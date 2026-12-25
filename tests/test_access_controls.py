"""Server approval, blocked people, age-restricted content and usage totals. Synthetic data only."""

from __future__ import annotations

import io
import json
import logging
import time
from contextlib import redirect_stdout
from types import SimpleNamespace
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastmcp import Client
from fastmcp.exceptions import ToolError

from discord_mcp import config, server, usage
from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, DynamoDBApprovals, StaticApprovals
from discord_mcp.reader import AccessDenied, Caller, Reader
from tests.fakes import ENG, GENERAL, GUILD, MEMBER, OTHER_GUILD, THREAD_ENG, FakeDiscord, PostingDiscord, approved

member = Caller(MEMBER, "token-member")


class BrokenApprovals:
    async def is_approved(self, guild_id: str) -> bool:
        raise RuntimeError("store down")

    async def is_blocked_user(self, user_id: str) -> bool:
        raise RuntimeError("store down")


async def test_list_servers_shows_only_approved(fake_discord: FakeDiscord) -> None:
    reader = Reader(fake_discord, StaticApprovals({OTHER_GUILD}))  # type: ignore[arg-type]
    assert await reader.list_servers(member) == []
    reader = Reader(fake_discord, approved())  # type: ignore[arg-type]
    assert [s["id"] for s in await reader.list_servers(member)] == [GUILD]


async def test_store_failure_denies(fake_discord: FakeDiscord) -> None:
    reader = Reader(fake_discord, BrokenApprovals())  # type: ignore[arg-type]
    with pytest.raises(AccessDenied):
        await reader.read_messages(GENERAL, member)
    with pytest.raises(AccessDenied):
        await reader.ensure_not_blocked(member)
    assert await reader.list_servers(member) == []
    assert fake_discord.content_reads == []


async def test_blocked_person_gets_nothing(fake_discord: FakeDiscord) -> None:
    reader = Reader(fake_discord, StaticApprovals({GUILD}, blocked_user_ids={MEMBER}))  # type: ignore[arg-type]
    with pytest.raises(AccessDenied):
        await reader.ensure_not_blocked(member)
    await reader.ensure_not_blocked(Caller("700000000000000002", "token-guest"))  # others fine


async def test_age_restricted_channels_and_threads_denied(fake_discord: FakeDiscord) -> None:
    reader = Reader(fake_discord, approved())  # type: ignore[arg-type]
    fake_discord.channels[ENG]["nsfw"] = True
    for channel in (ENG, THREAD_ENG):  # the thread inherits from its channel
        with pytest.raises(AccessDenied):
            await reader.read_messages(channel, member)
    assert ENG not in [c["id"] for c in await reader.list_channels(GUILD, member)]
    assert fake_discord.content_reads == []


@pytest.mark.parametrize("level", [1, 3, 4, None, "0"])  # explicit, age-restricted, then levels we don't know
async def test_adult_servers_denied(fake_discord: FakeDiscord, level: object) -> None:
    reader = Reader(fake_discord, approved())  # type: ignore[arg-type]
    fake_discord.guilds[GUILD]["nsfw_level"] = level
    with pytest.raises(AccessDenied):
        await reader.read_messages(GENERAL, member)
    with pytest.raises(AccessDenied):
        await reader.list_channels(GUILD, member)
    assert await reader.list_servers(member) == []  # not even its name
    assert fake_discord.content_reads == []


@pytest.mark.parametrize("level", [0, 2])  # default, safe
async def test_ordinary_servers_allowed(fake_discord: FakeDiscord, level: int) -> None:
    reader = Reader(fake_discord, approved())  # type: ignore[arg-type]
    fake_discord.guilds[GUILD]["nsfw_level"] = level
    assert [s["id"] for s in await reader.list_servers(member)] == [GUILD]
    assert (await reader.read_messages(GENERAL, member))["messages"]


