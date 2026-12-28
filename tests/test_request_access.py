"""Request access page: only real server managers, signed forms, IDs-only records. Synthetic data only."""

from __future__ import annotations

import re
import time
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, REQUESTS, DynamoDBApprovals
from discord_mcp.rate_limit import MemoryRateLimiter
from discord_mcp.request_access import CALLBACK, PATH, STATE_COOKIE, RequestAccess, Signer, clean_purpose, manages
from tests.test_access_controls import FakeTable

OWNED = "100000000000000011"
MANAGED = "100000000000000012"
MEMBER_ONLY = "100000000000000013"
ADMIN_USER = "700000000000000021"


def discord_handler(calls: list[str]) -> Any:
    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "user-token", "token_type": "Bearer"})
        if req.url.path.endswith("/oauth2/token/revoke"):
            return httpx.Response(200, json={})
        if req.url.path.endswith("/users/@me"):
            return httpx.Response(200, json={"id": ADMIN_USER})
        if req.url.path.endswith("/users/@me/guilds"):
            return httpx.Response(200, json=[
                {"id": OWNED, "name": "Owned <b>", "owner": True, "permissions": "0"},
                {"id": MANAGED, "name": "Managed", "owner": False, "permissions": str(1 << 5)},
                {"id": MEMBER_ONLY, "name": "Member only", "owner": False, "permissions": str(1 << 10)},
            ])
        return httpx.Response(404)
    return handler


@pytest.fixture
def setup() -> tuple[httpx.AsyncClient, FakeTable, list[str], list[str]]:
    table, calls, notified = FakeTable(), [], []
    store = DynamoDBApprovals("t", "us-east-1", client=table)
    ra = RequestAccess(
        client_id="123", client_secret="test-secret", base_url="https://mcp.example.test",
        signing_key="test-signing-key", store=store, notify=notified.append,
        limiter=MemoryRateLimiter(1),
        http=httpx.AsyncClient(transport=httpx.MockTransport(discord_handler(calls))),
    )
    app = Starlette(routes=[
        Route(PATH, ra.start, methods=["GET"]), Route(CALLBACK, ra.callback, methods=["GET"]),
        Route(PATH, ra.submit, methods=["POST"]),
    ])
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test")
    return client, table, calls, notified


async def _sign_in(client: httpx.AsyncClient) -> str:
    start = await client.get(PATH)
    assert "prompt=" not in start.text  # Discord shows its own approval screen, which a first sign-in needs
    state = re.search(r"state=([^&\"]+)", start.text)
    assert state and STATE_COOKIE in start.cookies
    page = await client.get(CALLBACK, params={"code": "abc", "state": httpx.QueryParams(f"s={state.group(1)}")["s"]})
    assert page.status_code == 200
    return page.text


def _session(page: str) -> str:
    m = re.search(r'name="session" value="([^"]+)"', page)
    assert m
    return m.group(1).replace("&quot;", '"')


ALL_YES = {"not_age_restricted": "yes", "not_for_children": "yes", "no_sensitive": "yes", "purpose": "A book club"}


async def test_lists_only_managed_servers_without_ending_sign_in(setup) -> None:
    client, _, calls, _ = setup
    page = await _sign_in(client)
    assert OWNED in page and MANAGED in page and MEMBER_ONLY not in page
    assert "Owned &lt;b&gt;" in page  # server names are escaped
    # Revoking would also end the admin's own sign-in to the connector; the token is just dropped.
    assert not any("revoke" in c for c in calls)


async def test_page_sends_security_headers(setup) -> None:
    client = setup[0]
    resp = await client.get(PATH)
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert resp.headers["x-frame-options"] == "DENY"


async def test_request_saved_as_ids_only_and_operator_notified(setup) -> None:
    client, table, _, notified = setup
    page = await _sign_in(client)
    resp = await client.post(PATH, data={"session": _session(page), "server_id": MANAGED, **ALL_YES})
    assert resp.status_code == 200 and "pending" in resp.text
    assert set(table.items[(REQUESTS, MANAGED)]) == {"collection", "key", "added_on", "name", "purpose", "ttl"}
    expires = int(table.items[(REQUESTS, MANAGED)]["ttl"]["N"])
    assert 89 * 86400 < expires - time.time() <= 90 * 86400  # unanswered requests are deleted after 90 days
    assert table.items[(REQUESTS, MANAGED)]["name"] == {"S": "Managed"}  # no user ID stored
    assert notified == [MANAGED]
    assert (COLLECTION, MANAGED) not in table.items  # a request never approves itself


