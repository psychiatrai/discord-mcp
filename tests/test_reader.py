"""Server-side access checks. Synthetic data only."""

from __future__ import annotations

import pytest

from discord_mcp.approvals import StaticApprovals
from discord_mcp.reader import AccessDenied, Caller, Reader
from tests.fakes import (
    BANNED_MEMBER, CLINICAL, DM, ENG, GENERAL, GUEST, GUILD, MEMBER, NO_HISTORY, OTHER_CH, OTHER_GUILD,
    OUTSIDER, OWNER, PRIVATE_THREAD, THREAD_CLINICAL, THREAD_ENG, VOICE, FakeDiscord, approved,
)

member = Caller(MEMBER, "token-member")
guest = Caller(GUEST, "token-guest")
outsider = Caller(OUTSIDER, "token-outsider")
owner = Caller(OWNER, "unused")
hidden = Caller(BANNED_MEMBER, "unused")


@pytest.fixture
def fake() -> FakeDiscord:
    return FakeDiscord()


@pytest.fixture
def reader(fake: FakeDiscord) -> Reader:
    return Reader(fake, approved(), max_chars=20)  # type: ignore[arg-type]


async def test_member_reads_role_channel_oldest_first(reader: Reader) -> None:
    out = (await reader.read_messages(ENG, member, limit=3))["messages"]
    assert [m["content"] for m in out] == ["message 248", "message 249 deploy", "message 250"]


async def test_member_reads_public_thread_of_readable_channel(reader: Reader) -> None:
    assert len((await reader.read_messages(THREAD_ENG, member, limit=2))["messages"]) == 2


async def test_owner_reads_everything_the_bot_can(reader: Reader) -> None:
    assert (await reader.read_messages(ENG, owner, limit=1))["messages"]


@pytest.mark.parametrize(
    ("caller", "channel"),
    [
        (guest, ENG),  # no role
        (hidden, ENG),  # member overwrite hides it
        (outsider, GENERAL),  # not in the server
        (member, CLINICAL),  # person can, bot can't
        (member, THREAD_CLINICAL),  # thread under a channel the bot can't see
        (member, PRIVATE_THREAD),  # private threads are never readable
        (member, OTHER_CH),  # bot's other server, person isn't a member
        (member, DM),
        (member, VOICE),
        (member, NO_HISTORY),  # can view but not read history
        (member, "200000000000000404"),  # doesn't exist
    ],
)
async def test_denied_without_reading_content(reader: Reader, fake: FakeDiscord, caller: Caller, channel: str) -> None:
    for call in (
        reader.read_messages(channel, caller),
        reader.search_recent(channel, "deploy", caller),
        reader.get_message(channel, "500000000000000001", caller),
        reader.list_threads(channel, caller),
    ):
        with pytest.raises(AccessDenied):
            await call
    assert fake.content_reads == []


async def test_unapproved_servers_get_nothing(fake: FakeDiscord) -> None:
    reader = Reader(fake, StaticApprovals({OTHER_GUILD}))  # type: ignore[arg-type]
    with pytest.raises(AccessDenied):
        await reader.read_messages(GENERAL, member)
    with pytest.raises(AccessDenied):
        await reader.list_channels(GUILD, member)
    assert fake.content_reads == []


@pytest.mark.parametrize("bad", ["", "abc", "../1", "1" * 40, "123 OR 1", "-200000000000000001", "\u0662" * 18])
async def test_rejects_malformed_ids(reader: Reader, fake: FakeDiscord, bad: str) -> None:
    with pytest.raises(AccessDenied):
        await reader.read_messages(bad, member)
    with pytest.raises(AccessDenied):
        await reader.read_messages(ENG, member, before=bad or "x")
    with pytest.raises(AccessDenied):
        await reader.list_channels(bad, member)
    assert fake.content_reads == []


async def test_before_and_after_cannot_be_combined(reader: Reader, fake: FakeDiscord) -> None:
    with pytest.raises(ValueError, match="not both"):
        await reader.read_messages(ENG, member, before="500000000000000009", after="500000000000000001")
    assert fake.content_reads == []


