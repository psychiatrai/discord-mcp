"""Says on every page who runs the connector and what it isn't part of.

Added to each HTML response as it leaves the app, so it also covers the sign-in and error pages
that FastMCP writes, and any page added later.
"""

from __future__ import annotations

import html
from collections.abc import MutableMapping
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

STYLE = "max-width:40rem;margin:2rem auto;padding:0 1rem;color:#52606d;font:14px/1.5 system-ui,sans-serif"


class AboutNote:
    def __init__(self, app: ASGIApp, text: str) -> None:
        self._app = app
        self._note = f'<footer style="{STYLE}">{html.escape(text, quote=False)}</footer>'.encode()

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
                head, end, tail = bytes(body).rpartition(b"</body>")
                # FastMCP's short error pages have no </body>, so the note goes at the end there.
                page = head + self._note + end + tail if end else bytes(body) + self._note
                MutableHeaders(raw=start["headers"])["content-length"] = str(len(page))
                await send(start)
                await send({"type": "http.response.body", "body": page})
                return
            await send(message)

        await self._app(scope, receive, add_note)
