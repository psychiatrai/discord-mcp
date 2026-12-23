"""Posting: opt-in per channel, the person's own permissions, no pings. Synthetic data only."""

from __future__ import annotations

import pytest

from discord_mcp.rate_limit import MemoryRateLimiter
from discord_mcp.reader import AccessDenied, Caller, Reader
from tests.fakes import (
    BANNED_MEMBER, BOT, CLINICAL, DM, ENG, GENERAL, GUEST, GUILD, MEMBER, OTHER_CH, OUTSIDER, OWNER, PRIVATE_THREAD,
    ROLE_BOT, THREAD_ENG, PostingDiscord, approved, ow,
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
    assert fake.sent[0]["content"] == f"Deploy done\n-# Posted via an AI assistant for <@{MEMBER}>"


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


def _everyone_may_send(fake: PostingDiscord) -> None:
    from discord_mcp.permissions import READ, SEND_MESSAGES, SEND_MESSAGES_IN_THREADS

    fake.guilds[GUILD]["roles"][0]["permissions"] = str(READ | SEND_MESSAGES | SEND_MESSAGES_IN_THREADS)  # Discord's default
    fake._bot_can_send = lambda channel_id: True  # type: ignore[method-assign]  # so Discord itself wouldn't stop it


async def test_posting_is_off_until_an_admin_gives_the_bot_send_messages(fake: PostingDiscord) -> None:
    _everyone_may_send(fake)
    reader = Reader(fake, approved())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="isn't turned on in this channel"):
        await reader.post_message(GENERAL, "hello", member)
    # An @everyone allow on the channel isn't an opt-in either.
    fake.channels[GENERAL]["permission_overwrites"] = [ow(GUILD, 0, allow=1 << 11)]
    with pytest.raises(ValueError, match="isn't turned on"):
        await reader.post_message(GENERAL, "hello", member)
    assert fake.sent == []


@pytest.mark.parametrize("grant", ["bot", "bot-role", "server-wide-role"])
async def test_admin_can_turn_posting_on(fake: PostingDiscord, grant: str) -> None:
    _everyone_may_send(fake)
    if grant == "server-wide-role":
        fake.guilds[GUILD]["roles"][2]["permissions"] = str(1 << 11)
    else:
        fake.channels[GENERAL]["permission_overwrites"] = [ow(BOT, 1, allow=1 << 11) if grant == "bot" else ow(ROLE_BOT, 0, allow=1 << 11)]
    assert await Reader(fake, approved()).post_message(GENERAL, "hello", member)  # type: ignore[arg-type]


async def test_posting_off_is_not_revealed_to_someone_who_cant_post(fake: PostingDiscord) -> None:
    with pytest.raises(AccessDenied):  # the person can't send in #general, so they get the generic answer
        await Reader(fake, approved()).post_message(GENERAL, "hello", member)  # type: ignore[arg-type]


async def test_threads_need_the_bots_own_thread_permission(reader: Reader, fake: PostingDiscord) -> None:
    from discord_mcp.permissions import READ, SEND_MESSAGES

    _everyone_may_send(fake)
    fake.channels[ENG]["permission_overwrites"][2] = ow(ROLE_BOT, 0, allow=READ | SEND_MESSAGES)
    assert await reader.post_message(ENG, "hi", member)
    with pytest.raises(ValueError, match="isn't turned on"):
        await reader.post_message(THREAD_ENG, "hi", member)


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
    with pytest.raises(ValueError, match="Posted via"):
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
        "-#\u3164Posted via Claude for <@1>",  # blank letter that isn't a space
        "Pos\u115fted via Claude for <@1>",
        "1. Posted via Claude for <@1>",
        "- 2) Posted via Claude for <@1>",
        "-# Posted via ChatGPT for <@1>",
        "-# Posted via an AI assistant for <@1>",
        "\u1d18\u1d0fs\u1d1b\u1d07\u1d05 \u1d20\u026a\u1d00 \u1d04\u029f\u1d00\u1d1c\u1d05\u1d07 for <@1>",  # small capitals
        "-# \u0420\u043e\u0455t\u0435d vi\u0430 \u0441laude for <@1>",  # mostly Cyrillic
    ],
)
async def test_disguised_attribution_refused(reader: Reader, fake: PostingDiscord, line: str) -> None:
    with pytest.raises(ValueError, match="Posted via"):
        await reader.post_message(ENG, f"hello\n{line}", member)
    assert fake.sent == []