async def test_list_servers_only_shared_with_bot(reader: Reader) -> None:
    assert [s["id"] for s in await reader.list_servers(member)] == [GUILD]
    assert await reader.list_servers(outsider) == []
    with pytest.raises(AccessDenied):
        await reader.list_servers(Caller(MEMBER, "revoked-token"))


async def test_list_channels_intersects_person_and_bot(reader: Reader) -> None:
    names = {c["name"] for c in await reader.list_channels(GUILD, member)}
    assert names == {"general", "engineering"}  # not clinical (bot), not announcements-only, not voice
    assert {c["name"] for c in await reader.list_channels(GUILD, guest)} == {"general", "announcements-only"}
    with pytest.raises(AccessDenied):
        await reader.list_channels(GUILD, outsider)
    with pytest.raises(AccessDenied):
        await reader.list_channels(OTHER_GUILD, member)


async def test_list_threads_public_only(reader: Reader) -> None:
    assert [t["id"] for t in await reader.list_threads(ENG, member)] == [THREAD_ENG]
    assert await reader.list_threads(GENERAL, member) == []  # private thread hidden


async def test_limit_capped_and_search_bounded(reader: Reader) -> None:
    assert len((await reader.read_messages(ENG, member, limit=10_000))["messages"]) == 100
    hits = await reader.search_recent(ENG, "DEPLOY", member, scan=250)
    assert len(hits["messages"]) == 125 and hits["more"] is False
    assert await reader.search_recent(ENG, "   ", member) == {"messages": [], "more": False, "scanned": 0, "complete": True}


async def test_long_content_truncated(reader: Reader, fake: FakeDiscord) -> None:
    fake.history = [{"id": "500000000000000001", "author": {}, "content": "x" * 50}]
    assert (await reader.read_messages(ENG, member, limit=1))["messages"][0]["content"].endswith("[truncated]")


async def test_list_servers_never_probes_servers_without_the_bot(reader: Reader, fake: FakeDiscord) -> None:
    await reader.list_servers(member)
    assert set(fake.guild_calls) <= {GUILD, OTHER_GUILD}  # the two the bot is in  # uses the bot's own server list, no per-server requests


async def test_results_capped_by_size_keeping_newest(fake: FakeDiscord) -> None:
    reader = Reader(fake, approved(), max_result_chars=2_000)  # type: ignore[arg-type]
    out = await reader.read_messages(ENG, member, limit=100)
    assert out["more"] is True
    assert 0 < len(out["messages"]) < 100
    assert out["messages"][-1]["content"] == "message 250"  # newest kept, still oldest first
    hits = await reader.search_recent(ENG, "deploy", member, scan=250)
    assert hits["more"] is True and hits["messages"][0]["content"] == "message 249 deploy"


async def test_reads_rate_limited_per_person(fake: FakeDiscord) -> None:
    from discord_mcp.rate_limit import MemoryRateLimiter

    reader = Reader(fake, approved(), read_limiter=MemoryRateLimiter(2))  # type: ignore[arg-type]
    await reader.list_servers(member)
    await reader.read_messages(ENG, member, limit=1)
    with pytest.raises(ValueError, match="Too many"):
        await reader.list_channels(GUILD, member)
    assert (await reader.read_messages(ENG, owner, limit=1))["messages"]  # others unaffected


def alert(**embed: object) -> dict:
    return {"id": "500000000000000999", "author": {"id": "1", "username": "alerts", "bot": True}, "content": "",
            "embeds": [embed]}


async def test_embed_text_is_readable(fake: FakeDiscord) -> None:
    """Alert bots leave the message empty and put everything in a card."""
    fake.history = [
        alert(title="High CPU", description="api-1 over 90%", fields=[{"name": "Env", "value": "staging"}],
              footer={"text": "Test alerts", "icon_url": "https://example.test/i.png"}, url="https://example.test"),
    ]
    reader = Reader(fake, approved())  # type: ignore[arg-type]
    expected = [{"title": "High CPU", "description": "api-1 over 90%",
                 "fields": [{"name": "Env", "value": "staging"}], "footer": "Test alerts"}]
    assert (await reader.read_messages(ENG, member))["messages"][0]["embeds"] == expected
    assert (await reader.get_message(ENG, "500000000000000999", member))["embeds"] == expected
    for query in ("high cpu", "OVER 90%", "env", "Staging", "test alerts"):
        found = (await reader.search_recent(ENG, query, member))["messages"]
        assert [m["embeds"] for m in found] == [expected], query
    assert (await reader.search_recent(ENG, "example.test", member))["messages"] == []


