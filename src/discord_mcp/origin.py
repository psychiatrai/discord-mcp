"""Only requests that came through our CloudFront distribution reach the app.

Lambda function URLs are public, so without this anyone could skip CloudFront and its firewall (template.yaml,
Firewall) by calling the function's own address. CloudFront adds a secret header to every request it passes on; the
app answers anything without it with a plain 404, as if nothing were there.
"""

from __future__ import annotations

import hmac
from typing import Any

HEADER = b"x-origin-verify"

Scope = dict[str, Any]


class OriginCheck:
    """ASGI middleware: refuse HTTP requests that don't carry the CloudFront secret header."""

    def __init__(self, app: Any, secret: str) -> None:
        if len(secret) < 32:
            raise ValueError("the origin secret is too short")
        self.app = app
        self._secret = secret.encode()

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            given = next((v for k, v in scope.get("headers", []) if k == HEADER), b"")
            if not hmac.compare_digest(given, self._secret):
                await send({"type": "http.response.start", "status": 404,
                            "headers": [(b"content-type", b"text/plain"), (b"content-length", b"9")]})
                await send({"type": "http.response.body", "body": b"Not Found"})
                return
        await self.app(scope, receive, send)


def protect(app: Any, secret: str | None) -> Any:
    """Wrap the app when a secret is set (a copy with its own host name); a copy without one serves as before."""
    return OriginCheck(app, secret) if secret else app
