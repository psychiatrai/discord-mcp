"""Daily clean-up: the bot leaves servers unapproved for 7 days, and nothing else. Synthetic IDs only."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from discord_mcp import app_secrets, cleanup, config
from discord_mcp.approvals import StaticApprovals
from discord_mcp.cleanup import MAX_LEAVES_PER_RUN, leave_unapproved
from discord_mcp.discord_api import DiscordClient, NotFound

NOW = datetime(2026, 12, 16, tzinfo=UTC)
BOT = "900000000000000001"
APPROVED = "100000000000000001"
OLD = "100000000000000002"  # unapproved, bot joined 8 days ago
NEW = "100000000000000003"  # unapproved, bot joined 2 days ago
BROKEN = "100000000000000004"  # Discord won't say when the bot joined


class FakeBot:
    def __init__(self, joined: dict[str, datetime | None]) -> None:
        self.joined = joined
        self.left: list[str] = []

    async def all_bot_guilds(self) -> list[dict[str, Any]]:
        return [{"id": g} for g in self.joined]

    async def bot_user_id(self) -> str:
        return BOT

    async def member(self, guild_id: str, user_id: str) -> dict[str, Any]:
        assert user_id == BOT  # only the bot's own membership is looked up
        when = self.joined[guild_id]
        if when is None:
            raise NotFound("gone")
        return {"joined_at": when.isoformat()}

    async def leave_guild(self, guild_id: str) -> None:
        self.left.append(guild_id)


async def test_leaves_only_servers_unapproved_after_7_days() -> None:
    bot = FakeBot({APPROVED: NOW - timedelta(days=30), OLD: NOW - timedelta(days=8), NEW: NOW - timedelta(days=2), BROKEN: None})
    counts = await leave_unapproved(bot, StaticApprovals({APPROVED}), now=NOW)
    assert bot.left == [OLD]
    assert counts == {"servers": 4, "approved": 1, "waiting": 1, "left": 1, "skipped": 1}


async def test_saves_servers_still_waiting_with_their_join_day() -> None:
    bot = FakeBot({APPROVED: NOW, OLD: NOW - timedelta(days=8), NEW: NOW - timedelta(days=2)})
    saved: list[tuple[dict[str, str], int]] = []
    await leave_unapproved(bot, StaticApprovals({APPROVED}), now=NOW, save=lambda *a: saved.append(a))
    assert saved == [({NEW: "2026-12-14"}, 0)]  # not the approved one, nor the one it just left


async def test_a_failed_leave_stays_listed_and_a_failed_lookup_is_counted() -> None:
    class CantLeave(FakeBot):
        async def leave_guild(self, guild_id: str) -> None:
            raise NotFound("refused")

    bot = CantLeave({OLD: NOW - timedelta(days=8), NEW: NOW - timedelta(days=2), BROKEN: None})
    saved: list[tuple[dict[str, str], int]] = []
    await leave_unapproved(bot, StaticApprovals(()), now=NOW, save=lambda *a: saved.append(a))
    assert saved == [({OLD: "2026-12-08", NEW: "2026-12-14"}, 1)]


async def test_a_failed_save_fails_the_run_only_after_the_clean_up_is_done(caplog: pytest.LogCaptureFixture) -> None:
    def broken(waiting: dict[str, str], unchecked: int) -> None:
        raise RuntimeError("store down")

    caplog.set_level(logging.INFO, logger="discord_mcp")
    other = "100000000000000005"
    bot = FakeBot({OLD: NOW - timedelta(days=8), NEW: NOW - timedelta(days=2), other: NOW - timedelta(days=9)})
    with pytest.raises(RuntimeError, match="store down"):  # Lambda counts it as an error, which sets off the alarm
        await leave_unapproved(bot, StaticApprovals(()), now=NOW, save=broken)
    assert bot.left == [OLD, other]
    assert caplog.messages[-1] == "cleanup done servers=3 approved=0 waiting=1 left=2 skipped=0"


class FailingApprovals(StaticApprovals):
    async def is_approved(self, guild_id: str) -> bool:
        raise RuntimeError("store down")


async def test_never_leaves_when_approvals_cant_be_checked() -> None:
    bot = FakeBot({OLD: NOW - timedelta(days=30)})
    counts = await leave_unapproved(bot, FailingApprovals(()), now=NOW)
    assert bot.left == [] and counts["skipped"] == 1


async def test_leaves_at_most_a_capped_number_per_run() -> None:
    guilds: dict[str, datetime | None] = {str(100000000000100000 + i): NOW - timedelta(days=9) for i in range(MAX_LEAVES_PER_RUN + 5)}
    bot = FakeBot(guilds)
    saved: list[tuple[dict[str, str], int]] = []
    counts = await leave_unapproved(bot, StaticApprovals(()), now=NOW, save=lambda *a: saved.append(a))
    assert len(bot.left) == MAX_LEAVES_PER_RUN and counts["skipped"] == 5
    assert set(saved[0][0]) == set(guilds) - set(bot.left)  # the rest are still listed


async def test_client_leave_uses_delete_and_accepts_no_content() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(f"{req.method} {req.url.path}")
        return httpx.Response(204)

    client = DiscordClient("test-bot-token", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.leave_guild(OLD)
    assert seen == [f"DELETE /api/v10/users/@me/guilds/{OLD}"]


async def test_grace_ends_at_exactly_7_days() -> None:
    bot = FakeBot({OLD: NOW - timedelta(days=7), NEW: NOW - timedelta(days=7) + timedelta(seconds=1)})
    await leave_unapproved(bot, StaticApprovals(()), now=NOW)
    assert bot.left == [OLD]


async def test_one_timeout_does_not_stop_the_run() -> None:
    class TimesOutOnce(FakeBot):
        async def leave_guild(self, guild_id: str) -> None:
            if guild_id == OLD:
                raise httpx.ReadTimeout("no answer")
            await super().leave_guild(guild_id)

    bot = TimesOutOnce({OLD: NOW - timedelta(days=8), NEW: NOW - timedelta(days=8)})
    counts = await leave_unapproved(bot, StaticApprovals(()), now=NOW)
    assert bot.left == [NEW] and counts["left"] == 1 and counts["skipped"] == 1


def test_handler_logs_ids_and_counts_on_lambda(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Lambda (like caplog) adds its own root handler at WARNING, so basicConfig alone would hide INFO lines."""
    bot = FakeBot({OLD: datetime.now(UTC) - timedelta(days=8)})
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset({APPROVED}))
    monkeypatch.setattr(app_secrets, "load_or_env", lambda: app_secrets.Secrets("t", "c", "j", "s"))
    monkeypatch.setattr("discord_mcp.discord_api.DiscordClient", lambda token: bot)
    monkeypatch.setattr(cleanup.log, "level", logging.NOTSET)
    cleanup.handler({}, None)
    assert bot.left == [OLD]
    assert [r.getMessage() for r in caplog.records] == [
        f"cleanup left server={OLD}",
        "cleanup done servers=1 approved=0 waiting=0 left=1 skipped=0",
    ]


def test_handler_uses_the_approval_table_when_no_servers_are_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    from discord_mcp.approvals import COLLECTION, DynamoDBApprovals
    from tests.test_access_controls import FakeTable

    table = FakeTable()
    DynamoDBApprovals("t", "us-east-1", client=table).add(COLLECTION, APPROVED, "2026-12-16")
    old = datetime.now(UTC) - timedelta(days=8)
    bot = FakeBot({APPROVED: old, OLD: old, NEW: datetime.now(UTC), BROKEN: None})
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset())
    monkeypatch.setattr(app_secrets, "load_or_env", lambda: app_secrets.Secrets("t", "c", "j", "s"))
    monkeypatch.setattr("discord_mcp.discord_api.DiscordClient", lambda token: bot)
    monkeypatch.setattr("boto3.client", lambda *a, **k: table)
    assert cleanup.handler({}, None)["approved"] == 1 and bot.left == [OLD]
    found = DynamoDBApprovals("t", "us-east-1", client=table).unapproved()
    assert found and set(found[1]) == {NEW} and found[2] == 1
