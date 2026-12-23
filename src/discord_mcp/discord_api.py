"""Minimal Discord REST client: GET requests, one POST to send a message, and one DELETE for the bot to leave a server.

Nothing about people or messages is cached. Only the bot's own user ID and the list of
server IDs the bot is in are kept in memory (the list for 5 minutes).
"""

from __future__ import annotations

import asyncio
import random
import time
from contextvars import ContextVar
from typing import Any

import httpx

API = "https://discord.com/api/v10"
MAX_RETRY_WAIT = 10.0  # seconds; longer waits fail fast instead of holding the request open
MIN_RETRY_WAIT = 0.5
MAX_RETRIES = 5  # per request, so many short waits can't turn into a stream of refused requests
MAX_TOTAL_WAIT = 25.0  # seconds one tool call may spend waiting on rate limits (the function stops at 60)
# When the current tool call must stop waiting (time.monotonic). start_call sets it; without it each request gets its own.
_wait_until: ContextVar[float | None] = ContextVar("wait_until", default=None)
BOT_GUILDS_TTL = 300.0
GUILD_PAGE = 200
SUPPRESS_EMBEDS = 1 << 2  # message flag: no link previews
MAX_GUILD_PAGES = 25  # up to 5,000 servers


def start_call() -> None:
    """Give one tool call a single waiting allowance, shared by every Discord request it makes."""
    _wait_until.set(time.monotonic() + MAX_TOTAL_WAIT)


class DiscordError(Exception):
    """Generic failure; the message never contains Discord payloads."""


class NotFound(DiscordError):
    """403 or 404: missing, or not visible to whoever asked."""


class Rejected(DiscordError):
    """Another 4xx: Discord refused the request, so nothing happened."""


class RateLimitedByDiscord(DiscordError):
    """Discord asked us to wait longer than we hold a request open."""


class PostUnconfirmed(DiscordError):
    """Discord may have accepted the message, but we never got a clear answer."""


