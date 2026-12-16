"""Access to Discord, checked on the server for every call.

A person can read (or post in) a channel only when all of these hold:
- the channel is in a server (no DMs, no group DMs),
- the server is allowed by this deployment (ALLOWED_GUILD_IDS, when set),
- the bot can see it and read its history (Discord enforces this on every bot request),
- the person is a member of that server and can see the channel and read its history
  (or send messages there, for posting), computed from Discord's own roles and
  permission overwrites at the time of the call.
Posting also needs the bot to have Send Messages there, which Discord enforces; server
admins opt in per channel by granting it. People under a Discord timeout can't post.
Private threads are never readable. Nothing is cached or stored.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from discord_mcp.discord_api import DiscordClient, DiscordError, NotFound
from discord_mcp.permissions import POST, POST_IN_THREAD, READ, can_read, channel_permissions, has
from discord_mcp.rate_limit import MemoryRateLimiter, RateLimited, RateLimiter

log = logging.getLogger("discord_mcp")

PUBLIC_THREAD_TYPES = {10, 11}  # announcement and public threads
PRIVATE_THREAD = 12
READABLE_TYPES = {0, 5, 15}  # text, announcement, forum
MAX_POST_CHARS = 2000


@dataclass(frozen=True)
class Caller:
    user_id: str
    user_token: str  # the person's Discord OAuth token; used only to list their servers


class AccessDenied(Exception):
    """Raised for anything the caller can't read. Message is generic on purpose."""

    def __init__(self) -> None:
        super().__init__("That isn't available to you through this connector.")


def _timed_out(member: dict[str, Any]) -> bool:
    """True while a moderator's timeout is active. Unreadable values count as timed out."""
    until = member.get("communication_disabled_until")
    if not until:
        return False
    try:
        return datetime.fromisoformat(str(until)) > datetime.now(UTC)
    except ValueError:
        return True


def snowflake(value: str) -> str:
    if not value.isdigit() or not 15 <= len(value) <= 21:
        raise AccessDenied()
    return value


