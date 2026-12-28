"""Operator page: approve or remove servers, block people, and see usage, all in one place.

Runs as its own function with its own URL and its own permissions, so the public server still can't
approve anything (template.yaml denies it). Only the Discord accounts in DISCORD_MCP_OPERATOR_USER_IDS
can use it; with none set, it doesn't start.

1. The operator signs in with Discord (identify only). The token is used once and never stored.
2. Their user ID must be on the list. It's checked again on every button press.
3. They can only approve or decline a server that is waiting, remove one that is approved, and block or
   unblock a person. They can't block an operator.

Usage figures are counts worked out from the public server's logs (usage_report.py).

Logs hold the ID acted on and the operator's own user ID. The session is a signed value that lasts 15
minutes and only works with the cookie of the browser that signed in.
"""

from __future__ import annotations

import asyncio
import datetime
import html
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode

import httpx
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from discord_mcp.about import AboutNote
from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, REQUESTS, DynamoDBApprovals
from discord_mcp.cleanup import GRACE
from discord_mcp.config import SELF_HOSTED_ABOUT, url_path
from discord_mcp.request_access import API, AUTHORIZE, SESSION_SECONDS, Signer, _page, _same
from discord_mcp.usage_report import DAILY_ROWS, DAYS, Report, Row, UsageReport

log = logging.getLogger("discord_mcp")

PATH = "/"
CALLBACK = "/callback"
COOKIE = "__Host-admin"  # the prefix makes browsers insist on HTTPS and this exact host
TITLE = "Connector admin"
NOTE = "Only for the people who run this connector."
NOTHING_CHANGED = "That entry isn't on the list any more, or the ID isn't valid, so nothing changed."
DISCORD_ID = re.compile(r"[0-9]{15,21}")
NONCE = re.compile(r"[A-Za-z0-9_-]{22}")
USAGE_SECONDS = 10.0
# Button: the list the entry must be on (it leaves that list), and what to say afterwards.
FROM_LIST = {
    "approve": (REQUESTS, "Approved. It takes effect within a minute. The bot tells the server, once it has been added and if it can post there."),
    "decline": (REQUESTS, "Declined."),
    "remove": (COLLECTION, "Removed. It takes effect within a minute."),
    "unblock": (BLOCKED_USERS, "Unblocked. It takes effect within a minute."),
}
CSS = """h3{font-size:1rem;margin:1.5rem 0 .5rem} li{margin:.75rem 0} li form{display:inline} ul{padding-left:1.25rem}
summary{cursor:pointer;color:#3f4fbf;padding:.25rem 0} input[name=id]{font:inherit;padding:.5rem;border:1px solid #7b8794;border-radius:6px}
.tiles{display:flex;flex-wrap:wrap;gap:.75rem;margin:1rem 0} .tiles div{flex:1 1 5rem;border:1px solid #cbd2d9;border-radius:6px;padding:.6rem .75rem}
dt{color:#52606d;font-size:.9rem} dd{margin:0;font-size:1.5rem;font-weight:600}
.scroll{overflow-x:auto} table{border-collapse:collapse;width:100%;font-size:.9rem;font-variant-numeric:tabular-nums}
th,td{padding:.45rem .5rem;border-bottom:1px solid #e4e7eb;text-align:right;white-space:nowrap} th:first-child{text-align:left;white-space:normal;width:40%}
tbody th{font-weight:400} thead th{color:#52606d;font-weight:600}
.track{display:block;height:8px;margin-top:.25rem} .bar{display:block;height:8px;min-width:2px;background:#3f4fbf;border-radius:0 4px 4px 0}
"""


