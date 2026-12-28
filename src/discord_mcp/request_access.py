"""Self-service "Request access" page for server admins.

1. The admin signs in with Discord (identify + guilds). The token is used for this one request and
   then dropped; it's never stored. We don't revoke it, because Discord would then also end the
   admin's own sign-in to the connector. It expires by itself.
2. We list only servers where Discord says they're the owner or have Manage Server.
3. They say what the server is for, and confirm it isn't age-restricted or aimed at children and won't use the
   bot in channels with health or other sensitive information.
4. The request is saved as the server ID, its name, that answer and the date, and the operator is notified.
   The answer is deleted with the request, when the operator approves or declines it.
   The operator approves on the operator page (admin.py) or with scripts/approve_server.py; the
   admin can come back to this page to see the status.

No token is stored, and the request doesn't say who made it. A per-person daily counter and the
30-day logs hold the admin's Discord user ID. People the operator blocked can't make requests.
The sign-in state lives in a short-lived signed value, not a database.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from discord_mcp.approvals import COLLECTION, REQUESTS, DynamoDBApprovals
from discord_mcp.config import url_path
from discord_mcp.permissions import ADMINISTRATOR
from discord_mcp.rate_limit import RateLimited, RateLimiter

log = logging.getLogger("discord_mcp")

API = "https://discord.com/api/v10"
AUTHORIZE = "https://discord.com/oauth2/authorize"
MANAGE_GUILD = 1 << 5
STATE_COOKIE = "ra_state"
SESSION_SECONDS = 15 * 60
PATH = "/request-access"
CALLBACK = "/request-access/callback"
GUILD_PAGE = 200
MAX_GUILD_PAGES = 5  # Discord caps a person at a few hundred servers
MAX_MANAGED = 200
MAX_PURPOSE = 200  # characters
REQUEST_TTL_SECONDS = 90 * 24 * 3600  # unanswered requests are deleted after 90 days

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    # No scripts, no outside resources; forms post only here. The callback URL holds a one-time code,
    # so it is never sent on as a referrer.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

BLOCKED = "This account can't request access."

DECLARATIONS = {
    "not_age_restricted": (
        "This server isn't age-restricted, and the bot won't see any channel with sexually explicit content, gore, "
        "other adult content, gambling, or dangerous or regulated goods."
    ),
    "not_for_children": "This server isn't aimed at children, and its members are 13 or older (Discord's minimum).",
    "no_sensitive": "We won't let the bot see channels with health, medical or other sensitive information.",
}


def _same(a: str, b: str) -> bool:
    """Constant-time comparison that also accepts non-ASCII input (compare_digest on str doesn't)."""
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


# Characters that could hide or reorder text on the operator page. Joiners stay: Urdu and emoji need them.
_HIDDEN = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def clean_purpose(text: str) -> str:
    """The answer on one line, or "" if nothing readable is left."""
    text = " ".join(_HIDDEN.sub("", " ".join(text.split())).split())
    return text if any(c.isalnum() for c in text) else ""


def manages(guild: dict[str, Any]) -> bool:
    """True if Discord says the signed-in person owns the server or has Manage Server there."""
    if guild.get("owner") is True:
        return True
    try:
        perms = int(guild.get("permissions") or 0)
    except (TypeError, ValueError):
        return False
    return bool(perms & (MANAGE_GUILD | ADMINISTRATOR))


class Signer:
    """Signs small JSON payloads so the browser can carry them without us storing anything."""

    def __init__(self, key: str, purpose: str = "request-access") -> None:
        self._key = hashlib.sha256(f"{purpose}:{key}".encode()).digest()

    def dumps(self, data: dict[str, Any]) -> str:
        body = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()
        sig = hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def loads(self, token: str) -> dict[str, Any] | None:
        body, _, sig = token.partition(".")
        good = hmac.new(self._key, body.encode("utf-8", "replace"), hashlib.sha256).hexdigest()
        if not sig or not _same(sig, good):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body.encode()))
        except ValueError:
            return None
        if not isinstance(data, dict) or float(data.get("exp", 0)) < time.time():
            return None
        return data