@pytest.mark.parametrize(
    ("server_id", "extra", "status"),
    [
        (MEMBER_ONLY, ALL_YES, 403),  # not a server they manage
        ("100000000000000099", ALL_YES, 403),  # not in their list at all
        (MANAGED, {"not_age_restricted": "yes", "purpose": "A book club"}, 400),  # declarations missing
        (MANAGED, {**ALL_YES, "purpose": ""}, 400),  # no answer
        (MANAGED, {**ALL_YES, "purpose": " \n\u202e .. "}, 400),  # nothing readable
        (MANAGED, {**ALL_YES, "purpose": "x" * 201}, 400),
    ],
)
async def test_bad_submissions_rejected(setup, server_id: str, extra: dict[str, str], status: int) -> None:
    client, table, _, notified = setup
    page = await _sign_in(client)
    resp = await client.post(PATH, data={"session": _session(page), "server_id": server_id, **extra})
    assert resp.status_code == status
    assert table.items == {} and notified == []


async def test_tampered_or_foreign_session_rejected(setup) -> None:
    client, table, _, _ = setup
    await _sign_in(client)
    forged = Signer("other-key").dumps({"u": "1", "g": [MEMBER_ONLY], "n": "x", "exp": time.time() + 60})
    resp = await client.post(PATH, data={"session": forged, "server_id": MEMBER_ONLY, **ALL_YES})
    assert resp.status_code == 400 and table.items == {}


async def test_callback_needs_matching_state(setup) -> None:
    client, _, calls, _ = setup
    resp = await client.get(CALLBACK, params={"code": "abc", "state": "garbage"})
    assert resp.status_code == 400 and calls == []  # never talks to Discord


async def test_approved_servers_show_status_and_cant_rerequest(setup) -> None:
    client, table, _, notified = setup
    table.items[(COLLECTION, OWNED)] = {"collection": {"S": COLLECTION}, "key": {"S": OWNED}}
    page = await _sign_in(client)
    assert "(approved)" in page
    resp = await client.post(PATH, data={"session": _session(page), "server_id": OWNED, **ALL_YES})
    assert "approved" in resp.text and notified == []


def _block(table: FakeTable) -> None:
    table.items[(BLOCKED_USERS, ADMIN_USER)] = {"collection": {"S": BLOCKED_USERS}, "key": {"S": ADMIN_USER}}


async def test_blocked_person_sees_no_servers(setup) -> None:
    client, table, _, _ = setup
    _block(table)
    start = await client.get(PATH)
    state = re.search(r"state=([^&\"]+)", start.text)
    assert state
    page = await client.get(CALLBACK, params={"code": "abc", "state": httpx.QueryParams(f"s={state.group(1)}")["s"]})
    assert page.status_code == 403 and MANAGED not in page.text


async def test_person_blocked_after_sign_in_cannot_submit(setup, monkeypatch) -> None:
    from discord_mcp import approvals

    client, table, _, notified = setup
    page = await _sign_in(client)
    _block(table)
    monkeypatch.setattr(approvals, "CACHE_SECONDS", 0.0)  # as if the one-minute cache had run out
    resp = await client.post(PATH, data={"session": _session(page), "server_id": MANAGED, **ALL_YES})
    assert resp.status_code == 403 and notified == [] and (REQUESTS, MANAGED) not in table.items


async def test_daily_request_limit(setup) -> None:
    client, table, _, notified = setup
    first = await _sign_in(client)
    assert (await client.post(PATH, data={"session": _session(first), "server_id": MANAGED, **ALL_YES})).status_code == 200
    second = await _sign_in(client)
    resp = await client.post(PATH, data={"session": _session(second), "server_id": OWNED, **ALL_YES})
    assert resp.status_code == 429 and notified == [MANAGED] and (REQUESTS, OWNED) not in table.items


async def test_non_ascii_and_cancelled_sign_in_get_a_page_not_a_crash(setup) -> None:
    client, _, calls, _ = setup
    assert (await client.get(CALLBACK, params={"code": "x", "state": "abc.\u00e9"})).status_code == 400
    assert (await client.post(PATH, data={"session": "a.\u00e9"})).status_code == 400
    cancelled = await client.get(CALLBACK, params={"error": "access_denied", "state": "x"})
    assert cancelled.status_code == 400 and "finish signing in" in cancelled.text
    assert calls == []


def test_manages() -> None:
    assert manages({"owner": True}) and manages({"permissions": str(1 << 3)}) and manages({"permissions": str(1 << 5)})
    assert not manages({"permissions": str(1 << 10)}) and not manages({"permissions": "junk"})