@pytest.mark.parametrize("flag", [1 << 4, 1 << 6, 1 << 7])  # explicit, gore, self-harm
async def test_media_flagged_by_discord_is_left_out(fake_discord: FakeDiscord, flag: int) -> None:
    reader = Reader(fake_discord, approved())  # type: ignore[arg-type]
    fake_discord.history = [{
        "id": "500000000000000999", "content": "hello",
        "attachments": [{"filename": "bad.png", "flags": flag | 1}, {"filename": "ok.png", "flags": 1 << 5}, {"filename": "plain.txt"}],
        "embeds": [{"title": "bad card", "flags": flag}, {"title": "fine card", "flags": 0}],
    }]
    out = (await reader.read_messages(GENERAL, member))["messages"][0]
    assert out["attachments"] == ["ok.png", "plain.txt"] and out["embeds"] == [{"title": "fine card"}]
    assert (await reader.search_recent(GENERAL, "bad card", member))["messages"] == []


def _signed_in(monkeypatch: pytest.MonkeyPatch, user: str = MEMBER) -> None:
    token = SimpleNamespace(token="token-member", claims={"sub": user})
    monkeypatch.setattr(server, "get_access_token", lambda: token)


async def test_usage_counts_have_no_content(fake_discord: FakeDiscord, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    mcp = server.build(Reader(fake_discord, approved()), None, record=lambda *a: calls.append(a))  # type: ignore[arg-type]
    _signed_in(monkeypatch)
    async with Client(mcp) as c:
        await c.call_tool("search_recent", {"channel_id": ENG, "query": "secret-term"})
        with pytest.raises(ToolError):
            await c.call_tool("read_messages", {"channel_id": "200000000000000003"})
        await c.call_tool("list_servers", {})
    assert calls[0] == ("search_recent", "ok", MEMBER, GUILD)  # the server's ID, never its name
    assert calls[1][:2] == ("read_messages", "denied")
    assert calls[2] == ("list_servers", "ok", MEMBER, None)
    assert "secret-term" not in repr(calls) and "Acme" not in repr(calls)


async def test_no_approved_server_says_how_to_ask(fake_discord: FakeDiscord, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    access = config.access_note("https://example.test/discord", by_request=True)
    mcp = server.build(
        Reader(fake_discord, StaticApprovals(())), None, record=lambda *a: calls.append(a), access=access  # type: ignore[arg-type]
    )
    _signed_in(monkeypatch)
    messages = []
    async with Client(mcp) as c:
        for tool, args in (
            ("list_servers", {}),
            ("list_channels", {"server_id": GUILD}),  # exists, not approved
            ("list_channels", {"server_id": "100000000000000099"}),  # doesn't exist
        ):
            with pytest.raises(ToolError, match="https://example.test/discord/request-access") as exc:
                await c.call_tool(tool, args)
            messages.append(str(exc.value))
    assert messages[1] == messages[2]  # a refusal never says whether the server exists
    assert calls[0] == ("list_servers", "ok", MEMBER, None)  # nothing went wrong, so it isn't counted as an error


async def test_blocked_person_denied_through_tools(fake_discord: FakeDiscord, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []
    reader = Reader(fake_discord, StaticApprovals({GUILD}, blocked_user_ids={MEMBER}))  # type: ignore[arg-type]
    mcp = server.build(reader, None, record=lambda *a: calls.append(a))
    _signed_in(monkeypatch)
    async with Client(mcp) as c:
        with pytest.raises(ToolError, match="isn't available"):
            await c.call_tool("list_servers", {})
    assert calls == [("list_servers", "denied", MEMBER, None)]


def test_usage_line_is_cloudwatch_metric_format() -> None:
    out = io.StringIO()
    with redirect_stdout(out):
        usage.record("read_messages", "ok", MEMBER, GUILD)
        usage.record("list_servers", "ok", MEMBER, None)
    first, second = (json.loads(line) for line in out.getvalue().splitlines())
    assert first["Calls"] == 1 and first["ServerId"] == GUILD and first["user"] == MEMBER
    dims = first["_aws"]["CloudWatchMetrics"][0]["Dimensions"]
    assert dims == [["Tool", "Outcome"]]  # no IDs in metrics: they outlive the 30-day logs
    assert second["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Tool", "Outcome"]]
    out = io.StringIO()
    with redirect_stdout(out):
        usage.record("read_messages", "error", MEMBER, GUILD)
    error = json.loads(out.getvalue())
    assert error["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Tool", "Outcome"], ["Outcome"]]  # the alarm's


class FakeTable:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.gets = 0

    def get_item(self, **kw: Any) -> dict[str, Any]:
        self.gets += 1
        k = (kw["Key"]["collection"]["S"], kw["Key"]["key"]["S"])
        return {"Item": self.items[k]} if k in self.items else {}

    def put_item(self, **kw: Any) -> None:
        item = kw["Item"]
        k = (item["collection"]["S"], item["key"]["S"])
        if kw.get("ConditionExpression") == "attribute_not_exists(#k)" and k in self.items:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
        self.items[k] = item

    def delete_item(self, **kw: Any) -> None:
        self.items.pop((kw["Key"]["collection"]["S"], kw["Key"]["key"]["S"]), None)

    def query(self, **kw: Any) -> dict[str, Any]:
        c = kw["ExpressionAttributeValues"][":c"]["S"]
        return {"Items": [v for (col, _), v in self.items.items() if col == c]}


async def test_dynamodb_store_and_script(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.approve_server import main

    table = FakeTable()
    store = DynamoDBApprovals("t", "us-east-1", client=table)
    assert main(["approve", GUILD], store) == 0
    assert main(["block-user", MEMBER], store) == 0
    assert store.list_ids(COLLECTION) == [GUILD] and store.list_ids(BLOCKED_USERS) == [MEMBER]
    assert set(table.items[(COLLECTION, GUILD)]) == {"collection", "key", "added_on"}  # IDs and a date only
    assert await store.is_approved(GUILD) and await store.is_blocked_user(MEMBER)
    assert not await store.is_approved(OTHER_GUILD)
    gets = table.gets
    assert await store.is_approved(GUILD)
    assert table.gets == gets  # cached for a minute
    clock = time.time()
    monkeypatch.setattr("discord_mcp.approvals.time.time", lambda: clock + 61)  # the wall clock, even if Lambda was frozen
    assert await store.is_approved(GUILD) and table.gets == gets + 1
    monkeypatch.setattr("discord_mcp.approvals.time.time", lambda: clock - 5)  # a clock set back never keeps old answers
    assert await store.is_approved(GUILD) and table.gets == gets + 2
    main(["revoke", GUILD], store)
    assert store.list_ids(COLLECTION) == []
    with pytest.raises(SystemExit):
        main(["approve", "not-an-id"], store)


@pytest.fixture
def fake_discord() -> FakeDiscord:
    return FakeDiscord()


def test_lists_are_read_fresh_and_across_pages() -> None:
    pages = [{"Items": [{"key": {"S": GUILD}}], "LastEvaluatedKey": {"k": {"S": "1"}}}, {"Items": [{"key": {"S": OTHER_GUILD}}]}]
    asked: list[dict[str, Any]] = []

    class Paged:
        def query(self, **kw: Any) -> dict[str, Any]:
            asked.append(kw)
            return pages[len(asked) - 1]

    assert DynamoDBApprovals("t", "us-east-1", client=Paged()).list_ids(COLLECTION) == [GUILD, OTHER_GUILD]
    assert all(kw["ConsistentRead"] for kw in asked) and asked[1]["ExclusiveStartKey"] == {"k": {"S": "1"}}


async def test_message_text_and_search_terms_never_reach_logs_or_usage(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = PostingDiscord()
    fake.history[0]["content"] = "MARKER-message"
    mcp = server.build(Reader(fake, approved()), auth=None)  # type: ignore[arg-type]
    _signed_in(monkeypatch)
    out = io.StringIO()
    with redirect_stdout(out):
        async with Client(mcp) as c:
            assert "MARKER-message" in str(await c.call_tool("read_messages", {"channel_id": ENG}))
            await c.call_tool("search_recent", {"channel_id": ENG, "query": "MARKER-search"})
            await c.call_tool("post_message", {"channel_id": ENG, "text": "MARKER-post"})
            with pytest.raises(ToolError):
                await c.call_tool("post_message", {"channel_id": GENERAL, "text": "MARKER-refused"})
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("discord_mcp")]
    assert out.getvalue().count("tool_call") == 4 and ours
    assert "MARKER" not in out.getvalue() + "".join(ours)
