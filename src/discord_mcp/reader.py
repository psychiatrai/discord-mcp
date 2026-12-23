"""Access to Discord, checked on the server for every call.

A person can read (or post in) a channel only when all of these hold:
- the channel is in a server (no DMs, no group DMs),
- the server was approved by this deployment's operator (see approvals.py),
- neither the server nor the channel is age-restricted,
- the bot can see it and read its history (Discord enforces this on every bot request),
- the person is a member of that server and can see the channel and read its history
  (or send messages there, for posting), computed from Discord's own roles and
  permission overwrites at the time of the call.
Posting also needs an admin to have given the bot itself (its role or the bot) Send Messages. What
@everyone may do doesn't count, so posting is off until someone turns it on. People under a Discord timeout, people who
haven't passed the server's membership screening, and locked threads can't take posts.
Private threads are never readable. Nothing is cached or stored, apart from per-minute
counters of how many calls each person made.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from discord_mcp.approvals import Approvals
from discord_mcp.discord_api import DiscordClient, NotFound, PostUnconfirmed, RateLimitedByDiscord, Rejected
from discord_mcp.permissions import (
    BYPASS_SLOWMODE, EMBED_LINKS, POST, POST_IN_THREAD, READ, READ_MESSAGE_HISTORY, SEND_MESSAGES,
    SEND_MESSAGES_IN_THREADS, can_read, channel_permissions, has, to_int,
)
from discord_mcp.rate_limit import (
    MemoryRateLimiter, MemorySlowMode, RateLimited, RateLimiter, SlowMode, SlowModeActive,
)

log = logging.getLogger("discord_mcp")

PUBLIC_THREAD_TYPES = {10, 11}  # announcement and public threads
PRIVATE_THREAD = 12
READABLE_TYPES = {0, 5, 15}  # text, announcement, forum
MAX_POST_CHARS = 2000
# Guild nsfw_level: 0 default, 2 safe. Anything else is refused: 1 explicit, 3 age-restricted, missing, or a level
# Discord adds later. Discord gives bots no reason (gore, gambling and so on) for a server or channel, only this
# level and each channel's nsfw flag.
ALLOWED_SERVER_LEVELS = {0, 2}
# Attachment and embed flags set by Discord's content scanning: explicit, gore, self-harm.
FLAGGED_MEDIA = 1 << 4 | 1 << 6 | 1 << 7

# The ID of the server the current tool call touched, for per-server usage totals.
current_server: ContextVar[str | None] = ContextVar("current_server", default=None)
ATTRIBUTION = "-# Posted via an AI assistant for"
SENDING = SEND_MESSAGES | SEND_MESSAGES_IN_THREADS
POSTING_OFF = (
    "Posting through this connector isn't turned on in this channel. A server admin can turn it on by giving the bot "
    "Send Messages (and Send Messages in Threads) there."
)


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
        when = datetime.fromisoformat(str(until))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when > datetime.now(UTC)


# Letters from other scripts (and digits) that look like Latin letters, as in "posted via".
# l, I, 1 and | all count as the same letter, since many fonts draw them alike.
_LOOKALIKES = str.maketrans(
    {
        "а": "a", "α": "a", "с": "c", "ϲ": "c", "ԁ": "d", "е": "e", "ε": "e", "і": "i", "ι": "i",
        "ӏ": "i", "l": "i", "1": "i", "|": "i", "ο": "o", "о": "o", "0": "o", "р": "p", "ρ": "p",
        "ѕ": "s", "τ": "t", "т": "t", "υ": "u", "ս": "u", "ν": "v", "ѵ": "v",
        "ᴀ": "a", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ɪ": "i", "ʟ": "i", "ᴏ": "o", "ᴘ": "p", "ꜱ": "s", "ᴛ": "t",
        "ᴜ": "u", "ᴠ": "v", "ꓑ": "p", "ꓳ": "o", "ꓢ": "s", "ꓔ": "t", "ꓰ": "e", "ꓓ": "d", "ꓦ": "v", "ꓲ": "i",
        "ꓮ": "a", "ꓚ": "c", "ꓡ": "i", "ꓴ": "u",
    }
)
_INVISIBLE_LETTERS = dict.fromkeys(map(ord, "\u115f\u1160\u3164\uffa0"))  # blank, but Python counts them as letters
_LIST_NUMBER = re.compile(r"^[\W_]*\d+[.)]\s")  # "1. " at the start of a line


def _skeleton(text: str) -> str:
    """Letters only, folded so that spacing, markdown, accents, invisible characters and common
    lookalike letters all compare equal."""
    plain = unicodedata.normalize("NFKC", text.translate(_INVISIBLE_LETTERS))
    plain = unicodedata.normalize("NFKD", _LIST_NUMBER.sub("", plain).casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c)).translate(_LOOKALIKES)
    return "".join(c for c in plain if c.isalnum())


# Any line starting "Posted via", so older posts' "Posted via Claude" lines and any assistant's name are covered.
_ATTRIBUTION_SKELETON = _skeleton("Posted via")


def _has_fake_attribution(text: str) -> bool:
    """True if a line starts like our attribution, so the post could pretend to be for someone else."""
    return any(_skeleton(line).startswith(_ATTRIBUTION_SKELETON) for line in text.splitlines())


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _unflagged(value: Any) -> list[dict[str, Any]]:
    """Attachments or embeds, without those Discord's content scanning marked as explicit, gore or self-harm."""
    return [v for v in _dicts(value) if not (isinstance(v.get("flags"), int) and v["flags"] & FLAGGED_MEDIA)]


