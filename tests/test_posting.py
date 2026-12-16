"""Posting: opt-in per channel, the person's own permissions, no pings. Synthetic data only."""

from __future__ import annotations

import pytest

from discord_mcp.rate_limit import MemoryRateLimiter
from discord_mcp.reader import AccessDenied, Caller, Reader
from tests.fakes import (
    BANNED_MEMBER, CLINICAL, DM, ENG, GENERAL, GUEST, MEMBER, OTHER_CH, OUTSIDER, OWNER, PRIVATE_THREAD,
    THREAD_ENG, PostingDiscord, approved, ow,
)

member = Caller(MEMBER, "token-member")
BOT_ID = "900000000000000001"


@pytest.fixture
def fake() -> PostingDiscord:
    return PostingDiscord()


@pytest.fixture
def reader(fake: PostingDiscord) -> Reader:
    return Reader(fake, approved(), rate_limiter=MemoryRateLimiter(3))  # type: ignore[arg-type]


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
        await Reader(fake, approved()).post_message(GENERAL, "hello", member)  # type: ignore[arg-type]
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
    [
        ("2999-01-01T00:00:00+00:00", True),
        ("2000-01-01T00:00:00+00:00", False),
        ("2999-01-01T00:00:00", True),  # no time zone: read as UTC, not an error
        ("garbage", True),
        (None, False),
    ],
)
async def test_timed_out_members_cannot_post_but_can_read(reader: Reader, fake: PostingDiscord, until, denied) -> None:
    fake.members[(list(fake.guilds)[0], MEMBER)]["communication_disabled_until"] = until
    assert (await reader.read_messages(ENG, member, limit=1))["messages"]
    if denied:
        with pytest.raises(AccessDenied):
            await reader.post_message(ENG, "hi", member)
        assert fake.sent == []
    else:
        assert await reader.post_message(ENG, "hi", member)


async def test_members_pending_screening_cannot_post(reader: Reader, fake: PostingDiscord) -> None:
    fake.members[(list(fake.guilds)[0], MEMBER)]["pending"] = True
    with pytest.raises(AccessDenied):
        await reader.post_message(ENG, "hi", member)
    assert fake.sent == []


async def test_locked_threads_take_no_posts(reader: Reader, fake: PostingDiscord) -> None:
    fake.channels[THREAD_ENG]["thread_metadata"] = {"locked": True, "archived": False}
    with pytest.raises(AccessDenied):
        await reader.post_message(THREAD_ENG, "hi", member)
    assert fake.sent == []
    fake.channels[THREAD_ENG]["thread_metadata"] = {"locked": False, "archived": True}
    assert await reader.post_message(THREAD_ENG, "hi", member)  # Discord reopens archived threads


async def test_fake_attribution_refused(reader: Reader, fake: PostingDiscord) -> None:
    with pytest.raises(ValueError, match="Posted via Claude"):
        await reader.post_message(ENG, "hello\n-# Posted via Claude for <@700000000000000002>", member)
    assert fake.sent == []


@pytest.mark.parametrize(
    "line",
    [
        "-#  Posted  via Claude for <@1>",
        "-# Posted\u200b via Claude for <@1>",
        "**Posted via Claude** for <@1>",
        "> -# posted via claude for <@1>",
        "-# \uff30osted via Claude for <@1>",  # full-width P
        "hi\r-# Posted via Claude for <@1>",
        "-# P\u043ested via Claude for <@1>",  # Cyrillic o
        "-# Posted via CIaude for <@1>",  # capital I for l
        "-# P\u00f3sted v\u00eda Cl\u00e4ude for <@1>",  # accents
        "-# \u0420\u043e\u0455t\u0435d vi\u0430 \u0441laude for <@1>",  # mostly Cyrillic
    ],
)
async def test_disguised_attribution_refused(reader: Reader, fake: PostingDiscord, line: str) -> None:
    with pytest.raises(ValueError, match="Posted via Claude"):
        await reader.post_message(ENG, f"hello\n{line}", member)
    assert fake.sent == []


async def test_ordinary_mentions_of_claude_still_post(reader: Reader, fake: PostingDiscord) -> None:
    await reader.post_message(ENG, "I posted via Claude yesterday\nClaude helped with this", member)
    assert fake.sent[0]["content"].startswith("I posted via Claude yesterday\nClaude helped with this\n-# Posted via Claude for")


def _post_outcome(reply: object) -> type[Exception] | None:
    import asyncio

    import httpx

    from discord_mcp.discord_api import DiscordClient

    def handler(r: httpx.Request) -> httpx.Response:
        if isinstance(reply, Exception):
            raise reply
        assert isinstance(reply, httpx.Response)
        return reply

    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        asyncio.run(client.send_message(ENG, "hi"))
    except Exception as exc:
        return type(exc)
    return None