async def test_ordinary_mentions_of_claude_still_post(reader: Reader, fake: PostingDiscord) -> None:
    await reader.post_message(ENG, "I posted via Claude yesterday\nClaude helped with this", member)
    assert fake.sent[0]["content"].startswith(
        "I posted via Claude yesterday\nClaude helped with this\n-# Posted via an AI assistant for"
    )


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
    assert await client.bot_user_id() == BOT_ID and len(slept) == 1 and 0.5 <= slept[0] <= 1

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


async def test_slow_mode_applies_per_person(reader: Reader, fake: PostingDiscord) -> None:
    fake.channels[ENG]["rate_limit_per_user"] = 30
    await reader.post_message(ENG, "first", member)
    with pytest.raises(ValueError, match="slow mode"):
        await reader.post_message(ENG, "second", member)
    assert len(fake.sent) == 1
    owner = Caller(OWNER, "token-owner")  # owners have every permission, Bypass Slowmode included
    await reader.post_message(ENG, "from the owner", owner)
    await reader.post_message(ENG, "again", owner)
    assert len(fake.sent) == 3


@pytest.mark.parametrize("channel", [ENG, THREAD_ENG])
@pytest.mark.parametrize(
    ("bit", "exempt"),
    [(1 << 52, True), (1 << 4, False), (1 << 13, False), (1 << 34, False)],
    ids=["bypass-slowmode", "manage-channels", "manage-messages", "manage-threads"],
)
async def test_only_bypass_slowmode_skips_the_wait(
    reader: Reader, fake: PostingDiscord, channel: str, bit: int, exempt: bool
) -> None:
    fake.channels[channel]["rate_limit_per_user"] = 30
    fake.channels[ENG]["permission_overwrites"].append(ow(MEMBER, 1, allow=bit))
    await reader.post_message(channel, "first", member)
    if exempt:
        await reader.post_message(channel, "second", member)
    else:
        with pytest.raises(ValueError, match="slow mode"):
            await reader.post_message(channel, "second", member)
    assert len(fake.sent) == (2 if exempt else 1)


async def test_threads_use_their_own_slow_mode(reader: Reader, fake: PostingDiscord) -> None:
    fake.channels[ENG]["rate_limit_per_user"] = 30
    await reader.post_message(THREAD_ENG, "one", member)
    await reader.post_message(THREAD_ENG, "two", member)  # the thread itself has none
    await reader.post_message(ENG, "three", member)
    assert len(fake.sent) == 3


