"""Posting: opt-in per channel, the person's own permissions, no pings. Synthetic data only."""

from __future__ import annotations

import pytest

from discord_mcp.rate_limit import MemoryRateLimiter
from discord_mcp.reader import AccessDenied, Caller, Reader
from tests.fakes import (
    BANNED_MEMBER, CLINICAL, DM, ENG, GENERAL, GUEST, MEMBER, OTHER_CH, OUTSIDER, OWNER, PRIVATE_THREAD,
    THREAD_ENG, PostingDiscord,
)

member = Caller(MEMBER, "token-member")


@pytest.fixture
def fake() -> PostingDiscord:
    return PostingDiscord()


@pytest.fixture
def reader(fake: PostingDiscord) -> Reader:
    return Reader(fake, rate_limiter=MemoryRateLimiter(3))  # type: ignore[arg-type]


async def test_member_posts_with_attribution(reader: Reader, fake: PostingDiscord) -> None:
    out = await reader.post_message(ENG, "  Deploy done  ", member)
    assert out == {"id": "510000000000000001", "channel_id": ENG}
    assert fake.sent[0]["content"] == f"Deploy done\n-# Posted via Claude for <@{MEMBER}>"


async def test_reply_and_thread(reader: Reader, fake: PostingDiscord) -> None:
    await reader.post_message(THREAD_ENG, "on it", member, reply_to="500000000000000001")
    assert fake.sent[0]["channel_id"] == THREAD_ENG
    assert fake.sent[0]["reply_to"] == "500000000000000001"


async def test_owner_can_post_where_bot_can(reader: Reader) -> None:
    assert await reader.post_message(ENG, "hi", Caller(OWNER, "unused"))


@pytest.mark.parametrize(
    ("user", "channel"),
    [
        (GUEST, ENG),  # can't see it
        (BANNED_MEMBER, ENG),  # member overwrite hides it
        (OUTSIDER, ENG),  # not in the server
        (MEMBER, GENERAL),  # admin didn't give the bot Send Messages here; person can't send either
        (MEMBER, CLINICAL),  # bot can't see it
        (MEMBER, PRIVATE_THREAD),
        (MEMBER, OTHER_CH),
        (MEMBER, DM),
        (MEMBER, "200000000000000007"),  # forum: would need a new thread
        (MEMBER, "abc"),
    ],
)
async def test_post_denied(reader: Reader, fake: PostingDiscord, user: str, channel: str) -> None:
    with pytest.raises(AccessDenied):
        await reader.post_message(channel, "hello", Caller(user, "unused"))
    assert fake.sent == []


async def test_bot_without_send_permission_is_denied(fake: PostingDiscord) -> None:
    # Person may send in #general (everyone has VIEW+READ only, so give them SEND), but the bot may not.
    from discord_mcp.permissions import SEND_MESSAGES

    fake.guilds[list(fake.guilds)[0]]["roles"][0]["permissions"] = str(int(fake.guilds[list(fake.guilds)[0]]["roles"][0]["permissions"]) | SEND_MESSAGES)
    fake._bot_can_send = lambda channel_id: False  # type: ignore[method-assign]
    with pytest.raises(AccessDenied):
        await Reader(fake).post_message(GENERAL, "hello", member)  # type: ignore[arg-type]
    assert fake.sent == []


async def test_empty_too_long_and_bad_reply(reader: Reader, fake: PostingDiscord) -> None:
    with pytest.raises(ValueError):
        await reader.post_message(ENG, "   ", member)
    with pytest.raises(ValueError):
        await reader.post_message(ENG, "x" * 1990, member)
    with pytest.raises(AccessDenied):
        await reader.post_message(ENG, "hi", member, reply_to="not-an-id")
    assert fake.sent == []


async def test_rate_limited_per_person(reader: Reader, fake: PostingDiscord) -> None:
    for _ in range(3):
        await reader.post_message(ENG, "hi", member)
    with pytest.raises(ValueError, match="Too many"):
        await reader.post_message(ENG, "hi", member)
    assert await reader.post_message(ENG, "hi", Caller(OWNER, "unused"))  # others unaffected


async def test_client_never_pings() -> None:
    import httpx

    from discord_mcp.discord_api import DiscordClient

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "510000000000000001"})

    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.send_message(ENG, "@everyone hi", reply_to="500000000000000001")
    import json

    body = json.loads(seen[0].content)
    assert body["allowed_mentions"] == {"parse": [], "replied_user": False}
    assert seen[0].method == "POST" and seen[0].url.path.endswith(f"/channels/{ENG}/messages")


@pytest.mark.parametrize(
    ("until", "denied"),
    [("2999-01-01T00:00:00+00:00", True), ("2000-01-01T00:00:00+00:00", False), ("garbage", True), (None, False)],
)
async def test_timed_out_members_cannot_post_but_can_read(reader: Reader, fake: PostingDiscord, until, denied) -> None:
    fake.members[(list(fake.guilds)[0], MEMBER)]["communication_disabled_until"] = until
    assert await reader.read_messages(ENG, member, limit=1)
    if denied:
        with pytest.raises(AccessDenied):
            await reader.post_message(ENG, "hi", member)
        assert fake.sent == []
    else:
        assert await reader.post_message(ENG, "hi", member)
