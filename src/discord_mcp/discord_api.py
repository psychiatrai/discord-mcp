"""Minimal Discord REST client: GET requests, plus one POST to send a message.

Nothing is cached between requests except the bot's own user ID.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

API = "https://discord.com/api/v10"


class DiscordError(Exception):
    """Generic failure; the message never contains Discord payloads."""


class NotFound(DiscordError):
    """403 or 404: missing, or not visible to whoever asked."""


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
            "User-Agent": "DiscordBot (https://github.com/psychiatrai/discord-mcp, 0.3)",
        }
        for _ in range(3):
            resp = await self._http.request(method, f"{API}{path}", headers=headers, params=params, json=json)
            if resp.status_code == 429:
                retry = float(resp.json().get("retry_after", 1))
                await asyncio.sleep(min(retry, 5))
                continue
            if resp.status_code in (403, 404):
                raise NotFound("not found or not permitted")
            if resp.status_code >= 400:
                raise DiscordError(f"discord returned {resp.status_code}")
            return resp.json()
        raise DiscordError("rate limited")

    async def _get(
        self, path: str, params: dict[str, str] | None = None, *, user_token: str | None = None
    ) -> Any:
        return await self._request("GET", path, params, user_token=user_token)

    # --- as the signed-in person (their OAuth token, "guilds" scope) ---

    async def user_guilds(self, user_token: str) -> list[dict[str, Any]]:
        return _list(await self._get("/users/@me/guilds", {"limit": "200"}, user_token=user_token))

    # --- as the bot ---

    async def bot_user_id(self) -> str:
        if self._bot_user_id is None:
            self._bot_user_id = str(_obj(await self._get("/users/@me"))["id"])
        return self._bot_user_id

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

    async def send_message(self, channel_id: str, content: str, reply_to: str | None = None) -> dict[str, Any]:
        """Post as the bot. Mentions never ping anyone; @everyone, @here and roles are inert."""
        body: dict[str, Any] = {"content": content, "allowed_mentions": {"parse": [], "replied_user": False}}
        if reply_to:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": True}
        return _obj(await self._request("POST", f"/channels/{channel_id}/messages", json=body))
