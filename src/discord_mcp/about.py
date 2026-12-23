"""Says on every page who runs the connector and what it isn't part of.

Added to each HTML response as it leaves the app, so it also covers the sign-in and error pages
that FastMCP writes, and any page added later. The page where a person connects their AI assistant also gets two notices
right above its buttons: their Discord server must be approved first, and they answer for their own Claude or ChatGPT account.
"""

from __future__ import annotations

import html
import re
from collections.abc import MutableMapping
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STYLE = "max-width:40rem;margin:2rem auto;padding:0 1rem;color:#52606d;font:14px/1.5 system-ui,sans-serif"

USAGE_POLICY = "https://www.anthropic.com/legal/aup"
OPENAI_POLICY = "https://openai.com/policies/usage-policies/"
CONNECT_NOTICE = (
    '<div style="text-align:left;margin:1.5rem 0;padding:1rem;border:2px solid #b7791f;border-radius:8px;'
    'background:#fffbeb;color:#1f2933;font:15px/1.5 system-ui,sans-serif">'
    "<strong>You're responsible for what your AI assistant reads on your account.</strong>"
    "<p style='margin:.5rem 0 0'>Messages you ask it to read go to Anthropic (Claude) or OpenAI (ChatGPT) "
    "under your own account there. "
    "We leave out channels, servers and files that Discord marks as age-restricted, explicit, gore or self-harm, "
    "but we can't catch what nobody has marked.</p>"
    "<p style='margin:.5rem 0 0'>Don't use it on channels with content that breaks "
    f'<a href="{USAGE_POLICY}" target="_blank" rel="noopener noreferrer" style="color:#3f4fbf">Anthropic\'s Usage Policy</a> or '
    f'<a href="{OPENAI_POLICY}" target="_blank" rel="noopener noreferrer" style="color:#3f4fbf">OpenAI\'s Usage Policies</a>. '
    "Either company can limit, suspend or close accounts it believes broke its policy.</p></div>"
).encode()
ACCESS_NOTICE = (
    '<div style="text-align:left;margin:1.5rem 0;padding:1rem;border:2px solid #3f4fbf;border-radius:8px;'
    "background:#f5f7ff;color:#1f2933;font:15px/1.5 system-ui,sans-serif;overflow-wrap:anywhere\">{text}</div>"
)
CONNECT_FORM = b'<form id="consentForm"'  # FastMCP's page; a test fails if an update renames it


class AboutNote:
    def __init__(self, app: ASGIApp, text: str, access: str = "") -> None:
        self._app = app
        linked = re.sub(
            r"https://[^\s<]+[^\s<.]",
            lambda m: f'<a href="{m[0]}" target="_blank" rel="noopener noreferrer" style="color:#3f4fbf">{m[0]}</a>',
            html.escape(access),
        )
        notice = ACCESS_NOTICE.format(text=linked).encode() if access else b""
        self._connect_notice = notice + CONNECT_NOTICE
        # FastMCP's pages lay their body out as a row, which would put the note beside the card and, on a phone,
        # push the card off the screen. Stacking them does nothing on our own pages.
        self._note = f'<style>body{{flex-direction:column}}</style><footer style="{STYLE}">{html.escape(text, quote=False)}</footer>'.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        start: MutableMapping[str, Any] | None = None
        body = bytearray()

        async def add_note(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                if MutableHeaders(raw=message["headers"]).get("content-type", "").startswith("text/html"):
                    start = message  # held back until the page is complete, because its length changes
                    return
            elif message["type"] == "http.response.body" and start is not None:
                body.extend(message.get("body", b""))
                if message.get("more_body"):
                    return
                if scope["path"].endswith("/consent"):
                    body[:] = body.replace(CONNECT_FORM, self._connect_notice + CONNECT_FORM, 1)
                head, end, tail = bytes(body).rpartition(b"</body>")
                # FastMCP's short error pages have no </body>, so the note goes at the end there.
                page = head + self._note + end + tail if end else bytes(body) + self._note
                MutableHeaders(raw=start["headers"])["content-length"] = str(len(page))
                await send(start)
                await send({"type": "http.response.body", "body": page})
                return
            await send(message)

        await self._app(scope, receive, add_note)
