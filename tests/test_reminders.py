"""Reminders to servers that added the bot but never asked for access. Synthetic IDs only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from discord_mcp import app_secrets, cleanup, config, reminders
from discord_mcp.approvals import COLLECTION, REMINDERS, REQUESTS, DynamoDBApprovals
from discord_mcp.cleanup import GRACE
from discord_mcp.discord_api import DiscordClient, NotFound, PostUnconfirmed, RateLimitedByDiscord
from tests.test_access_controls import FakeTable

NOW = datetime(2026, 12, 16, 5, tzinfo=UTC)
BASE = "https://connector.example.test/discord"
NEW, ENDING, OTHER = "100000000000000001", "100000000000000002", "100000000000000003"
CHANNEL = "200000000000000001"


class FakeDiscord:
    def __init__(self, guild: dict[str, Any] | None = None, channel: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.guild_data = {"system_channel_id": CHANNEL, "nsfw_level": 0, **(guild or {})}
        self.channel_data = channel or {}
        self.error = error
        self.sent: list[tuple[str, str]] = []

    async def guild(self, guild_id: str) -> dict[str, Any]:
        return self.guild_data

    async def channel(self, channel_id: str) -> dict[str, Any]:
        return self.channel_data

    async def send_message(
        self, channel_id: str, content: str, reply_to: str | None = None, *, suppress_embeds: bool = False
    ) -> dict[str, Any]:
        assert suppress_embeds
        if self.error:
            raise self.error
        self.sent.append((channel_id, content))
        return {"id": "1"}


@pytest.fixture
def store() -> DynamoDBApprovals:
    return DynamoDBApprovals("t", "us-east-1", client=FakeTable())


async def run(bot: FakeDiscord, store: Any, joined: dict[str, datetime], now: datetime = NOW) -> dict[str, int]:
    return await reminders.remind(bot, store, joined, now=now, grace=GRACE, base_url=BASE)


async def test_one_week_gives_exactly_two_notices(store: DynamoDBApprovals) -> None:
    bot = FakeDiscord()
    joined = NOW - timedelta(hours=10)
    days = []
    for day in range(7):
        before = len(bot.sent)
        await run(bot, store, {NEW: joined}, NOW + timedelta(days=day))
        await run(bot, store, {NEW: joined}, NOW + timedelta(days=day))  # a second run the same day adds nothing
        days += [day] * (len(bot.sent) - before)
    assert days == [0, 5]
    first, last = (text for _, text in bot.sent)
    leaves = f"<t:{int((joined + GRACE).timestamp())}:D>"
    for text in (first, last):
        assert f"<{BASE}/request-access>" in text and leaves in text and "@" not in text
    assert "one more reminder" in first and "last reminder" in last
    assert {c for c, _ in bot.sent} == {CHANNEL}


@pytest.mark.parametrize(
    ("days", "expected"),
    [(-1, None), (0, "first"), (3.9, "first"), (4, None), (4.9, None), (5, "last"), (6.9, "last"), (7, None), (30, None)],
)
def test_which_notice_is_due(days: float, expected: str | None) -> None:
    assert reminders.stage(timedelta(days=days), GRACE) == expected


async def test_servers_that_asked_hear_nothing(store: DynamoDBApprovals) -> None:
    store.add(REQUESTS, NEW, "2026-12-16", "Test server")
    bot = FakeDiscord()
    await run(bot, store, {NEW: NOW})
    assert bot.sent == [] and store.notices()[0] == {}


async def test_adding_the_bot_again_starts_over(store: DynamoDBApprovals) -> None:
    bot = FakeDiscord()
    await run(bot, store, {NEW: NOW - timedelta(days=2)})
    await run(bot, store, {NEW: NOW - timedelta(hours=1)})
    assert len(bot.sent) == 2


@pytest.mark.parametrize(
    ("bot", "outcome"),
    [
        (FakeDiscord(), "posted"),
        (FakeDiscord(guild={"system_channel_id": None}), "not posted"),
        (FakeDiscord(guild={"nsfw_level": 3}), "not posted"),
        (FakeDiscord(guild={"nsfw_level": None}), "not posted"),
        (FakeDiscord(channel={"nsfw": True}), "not posted"),
        (FakeDiscord(error=NotFound("no")), "not posted"),
        (FakeDiscord(error=PostUnconfirmed("?")), "unclear"),
        (FakeDiscord(error=RuntimeError("bug")), "unclear"),
    ],
)
async def test_outcome_is_saved_and_never_retried(bot: FakeDiscord, outcome: str, store: DynamoDBApprovals) -> None:
    await run(bot, store, {NEW: NOW})
    assert store.notices()[0] == {NEW: ("2026-12-16", outcome)}
    sent = len(bot.sent)
    bot.error, bot.guild_data, bot.channel_data = None, {"system_channel_id": CHANNEL, "nsfw_level": 0}, {}
    await run(bot, store, {NEW: NOW})
    assert len(bot.sent) == sent == (1 if outcome == "posted" else 0)


async def test_nothing_is_posted_when_the_store_is_down() -> None:
    class Down(FakeTable):
        def put_item(self, **kw: Any) -> None:
            raise RuntimeError("store down")

    bot = FakeDiscord()
    counts = await run(bot, DynamoDBApprovals("t", "us-east-1", client=Down()), {NEW: NOW, OTHER: NOW})
    assert bot.sent == [] and counts["failed"] == 2


async def test_a_rate_limit_stops_the_run(store: DynamoDBApprovals) -> None:
    counts = await run(FakeDiscord(error=RateLimitedByDiscord("wait")), store, {NEW: NOW, OTHER: NOW})
    assert counts["failed"] == 1 and len(store.notices()[0]) == 1


async def test_a_run_is_capped_and_serves_those_leaving_soonest_first(store: DynamoDBApprovals, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reminders, "MAX_PER_RUN", 1)
    await run(FakeDiscord(), store, {NEW: NOW, ENDING: NOW - timedelta(days=5)})
    assert set(store.notices()[0]) == {ENDING}


async def test_a_slow_discord_cannot_use_up_the_clean_up(store: DynamoDBApprovals, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    class Slow(FakeDiscord):
        async def guild(self, guild_id: str) -> dict[str, Any]:
            await asyncio.sleep(30)
            raise AssertionError

    monkeypatch.setattr(reminders, "MAX_SECONDS", 0.05)
    await run(Slow(), store, {NEW: NOW})
    assert store.notices()[0] == {NEW: ("2026-12-16", "unclear")}


def whole_run(
    monkeypatch: pytest.MonkeyPatch, base_url: str, member_joined: dict[str, datetime], approved_on: str = "2026-12-01", event: Any = None
) -> tuple[FakeTable, list[tuple[str, str, Any]]]:
    """The real handler and Discord client against a made-up Discord."""
    calls: list[tuple[str, str, Any]] = []

    def answer(req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api/v10")
        calls.append((req.method, path, json.loads(req.content) if req.content else None))
        if path == "/users/@me":
            return httpx.Response(200, json={"id": "900000000000000001"})
        if path == "/users/@me/guilds":
            return httpx.Response(200, json=[{"id": g} for g in member_joined])
        if "/members/" in path:
            return httpx.Response(200, json={"joined_at": member_joined[path.split("/")[2]].isoformat()})
        if req.method == "DELETE":
            return httpx.Response(204)
        if path.startswith("/guilds/"):
            return httpx.Response(200, json={"system_channel_id": CHANNEL, "nsfw_level": 0})
        return httpx.Response(200, json={"id": CHANNEL})

    table = FakeTable()
    DynamoDBApprovals("t", "us-east-1", client=table).add(COLLECTION, OTHER, approved_on)
    client = DiscordClient("test-token", http=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset())
    monkeypatch.setattr(config, "BASE_URL", base_url)
    monkeypatch.setattr(app_secrets, "load_or_env", lambda: app_secrets.Secrets("t", "c", "j", "s"))
    monkeypatch.setattr("discord_mcp.discord_api.DiscordClient", lambda token: client)
    monkeypatch.setattr("boto3.client", lambda *a, **k: table)
    cleanup.handler(event or {}, None)
    return table, calls


def test_the_daily_run_reminds_unapproved_servers_only(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    joined = {NEW: now - timedelta(hours=1), ENDING: now - timedelta(days=8), OTHER: now - timedelta(hours=1)}
    table, calls = whole_run(monkeypatch, BASE, joined)
    [(_, path, body)] = [c for c in calls if c[0] == "POST"]
    assert path == f"/channels/{CHANNEL}/messages" and "/users/@me/channels" not in {c[1] for c in calls}  # never a DM
    assert body["allowed_mentions"] == {"parse": [], "replied_user": False} and body["flags"] == 4
    assert [c[1] for c in calls if c[0] == "DELETE"] == [f"/users/@me/guilds/{ENDING}"]
    assert [k[1].split("#")[0] for k in table.items if k[0] == REMINDERS] == [NEW]
    assert DynamoDBApprovals("t", "us-east-1", client=table).unapproved() is not None


def test_no_reminders_without_a_request_page(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = whole_run(monkeypatch, "", {NEW: datetime.now(UTC)})
    assert not [c for c in calls if c[0] == "POST"]


def test_the_latest_reminder_counts(store: DynamoDBApprovals) -> None:
    joined = NOW - timedelta(days=5)
    store.finish_reminder(NEW, "last", joined, "2026-12-16", "not posted")
    store.finish_reminder(NEW, "first", joined, "2026-12-11", "posted")
    assert store.notices()[0] == {NEW: ("2026-12-16", "not posted")}


# --- word that a server was approved ---


async def tell(bot: FakeDiscord, store: Any, now: datetime = NOW) -> str | None:
    return await reminders.announce(bot, store, NEW, now=now, base_url=BASE)


async def test_an_approved_server_is_told_once(store: DynamoDBApprovals) -> None:
    store.add(COLLECTION, NEW, "2026-12-16", "Test server")
    bot = FakeDiscord()
    assert await tell(bot, store) == "posted"
    for day in range(9):
        assert await tell(bot, store, NOW + timedelta(days=day)) is None
    [(channel, text)] = bot.sent
    assert channel == CHANNEL and f"<{BASE}/mcp>" in text and "approved" in text and "@" not in text
    assert "Test server" not in text
    assert store.notices() == ({}, {NEW: ("2026-12-16", "posted")})  # not mistaken for a reminder


async def test_a_server_approved_before_the_bot_is_added_is_told_later(store: DynamoDBApprovals) -> None:
    store.add(COLLECTION, NEW, "2026-12-16")

    class NotThere(FakeDiscord):
        async def guild(self, guild_id: str) -> dict[str, Any]:
            raise NotFound("no")

    assert await tell(NotThere(), store) is None and store.notices() == ({}, {})
    assert await tell(FakeDiscord(), store, NOW + timedelta(days=3)) == "posted"


@pytest.mark.parametrize("approved_on", [None, "2026-12-01"])
async def test_unapproved_and_long_approved_servers_hear_nothing(approved_on: str | None, store: DynamoDBApprovals) -> None:
    if approved_on:
        store.add(COLLECTION, NEW, approved_on)
    else:
        store.add(REQUESTS, NEW, "2026-12-16")
    bot = FakeDiscord()
    assert await tell(bot, store) is None and bot.sent == []


@pytest.mark.parametrize(
    ("bot", "outcome"),
    [
        (FakeDiscord(guild={"system_channel_id": None}), "not posted"),
        (FakeDiscord(guild={"nsfw_level": 3}), "not posted"),
        (FakeDiscord(error=NotFound("no")), "not posted"),
        (FakeDiscord(error=PostUnconfirmed("?")), "unclear"),
    ],
)
async def test_an_approval_notice_is_never_tried_twice(bot: FakeDiscord, outcome: str, store: DynamoDBApprovals) -> None:
    store.add(COLLECTION, NEW, "2026-12-16")
    assert await tell(bot, store) == outcome
    assert await tell(FakeDiscord(), store) is None
    assert store.notices()[1] == {NEW: ("2026-12-16", outcome)}


async def test_one_failure_does_not_stop_the_other_approval_notices(store: DynamoDBApprovals) -> None:
    for gid in (NEW, OTHER):
        store.add(COLLECTION, gid, "2026-12-16")

    class FirstFails(FakeDiscord):
        async def guild(self, guild_id: str) -> dict[str, Any]:
            if guild_id == NEW:
                raise RuntimeError("bug")
            return self.guild_data

    bot = FirstFails()
    await reminders.announce_all(bot, store, [NEW, OTHER], now=NOW, base_url=BASE)
    assert len(bot.sent) == 1


def test_the_daily_run_tells_newly_approved_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    _, calls = whole_run(monkeypatch, BASE, {OTHER: now}, approved_on=now.date().isoformat())
    [(_, path, body)] = [c for c in calls if c[0] == "POST"]
    assert path == f"/channels/{CHANNEL}/messages" and "is approved" in body["content"]
    assert body["allowed_mentions"] == {"parse": [], "replied_user": False}


def test_the_operator_page_event_only_posts_that_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    joined = {ENDING: now - timedelta(days=8), OTHER: now}  # ENDING is due to be left, but not by this run
    table, calls = whole_run(monkeypatch, BASE, joined, now.date().isoformat(), {"approved": OTHER})
    assert [c[0] for c in calls] == ["GET", "GET", "POST"] and not [c for c in calls if ENDING in c[1]]
    assert {k[0] for k in table.items} == {COLLECTION, REMINDERS}


@pytest.mark.parametrize("value", [None, "", "abc", 5, ["1"], "../users/@me", ENDING])
def test_a_bad_or_unapproved_id_from_the_event_does_nothing(value: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    _, calls = whole_run(monkeypatch, BASE, {ENDING: now - timedelta(days=8)}, now.date().isoformat(), {"approved": value})
    assert calls == []


def test_the_event_never_starts_a_clean_up_with_a_fixed_server_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_secrets, "load_or_env", lambda: app_secrets.Secrets("t", "c", "j", "s"))
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset({OTHER}))
    monkeypatch.setattr(config, "BASE_URL", BASE)
    monkeypatch.setattr(cleanup, "leave_unapproved", None)  # calling it would fail
    assert cleanup.handler({"approved": OTHER}, None) == {}