def _footer(embed: dict[str, Any]) -> str:
    footer = embed.get("footer")
    return _text(footer.get("text")) if isinstance(footer, dict) else ""


def _embed_text(msg: dict[str, Any]) -> str:
    """Every word search should look at in a message's embeds."""
    parts: list[str] = []
    for embed in _unflagged(msg.get("embeds")):
        parts += [_text(embed.get("title")), _text(embed.get("description"))]
        for field in _dicts(embed.get("fields")):
            parts += [_text(field.get("name")), _text(field.get("value"))]
        parts.append(_footer(embed))
    return "\n".join(p for p in parts if p)


def snowflake(value: str) -> str:
    if not (value.isascii() and value.isdigit()) or not 15 <= len(value) <= 21:
        raise AccessDenied()
    return value


class Reader:
    def __init__(
        self,
        client: DiscordClient,
        approvals: Approvals,
        *,
        max_messages: int = 100,
        max_scan: int = 1000,
        max_chars: int = 4000,
        max_servers: int = 100,
        max_result_chars: int = 100_000,
        rate_limiter: RateLimiter | None = None,
        read_limiter: RateLimiter | None = None,
        slow_mode: SlowMode | None = None,
    ) -> None:
        self._client = client
        self._approvals = approvals
        self._max_messages = max_messages
        self._max_scan = max_scan
        self._max_chars = max_chars
        self._max_servers = max_servers
        self._max_result_chars = max_result_chars
        self._rate_limiter: RateLimiter = rate_limiter or MemoryRateLimiter(10)
        self._read_limiter: RateLimiter = read_limiter or MemoryRateLimiter(60)
        self._slow_mode: SlowMode = slow_mode or MemorySlowMode()

    async def _count_read(self, caller: Caller) -> None:
        try:
            await self._read_limiter.hit(caller.user_id)
        except RateLimited:
            raise ValueError("Too many requests in a minute. Please wait a moment.") from None

    async def ensure_not_blocked(self, caller: Caller) -> None:
        """Deny everything to a person the operator blocked after a misuse report."""
        try:
            blocked = await self._approvals.is_blocked_user(caller.user_id)
        except Exception:  # store unreachable: deny
            log.warning("block check failed user=%s", caller.user_id)
            blocked = True
        if blocked:
            raise AccessDenied()

    async def _guild_allowed(self, guild_id: str | None) -> bool:
        if not guild_id:
            return False
        try:
            return await self._approvals.is_approved(guild_id)
        except Exception:  # approval store unreachable: deny
            log.warning("approval check failed server=%s", guild_id)
            return False

    async def _listable(self, guild_id: str) -> bool:
        """Approved and not age-restricted, so even a restricted server's name isn't passed on."""
        if not await self._guild_allowed(guild_id):
            return False
        try:
            guild = await self._client.guild(guild_id)
        except (NotFound, Rejected):
            return False
        return guild.get("nsfw_level") in ALLOWED_SERVER_LEVELS

    async def _guild_context(self, guild_id: str, user_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """Guild and the caller's membership. Deny if the server isn't approved, is age-restricted,
        or either is missing."""
        if not await self._guild_allowed(guild_id):
            raise AccessDenied()
        try:
            guild, member = await asyncio.gather(
                self._client.guild(guild_id),
                self._client.member(guild_id, user_id),
            )
        except (NotFound, Rejected):
            raise AccessDenied() from None
        if guild.get("nsfw_level") not in ALLOWED_SERVER_LEVELS:
            raise AccessDenied()
        current_server.set(guild_id)
        return guild, member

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

    async def _check(self, channel_id: str, caller: Caller) -> dict[str, Any]:
        """Return the channel if the caller may read it; otherwise raise AccessDenied."""
        channel, _ = await self._access(channel_id, caller)
        return channel

    async def _access(
        self, channel_id: str, caller: Caller, *, post: bool = False, reply: bool = False
    ) -> tuple[dict[str, Any], int]:
        """The channel and the caller's permissions there, if they may read it (or post in it)."""
        channel_id = snowflake(channel_id)
        try:
            channel = await self._client.channel(channel_id)
        except (NotFound, Rejected):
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
            except (NotFound, Rejected):
                raise AccessDenied() from None
        elif ctype in READABLE_TYPES:
            base = channel
        else:
            raise AccessDenied()  # private threads, voice, categories, unknown types

        if base.get("guild_id") != guild_id or base.get("type") not in READABLE_TYPES:
            raise AccessDenied()
        if channel.get("nsfw") or base.get("nsfw"):
            raise AccessDenied()  # age-restricted channels are never read or posted in
        if post and ctype == 15:
            raise AccessDenied()  # forums take posts as new threads, which we don't create
        if post and (channel.get("thread_metadata") or {}).get("locked"):
            # Only Manage Threads can post in a locked thread; the bot may have it when the person doesn't.
            raise AccessDenied()
        needed = READ
        if post:
            needed = POST_IN_THREAD if ctype in PUBLIC_THREAD_TYPES else POST
            if reply:
                needed |= READ_MESSAGE_HISTORY  # Discord asks this of anyone who replies
        guild, member = await self._guild_context(guild_id, caller.user_id)
        if post and (_timed_out(member) or member.get("pending")):
            # Discord blocks timed-out members, and members who haven't passed membership screening.
            log.info("denied user=%s channel=%s reason=member_state", caller.user_id, channel_id)
            raise AccessDenied()
        perms = self._perms(guild, member, caller.user_id, base)
        if not has(perms, needed):
            log.info("denied user=%s channel=%s reason=permissions", caller.user_id, channel_id)
            raise AccessDenied()
        if post and not await self._bot_may_post(guild, base, needed):
            log.info("denied user=%s channel=%s reason=posting_off", caller.user_id, channel_id)
            raise ValueError(POSTING_OFF)  # only said to someone who may post here themselves
        return channel, perms

    async def _bot_may_post(self, guild: dict[str, Any], channel: dict[str, Any], needed: int) -> bool:
        """True if an admin gave the bot itself permission to send here. A bot also gets whatever @everyone
        may do, which on most servers includes sending, so that part is left out."""
        guild_id = str(guild.get("id"))
        sending = needed & SENDING
        try:
            bot_id = await self._client.bot_user_id()
            bot = await self._client.member(guild_id, bot_id)
        except (NotFound, Rejected):
            return False

        def without(item: dict[str, Any], key: str) -> dict[str, Any]:
            return {**item, key: to_int(item.get(key)) & ~sending} if str(item.get("id")) == guild_id else item

        roles = [without(r, "permissions") for r in guild.get("roles") or []]
        overwrites = [without(o, "allow") for o in channel.get("permission_overwrites") or []]
        perms = self._perms({**guild, "roles": roles}, bot, bot_id, {**channel, "permission_overwrites": overwrites})
        return has(perms, needed)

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
        if ref.get("type") == 1:
            out["forwarded"] = True  # its text came from another channel, so it isn't read here
        elif ref.get("message_id"):
            out["reply_to"] = ref["message_id"]
        thread = msg.get("thread") or {}
        if thread.get("id") and thread.get("type") in PUBLIC_THREAD_TYPES:
            out["thread"] = {"id": thread["id"], "name": thread.get("name")}
        files = [a.get("filename") for a in _unflagged(msg.get("attachments")) if a.get("filename")]
        if files:
            out["attachments"] = files
        embeds = self._format_embeds(msg)
        if embeds:
            out["embeds"] = embeds
        return out

    def _format_embeds(self, msg: dict[str, Any]) -> list[dict[str, Any]]:
        """The text of a message's embeds. Alert bots often put everything here and leave the message empty.
        All of one message's embeds share a single max_chars allowance."""
        left = self._max_chars

        def cut(value: Any) -> str:
            nonlocal left
            text = _text(value)
            kept = text[:left]
            left -= len(kept)
            return kept + (" [truncated]" if len(kept) < len(text) else "")

        out: list[dict[str, Any]] = []
        for embed in _unflagged(msg.get("embeds")):
            if left <= 0:
                break
            item: dict[str, Any] = {}
            for key in ("title", "description"):
                if text := cut(embed.get(key)):
                    item[key] = text
            fields = []
            for field in _dicts(embed.get("fields")):
                if left <= 0:
                    break
                fields.append({"name": cut(field.get("name")), "value": cut(field.get("value"))})
            if fields:
                item["fields"] = fields
            if footer := cut(_footer(embed)):
                item["footer"] = footer
            # A picture or video has no text; say it's there.
            out.append(item or {"type": _text(embed.get("type")) or "unknown"})
        return out

    def _capped(self, msgs: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
        """Format messages until the result reaches max_result_chars. True if some were left out."""
        out: list[dict[str, Any]] = []
        size = 0
        for m in msgs:
            item = self._format(m)
            size += len(json.dumps(item, ensure_ascii=False))
            if out and size > self._max_result_chars:
                return out, True
            out.append(item)
        return out, False

    # ---- tools ----

    async def list_servers(self, caller: Caller) -> list[dict[str, Any]]:
        """Servers the caller is in that also have the bot (and that this deployment allows)."""
        await self._count_read(caller)
        try:
            mine, bot_guilds = await asyncio.gather(
                self._client.user_guilds(caller.user_token), self._client.bot_guild_ids()
            )
        except (NotFound, Rejected):
            raise AccessDenied() from None
        candidates = [g for g in mine if str(g.get("id")) in bot_guilds][: self._max_servers]
        approved = await asyncio.gather(*(self._listable(str(g["id"])) for g in candidates))
        return [{"id": str(g["id"]), "name": g.get("name")} for g, ok in zip(candidates, approved, strict=True) if ok]

    async def list_channels(self, guild_id: str, caller: Caller) -> list[dict[str, Any]]:
        await self._count_read(caller)
        guild_id = snowflake(guild_id)
        guild, member = await self._guild_context(guild_id, caller.user_id)
        try:
            bot_id = await self._client.bot_user_id()
            bot_member = await self._client.member(guild_id, bot_id)
            channels = await self._client.guild_channels(guild_id)
        except (NotFound, Rejected):
            raise AccessDenied() from None
        out = []
        for ch in channels:
            if ch.get("type") not in READABLE_TYPES or ch.get("nsfw"):
                continue
            if not can_read(self._perms(guild, member, caller.user_id, ch)):
                continue
            if not can_read(self._perms(guild, bot_member, bot_id, ch)):
                continue
            out.append({"id": ch["id"], "name": ch.get("name"), "type": "forum" if ch.get("type") == 15 else "text", "topic": ch.get("topic")})
        return out

    async def list_threads(self, channel_id: str, caller: Caller, include_archived: bool = False) -> list[dict[str, Any]]:
        await self._count_read(caller)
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
        except (NotFound, Rejected):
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
    ) -> dict[str, Any]:
        """Newest messages first from Discord; returned oldest first. `more` means some were left out for size."""
        await self._count_read(caller)
        before = snowflake(before) if before else None
        after = snowflake(after) if after else None
        if before and after:
            raise ValueError("Use either before or after, not both.")  # Discord takes only one
        await self._check(channel_id, caller)
        limit = max(1, min(limit, self._max_messages))
        try:
            msgs = await self._client.messages(channel_id, limit, before=before, after=after)
        except (NotFound, Rejected):
            raise AccessDenied() from None
        items, more = self._capped(msgs)  # Discord returns newest first; keep the newest when capping
        items.reverse()  # oldest first
        log.info("read_messages user=%s channel=%s count=%d more=%s", caller.user_id, channel_id, len(items), more)
        return {"messages": items, "more": more}

    async def get_message(self, channel_id: str, message_id: str, caller: Caller) -> dict[str, Any]:
        await self._count_read(caller)
        message_id = snowflake(message_id)
        await self._check(channel_id, caller)
        try:
            msg = await self._client.message(channel_id, message_id)
        except (NotFound, Rejected):
            raise AccessDenied() from None
        return self._format(msg)

    async def search_recent(self, channel_id: str, query: str, caller: Caller, scan: int = 500) -> dict[str, Any]:
        """Case-insensitive text match over recent history (bots have no search API). Newest first.
        If Discord's rate limit cuts the search short, returns what it found, with `complete` false."""
        await self._count_read(caller)
        await self._check(channel_id, caller)
        needle = query.strip().lower()
        if not needle:
            return {"messages": [], "more": False, "scanned": 0, "complete": True}
        scan = max(1, min(scan, self._max_scan))
        found: list[dict[str, Any]] = []
        before: str | None = None
        seen = 0
        complete = True
        try:
            while seen < scan:
                try:
                    batch = await self._client.messages(channel_id, min(100, scan - seen), before=before)
                except RateLimitedByDiscord:
                    if not seen:
                        raise  # nothing to return
                    complete = False
                    break
                if not batch:
                    break
                seen += len(batch)
                found += [
                    m for m in batch if needle in str(m.get("content") or "").lower() or needle in _embed_text(m).lower()
                ]
                before = str(batch[-1]["id"])
        except (NotFound, Rejected):
            raise AccessDenied() from None
        items, more = self._capped(found)
        log.info(
            "search_recent user=%s channel=%s scanned=%d hits=%d complete=%s",
            caller.user_id, channel_id, seen, len(found), complete,
        )
        return {"messages": items, "more": more, "scanned": seen, "complete": complete}

    async def _start_slow_mode(self, channel: dict[str, Any], perms: int, caller: Caller) -> float | None:
        """Discord doesn't apply slow mode to bots, so we apply the channel's (or thread's) own wait
        to each person. As in Discord, only Bypass Slowmode (or owner or admin) skips it.
        Returns when the wait ends, or None if there isn't one."""
        try:
            seconds = int(channel.get("rate_limit_per_user") or 0)
        except (TypeError, ValueError):
            seconds = 0
        if seconds <= 0 or has(perms, BYPASS_SLOWMODE):
            return None
        try:
            return await self._slow_mode.claim(caller.user_id, str(channel.get("id")), min(seconds, 21600))
        except SlowModeActive as exc:
            raise ValueError(
                f"This channel has slow mode on. You can post here again in {exc.wait_seconds} seconds."
            ) from None

    async def _cancel_slow_mode(self, channel: dict[str, Any], caller: Caller, until: float | None) -> None:
        """Nothing was posted, so the person shouldn't have to wait."""
        if until is None:
            return
        try:
            await self._slow_mode.release(caller.user_id, str(channel.get("id")), until)
        except Exception:  # the wait then just runs out; report the failed post, not this
            log.warning("slow mode release failed user=%s channel=%s", caller.user_id, channel.get("id"))

    async def post_message(
        self, channel_id: str, text: str, caller: Caller, reply_to: str | None = None
    ) -> dict[str, Any]:
        """Post as the bot, attributed to the caller. Mentions never ping."""
        reply_to = snowflake(reply_to) if reply_to else None
        body = text.strip()
        if not body:
            raise ValueError("Message is empty.")
        if _has_fake_attribution(body):
            # Refused rather than quietly edited, so the person sees exactly what gets posted.
            raise ValueError(
                'Please remove the line that starts like "Posted via ...". The connector adds its own line saying who asked for the post.'
            )
        # Counted before the access check on purpose, so denied attempts can't be used to probe quickly.
        try:
            await self._rate_limiter.hit(caller.user_id)
        except RateLimited:
            raise ValueError("Too many posts in a minute. Please wait a moment.") from None
        channel, perms = await self._access(channel_id, caller, post=True, reply=reply_to is not None)
        content = f"{body}\n{ATTRIBUTION} <@{caller.user_id}>"
        if len(content) > MAX_POST_CHARS:
            raise ValueError(f"Message is too long (Discord allows {MAX_POST_CHARS} characters including the attribution).")
        slow_until = await self._start_slow_mode(channel, perms, caller)
        try:
            # The bot may be allowed link previews when the person isn't.
            sent = await self._client.send_message(
                channel_id, content, reply_to, suppress_embeds=not has(perms, EMBED_LINKS)
            )
        except PostUnconfirmed:
            log.warning("post_message unconfirmed user=%s channel=%s", caller.user_id, channel_id)
            raise ValueError(
                "Discord didn't confirm this post. It may have gone through: check the channel before trying again."
            ) from None
        except RateLimitedByDiscord:
            await self._cancel_slow_mode(channel, caller, slow_until)
            raise
        except (NotFound, Rejected):
            await self._cancel_slow_mode(channel, caller, slow_until)
            raise AccessDenied() from None
        log.info("post_message user=%s channel=%s message=%s", caller.user_id, channel_id, sent.get("id"))
        return {"id": sent.get("id"), "channel_id": channel_id}
