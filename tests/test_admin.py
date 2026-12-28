"""Operator page: only listed Discord accounts, only entries on the lists. Synthetic data only."""

from __future__ import annotations

import datetime
import html
import logging
import re
import time
from typing import Any

import httpx
import pytest

from discord_mcp import admin as admin_module
from discord_mcp.admin import announcer, CALLBACK, COOKIE, PATH, Admin, build
from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, REQUESTS, DynamoDBApprovals
from discord_mcp.request_access import Signer
from discord_mcp.usage_report import UsageReport
from tests.test_access_controls import FakeTable

OPERATOR = "700000000000000031"
STRANGER = "700000000000000032"
WAITING = "100000000000000021"
WAITING_2 = "100000000000000022"
NEVER_ASKED = "100000000000000023"
KEY = "test-signing-key"
BASE = "https://admin.example.test"


class Site:
    def __init__(self, user_id: str = OPERATOR, operators: frozenset[str] = frozenset({OPERATOR}), logs: Any = None) -> None:
        self.user_id = user_id
        self.calls: list[str] = []
        self.token_status = 200
        self.table = FakeTable()
        self.store = DynamoDBApprovals("t", "us-east-1", client=self.table)
        self.store.add(REQUESTS, WAITING, "2026-12-16", "Test <b>server</b>")
        self.store.add(REQUESTS, WAITING_2, "2026-12-16", "Second server")
        self.admin = Admin(
            client_id="123", client_secret="test-secret", base_url=BASE, signing_key=KEY, operators=operators,
            store=self.store, usage=UsageReport("g", "us-east-1", client=logs) if logs else None, http=httpx.AsyncClient(transport=httpx.MockTransport(self._discord)),
        )
        self.client = self.browser()

    def browser(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=build(self.admin)), base_url=BASE)

    def _discord(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(f"{req.method} {req.url.path}")
        if req.url.path.endswith("/oauth2/token"):
            return httpx.Response(self.token_status, json={"access_token": "user-token"})
        if req.url.path.endswith("/users/@me"):
            return httpx.Response(200, json={"id": self.user_id})
        return httpx.Response(404)

    async def state(self) -> str:
        start = await self.client.get(PATH)
        m = re.search(r'href="([^"]+oauth2[^"]+)"', start.text)
        assert m
        url = httpx.URL(html.unescape(m.group(1)))
        assert "prompt" not in url.params  # Discord shows its own approval screen, which a first sign-in needs
        assert url.params["scope"] == "identify" and url.params["redirect_uri"] == f"{BASE}{CALLBACK}"
        return url.params["state"]

    async def sign_in(self) -> httpx.Response:
        return await self.client.get(CALLBACK, params={"code": "abc", "state": await self.state()})

    async def session(self) -> str:
        m = re.search(r'name="session" value="([^"]+)"', (await self.sign_in()).text)
        assert m
        return html.unescape(m.group(1))

    def saved(self) -> set[tuple[str, str]]:
        return set(self.table.items)


UNCHANGED = {(REQUESTS, WAITING), (REQUESTS, WAITING_2)}


def press(session: str, action: str = "approve", server_id: str = WAITING) -> dict[str, str]:
    return {"session": session, "action": action, "id": server_id}


async def test_operator_sees_waiting_servers_with_names_escaped() -> None:
    page = await Site().sign_in()
    assert page.status_code == 200 and WAITING in page.text and WAITING_2 in page.text
    assert "Test &lt;b&gt;server&lt;/b&gt;" in page.text and "<b>server" not in page.text
    assert "default-src 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"


async def test_approve_moves_only_that_server_and_keeps_its_name() -> None:
    site = Site()
    resp = await site.client.post(PATH, data=press(await site.session()))
    assert resp.status_code == 200 and "Approved." in resp.text
    assert site.saved() == {(COLLECTION, WAITING), (REQUESTS, WAITING_2)}
    assert site.store.list_entries(COLLECTION) == [(WAITING, "Test <b>server</b>")]
    assert "ttl" not in site.table.items[(COLLECTION, WAITING)]  # an approval never expires by itself


async def test_decline_clears_the_request_without_approving() -> None:
    site = Site()
    resp = await site.client.post(PATH, data=press(await site.session(), "decline"))
    assert "Declined." in resp.text and site.saved() == {(REQUESTS, WAITING_2)}


async def test_other_discord_account_is_refused_and_sees_nothing() -> None:
    site = Site(user_id=STRANGER)
    page = await site.sign_in()
    assert page.status_code == 403 and WAITING not in page.text and "session" not in page.text


async def test_operator_removed_from_the_list_cannot_use_an_open_page() -> None:
    site = Site()
    session = await site.session()
    site.admin._operators = frozenset({STRANGER})
    resp = await site.client.post(PATH, data=press(session))
    assert resp.status_code == 403 and site.saved() == UNCHANGED


async def test_session_only_works_in_the_browser_that_signed_in() -> None:
    site = Site()
    session = await site.session()
    stolen = site.browser()
    assert (await stolen.post(PATH, data=press(session))).status_code == 400  # no cookie
    await stolen.get(PATH)  # its own cookie doesn't match either
    assert (await stolen.post(PATH, data=press(session))).status_code == 400
    assert site.saved() == UNCHANGED


@pytest.mark.parametrize("case", ["request-access-key", "other-key", "state-as-session", "expired", "no-user", "junk", "é.é"])
async def test_forged_expired_or_malformed_sessions_rejected(case: str) -> None:
    site = Site()
    state = await site.state()
    nonce = site.client.cookies[COOKIE]
    good: dict[str, Any] = {"k": "session", "u": OPERATOR, "n": nonce, "exp": time.time() + 60}
    ours = Signer(KEY, purpose="admin")
    token = {
        # The public server holds the same key, but what its page signs must never count here.
        "request-access-key": Signer(KEY).dumps(good),
        "other-key": Signer("other", purpose="admin").dumps(good),
        "state-as-session": state,
        "expired": ours.dumps({**good, "exp": time.time() - 1}),
        "no-user": ours.dumps({k: v for k, v in good.items() if k != "u"}),
    }.get(case, case)
    resp = await site.client.post(PATH, data=press(token))
    assert resp.status_code in (400, 403) and site.saved() == UNCHANGED
    assert (await site.client.post(PATH, data=press(ours.dumps(good)))).status_code == 200  # the check itself works


@pytest.mark.parametrize("server_id", [NEVER_ASKED, "", "not-an-id", "../x"])
async def test_only_waiting_servers_can_be_approved(server_id: str) -> None:
    site = Site()
    resp = await site.client.post(PATH, data=press(await site.session(), server_id=server_id))
    assert "nothing changed" in resp.text and site.saved() == UNCHANGED


@pytest.mark.parametrize("action", ["", "revoke", "block-user", "APPROVE", "add"])
async def test_unknown_actions_rejected(action: str) -> None:
    site = Site()
    resp = await site.client.post(PATH, data=press(await site.session(), action))
    assert resp.status_code == 400 and site.saved() == UNCHANGED


async def test_pressing_twice_is_harmless() -> None:
    site = Site()
    session = await site.session()
    await site.client.post(PATH, data=press(session))
    again = await site.client.post(PATH, data=press(session, "decline"))
    assert "nothing changed" in again.text and (COLLECTION, WAITING) in site.saved()


async def test_a_link_can_never_approve() -> None:
    site = Site()
    resp = await site.client.get(PATH, params=press(await site.session()))
    assert resp.status_code == 200 and site.saved() == UNCHANGED


async def test_callback_needs_our_state_and_handles_failures() -> None:
    site = Site()
    assert (await site.client.get(CALLBACK, params={"code": "abc", "state": "garbage"})).status_code == 400
    other = await site.state()
    assert (await site.browser().get(CALLBACK, params={"code": "abc", "state": other})).status_code == 400
    assert (await site.client.get(CALLBACK, params={"error": "access_denied"})).status_code == 400
    assert site.calls == []  # none of these reach Discord
    site.token_status = 400
    assert (await site.sign_in()).status_code == 502


async def test_database_failure_shows_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site()
    session = await site.session()

    def down(*_: object, **__: object) -> None:
        raise RuntimeError("store down")

    monkeypatch.setattr(site.store, "list_entries", down)
    resp = await site.client.post(PATH, data=press(session))
    assert resp.status_code == 503 and "store down" not in resp.text and site.saved() == UNCHANGED


async def test_logs_hold_ids_only(caplog: pytest.LogCaptureFixture) -> None:
    site = Site()
    with caplog.at_level(logging.INFO, logger="discord_mcp"):
        session = await site.session()
        await site.client.post(PATH, data=press(session))
    text = " ".join(r.getMessage() for r in caplog.records if r.name == "discord_mcp")
    assert f"admin approve id={WAITING} user={OPERATOR}" in text
    assert "server</b>" not in text and "user-token" not in text and session not in text


async def test_never_touches_blocked_people() -> None:
    site = Site()
    site.store.add(BLOCKED_USERS, STRANGER, "2026-12-16")
    await site.client.post(PATH, data=press(await site.session(), server_id=STRANGER))
    assert (BLOCKED_USERS, STRANGER) in site.saved()


@pytest.mark.parametrize("missing", ["OPERATOR_USER_IDS", "ADMIN_BASE_URL"])
def test_does_not_start_without_operators_or_url(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    from discord_mcp import config

    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "123")
    monkeypatch.setattr(config, "ADMIN_BASE_URL", BASE)
    monkeypatch.setattr(config, "OPERATOR_USER_IDS", frozenset({OPERATOR}))
    monkeypatch.setattr(config, missing, type(getattr(config, missing))())
    with pytest.raises(RuntimeError):
        admin_module.create_app()


async def test_page_works_under_a_path_on_a_shared_host(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site()
    base = "https://connectors.example.test/discord/admin"
    site.admin = Admin(
        client_id="123", client_secret="test-secret", base_url=base, signing_key=KEY, operators=frozenset({OPERATOR}),
        store=site.store, http=httpx.AsyncClient(transport=httpx.MockTransport(site._discord)),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=build(site.admin)), base_url="https://connectors.example.test"
    ) as c:
        start = await c.get("/discord/admin")
        m = re.search(r'href="([^"]+oauth2[^"]+)"', start.text)
        assert m
        url = httpx.URL(html.unescape(m.group(1)))
        assert url.params["redirect_uri"] == f"{base}/callback"
        page = await c.get("/discord/admin/callback", params={"code": "abc", "state": url.params["state"]})
        assert page.status_code == 200 and 'action="/discord/admin"' in page.text
        token = re.search(r'name="session" value="([^"]+)"', page.text)
        assert token
        done = await c.post("/discord/admin", data=press(html.unescape(token.group(1))))
        assert done.status_code == 200 and (COLLECTION, WAITING) in site.saved()
        refused = await c.get("/discord/admin/callback")
        assert refused.status_code == 400 and 'href="/discord/admin"' in refused.text
        assert all("An independent, open-source developer tool" in r.text for r in (start, page, done, refused))
        assert (await c.get("/")).status_code == 404 and (await c.get("/callback")).status_code == 404


APPROVED = "100000000000000024"


async def test_remove_an_approved_server() -> None:
    site = Site()
    site.store.add(COLLECTION, APPROVED, "2026-12-16", "Old server")
    resp = await site.client.post(PATH, data=press(await site.session(), "remove", APPROVED))
    assert "Old server: Removed." in resp.text and site.saved() == UNCHANGED


async def test_block_and_unblock_a_person() -> None:
    site = Site()
    session = await site.session()
    resp = await site.client.post(PATH, data=press(session, "block", f" {STRANGER} "))
    assert "Blocked." in resp.text and site.saved() == UNCHANGED | {(BLOCKED_USERS, STRANGER)}
    resp = await site.client.post(PATH, data=press(session, "unblock", STRANGER))
    assert "Unblocked." in resp.text and site.saved() == UNCHANGED


@pytest.mark.parametrize("user_id", [OPERATOR, "", "12", "not-an-id", "7" * 22, "\u0667" * 18])
async def test_block_refuses_operators_and_bad_ids(user_id: str) -> None:
    site = Site()
    resp = await site.client.post(PATH, data=press(await site.session(), "block", user_id))
    assert "nothing changed" in resp.text and site.saved() == UNCHANGED


@pytest.mark.parametrize(("action", "id_"), [("remove", WAITING), ("remove", STRANGER), ("unblock", APPROVED), ("approve", APPROVED)])
async def test_each_button_only_touches_its_own_list(action: str, id_: str) -> None:
    site = Site()
    site.store.add(COLLECTION, APPROVED, "2026-12-16", "Old server")
    site.store.add(BLOCKED_USERS, STRANGER, "2026-12-16")
    before = site.saved()
    resp = await site.client.post(PATH, data=press(await site.session(), action, id_))
    assert "nothing changed" in resp.text and site.saved() == before


@pytest.mark.parametrize("action", ["remove", "block", "unblock", "refresh"])
async def test_new_buttons_need_a_listed_operator(action: str) -> None:
    site = Site()
    site.store.add(COLLECTION, APPROVED, "2026-12-16", "Old server")
    site.store.add(BLOCKED_USERS, STRANGER, "2026-12-16")
    before, session = site.saved(), await site.session()
    id_ = APPROVED if action == "remove" else STRANGER
    assert (await site.browser().post(PATH, data=press(session, action, id_))).status_code == 400  # another browser
    site.admin._operators = frozenset({"700000000000000039"})
    resp = await site.client.post(PATH, data=press(session, action, id_))
    assert resp.status_code == 403 and site.saved() == before and "Old server" not in resp.text


class FakeLogs:
    """CloudWatch Logs Insights, answering each query by what it groups on."""

    def __init__(self, today: str, status: str = "Complete") -> None:
        self.today, self.status, self.started = today, status, []  # type: ignore[var-annotated]

    def start_query(self, **kw: Any) -> dict[str, str]:
        self.started.append(kw)
        return {"queryId": str(len(self.started) - 1)}

    def get_query_results(self, *, queryId: str) -> dict[str, Any]:
        query = self.started[int(queryId)]["queryString"]
        counts = {"calls": "1200", "people": "3", "refused": "2", "errors": "1"}
        rows = [counts]
        if "by ServerId" in query:
            rows = [{**counts, "ServerId": APPROVED, "last_used": "2026-12-16 10:11:12.000"}, {**counts, "ServerId": NEVER_ASKED}]
        elif "by Tool" in query:
            rows = [{**counts, "Tool": "read_<b>messages"}]
        elif "bin(1d)" in query:
            rows = [{**counts, "day": f"{self.today} 00:00:00.000"}]
        return {"status": self.status, "results": [[{"field": k, "value": v} for k, v in r.items()] for r in rows]}


async def test_usage_is_shown_to_operators_only() -> None:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    logs = FakeLogs(today)
    site = Site(logs=logs)
    site.store.add(COLLECTION, APPROVED, "2026-12-16", "Old <server>")
    assert "Usage</h2>" not in (await site.client.get(PATH)).text and logs.started == []
    page = (await site.sign_in()).text
    assert "<dd>1,200</dd>" in page and "2026-12-16 10:11" in page and f"{today}<span class='track'" in page
    assert "Old &lt;server&gt; <span" in page and f"No name (not approved now) <span class='status'>{NEVER_ASKED}" in page
    assert "read_&lt;b&gt;messages" in page
    assert page.count("scope='row'") == 7 + 2 + 1  # quiet days are listed too
    assert len(logs.started) == 4 and all(q["logGroupName"] == "g" for q in logs.started)
    await site.sign_in()
    assert len(logs.started) == 4  # kept for a minute
    stranger = Site(user_id=STRANGER, logs=FakeLogs(today))
    assert "Usage</h2>" not in (await stranger.sign_in()).text


async def test_approvals_work_when_usage_fails() -> None:
    site = Site(logs=FakeLogs("2026-12-16", status="Failed"))
    page = await site.sign_in()
    assert page.status_code == 200 and "couldn't be loaded" in page.text and WAITING in page.text


async def test_slow_usage_never_holds_up_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    site = Site(logs=FakeLogs("2026-12-16"))
    assert site.admin._usage

    async def slow() -> Any:
        await asyncio.sleep(30)

    monkeypatch.setattr(site.admin._usage, "get", slow)
    monkeypatch.setattr(admin_module, "USAGE_SECONDS", 0.01)
    page = await asyncio.wait_for(site.sign_in(), 5)
    assert "couldn't be loaded" in page.text and WAITING in page.text


async def test_usage_queries_cover_whole_days_and_every_refusal() -> None:
    logs = FakeLogs("2026-12-16")
    await UsageReport("g", "us-east-1", client=logs).get()
    assert sorted({(q["endTime"] // 86400) - q["startTime"] // 86400 + 1 for q in logs.started}) == [7, 30]
    assert all(q["startTime"] % 86400 == 0 for q in logs.started)
    assert all("Outcome in ['denied', 'rejected']" in q["queryString"] for q in logs.started)


async def test_second_tab_keeps_the_first_one_signed_in() -> None:
    site = Site()
    session = await site.session()
    again = await site.client.get(PATH)
    cookie = again.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert (await site.client.post(PATH, data=press(session, "decline"))).status_code == 200


async def test_a_planted_cookie_value_is_replaced() -> None:
    site = Site()
    resp = await site.client.get(PATH, headers={"cookie": f"{COOKIE}=short"})
    assert f"{COOKIE}=short" not in resp.headers["set-cookie"]


async def test_declining_a_repeat_request_says_the_server_is_still_approved() -> None:
    site = Site()
    site.store.add(COLLECTION, WAITING, "2026-12-16", "Test")
    resp = await site.client.post(PATH, data=press(await site.session(), "decline"))
    assert "still approved" in resp.text and "Declined." not in resp.text


def test_operator_page_has_its_own_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from discord_mcp import app_secrets, config

    monkeypatch.delenv("DISCORD_MCP_ADMIN_SIGNING_KEY", raising=False)
    monkeypatch.setattr(config, "ADMIN_KEY_SECRET_ID", "")
    with pytest.raises(RuntimeError):  # never falls back to the key the public server holds
        app_secrets.load_admin_key()
    monkeypatch.setenv("DISCORD_MCP_ADMIN_SIGNING_KEY", "short")
    with pytest.raises(ValueError):
        app_secrets.load_admin_key()


def test_start_up_signs_sessions_with_the_pages_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from discord_mcp import app_secrets, config

    used: dict[str, Any] = {}
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "123")
    monkeypatch.setattr(config, "ADMIN_BASE_URL", BASE)
    monkeypatch.setattr(config, "OPERATOR_USER_IDS", frozenset({OPERATOR}))
    monkeypatch.setenv("DISCORD_MCP_ADMIN_SIGNING_KEY", "only-for-the-operator-page-" + "x" * 20)
    monkeypatch.setattr(app_secrets, "load_or_env", lambda: SimpleNamespace(client_secret="c", jwt_signing_key="shared"))
    monkeypatch.setattr(admin_module, "Admin", lambda **kw: used.update(kw) or Site().admin)
    admin_module.create_app()
    assert used["signing_key"].startswith("only-for-the-operator-page-")


async def test_servers_that_never_asked_are_listed_without_an_approve_button() -> None:
    site = Site()
    today = datetime.date.today()
    added, leaves = today - datetime.timedelta(days=1), today + datetime.timedelta(days=7)
    site.store.save_unapproved({NEVER_ASKED: str(added), WAITING: str(added), "<b>x": "bad"}, str(today))
    page = (await site.sign_in()).text
    section = page.split("Added the bot, no request</h2>")[1].split("<h2>")[0]
    assert NEVER_ASKED in section and f"added {added}, bot leaves around {leaves}" in section
    assert WAITING not in section  # it asked, so it's under Waiting for approval
    assert "&lt;b&gt;x" in section and "join date unknown" in section and "<button" not in section
    resp = await site.client.post(PATH, data=press(await site.session(), "approve", NEVER_ASKED))
    assert admin_module.NOTHING_CHANGED.split("'")[0] in resp.text and (COLLECTION, NEVER_ASKED) not in site.saved()


async def test_an_old_or_missing_unapproved_list_is_not_shown_as_empty() -> None:
    site = Site()
    assert "hasn't saved a list" in (await site.sign_in()).text
    site.store.save_unapproved({NEVER_ASKED: "2026-12-01"}, "2026-12-02", now=time.time() - 4 * 24 * 3600)
    page = (await site.sign_in()).text
    assert "hasn't saved a list" in page and NEVER_ASKED not in page
    site.store.save_unapproved({}, "2026-12-23")
    assert "None." in (await site.sign_in()).text


async def test_servers_that_could_not_be_checked_are_mentioned() -> None:
    site = Site()
    note = "3 more couldn't be checked, so this list may be missing some."
    for servers in ({}, {NEVER_ASKED: str(datetime.date.today())}):
        site.store.save_unapproved(servers, "2026-12-23", 3)
        section = (await site.sign_in()).text.split("Added the bot, no request</h2>")[1].split("<h2>")[0]
        assert note in section and "None." not in section
        assert (NEVER_ASKED in section) == bool(servers)


async def test_a_server_the_bot_failed_to_leave_shows_as_overdue() -> None:
    site = Site()
    today = datetime.date.today()
    due, overdue = today - datetime.timedelta(days=8), today - datetime.timedelta(days=9)
    site.store.save_unapproved({NEVER_ASKED: str(overdue), WAITING_2 + "0": str(due)}, str(today))
    page = (await site.sign_in()).text
    assert f"added {overdue}, the bot should have left by now" in page
    assert f"added {due}, bot leaves around {today}" in page


async def test_the_last_reminder_is_shown_for_each_server() -> None:
    site = Site()
    now = datetime.datetime.now(datetime.UTC)
    servers = {str(100000000000000040 + i): outcome for i, outcome in enumerate(["posted", "not posted", "unclear", ""])}
    for gid, outcome in servers.items():
        if outcome:
            site.store.finish_reminder(gid, "first", now, "2026-12-24", outcome)
    site.store.save_unapproved({gid: str(now.date()) for gid in servers}, str(now.date()))
    page = (await site.sign_in()).text
    for text in ("Reminder posted on 2026-12-24.", "couldn't be posted on 2026-12-24", "Discord didn't confirm", "No reminder yet."):
        assert page.count(html.escape(text)) == 1


async def test_approving_asks_for_the_notice_and_nothing_else_does() -> None:
    site = Site()
    told: list[str] = []

    def announce(guild_id: str) -> None:
        assert (COLLECTION, guild_id) in site.saved() and (REQUESTS, guild_id) not in site.saved()  # saved first
        told.append(guild_id)

    site.admin._announce = announce
    session = await site.session()
    await site.client.post(PATH, data=press(session, "decline", WAITING_2))
    assert told == []
    await site.client.post(PATH, data=press(session))
    await site.client.post(PATH, data=press(session))  # pressed twice
    await site.client.post(PATH, data=press(session, "remove"))
    assert told == [WAITING]


async def test_an_approval_stands_when_the_notice_cannot_start(caplog: pytest.LogCaptureFixture) -> None:
    site = Site()

    def announce(guild_id: str) -> None:
        raise RuntimeError("secret detail")

    site.admin._announce = announce
    page = await site.client.post(PATH, data=press(await site.session()))
    assert page.status_code == 200 and "Approved." in page.text and (COLLECTION, WAITING) in site.saved()
    assert "secret detail" not in caplog.text + page.text


async def test_the_page_says_whether_an_approved_server_was_told() -> None:
    site = Site()
    now = datetime.datetime.now(datetime.UTC)
    for i, outcome in enumerate(["posted", "not posted", "unclear", ""]):
        gid = str(100000000000000040 + i)
        site.store.add(COLLECTION, gid, "2026-12-24", "Server")
        if outcome:
            site.store.finish_reminder(gid, "approved", now, "2026-12-24", outcome)
    page = (await site.sign_in()).text
    for text in ("The bot told this server on 2026-12-24", "The bot couldn't tell this server", "The bot may have told this server on 2026-12-24"):
        assert page.count(html.escape(text)) == 1


def test_the_notice_is_asked_for_without_waiting() -> None:
    calls: list[dict[str, Any]] = []

    class Lambda:
        def invoke(self, **kw: Any) -> None:
            calls.append(kw)

    announcer("clean-up", "us-east-1", client=Lambda())(WAITING)
    assert calls == [{"FunctionName": "clean-up", "InvocationType": "Event", "Payload": b'{"approved": "%s"}' % WAITING.encode()}]


async def test_each_request_shows_what_the_server_is_for() -> None:
    site = Site()
    site.store.add(REQUESTS, WAITING, "2026-12-28", "Test server", purpose="A <b>book</b> club")
    session = await site.session()  # the other request is from before the question
    page = (await site.client.post(PATH, data=press(session, "refresh"))).text
    assert "What it's for: <bdi>A &lt;b&gt;book&lt;/b&gt; club</bdi>" in page and page.count("no answer, because they asked before") == 1
    await site.client.post(PATH, data=press(session))
    assert "book" not in str(site.table.items) and (COLLECTION, WAITING) in site.saved()  # deleted on approval
