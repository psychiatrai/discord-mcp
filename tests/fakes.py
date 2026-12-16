"""A fake Discord with synthetic IDs. Mirrors what the real API returns to the bot."""

from __future__ import annotations

from typing import Any

from discord_mcp.approvals import StaticApprovals
from discord_mcp.discord_api import NotFound
from discord_mcp.permissions import READ, VIEW_CHANNEL

GUILD = "100000000000000001"
OTHER_GUILD = "100000000000000002"  # bot is in it, the member isn't
NO_BOT_GUILD = "100000000000000003"  # member is in it, the bot isn't
BOT = "900000000000000001"
OWNER = "700000000000000009"
MEMBER = "700000000000000001"  # plain member, has the "eng" role
GUEST = "700000000000000002"  # in the server, no roles
OUTSIDER = "700000000000000003"  # not in the server
BANNED_MEMBER = "700000000000000004"  # eng role, but a member overwrite hides #eng

ROLE_ENG = "110000000000000001"
ROLE_BOT = "110000000000000002"

GENERAL = "200000000000000001"  # everyone can read
ENG = "200000000000000002"  # @everyone denied view; eng role and bot allowed
CLINICAL = "200000000000000003"  # eng role can read, bot denied
VOICE = "200000000000000004"
OTHER_CH = "200000000000000005"  # in OTHER_GUILD
NO_HISTORY = "200000000000000006"  # eng can view but not read history

THREAD_ENG = "300000000000000001"
PRIVATE_THREAD = "300000000000000002"
THREAD_CLINICAL = "300000000000000003"
DM = "400000000000000001"


def approved() -> StaticApprovals:
    """Both servers the bot is in are approved; NO_BOT_GUILD isn't."""
    return StaticApprovals({GUILD, OTHER_GUILD})


USER_TOKENS = {"token-member": MEMBER, "token-guest": GUEST, "token-outsider": OUTSIDER}


def msg(i: int, content: str) -> dict[str, Any]:
    return {
        "id": str(500000000000000000 + i),
        "author": {"id": "600000000000000001", "username": "dev-a", "global_name": "Dev A"},
        "timestamp": f"2026-12-16T00:00:{i % 60:02d}Z",
        "content": content,
    }


def ow(id_: str, type_: int, allow: int = 0, deny: int = 0) -> dict[str, Any]:
    return {"id": id_, "type": type_, "allow": str(allow), "deny": str(deny)}