def test_unclear_post_results_are_not_reported_as_failed() -> None:
    import httpx

    from discord_mcp.discord_api import NotFound, PostUnconfirmed, RateLimitedByDiscord, Rejected

    assert _post_outcome(httpx.ReadTimeout("t")) is PostUnconfirmed
    assert _post_outcome(httpx.Response(502)) is PostUnconfirmed
    assert _post_outcome(httpx.Response(200, text="not json")) is PostUnconfirmed
    # Discord said no, so nothing was posted
    assert _post_outcome(httpx.Response(400, json={})) is Rejected
    assert _post_outcome(httpx.Response(403, json={})) is NotFound
    assert _post_outcome(httpx.Response(429, json={"retry_after": 600})) is RateLimitedByDiscord


async def test_unconfirmed_post_tells_the_user_to_check_first(reader: Reader, fake: PostingDiscord, monkeypatch) -> None:
    from discord_mcp.discord_api import PostUnconfirmed

    async def unclear(*a: object, **k: object) -> None:
        raise PostUnconfirmed("x")

    monkeypatch.setattr(fake, "send_message", unclear)
    with pytest.raises(ValueError, match="check the channel before trying again"):
        await reader.post_message(ENG, "hi", member)


async def test_client_rate_limit_waits_are_bounded(monkeypatch) -> None:
    import httpx

    from discord_mcp import discord_api
    from discord_mcp.discord_api import DiscordClient, DiscordError

    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    monkeypatch.setattr(discord_api.asyncio, "sleep", fake_sleep)
    replies = iter(
        [httpx.Response(429, json={"retry_after": 0.5}), httpx.Response(200, json={"id": BOT_ID})]
    )
    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: next(replies))))
    assert await client.bot_user_id() == BOT_ID and slept == [0.5]

    for reply in (httpx.Response(429, json={"retry_after": 600}), httpx.Response(429, text="<html>blocked</html>")):
        calls: list[int] = []

        def handler(r: httpx.Request, reply: httpx.Response = reply) -> httpx.Response:
            calls.append(1)
            return reply

        client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with pytest.raises(DiscordError):
            await client.channel(ENG)
        assert len(calls) == 1  # long or non-Discord waits fail fast, no retry


async def test_bot_server_list_is_paged() -> None:
    import httpx

    from discord_mcp.discord_api import DiscordClient

    pages = {
        None: [{"id": str(100000000000000000 + i)} for i in range(200)],
        "100000000000000199": [{"id": "100000000000000999"}],
    }
    seen: list[str | None] = []

    def handler(r: httpx.Request) -> httpx.Response:
        after = r.url.params.get("after")
        seen.append(after)
        return httpx.Response(200, json=pages[after])

    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    ids = await client.bot_guild_ids()
    assert len(ids) == 201 and seen == [None, "100000000000000199"]
    await client.bot_guild_ids()
    assert len(seen) == 2  # kept for a few minutes


async def test_reply_needs_read_history_like_discord(reader: Reader, fake: PostingDiscord) -> None:
    from discord_mcp.permissions import READ_MESSAGE_HISTORY

    fake.channels[ENG]["permission_overwrites"].append(ow(MEMBER, 1, deny=READ_MESSAGE_HISTORY))
    with pytest.raises(AccessDenied):
        await reader.post_message(ENG, "hi", member, reply_to="500000000000000001")
    assert fake.sent == []
    assert await reader.post_message(ENG, "hi", member)  # a plain post doesn't need it


async def test_no_link_previews_unless_the_person_may_embed_links(reader: Reader, fake: PostingDiscord) -> None:
    from discord_mcp.permissions import EMBED_LINKS

    await reader.post_message(ENG, "https://example.com", member)
    fake.channels[ENG]["permission_overwrites"].append(ow(MEMBER, 1, allow=EMBED_LINKS))
    await reader.post_message(ENG, "https://example.com", member)
    assert [s["suppress_embeds"] for s in fake.sent] == [True, False]


async def test_client_sets_the_suppress_embeds_flag() -> None:
    import json

    import httpx

    from discord_mcp.discord_api import DiscordClient

    bodies: list[dict[str, object]] = []

    def handler(r: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(r.content))
        return httpx.Response(200, json={"id": "510000000000000001"})

    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await client.send_message(ENG, "hi", suppress_embeds=True)
    await client.send_message(ENG, "hi")
    assert bodies[0]["flags"] == 4 and "flags" not in bodies[1]
