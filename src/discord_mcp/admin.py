"""Operator page: see which servers asked for access, and approve or decline them.

Runs as its own function with its own URL and its own permissions, so the public server still can't
approve anything (template.yaml denies it). Only the Discord accounts in DISCORD_MCP_OPERATOR_USER_IDS
can use it; with none set, it doesn't start.

1. The operator signs in with Discord (identify only). The token is used once and never stored.
2. Their user ID must be on the list. It's checked again on every button press.
3. They can only approve or decline a server that is waiting. Revoking a server and blocking people
   stay in scripts/approve_server.py.

Logs hold server IDs and the operator's own user ID. The session is a signed value that lasts 15
minutes and only works with the cookie of the browser that signed in.
"""

from __future__ import annotations

import asyncio
import datetime
import html
import logging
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
from discord_mcp.approvals import COLLECTION, REQUESTS, DynamoDBApprovals
from discord_mcp.config import SELF_HOSTED_ABOUT, url_path
from discord_mcp.request_access import API, AUTHORIZE, SESSION_SECONDS, Signer, _page, _same

log = logging.getLogger("discord_mcp")

PATH = "/"
CALLBACK = "/callback"
COOKIE = "__Host-admin"  # the prefix makes browsers insist on HTTPS and this exact host
TITLE = "Server approvals"
NOTE = "Only for the people who run this connector."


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
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect = f"{base_url}{CALLBACK}"
        prefix = url_path(base_url)
        self.path = prefix or PATH  # as the browser sees it
        self.callback_path = f"{prefix}{CALLBACK}"
        # Its own key purpose: values signed by the public Request access page are never valid here.
        self._signer = Signer(signing_key, purpose="admin")
        self._operators = operators
        self._store = store
        self._http = http or httpx.AsyncClient(timeout=15)

    async def start(self, request: Request) -> Response:
        nonce = secrets.token_urlsafe(16)
        state = self._signer.dumps({"k": "state", "n": nonce, "exp": time.time() + SESSION_SECONDS})
        url = AUTHORIZE + "?" + urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "scope": "identify",
                "redirect_uri": self._redirect,
                "state": state,
                "prompt": "none",
            }
        )
        body = (
            f"<h1>{TITLE}</h1><p>Approve or decline Discord servers that asked to use the connector.</p>"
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
        user_id = str(session.get("u"))
        if user_id not in self._operators:
            return self._error("This Discord account can't use this page.", 403)
        action, gid = str(form.get("action", "")), str(form.get("server_id", ""))
        if action not in ("approve", "decline"):
            return self._error("Please use the Approve or Decline button.")
        waiting = dict(await asyncio.to_thread(self._store.list_entries, REQUESTS))
        if gid not in waiting:
            return await self._list(token, "That server isn't waiting any more, so nothing changed.")
        if action == "approve":
            today = datetime.date.today().isoformat()
            await asyncio.to_thread(self._store.add, COLLECTION, gid, today, waiting[gid])
        await asyncio.to_thread(self._store.remove, REQUESTS, gid)
        log.info("admin %s server=%s user=%s", action, gid, user_id)
        done = "Approved. It takes effect within a minute." if action == "approve" else "Declined."
        return await self._list(token, f"{waiting[gid] or gid}: {done}")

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
        waiting, approved = await asyncio.gather(
            asyncio.to_thread(self._store.list_entries, REQUESTS),
            asyncio.to_thread(self._store.list_entries, COLLECTION),
        )
        rows = "".join(
            f'<form method="post" action="{self.path}"><fieldset><legend>{html.escape(name or "No name")}</legend>'
            f'<p class="status">Server ID {html.escape(gid)}</p>'
            f'<input type="hidden" name="session" value="{html.escape(session)}">'
            f'<input type="hidden" name="server_id" value="{html.escape(gid)}">'
            '<button class="btn" name="action" value="approve">Approve</button> '
            '<button class="btn plain" name="action" value="decline">Decline</button></fieldset></form>'
            for gid, name in waiting
        )
        done = "".join(
            f"<li>{html.escape(name or 'No name')} <span class='status'>{html.escape(gid)}</span></li>"
            for gid, name in approved
        )
        body = (
            f"<h1>{TITLE}</h1>"
            + (f'<p role="status"><strong>{html.escape(message)}</strong></p>' if message else "")
            + "<h2>Waiting</h2>"
            + (
                "<p>Approve only servers you recognise or have checked. They mustn't be age-restricted, aimed at "
                "children, or let the bot into channels with health or other sensitive information.</p>" + rows
                if rows
                else "<p>No servers are waiting.</p>"
            )
            + "<h2>Approved</h2>"
            + (f"<ul>{done}</ul>" if done else "<p>No servers are approved yet.</p>")
        )
        return _page(TITLE, body, note=NOTE)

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


def build(admin: Admin, about: str = SELF_HOSTED_ABOUT) -> Starlette:
    return Starlette(
        middleware=[Middleware(AboutNote, text=about)],
        routes=[
            Route(admin.path, admin.safe(admin.start), methods=["GET"]),
            Route(admin.callback_path, admin.safe(admin.callback), methods=["GET"]),
            Route(admin.path, admin.safe(admin.decide), methods=["POST"]),
        ]
    )


def create_app() -> Starlette:
    """ASGI app for the admin function (uvicorn behind the AWS Lambda Web Adapter)."""
    from discord_mcp import app_secrets, config

    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "httpcore", "uvicorn"):
        logging.getLogger(name).setLevel(logging.WARNING)
    if not (config.DISCORD_CLIENT_ID and config.ADMIN_BASE_URL and config.OPERATOR_USER_IDS):
        raise RuntimeError("DISCORD_CLIENT_ID, DISCORD_MCP_ADMIN_BASE_URL and DISCORD_MCP_OPERATOR_USER_IDS must be set")
    secret = app_secrets.load_or_env()
    return build(
        Admin(
            client_id=config.DISCORD_CLIENT_ID,
            client_secret=secret.client_secret,
            base_url=config.ADMIN_BASE_URL,
            signing_key=secret.jwt_signing_key,
            operators=config.OPERATOR_USER_IDS,
            store=DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION),
        ),
        about=config.about(config.ADMIN_BASE_URL),
    )