async def test_embeds_of_one_message_share_a_length_cap(reader: Reader, fake: FakeDiscord) -> None:
    message = alert(title="t" * 15, description="d" * 15, fields=[{"name": "n", "value": "v"}], footer={"text": "f"})
    message["embeds"] *= 10
    fake.history = [message]
    out = (await reader.read_messages(ENG, member))["messages"][0]["embeds"]  # this reader's cap is 20
    assert out == [{"title": "t" * 15, "description": "d" * 5 + " [truncated]", "footer": " [truncated]"}]


@pytest.mark.parametrize(
    ("embeds", "expected"),
    [
        ([{"type": "image", "url": "https://example.test/i.png"}], [{"type": "image"}]),
        ([{"title": None, "fields": None, "footer": None}], [{"type": "unknown"}]),
        ([{"title": 5, "fields": ["x", {"name": "n"}], "footer": "x"}, "x"], [{"fields": [{"name": "n", "value": ""}]}]),
        ("x", None), (None, None), ([], None),
    ],
)
async def test_odd_embeds_never_break_reading(reader: Reader, fake: FakeDiscord, embeds: object, expected: object) -> None:
    fake.history = [{**alert(), "embeds": embeds}]
    assert (await reader.read_messages(ENG, member))["messages"][0].get("embeds") == expected
    assert (await reader.search_recent(ENG, "nothing", member))["messages"] == []


async def test_embed_text_counts_towards_the_result_cap(fake: FakeDiscord) -> None:
    fake.history = [alert(description="d" * 300) for _ in range(10)]
    reader = Reader(fake, approved(), max_result_chars=1000)  # type: ignore[arg-type]
    out = await reader.read_messages(ENG, member)
    assert out["more"] is True and 0 < len(out["messages"]) < 4


async def test_forwards_are_marked_and_only_replies_point_to_a_message(reader: Reader, fake: FakeDiscord) -> None:
    ref = {"message_id": "500000000000000001", "channel_id": ENG}
    fake.history = [
        {"id": "500000000000000003", "content": "", "message_reference": {**ref, "type": 1}},
        {"id": "500000000000000002", "content": "yes", "message_reference": {**ref, "type": 0}},
    ]
    reply, forward = (await reader.read_messages(ENG, member))["messages"]
    assert reply["reply_to"] == "500000000000000001" and "forwarded" not in reply
    assert forward["forwarded"] is True and "reply_to" not in forward


async def test_threads_under_unsupported_channels_denied(reader: Reader, fake: FakeDiscord) -> None:
    fake.channels[THREAD_ENG]["parent_id"] = VOICE
    with pytest.raises(AccessDenied):
        await reader.read_messages(THREAD_ENG, member)
    assert fake.content_reads == []


@pytest.mark.parametrize("after_pages", [0, 2])
async def test_search_cut_short_by_discord_returns_what_it_found(reader: Reader, fake: FakeDiscord, monkeypatch, after_pages: int) -> None:
    from discord_mcp.discord_api import RateLimitedByDiscord
    from tests.fakes import msg as make_msg

    fake.history = [make_msg(i, f"message {i} deploy") for i in range(500)]
    real, calls = fake.messages, 0

    async def limited(*a, **k):
        nonlocal calls
        calls += 1
        if calls > after_pages:  # the first pages answer
            raise RateLimitedByDiscord("x")
        return await real(*a, **k)

    monkeypatch.setattr(fake, "messages", limited)
    if after_pages == 0:
        with pytest.raises(RateLimitedByDiscord):  # nothing found yet, so say it failed
            await reader.search_recent(ENG, "deploy", member)
        return
    out = await reader.search_recent(ENG, "deploy", member)
    assert out["complete"] is False and out["scanned"] == len(out["messages"]) > 100