NOTE = (
    "For a request we store the server's ID and name, what you say it's for, and the date. "
    "Our logs keep your Discord user ID for 30 days."
)


def _page(title: str, body: str, status: int = 200, note: str = NOTE, css: str = "") -> HTMLResponse:
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body{{font:16px/1.5 system-ui,sans-serif;max-width:40rem;margin:2rem auto;padding:0 1rem;color:#1f2933}}
h1{{font-size:1.5rem}} .btn{{display:inline-block;background:#3f4fbf;color:#fff;padding:.6rem 1rem;border:0;border-radius:6px;text-decoration:none;font-size:1rem;cursor:pointer}}
.btn.plain{{background:#fff;color:#3f4fbf;outline:1px solid #3f4fbf;outline-offset:-1px}} h2{{font-size:1.15rem;margin-top:2rem}}
label{{display:block;margin:.5rem 0}} fieldset{{border:1px solid #cbd2d9;border-radius:6px;margin:1rem 0}}
input[name=purpose]{{font:inherit;box-sizing:border-box;width:100%;padding:.5rem;border:1px solid #7b8794;border-radius:6px}}
.status{{color:#52606d;font-size:.9rem}} .note{{color:#52606d;font-size:.9rem;margin-top:2rem}}
{css}</style></head><body>{body}
<p class="note">{html.escape(note, quote=False)}</p>
</body></html>"""
    return HTMLResponse(doc, status_code=status, headers=SECURITY_HEADERS)


class RequestAccess:
    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        base_url: str,
        signing_key: str,
        store: DynamoDBApprovals,
        notify: Callable[[str], None],
        limiter: RateLimiter,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect = f"{base_url}{CALLBACK}"
        self._path = f"{url_path(base_url)}{PATH}"  # as the browser sees it, for links, forms and the cookie
        self._signer = Signer(signing_key)
        self._store = store
        self._notify = notify
        self._limiter = limiter
        self._http = http or httpx.AsyncClient(timeout=15)

    # --- GET /request-access ---
    async def start(self, request: Request) -> Response:
        nonce = secrets.token_urlsafe(16)
        state = self._signer.dumps({"n": nonce, "exp": time.time() + SESSION_SECONDS})
        url = AUTHORIZE + "?" + urlencode(
            {
                "client_id": self._client_id,
                "response_type": "code",
                "scope": "identify guilds",
                "redirect_uri": self._redirect,
                "state": state,
            }
        )
        body = (
            "<h1>Request access for your Discord server</h1>"
            "<p>Server owners and people with <strong>Manage Server</strong> can ask for the Discord connector "
            "to be turned on for their server. Sign in with Discord to pick the server.</p>"
            "<p>The connector does nothing in a server until we approve it, even if the bot is already there. "
            "Without approval, the bot leaves about 7 days after it was added. Before that it posts up to two reminders in the "
            "server's system channel, if it can post there.</p>"
            f'<p><a class="btn" href="{html.escape(url)}">Sign in with Discord</a></p>'
        )
        resp = _page("Request access", body)
        resp.set_cookie(STATE_COOKIE, nonce, max_age=SESSION_SECONDS, httponly=True, secure=True, samesite="lax", path=self._path)
        return resp

    # --- GET /request-access/callback ---
    async def callback(self, request: Request) -> Response:
        state = self._signer.loads(request.query_params.get("state", ""))
        nonce = request.cookies.get(STATE_COOKIE, "")
        code = request.query_params.get("code", "")
        if request.query_params.get("error"):
            return self._error("You didn't finish signing in with Discord, so nothing was sent.")
        if not state or not nonce or not _same(str(state.get("n")), nonce) or not code:
            return self._error("That sign-in link expired or didn't come from this page.")
        try:
            token = await self._exchange(code)
            user_id, guilds = await self._me(token)
            del token  # used once, never stored
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            log.info("request-access sign-in failed")
            return self._error("Discord sign-in didn't work. Please try again.", 502)

        if await self._blocked(user_id):
            return self._error(BLOCKED, 403)
        managed = [g for g in guilds if manages(g) and str(g.get("id", "")).isdigit()][:MAX_MANAGED]
        if not managed:
            return self._error("You don't own or manage any Discord server, so there's nothing to request.", 403)
        statuses = await asyncio.gather(*(self._status(str(g["id"])) for g in managed))
        rows = []
        for g, status in zip(managed, statuses, strict=True):
            gid = str(g["id"])
            label = f"{html.escape(str(g.get('name') or gid))} <span class='status'>({status})</span>"
            disabled = " disabled" if status != "not requested" else ""
            rows.append(f'<label><input type="radio" name="server_id" value="{gid}" required{disabled}> {label}</label>')
        session = self._signer.dumps(
            {
                "u": user_id,
                "g": [str(g["id"]) for g in managed],
                "names": {str(g["id"]): str(g.get("name") or "")[:100] for g in managed},
                "n": nonce,
                "exp": time.time() + SESSION_SECONDS,
            }
        )
        checks = "".join(
            f'<label><input type="checkbox" name="{key}" value="yes" required> {html.escape(text)}</label>'
            for key, text in DECLARATIONS.items()
        )
        body = (
            "<h1>Choose a server</h1>"
            "<p><strong>Before you invite the bot:</strong> it can read every channel that everyone in your server "
            "can read. To keep it out of a channel, deny it View Channel there. It can post only in channels where you "
            "give the bot itself Send Messages. The only exceptions are its own short notices in the system channel: up to two "
            "reminders to request access, and one when the server is approved.</p>"
            f'<form method="post" action="{self._path}">'
            f'<input type="hidden" name="session" value="{html.escape(session)}">'
            f"<fieldset><legend>Servers you manage</legend>{''.join(rows)}</fieldset>"
            '<p><label for="purpose">What is this server for?</label>'
            f'<input id="purpose" name="purpose" maxlength="{MAX_PURPOSE}" required pattern=".*\\S.*" dir="auto" autocomplete="off" '
            'title="A few words about your server" aria-describedby="purpose-hint"><br>'
            "<span class='status' id='purpose-hint'>A few words are enough, for example \"a book club\" or \"our company's team chat\". "
            "Please leave out names, contact details and health information.</span></p>"
            f"<fieldset><legend>Please confirm</legend>{checks}</fieldset>"
            '<button class="btn" type="submit">Request access</button></form>'
        )
        return _page("Request access", body)

    # --- POST /request-access ---
    async def submit(self, request: Request) -> Response:
        form = await request.form()
        session = self._signer.loads(str(form.get("session", "")))
        nonce = request.cookies.get(STATE_COOKIE, "")
        if not session or not nonce or not _same(str(session.get("n")), nonce):
            return self._error("This form expired. Please sign in again.")
        gid = str(form.get("server_id", ""))
        names: dict[str, str] = session.get("names", {})
        if gid not in session.get("g", []):
            return self._error("Please pick one of the servers you manage.", 403)
        if any(form.get(key) != "yes" for key in DECLARATIONS):
            return self._error("Please confirm all three points.")
        purpose = clean_purpose(str(form.get("purpose", "")))
        if not purpose:
            return self._error("Please say in a few words what the server is for.")
        if len(purpose) > MAX_PURPOSE:
            return self._error(f"Please say what the server is for in at most {MAX_PURPOSE} characters.")
        user_id = str(session.get("u"))
        if await self._blocked(user_id):
            return self._error(BLOCKED, 403)
        # Fresh, not from memory: it may have been approved a moment ago.
        self._store.forget(COLLECTION, gid)
        self._store.forget(REQUESTS, gid)
        status = await self._status(gid)
        if status == "not requested":
            try:
                await self._limiter.hit(user_id)
            except RateLimited:
                return self._error("You've sent several requests today. Please try again tomorrow.", 429)
            await self._add_request(gid, names.get(gid, ""), purpose)
            try:
                await asyncio.to_thread(self._notify, gid)
            except Exception:  # the request is saved; a missed notice shows up in list-requests
                log.warning("request-access notify failed server=%s", gid)
            log.info("request-access requested server=%s user=%s", gid, user_id)
            status = "pending"
        resp = _page(
            "Request received",
            "<h1>Request received</h1>"
            f"<p>Status: <strong>{html.escape(status)}</strong>. We review requests by hand. Come back to "
            f'<a href="{self._path}">this page</a> to check; once it says approved, members can sign in from Claude or ChatGPT.</p>',
        )
        resp.delete_cookie(STATE_COOKIE, path=self._path)
        return resp

    # --- helpers ---
    def _error(self, message: str, status: int = 400) -> HTMLResponse:
        body = f'<h1>Request access</h1><p>{html.escape(message)}</p><p><a href="{self._path}">Start again</a></p>'
        return _page("Request access", body, status)

    async def _blocked(self, user_id: str) -> bool:
        try:
            return await self._store.is_blocked_user(user_id)
        except Exception:  # store unreachable: deny
            log.warning("request-access block check failed user=%s", user_id)
            return True

    async def _status(self, guild_id: str) -> str:
        if await self._store.has(COLLECTION, guild_id):
            return "approved"
        if await self._store.has(REQUESTS, guild_id):
            return "pending"
        return "not requested"

    async def _add_request(self, guild_id: str, name: str, purpose: str) -> None:
        await asyncio.to_thread(
            self._store.add, REQUESTS, guild_id, datetime.date.today().isoformat(), name,
            expires_at=int(time.time()) + REQUEST_TTL_SECONDS, purpose=purpose,
        )
        self._store.forget(REQUESTS, guild_id)

    async def _exchange(self, code: str) -> str:
        resp = await self._http.post(
            f"{API}/oauth2/token",
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": self._redirect},
            auth=(self._client_id, self._client_secret),
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])

    async def _me(self, token: str) -> tuple[str, list[dict[str, Any]]]:
        headers = {"Authorization": f"Bearer {token}"}
        user = await self._http.get(f"{API}/users/@me", headers=headers)
        user.raise_for_status()
        out: list[dict[str, Any]] = []
        params = {"limit": str(GUILD_PAGE)}
        for _ in range(MAX_GUILD_PAGES):
            resp = await self._http.get(f"{API}/users/@me/guilds", headers=headers, params=params)
            resp.raise_for_status()
            page = resp.json()
            if not isinstance(page, list):
                raise ValueError("unexpected guilds shape")
            out += [g for g in page if isinstance(g, dict)]
            if len(page) < GUILD_PAGE or not out:
                break
            params = {"limit": str(GUILD_PAGE), "after": str(out[-1].get("id", ""))}
        return str(user.json()["id"]), out


def sns_notifier(topic_arn: str, region: str, admin_url: str = "") -> Callable[[str], None]:
    """Email the operator through an SNS topic. The notice holds only the server ID."""
    if not topic_arn:
        return lambda guild_id: log.info("request-access pending server=%s (no topic set)", guild_id)
    import boto3

    sns = boto3.client("sns", region_name=region)

    def notify(guild_id: str) -> None:
        sns.publish(
            TopicArn=topic_arn,
            Subject="Discord connector: new server access request",
            Message=(
                f"Server {guild_id} asked for access.\n\n"
                + (f"Approve or decline: {admin_url}\n\nOr use the script:\n" if admin_url else "")
                + f"Approve: python scripts/approve_server.py approve {guild_id}\n"
                f"Decline: python scripts/approve_server.py decline {guild_id}\n"
            ),
        )

    return notify


def register(mcp: Any, ra: RequestAccess) -> None:
    mcp.custom_route(PATH, methods=["GET"])(ra.start)
    mcp.custom_route(CALLBACK, methods=["GET"])(ra.callback)
    mcp.custom_route(PATH, methods=["POST"])(ra.submit)
