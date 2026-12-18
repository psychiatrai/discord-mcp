"""Requests that skip CloudFront (and its firewall) get nothing (origin.py)."""

from __future__ import annotations

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from discord_mcp import origin

SECRET = "s" * 64


def _app() -> Starlette:
    async def ok(request: object) -> PlainTextResponse:
        return PlainTextResponse("ok", headers={"set-cookie": "a=b"})

    return Starlette(routes=[Route("/discord/authorize", ok)])


async def _get(headers: dict[str, str | bytes], secret: str | None = SECRET) -> httpx.Response:
    app = origin.protect(_app(), secret)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://fn.test") as c:
        return await c.get("/discord/authorize", headers=headers)


async def test_requests_from_cloudfront_pass() -> None:
    r = await _get({"x-origin-verify": SECRET})
    assert r.status_code == 200 and r.text == "ok"


@pytest.mark.parametrize("value", [None, "", "wrong", SECRET[:-1], SECRET + "x", SECRET.upper(), b"\xe9" * 64])
async def test_requests_without_the_header_get_a_bare_404(value: str | bytes | None) -> None:
    r = await _get({} if value is None else {"x-origin-verify": value})
    assert r.status_code == 404 and r.text == "Not Found" and "set-cookie" not in r.headers


async def test_copies_without_cloudfront_serve_as_before() -> None:
    assert (await _get({}, secret=None)).status_code == 200


def test_short_secret_refused() -> None:
    with pytest.raises(ValueError):
        origin.OriginCheck(_app(), "short")