def _obj(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise DiscordError("unexpected response shape")
    return data


def _list(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise DiscordError("unexpected response shape")
    return data


class DiscordClient:
    def __init__(self, bot_token: str, http: httpx.AsyncClient | None = None) -> None:
        self._http = http or httpx.AsyncClient(timeout=15)
        self._bot_auth = f"Bot {bot_token}"
        self._bot_user_id: str | None = None
        self._bot_guilds: tuple[float, frozenset[str]] | None = None

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        *,
        user_token: str | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        headers = {
            "Authorization": f"Bearer {user_token}" if user_token else self._bot_auth,
            "User-Agent": "DiscordBot (https://github.com/psychiatrai/discord-mcp, 0.1.0)",
        }
        until = _wait_until.get() or time.monotonic() + MAX_TOTAL_WAIT
        retries = 0
        while True:
            resp = await self._http.request(method, f"{API}{path}", headers=headers, params=params, json=json)
            if resp.status_code == 429:
                try:
                    retry = float(resp.json().get("retry_after", 1))
                except (ValueError, AttributeError, TypeError):
                    retry = MAX_RETRY_WAIT + 1  # not Discord's JSON (e.g. a Cloudflare block): don't retry
                # A little extra, different each time, so copies waiting on the same limit don't all return at once.
                wait = max(MIN_RETRY_WAIT, retry) + random.uniform(0, 0.5)
                if retries >= MAX_RETRIES or not retry <= MAX_RETRY_WAIT or time.monotonic() + wait > until:
                    raise RateLimitedByDiscord("rate limited")
                retries += 1
                await asyncio.sleep(wait)
                continue
            if resp.status_code in (403, 404):
                raise NotFound("not found or not permitted")
            if 400 <= resp.status_code < 500:
                raise Rejected(f"discord returned {resp.status_code}")
            if resp.status_code >= 500:
                raise DiscordError(f"discord returned {resp.status_code}")
            if resp.status_code == 204:
                return None
            try:
                return resp.json()
            except ValueError:
                raise DiscordError("unreadable response") from None

    async def _get(
        self, path: str, params: dict[str, str] | None = None, *, user_token: str | None = None
    ) -> Any:
        return await self._request("GET", path, params, user_token=user_token)

    # --- as the signed-in person (their OAuth token, "guilds" scope) ---

    async def _all_guilds(self, user_token: str | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        params = {"limit": str(GUILD_PAGE)}
        for _ in range(MAX_GUILD_PAGES):
            page = _list(await self._get("/users/@me/guilds", params, user_token=user_token))
            out += page
            if len(page) < GUILD_PAGE:
                break
            params = {"limit": str(GUILD_PAGE), "after": str(page[-1]["id"])}
        return out

    async def user_guilds(self, user_token: str) -> list[dict[str, Any]]:
        return await self._all_guilds(user_token)

    # --- as the bot ---

    async def all_bot_guilds(self) -> list[dict[str, Any]]:
        """Every server the bot is in, fresh (no cache). Used by the daily clean-up."""
        return await self._all_guilds(None)

    async def leave_guild(self, guild_id: str) -> None:
        """The bot leaves a server. Only the daily clean-up calls this, never a person's request."""
        await self._request("DELETE", f"/users/@me/guilds/{guild_id}")

    async def bot_user_id(self) -> str:
        if self._bot_user_id is None:
            self._bot_user_id = str(_obj(await self._get("/users/@me"))["id"])
        return self._bot_user_id

    async def bot_guild_ids(self) -> frozenset[str]:
        """Servers the bot is in. One paged call instead of probing each server (which Discord
        would count as invalid requests for servers the bot isn't in)."""
        now = time.time()  # not monotonic(): that may stop while Lambda freezes an idle copy
        if self._bot_guilds is None or not 0 <= now - self._bot_guilds[0] <= BOT_GUILDS_TTL:
            ids = frozenset(str(g["id"]) for g in await self._all_guilds(None))
            self._bot_guilds = (now, ids)
        return self._bot_guilds[1]

    async def guild(self, guild_id: str) -> dict[str, Any]:
        return _obj(await self._get(f"/guilds/{guild_id}"))

    async def member(self, guild_id: str, user_id: str) -> dict[str, Any]:
        return _obj(await self._get(f"/guilds/{guild_id}/members/{user_id}"))

    async def guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        return _list(await self._get(f"/guilds/{guild_id}/channels"))

    async def channel(self, channel_id: str) -> dict[str, Any]:
        return _obj(await self._get(f"/channels/{channel_id}"))

    async def messages(
        self, channel_id: str, limit: int, before: str | None = None, after: str | None = None
    ) -> list[dict[str, Any]]:
        params = {"limit": str(limit)}
        if before:
            params["before"] = before
        if after:
            params["after"] = after
        return _list(await self._get(f"/channels/{channel_id}/messages", params))

    async def message(self, channel_id: str, message_id: str) -> dict[str, Any]:
        return _obj(await self._get(f"/channels/{channel_id}/messages/{message_id}"))

    async def active_threads(self, guild_id: str) -> list[dict[str, Any]]:
        return _list(_obj(await self._get(f"/guilds/{guild_id}/threads/active")).get("threads", []))

    async def archived_public_threads(self, channel_id: str) -> list[dict[str, Any]]:
        data = _obj(await self._get(f"/channels/{channel_id}/threads/archived/public", {"limit": "50"}))
        return _list(data.get("threads", []))

    async def send_message(
        self, channel_id: str, content: str, reply_to: str | None = None, *, suppress_embeds: bool = False
    ) -> dict[str, Any]:
        """Post as the bot. Mentions never ping anyone; @everyone, @here and roles are inert."""
        body: dict[str, Any] = {"content": content, "allowed_mentions": {"parse": [], "replied_user": False}}
        if suppress_embeds:
            body["flags"] = SUPPRESS_EMBEDS
        if reply_to:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": True}
        try:
            return _obj(await self._request("POST", f"/channels/{channel_id}/messages", json=body))
        except (NotFound, Rejected, RateLimitedByDiscord):
            raise  # Discord said no: nothing was posted
        except (httpx.HTTPError, ValueError, DiscordError):  # timeout, 5xx or an unreadable reply
            raise PostUnconfirmed("no clear answer from discord") from None