class Reader:
    def __init__(
        self,
        client: DiscordClient,
        allowed_guild_ids: Iterable[str] = (),
        *,
        max_messages: int = 100,
        max_scan: int = 1000,
        max_chars: int = 4000,
        max_servers: int = 100,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self._client = client
        self._allowed_guilds = frozenset(allowed_guild_ids)
        self._max_messages = max_messages
        self._max_scan = max_scan
        self._max_chars = max_chars
        self._max_servers = max_servers
        self._rate_limiter: RateLimiter = rate_limiter or MemoryRateLimiter(10)

    def _guild_allowed(self, guild_id: str | None) -> bool:
        if not guild_id:
            return False
        return not self._allowed_guilds or guild_id in self._allowed_guilds

    async def _guild_context(self, guild_id: str, user_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Guild, the caller's membership and the bot's membership. Deny if either is missing."""
        if not self._guild_allowed(guild_id):
            raise AccessDenied()
        try:
            bot_id = await self._client.bot_user_id()
            guild, member, bot_member = await asyncio.gather(
                self._client.guild(guild_id),
                self._client.member(guild_id, user_id),
                self._client.member(guild_id, bot_id),
            )
        except NotFound:
            raise AccessDenied() from None
        return guild, member, bot_member

    @staticmethod
    def _perms(guild: dict[str, Any], member: dict[str, Any], user_id: str, channel: dict[str, Any]) -> int:
        roles = {str(r.get("id")): r.get("permissions") for r in guild.get("roles") or []}
        return channel_permissions(
            guild_id=str(guild.get("id")),
            owner_id=str(guild["owner_id"]) if guild.get("owner_id") else None,
            user_id=user_id,
            member_role_ids=[str(r) for r in member.get("roles") or []],
            roles=roles,
            overwrites=channel.get("permission_overwrites") or [],
        )

    async def _check(self, channel_id: str, caller: Caller, *, post: bool = False) -> dict[str, Any]:
        """Return the channel if the caller may read it (or post in it); otherwise raise AccessDenied."""
        channel_id = snowflake(channel_id)
        try:
            channel = await self._client.channel(channel_id)
        except DiscordError:
            raise AccessDenied() from None
        guild_id = channel.get("guild_id")
        if not isinstance(guild_id, str):
            raise AccessDenied()  # DMs and group DMs

        ctype = channel.get("type")
        if ctype in PUBLIC_THREAD_TYPES:
            parent_id = channel.get("parent_id")
            if not isinstance(parent_id, str):
                raise AccessDenied()
            try:
                base = await self._client.channel(parent_id)
            except DiscordError:
                raise AccessDenied() from None
        elif ctype in READABLE_TYPES:
            base = channel
        else:
            raise AccessDenied()  # private threads, voice, categories, unknown types

        if base.get("guild_id") != guild_id:
            raise AccessDenied()
        if post and ctype == 15:
            raise AccessDenied()  # forums take posts as new threads, which we don't create
        needed = READ
        if post:
            needed = POST_IN_THREAD if ctype in PUBLIC_THREAD_TYPES else POST
        guild, member, _ = await self._guild_context(guild_id, caller.user_id)
        if post and _timed_out(member):
            log.info("denied user=%s channel=%s reason=timeout", caller.user_id, channel_id)
            raise AccessDenied()
        if not has(self._perms(guild, member, caller.user_id, base), needed):
            log.info("denied user=%s channel=%s reason=permissions", caller.user_id, channel_id)
            raise AccessDenied()
        return channel

    def _format(self, msg: dict[str, Any]) -> dict[str, Any]:
        author = msg.get("author") or {}
        content = str(msg.get("content") or "")
        truncated = len(content) > self._max_chars
        out: dict[str, Any] = {
            "id": msg.get("id"),
            "author": author.get("global_name") or author.get("username"),
            "author_id": author.get("id"),
            "bot": bool(author.get("bot")),
            "timestamp": msg.get("timestamp"),
            "content": content[: self._max_chars] + (" [truncated]" if truncated else ""),
        }
        if msg.get("edited_timestamp"):
            out["edited"] = msg["edited_timestamp"]
        ref = msg.get("message_reference") or {}
        if ref.get("message_id"):
            out["reply_to"] = ref["message_id"]
        thread = msg.get("thread") or {}
        if thread.get("id") and thread.get("type") in PUBLIC_THREAD_TYPES:
            out["thread"] = {"id": thread["id"], "name": thread.get("name")}
        files = [a.get("filename") for a in msg.get("attachments") or [] if a.get("filename")]
        if files:
            out["attachments"] = files
        if msg.get("embeds"):
            out["embeds"] = len(msg["embeds"])
        return out

    # ---- tools ----

    async def list_servers(self, caller: Caller) -> list[dict[str, Any]]:
        """Servers the caller is in that also have the bot (and that this deployment allows)."""
        try:
            mine = await self._client.user_guilds(caller.user_token)
        except DiscordError:
            raise AccessDenied() from None
        candidates = [g for g in mine if self._guild_allowed(str(g.get("id")))][: self._max_servers]
        sem = asyncio.Semaphore(5)

        async def has_bot(g: dict[str, Any]) -> dict[str, Any] | None:
            async with sem:
                try:
                    await self._client.guild(str(g["id"]))
                except DiscordError:
                    return None
            return {"id": str(g["id"]), "name": g.get("name")}

        found = await asyncio.gather(*(has_bot(g) for g in candidates))
        return [g for g in found if g is not None]

    async def list_channels(self, guild_id: str, caller: Caller) -> list[dict[str, Any]]:
        guild_id = snowflake(guild_id)
        guild, member, bot_member = await self._guild_context(guild_id, caller.user_id)
        bot_id = await self._client.bot_user_id()
        try:
            channels = await self._client.guild_channels(guild_id)
        except DiscordError:
            raise AccessDenied() from None
        out = []
        for ch in channels:
            if ch.get("type") not in READABLE_TYPES:
                continue
            if not can_read(self._perms(guild, member, caller.user_id, ch)):
                continue
            if not can_read(self._perms(guild, bot_member, bot_id, ch)):
                continue
            out.append({"id": ch["id"], "name": ch.get("name"), "type": "forum" if ch.get("type") == 15 else "text", "topic": ch.get("topic")})
        return out

    async def list_threads(self, channel_id: str, caller: Caller, include_archived: bool = False) -> list[dict[str, Any]]:
        channel = await self._check(channel_id, caller)
        if channel.get("type") not in READABLE_TYPES:
            raise AccessDenied()
        try:
            threads = [
                t
                for t in await self._client.active_threads(str(channel["guild_id"]))
                if t.get("parent_id") == channel["id"]
            ]
            if include_archived:
                threads += await self._client.archived_public_threads(channel["id"])
        except DiscordError:
            raise AccessDenied() from None
        return [
            {
                "id": t["id"],
                "name": t.get("name"),
                "message_count": t.get("message_count"),
                "archived": bool((t.get("thread_metadata") or {}).get("archived")),
            }
            for t in threads
            if t.get("type") in PUBLIC_THREAD_TYPES
        ]

    async def read_messages(
        self, channel_id: str, caller: Caller, limit: int = 50, before: str | None = None, after: str | None = None
    ) -> list[dict[str, Any]]:
        before = snowflake(before) if before else None
        after = snowflake(after) if after else None
        await self._check(channel_id, caller)
        limit = max(1, min(limit, self._max_messages))
        try:
            msgs = await self._client.messages(channel_id, limit, before=before, after=after)
        except DiscordError:
            raise AccessDenied() from None
        log.info("read_messages user=%s channel=%s count=%d", caller.user_id, channel_id, len(msgs))
        return [self._format(m) for m in reversed(msgs)]  # oldest first

    async def get_message(self, channel_id: str, message_id: str, caller: Caller) -> dict[str, Any]:
        message_id = snowflake(message_id)
        await self._check(channel_id, caller)
        try:
            msg = await self._client.message(channel_id, message_id)
        except DiscordError:
            raise AccessDenied() from None
        return self._format(msg)

    async def search_recent(self, channel_id: str, query: str, caller: Caller, scan: int = 500) -> list[dict[str, Any]]:
        """Case-insensitive text match over recent history (bots have no search API)."""
        await self._check(channel_id, caller)
        needle = query.strip().lower()
        if not needle:
            return []
        scan = max(1, min(scan, self._max_scan))
        found: list[dict[str, Any]] = []
        before: str | None = None
        seen = 0
        try:
            while seen < scan:
                batch = await self._client.messages(channel_id, min(100, scan - seen), before=before)
                if not batch:
                    break
                seen += len(batch)
                found += [m for m in batch if needle in str(m.get("content") or "").lower()]
                before = str(batch[-1]["id"])
        except DiscordError:
            raise AccessDenied() from None
        log.info("search_recent user=%s channel=%s scanned=%d hits=%d", caller.user_id, channel_id, seen, len(found))
        return [self._format(m) for m in found]

    async def post_message(
        self, channel_id: str, text: str, caller: Caller, reply_to: str | None = None
    ) -> dict[str, Any]:
        """Post as the bot, attributed to the caller. Mentions never ping."""
        reply_to = snowflake(reply_to) if reply_to else None
        body = text.strip()
        if not body:
            raise ValueError("Message is empty.")
        try:
            await self._rate_limiter.hit(caller.user_id)
        except RateLimited:
            raise ValueError("Too many posts in a minute. Please wait a moment.") from None
        await self._check(channel_id, caller, post=True)
        content = f"{body}\n-# Posted via Claude for <@{caller.user_id}>"
        if len(content) > MAX_POST_CHARS:
            raise ValueError(f"Message is too long (Discord allows {MAX_POST_CHARS} characters including the attribution).")
        try:
            sent = await self._client.send_message(channel_id, content, reply_to)
        except DiscordError:
            raise AccessDenied() from None
        log.info("post_message user=%s channel=%s message=%s", caller.user_id, channel_id, sent.get("id"))
        return {"id": sent.get("id"), "channel_id": channel_id}