def test_signer_expiry() -> None:
    s = Signer("k")
    assert s.loads(s.dumps({"exp": time.time() + 5})) is not None
    assert s.loads(s.dumps({"exp": time.time() - 1})) is None
    assert s.loads("not.signed") is None


def test_script_approve_clears_request_and_decline() -> None:
    from scripts.approve_server import main

    table = FakeTable()
    store = DynamoDBApprovals("t", "us-east-1", client=table)
    store.add(REQUESTS, OWNED, "2026-12-16", "Owned server")
    store.add(REQUESTS, MANAGED, "2026-12-16")
    assert sorted(store.list_ids(REQUESTS)) == [OWNED, MANAGED]
    main(["approve", OWNED], store)
    main(["decline", MANAGED], store)
    assert store.list_ids(REQUESTS) == []
    assert store.list_entries(COLLECTION) == [(OWNED, "Owned server")]  # name carried from the request
    main(["block-user", ADMIN_USER, "--name", "ignored"], store)
    assert "name" not in table.items[("blocked-user", ADMIN_USER)]  # never a name for people


async def test_servers_listed_across_pages() -> None:
    table = FakeTable()
    first = [{"id": str(100000000000001000 + i), "name": f"S{i}", "owner": False, "permissions": "0"} for i in range(200)]
    last = [{"id": "100000000000009999", "name": "Late", "owner": True, "permissions": "0"}]
    base = discord_handler([])

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/users/@me/guilds"):
            return httpx.Response(200, json=last if "after" in req.url.params else first)
        return base(req)

    ra = RequestAccess(
        client_id="123", client_secret="test-secret", base_url="https://mcp.example.test",
        signing_key="test-signing-key", store=DynamoDBApprovals("t", "us-east-1", client=table),
        notify=lambda g: None, limiter=MemoryRateLimiter(1),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    app = Starlette(routes=[Route(PATH, ra.start, methods=["GET"]), Route(CALLBACK, ra.callback, methods=["GET"])])
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test")
    page = await _sign_in(client)
    assert "100000000000009999" in page  # the 201st server is still found


async def test_no_second_request_for_a_server_approved_a_moment_ago(setup) -> None:
    client, table, _, notified = setup
    page = await _sign_in(client)  # remembers "not approved" for a minute
    table.items[(COLLECTION, OWNED)] = {"collection": {"S": COLLECTION}, "key": {"S": OWNED}}
    resp = await client.post(PATH, data={"session": _session(page), "server_id": OWNED, **ALL_YES})
    assert "approved" in resp.text and (REQUESTS, OWNED) not in table.items and notified == []


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("  A book\r\n club\t", "A book club"),
        ("team\x1b[31m\u202echat\x00", "team[31mchat"),
        ("\u06a9\u062a\u0627\u0628\u200c\u06a9\u0644\u0628", "\u06a9\u062a\u0627\u0628\u200c\u06a9\u0644\u0628"),  # Urdu keeps its joiners
        ("\U0001f600", ""),
        ("...", ""),
    ],
)
def test_the_answer_is_one_readable_line(typed: str, kept: str) -> None:
    assert clean_purpose(typed) == kept


async def test_the_answer_goes_with_the_request_and_is_never_logged(setup, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    client, table, _, _ = setup
    page = await _sign_in(client)
    assert 'name="purpose" maxlength="200" required' in page
    await client.post(PATH, data={"session": _session(page), "server_id": MANAGED, **ALL_YES, "purpose": "Unusual answer"})
    assert table.items[(REQUESTS, MANAGED)]["purpose"] == {"S": "Unusual answer"}
    assert "Unusual answer" not in caplog.text
    from scripts.approve_server import main

    assert main(["approve", MANAGED], DynamoDBApprovals("t", "us-east-1", client=table)) == 0
    assert "Unusual answer" not in str(table.items) and (COLLECTION, MANAGED) in table.items


def test_the_script_lists_answers(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.approve_server import main

    store = DynamoDBApprovals("t", "us-east-1", client=FakeTable())
    store.add(REQUESTS, MANAGED, "2026-12-28", "Managed", purpose="A book club")
    store.add(REQUESTS, OWNED, "2026-12-28")  # from before the question
    assert main(["list-requests"], store) == 0
    assert capsys.readouterr().out.splitlines() == [f"{MANAGED}\tManaged\tA book club", f"{OWNED}\tNo name\tNo answer"]