class Admin:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        base_url: str,
        signing_key: str,
        operators: frozenset[str],
        store: DynamoDBApprovals,
        usage: UsageReport | None = None,
        announce: Callable[[str], None] | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect = f"{base_url}{CALLBACK}"
        prefix = url_path(base_url)
        self.path = prefix or PATH  # as the browser sees it
        self.callback_path = f"{prefix}{CALLBACK}"
        # A key the public server can't read (app_secrets.load_admin_key), so even code running there couldn't
        # make a session for this page. Its own purpose too: what other pages sign is never valid here.
        self._signer = Signer(signing_key, purpose="admin")
        self._operators = operators
        self._store = store
        self._usage = usage
        self._announce = announce
        self._http = http or httpx.AsyncClient(timeout=15)

    async def start(self, request: Request) -> Response:
        # Keep this browser's value if it has one, so opening the page twice doesn't end the first one's session.
        nonce = request.cookies.get(COOKIE, "")
        if not NONCE.fullmatch(nonce):
            nonce = secrets.token_urlsafe(16)
        state = self._signer.dumps({"k": "state", "n": nonce, "exp": time.time() + SESSION_SECONDS})
        url = AUTHORIZE + "?" + urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "scope": "identify",
                "redirect_uri": self._redirect,
                "state": state,
            }
        )
        body = (
            f"<h1>{TITLE}</h1><p>Approve servers, see usage and block people.</p>"
            f'<p><a class="btn" href="{html.escape(url)}">Sign in with Discord</a></p>'
        )
        resp = _page(TITLE, body, note=NOTE)
        resp.set_cookie(COOKIE, nonce, max_age=2 * SESSION_SECONDS, httponly=True, secure=True, samesite="lax", path="/")
        return resp

    async def callback(self, request: Request) -> Response:
        state = self._read(request, request.query_params.get("state", ""), "state")
        code = request.query_params.get("code", "")
        if request.query_params.get("error"):
            return self._error("You didn't finish signing in with Discord.")
        if not state or not code:
            return self._error("That sign-in link expired or didn't come from this page.")
        try:
            user_id = await self._sign_in(code)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            log.info("admin sign-in failed")
            return self._error("Discord sign-in didn't work. Please try again.", 502)
        if user_id not in self._operators:
            log.warning("admin sign-in refused")
            return self._error("This Discord account can't use this page.", 403)
        session = self._signer.dumps(
            {"k": "session", "u": user_id, "n": state["n"], "exp": time.time() + SESSION_SECONDS}
        )
        return await self._list(session)

    async def decide(self, request: Request) -> Response:
        form = await request.form()
        token = str(form.get("session", ""))
        session = self._read(request, token, "session")
        if not session:
            return self._error("This page expired. Please sign in again.")
        operator = str(session.get("u"))
        if operator not in self._operators:
            return self._error("This Discord account can't use this page.", 403)
        action, id_ = str(form.get("action", "")), str(form.get("id", "")).strip()
        if action == "refresh":
            return await self._list(token)
        if action == "block":
            message = await self._block(id_)
        elif action in FROM_LIST:
            message = await self._from_list(action, id_)
        else:
            return self._error("Please use one of the buttons on the page.")
        if message:
            log.info("admin %s id=%s user=%s", action, id_, operator)
        return await self._list(token, message or NOTHING_CHANGED)

    async def _from_list(self, action: str, id_: str) -> str | None:
        """Act on an entry that is on the matching list right now; None when it isn't."""
        collection, done = FROM_LIST[action]
        listed = dict(await asyncio.to_thread(self._store.list_entries, collection))
        if id_ not in listed:
            return None
        if action == "approve":
            await asyncio.to_thread(self._store.add, COLLECTION, id_, _today(), listed[id_])
        await asyncio.to_thread(self._store.remove, collection, id_)
        if action == "approve" and self._announce:
            try:
                await asyncio.to_thread(self._announce, id_)
            except Exception as exc:  # the approval is saved; the daily clean-up posts the notice instead
                log.warning("approval notice not started server=%s error=%s", id_, type(exc).__name__)
        if action == "decline" and id_ in dict(await asyncio.to_thread(self._store.list_entries, COLLECTION)):
            return f"{listed[id_] or id_}: The request is gone, but this server is still approved. Use Remove to stop it."
        return f"{listed[id_] or id_}: {done}"

    async def _block(self, id_: str) -> str | None:
        if not DISCORD_ID.fullmatch(id_) or id_ in self._operators:
            return None
        await asyncio.to_thread(self._store.add, BLOCKED_USERS, id_, _today())
        return f"{id_}: Blocked. It takes effect within a minute."

    # --- helpers ---
    def _error(self, message: str, status: int = 400) -> HTMLResponse:
        body = f'<h1>{TITLE}</h1><p>{html.escape(message)}</p><p><a href="{self.path}">Start again</a></p>'
        return _page(TITLE, body, status, note=NOTE)

    def safe(self, handler: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
        """Show a plain page, not a crash, when the database can't be reached."""

        async def wrapped(request: Request) -> Response:
            try:
                return await handler(request)
            except Exception as exc:
                log.error("admin page failed: %s", type(exc).__name__)
                return self._error("Something went wrong, so this may not have been saved. Start again to check.", 503)

        return wrapped

    def _read(self, request: Request, token: str, kind: str) -> dict[str, Any] | None:
        """The signed value, if it's ours, unexpired, the right kind and from this same browser."""
        data = self._signer.loads(token)
        nonce = request.cookies.get(COOKIE, "")
        if not data or data.get("k") != kind or not nonce or not _same(str(data.get("n")), nonce):
            return None
        return data

    async def _list(self, session: str, message: str = "") -> Response:
        asked, approved, blocked, unasked, (reminded, told), usage = await asyncio.gather(
            asyncio.to_thread(self._store.requests),
            asyncio.to_thread(self._store.list_entries, COLLECTION),
            asyncio.to_thread(self._store.list_entries, BLOCKED_USERS),
            asyncio.to_thread(self._store.unapproved),
            asyncio.to_thread(self._store.notices),
            self._usage_section(),
        )
        waiting = {gid: name for gid, name, _ in asked}

        def form(inner: str, id_: str = "") -> str:
            hidden = f'<input type="hidden" name="id" value="{html.escape(id_)}">' if id_ else ""
            return (
                f'<form method="post" action="{self.path}">'
                f'<input type="hidden" name="session" value="{html.escape(session)}">{hidden}{inner}</form>'
            )

        def button(action: str, text: str, style: str = "btn plain") -> str:
            return f'<button class="{style}" name="action" value="{action}">{text}</button>'

        def label(id_: str, name: str) -> str:
            return f"{html.escape(name or 'No name')} <span class='status'>{html.escape(id_)}</span>"

        requests = "".join(
            f"<fieldset><legend>{html.escape(name or 'No name')}</legend><p class='status'>Server ID {html.escape(gid)}</p>"
            f"<p>What it's for: {f'<bdi>{html.escape(purpose)}</bdi>' if purpose else 'no answer, because they asked before this question was added'}</p>"
            + form(button("approve", "Approve", "btn") + " " + button("decline", "Decline"), gid)
            + "</fieldset>"
            for gid, name, purpose in asked
        )
        # Removing takes two steps: open the row, read what happens, then press the button.
        servers = "".join(
            f"<li>{label(gid, name)}{_told(told.get(gid))}<details><summary>Remove</summary><p>The connector stops working there within a minute, and "
            "the bot leaves at the next daily clean-up if it joined over 7 days ago. To come back, they must ask again.</p>"
            + form(button("remove", "Remove this server"), gid)
            + "</details></li>"
            for gid, name in approved
        )
        people = "".join(
            f"<li><span>{html.escape(uid)}</span> {form(button('unblock', 'Unblock'), uid)}</li>" for uid, _ in blocked
        )
        body = (
            f"<h1>{TITLE}</h1>"
            + (f'<p role="status"><strong>{html.escape(message)}</strong></p>' if message else "")
            + form(button("refresh", "Refresh"))
            + "<h2>Waiting for approval</h2>"
            + (
                "<p>Approve a server unless its name or answer suggests something we don't allow: a server that is "
                "age-restricted or aimed at children, or that would let the bot into channels with adult content, gore, "
                "gambling, dangerous or regulated goods, or health or other sensitive information. Whoever asked has "
                "confirmed that none of this applies. If you learn otherwise later, remove the server below.</p>" + requests
                if requests
                else "<p>No servers are waiting.</p>"
            )
            + _unasked_html(unasked, {*waiting, *(gid for gid, _ in approved)}, reminded)
            + "<h2>Approved servers</h2>"
            + (f"<ul>{servers}</ul>" if servers else "<p>No servers are approved yet.</p>")
            + _usage_html(usage, {**waiting, **dict(approved)}, {gid for gid, _ in approved})
            + "<h2>Blocked people</h2><p>Block someone after a misuse report. They can't use the connector in any server.</p>"
            + (f"<ul>{people}</ul>" if people else "<p>Nobody is blocked.</p>")
            + form(
                '<label for="block-id">Discord user ID</label>'
                '<input id="block-id" name="id" inputmode="numeric" pattern="[0-9]{15,21}" required '
                'title="A Discord user ID: 15 to 21 digits" autocomplete="off"> ' + button("block", "Block")
            )
        )
        return _page(TITLE, body, note=NOTE, css=CSS)

    async def _usage_section(self) -> Report | str:
        """The figures, or a line saying why there are none. Approvals keep working either way."""
        if not self._usage:
            return ""
        try:
            return await asyncio.wait_for(self._usage.get(), USAGE_SECONDS)
        except Exception as exc:
            log.error("usage figures failed: %s", type(exc).__name__)
            return "The usage figures couldn't be loaded. Press Refresh to try again."

    async def _sign_in(self, code: str) -> str:
        resp = await self._http.post(
            f"{API}/oauth2/token",
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": self._redirect},
            auth=(self._client_id, self._client_secret),
        )
        resp.raise_for_status()
        token = str(resp.json()["access_token"])
        user = await self._http.get(f"{API}/users/@me", headers={"Authorization": f"Bearer {token}"})
        user.raise_for_status()
        return str(user.json()["id"])


REMINDED = {
    "posted": "Reminder posted on {}.",
    "not posted": "A reminder couldn't be posted on {}: there's no system channel the bot may post in.",
}


TOLD = {
    "posted": "The bot told this server on {} that it's approved.",
    "not posted": "The bot couldn't tell this server that it's approved ({}): there's no system channel it may post in.",
}


def _told(last: tuple[str, str] | None) -> str:
    if not last:
        return ""
    text = TOLD.get(last[1], "The bot may have told this server on {} that it's approved, but Discord didn't confirm it.")
    return f"<br><span class='status'>{html.escape(text.format(last[0]))}</span>"


def _reminded(last: tuple[str, str] | None) -> str:
    if not last:
        return "No reminder yet."
    return html.escape(REMINDED.get(last[1], "A reminder may have been posted on {}, but Discord didn't confirm it.").format(last[0]))


def _unasked_html(
    found: tuple[str, dict[str, str], int] | None, known: set[str], reminded: dict[str, tuple[str, str]]
) -> str:
    """Servers that added the bot but have no open request. There's nothing to approve: they haven't confirmed
    the points on the Request access page."""
    head = "<h2>Added the bot, no request</h2>"
    if found is None:
        return head + "<p>The daily check hasn't saved a list in the last 3 days.</p>"
    checked, servers, unchecked = found
    rows = "".join(
        f"<li>Server ID {html.escape(gid)} <span class='status'>{_joined(day)}</span><br>"
        f"<span class='status'>{_reminded(reminded.get(gid))}</span></li>"
        for gid, day in sorted(servers.items(), key=lambda s: s[1], reverse=True)
        if gid not in known
    )
    note = f"<p class='status'>From the daily check on {html.escape(checked)}, which runs at 05:00 UTC.</p>"
    if rows:
        head += (
            "<p>The connector does nothing in these servers. Someone who manages the server has to ask on the Request "
            f"access page first. The bot reminds them up to twice. Declined servers show here too.</p><ul>{rows}</ul>"
        )
    if unchecked:
        head += f"<p>{unchecked} more couldn't be checked, so this list may be missing some.</p>"
    elif not rows:
        head += "<p>None.</p>"
    return head + note


def _joined(day: str) -> str:
    try:
        joined = datetime.date.fromisoformat(day)
    except ValueError:
        return "join date unknown"
    leaves = joined + GRACE + datetime.timedelta(days=1)
    if leaves < datetime.date.today():
        return f"added {joined}, the bot should have left by now"
    return f"added {joined}, bot leaves around {leaves}"


def _today() -> str:
    return datetime.date.today().isoformat()


def _table(head: str, rows: list[Row], cells: Callable[[Row], str], extra: str = "") -> str:
    body = "".join(
        f"<tr><th scope='row'>{cells(r)}</th><td>{r.calls:,}</td><td>{r.people:,}</td><td>{r.refused:,}</td>"
        f"<td>{r.errors:,}</td>" + (f"<td>{html.escape(r.last_used)}</td>" if extra else "") + "</tr>"
        for r in rows
    )
    return (
        f"<div class='scroll' tabindex='0' role='region' aria-label='{head}'><table><thead><tr><th scope='col'>{head}</th>"
        "<th scope='col'>Calls</th><th scope='col'>People</th><th scope='col'>Refused</th><th scope='col'>Errors</th>"
        + (f"<th scope='col'>{extra}</th>" if extra else "")
        + f"</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _usage_html(usage: Report | str, names: dict[str, str], approved: set[str]) -> str:
    if not usage:
        return ""
    if isinstance(usage, str):
        return f"<h2>Usage</h2><p>{usage}</p>"
    total = usage.total
    tiles = "".join(
        f"<div><dt>{name}</dt><dd>{value:,}</dd></div>"
        for name, value in (
            ("Calls", total.calls), ("People", total.people), ("Servers", len(usage.servers)),
            ("Refused", total.refused), ("Errors", total.errors),
        )
    )
    most = max((d.calls for d in usage.days), default=0) or 1

    def day(row: Row) -> str:
        bar = f"<span class='bar' style='width:{row.calls / most * 100:.0f}%'></span>" if row.calls else ""
        return f"{html.escape(row.label)}<span class='track' aria-hidden='true'>{bar}</span>"

    def server(row: Row) -> str:
        note = "" if row.label in approved else " (not approved now)"
        return f"{html.escape(names.get(row.label) or 'No name')}{note} <span class='status'>{html.escape(row.label)}</span>"

    return (
        f"<h2>Usage</h2><p>The last {DAYS} days. Times and days are in UTC.</p><dl class='tiles'>{tiles}</dl>"
        + f"<h3>Last {DAILY_ROWS} days</h3>" + _table("Day", usage.days, day)
        + (
            "<h3>By server</h3>" + _table("Server", usage.servers, server, "Last used")
            + "<h3>By tool</h3>" + _table("Tool", usage.tools, lambda r: html.escape(r.label))
            if usage.tools
            else ""
        )
        + "<p class='status'>Refused means no access, a limit or a request that wasn't valid. Calls that name no "
        "approved server count only in the totals, by day and by tool.</p>"
    )


def build(admin: Admin, about: str = SELF_HOSTED_ABOUT) -> Starlette:
    return Starlette(
        middleware=[Middleware(AboutNote, text=about)],
        routes=[
            Route(admin.path, admin.safe(admin.start), methods=["GET"]),
            Route(admin.callback_path, admin.safe(admin.callback), methods=["GET"]),
            Route(admin.path, admin.safe(admin.decide), methods=["POST"]),
        ]
    )


def announcer(function: str, region: str, client: Any = None) -> Callable[[str], None]:
    """Ask the clean-up function, which has the bot's sign-in and no URL, to tell a server it was approved."""
    if client is None:
        import boto3

        client = boto3.client("lambda", region_name=region)

    def announce(guild_id: str) -> None:
        client.invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps({"approved": guild_id}).encode())

    return announce


def create_app() -> Any:
    """ASGI app for the admin function (uvicorn behind the AWS Lambda Web Adapter)."""
    from discord_mcp import app_secrets, config, origin

    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "httpcore", "uvicorn"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if not (config.DISCORD_CLIENT_ID and config.ADMIN_BASE_URL and config.OPERATOR_USER_IDS):
        raise RuntimeError("DISCORD_CLIENT_ID, DISCORD_MCP_ADMIN_BASE_URL and DISCORD_MCP_OPERATOR_USER_IDS must be set")
    secret = app_secrets.load_or_env()
    return origin.protect(build(
        Admin(
            client_id=config.DISCORD_CLIENT_ID,
            client_secret=secret.client_secret,
            base_url=config.ADMIN_BASE_URL,
            signing_key=app_secrets.load_admin_key(),
            operators=config.OPERATOR_USER_IDS,
            store=DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION),
            usage=UsageReport(config.USAGE_LOG_GROUP, config.AWS_REGION) if config.USAGE_LOG_GROUP else None,
            announce=announcer(config.CLEANUP_FUNCTION, config.AWS_REGION) if config.CLEANUP_FUNCTION else None,
        ),
        about=config.about(config.ADMIN_BASE_URL),
    ), app_secrets.load_origin_secret())