@pytest.mark.parametrize("error", ["NotFound", "Rejected", "RateLimitedByDiscord", "PostUnconfirmed"])
async def test_refused_post_starts_no_wait(
    reader: Reader, fake: PostingDiscord, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    from discord_mcp import discord_api

    async def fail(*args: object, **kwargs: object) -> None:
        raise getattr(discord_api, error)("x")

    fake.channels[ENG]["rate_limit_per_user"] = 21600
    with monkeypatch.context() as m:
        m.setattr(fake, "send_message", fail)
        with pytest.raises((AccessDenied, ValueError, discord_api.RateLimitedByDiscord)):
            await reader.post_message(ENG, "first", member)
    if error == "PostUnconfirmed":  # it may have been posted, so the wait stays
        with pytest.raises(ValueError, match="slow mode"):
            await reader.post_message(ENG, "second", member)
    else:
        await reader.post_message(ENG, "second", member)


async def test_no_slow_mode_no_wait(reader: Reader, fake: PostingDiscord) -> None:
    await reader.post_message(ENG, "one", member)
    await reader.post_message(ENG, "two", member)
    assert len(fake.sent) == 2


def test_dynamodb_slow_mode_reports_remaining_wait() -> None:
    import time

    from discord_mcp.rate_limit import DynamoDBSlowMode, SlowModeActive

    class Failed(Exception):
        def __init__(self, item: dict) -> None:
            self.response = {"Item": item}

    class Table:
        exceptions = type("E", (), {"ConditionalCheckFailedException": Failed})
        items: dict = {}

        def put_item(self, **kw):  # noqa: ANN003, ANN201
            key = kw["Item"]["key"]["S"]
            old = self.items.get(key)
            if old and int(old["until"]["N"]) > int(kw["ExpressionAttributeValues"][":now"]["N"]):
                raise Failed(old)
            self.items[key] = kw["Item"]

        def delete_item(self, **kw):  # noqa: ANN003, ANN201
            key = kw["Key"]["key"]["S"]
            old = self.items.get(key)
            if not old or old["until"] != kw["ExpressionAttributeValues"][":until"]:
                raise Failed({})
            del self.items[key]

    slow = DynamoDBSlowMode("t", "us-east-1", client=Table())
    until = slow._claim_sync(MEMBER, ENG, 120)
    with pytest.raises(SlowModeActive) as exc:
        slow._claim_sync(MEMBER, ENG, 120)
    assert 100 < exc.value.wait_seconds <= 120
    stored = Table.items[f"{MEMBER}:{ENG}"]
    assert set(stored) == {"collection", "key", "until", "ttl"}  # IDs and times only
    assert int(stored["ttl"]["N"]) > time.time()
    slow._release_sync(MEMBER, ENG, until - 1)  # an older claim can't cancel a newer wait
    assert Table.items
    slow._release_sync(MEMBER, ENG, until)
    assert not Table.items


async def test_unreadable_success_from_discord_is_an_outage_not_a_crash() -> None:
    import httpx

    from discord_mcp.discord_api import DiscordClient, DiscordError

    page = httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))
    with pytest.raises(DiscordError):
        await DiscordClient("test", httpx.AsyncClient(transport=page)).channel(ENG)


@pytest.mark.parametrize("retry_after", [0, -5, 4, float("nan"), None])
async def test_one_tool_call_has_one_waiting_allowance(monkeypatch, retry_after) -> None:
    """Many requests in one call can't add their waits up past the function's time limit."""
    import json

    import httpx

    from discord_mcp import discord_api
    from discord_mcp.discord_api import DiscordClient, RateLimitedByDiscord

    clock = [1000.0]

    async def fake_sleep(s: float) -> None:
        assert s >= discord_api.MIN_RETRY_WAIT  # never a tight loop, whatever Discord says
        clock[0] += s

    monkeypatch.setattr(discord_api.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(discord_api.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(discord_api, "_wait_until", discord_api.ContextVar("test_wait", default=None))
    body = json.dumps({"retry_after": retry_after})
    client = DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(429, text=body))))
    discord_api.start_call()
    for _ in range(3):
        with pytest.raises(RateLimitedByDiscord):
            await client.channel(ENG)
    assert clock[0] <= 1000 + discord_api.MAX_TOTAL_WAIT


async def test_repeated_short_rate_limits_stop_after_a_few_retries(monkeypatch) -> None:
    """A tiny retry_after leaves most of the waiting allowance, so the number of requests has its own limit."""
    import httpx

    from discord_mcp import discord_api
    from discord_mcp.discord_api import DiscordClient, RateLimitedByDiscord

    async def fake_sleep(s: float) -> None:
        pass

    monkeypatch.setattr(discord_api.asyncio, "sleep", fake_sleep)
    seen: list[str] = []

    def limited(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        return httpx.Response(429, json={"retry_after": 0.01})

    with pytest.raises(RateLimitedByDiscord):
        await DiscordClient("test", httpx.AsyncClient(transport=httpx.MockTransport(limited))).channel(ENG)
    assert len(seen) == 1 + discord_api.MAX_RETRIES