class FakeDiscord:
    def __init__(self) -> None:
        self.guilds = {
            GUILD: {
                "id": GUILD,
                "owner_id": OWNER,
                "name": "Acme", "nsfw_level": 0,
                "roles": [
                    {"id": GUILD, "permissions": str(READ)},
                    {"id": ROLE_ENG, "permissions": "0"},
                    {"id": ROLE_BOT, "permissions": "0"},
                ],
            },
            OTHER_GUILD: {"id": OTHER_GUILD, "owner_id": OWNER, "name": "Other", "nsfw_level": 0, "roles": [{"id": OTHER_GUILD, "permissions": str(READ)}]},
        }
        self.members = {
            (GUILD, MEMBER): {"roles": [ROLE_ENG]},
            (GUILD, GUEST): {"roles": []},
            (GUILD, OWNER): {"roles": []},
            (GUILD, BANNED_MEMBER): {"roles": [ROLE_ENG]},
            (GUILD, BOT): {"roles": [ROLE_BOT]},
            (OTHER_GUILD, BOT): {"roles": []},
        }
        hide_from_everyone = ow(GUILD, 0, deny=VIEW_CHANNEL)
        self.channels: dict[str, dict[str, Any]] = {
            GENERAL: {"id": GENERAL, "type": 0, "guild_id": GUILD, "name": "general", "permission_overwrites": []},
            ENG: {
                "id": ENG, "type": 0, "guild_id": GUILD, "name": "engineering",
                "permission_overwrites": [
                    hide_from_everyone, ow(ROLE_ENG, 0, allow=READ), ow(ROLE_BOT, 0, allow=READ),
                    ow(BANNED_MEMBER, 1, deny=VIEW_CHANNEL),
                ],
            },
            CLINICAL: {
                "id": CLINICAL, "type": 0, "guild_id": GUILD, "name": "clinical",
                "permission_overwrites": [hide_from_everyone, ow(ROLE_ENG, 0, allow=READ)],
            },
            NO_HISTORY: {
                "id": NO_HISTORY, "type": 0, "guild_id": GUILD, "name": "announcements-only",
                "permission_overwrites": [ow(ROLE_ENG, 0, deny=1 << 16)],
            },
            VOICE: {"id": VOICE, "type": 2, "guild_id": GUILD, "name": "voice", "permission_overwrites": []},
            OTHER_CH: {"id": OTHER_CH, "type": 0, "guild_id": OTHER_GUILD, "name": "elsewhere", "permission_overwrites": []},
            THREAD_ENG: {"id": THREAD_ENG, "type": 11, "guild_id": GUILD, "parent_id": ENG, "name": "deploy"},
            PRIVATE_THREAD: {"id": PRIVATE_THREAD, "type": 12, "guild_id": GUILD, "parent_id": GENERAL},
            THREAD_CLINICAL: {"id": THREAD_CLINICAL, "type": 11, "guild_id": GUILD, "parent_id": CLINICAL},
            DM: {"id": DM, "type": 1},
        }
        self.history = [msg(i, f"message {i} deploy" if i % 2 else f"message {i}") for i in range(250, 0, -1)]
        self.content_reads: list[str] = []
        self.guild_calls: list[str] = []

    def _bot_sees(self, channel_id: str) -> bool:
        ch = self.channels[channel_id]
        if ch.get("type") == 1:
            return False
        if ch.get("type") in (11, 12):
            ch = self.channels[ch["parent_id"]]
        return ch["id"] != CLINICAL  # bot was denied #clinical

    # --- user-token call ---
    async def user_guilds(self, user_token: str) -> list[dict[str, Any]]:
        uid = USER_TOKENS.get(user_token)
        if uid is None:
            raise NotFound("bad token")
        ids = {g for (g, u) in self.members if u == uid}
        if uid == MEMBER:
            ids.add(NO_BOT_GUILD)
        return [{"id": g, "name": f"guild-{g[-1]}"} for g in sorted(ids)]

    # --- bot calls ---
    async def bot_user_id(self) -> str:
        return BOT

    async def bot_guild_ids(self) -> frozenset[str]:
        return frozenset(g for (g, u) in self.members if u == BOT)

    async def guild(self, guild_id: str) -> dict[str, Any]:
        self.guild_calls.append(guild_id)
        if guild_id not in self.guilds:
            raise NotFound("x")
        return self.guilds[guild_id]

    async def member(self, guild_id: str, user_id: str) -> dict[str, Any]:
        if (guild_id, user_id) not in self.members:
            raise NotFound("x")
        return self.members[(guild_id, user_id)]

    async def guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        return [c for c in self.channels.values() if c.get("guild_id") == guild_id and c["type"] not in (11, 12)]

    async def channel(self, channel_id: str) -> dict[str, Any]:
        if channel_id not in self.channels or not self._bot_sees(channel_id):
            raise NotFound("x")
        return self.channels[channel_id]

    async def messages(self, channel_id: str, limit: int, before: str | None = None, after: str | None = None):
        if not self._bot_sees(channel_id):
            raise NotFound("x")
        self.content_reads.append(channel_id)
        items = self.history
        if before:
            items = [m for m in items if int(m["id"]) < int(before)]
        return items[:limit]

    async def message(self, channel_id: str, message_id: str) -> dict[str, Any]:
        self.content_reads.append(channel_id)
        for m in self.history:
            if m["id"] == message_id:
                return m
        raise NotFound("x")

    async def active_threads(self, guild_id: str):
        return [c for c in self.channels.values() if c.get("type") in (11, 12) and c.get("guild_id") == guild_id]

    async def archived_public_threads(self, channel_id: str):
        return []


class PostingDiscord(FakeDiscord):
    """Adds Send Messages for the eng role and the bot in #engineering, and records posts."""

    def __init__(self) -> None:
        super().__init__()
        from discord_mcp.permissions import SEND_MESSAGES, SEND_MESSAGES_IN_THREADS

        send = READ | SEND_MESSAGES | SEND_MESSAGES_IN_THREADS
        self.channels[ENG]["permission_overwrites"] = [
            ow(GUILD, 0, deny=VIEW_CHANNEL), ow(ROLE_ENG, 0, allow=send), ow(ROLE_BOT, 0, allow=send),
            ow(BANNED_MEMBER, 1, deny=VIEW_CHANNEL),
        ]
        self.forum = "200000000000000007"
        self.channels[self.forum] = {"id": self.forum, "type": 15, "guild_id": GUILD, "name": "ideas",
                                     "permission_overwrites": [ow(ROLE_ENG, 0, allow=send), ow(ROLE_BOT, 0, allow=send)]}
        self.sent: list[dict[str, Any]] = []

    def _bot_can_send(self, channel_id: str) -> bool:
        ch = self.channels[channel_id]
        if ch.get("type") in (11, 12):
            ch = self.channels[ch["parent_id"]]
        return ch["id"] in (ENG, self.forum)  # admin granted Send Messages only here

    async def send_message(
        self, channel_id: str, content: str, reply_to: str | None = None, *, suppress_embeds: bool = False
    ) -> dict[str, Any]:
        if channel_id not in self.channels or not self._bot_sees(channel_id) or not self._bot_can_send(channel_id):
            raise NotFound("x")
        self.sent.append({"channel_id": channel_id, "content": content, "reply_to": reply_to, "suppress_embeds": suppress_embeds})
        return {"id": "510000000000000001"}
