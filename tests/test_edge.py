"""The edge functions in template.yaml: only our own paths and cookies get through (run with Node), and MCP apps
see the sign-in header."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest

NODE = shutil.which("node")
TEMPLATE = (Path(__file__).parent.parent / "template.yaml").read_text()

PLATFORM = "platform_session"  # a cookie another site set for the whole domain
PUBLIC = {"ra_state", "__Host-MCP_CONSENT_STATE_ab12", "__Host-MCP_APPROVED_CLIENTS"}
OPERATOR = "__Host-admin"


def edge(uri: str) -> dict[str, Any]:
    """What the function passes on for a request that carries every kind of cookie."""
    if NODE is None:
        pytest.skip("needs Node")
    m = re.search(r"FunctionCode: \|\n(.*?)\n\n  \w", TEMPLATE, re.S)
    assert m
    names = [PLATFORM, OPERATOR, *PUBLIC, "x__Host-admin", "ra_state2"]
    event = {"request": {"method": "GET", "uri": uri, "cookies": {n: {"value": "1"} for n in names}}}
    script = f"{textwrap.dedent(m.group(1))}\nconsole.log(JSON.stringify(handler({json.dumps(event)})));"
    result: dict[str, Any] = json.loads(subprocess.run([NODE, "-e", script], capture_output=True, check=True).stdout)
    return result


@pytest.mark.parametrize(
    "uri",
    [
        "/discord/mcp", "/discord/authorize", "/discord/request-access/callback",
        "/.well-known/oauth-protected-resource/discord/mcp", "/.well-known/oauth-authorization-server/discord",
        "/discord/administrator",  # not the operator page, so never its cookie
        "/.well-known/ai-catalog.json", "/discord/mcp/server-card",
    ],
)
def test_public_paths_get_only_the_public_cookies(uri: str) -> None:
    request = edge(uri)
    assert request["uri"] == uri and set(request["cookies"]) == PUBLIC


@pytest.mark.parametrize("uri", ["/discord/admin", "/discord/admin/callback"])
def test_operator_page_gets_only_its_own_cookie(uri: str) -> None:
    assert set(edge(uri)["cookies"]) == {OPERATOR}


def test_trailing_slash_is_dropped() -> None:
    assert edge("/discord/admin/")["uri"] == "/discord/admin"


@pytest.mark.parametrize(
    "uri", ["/", "", "/discord", "/mcp", "/discordx/mcp", "/.env", "/.well-known/openid-configuration", "/x/discord/mcp",
            "/.well-known/ai-catalog.jsonx", "/.well-known/ai-catalog",
            "/discord/%61dmin", "/discord//admin", "/discord/x/../admin", "/discord/admin/..", "/discord/./admin"]
)
def test_everything_else_stops_at_the_edge(uri: str) -> None:
    assert edge(uri) == {"statusCode": 404, "statusDescription": "Not Found"}


def edge_response(headers: dict[str, str]) -> dict[str, Any]:
    """What the Lambda@Edge origin-response function passes on for a 401 with these headers."""
    m = re.search(r"EdgeAuthHeaderFunction:.*?InlineCode: \|\n(.*?)\n\n  \S", TEMPLATE, re.S)
    assert m
    space: dict[str, Any] = {}
    exec(textwrap.dedent(m.group(1)), space)  # noqa: S102 - our own template's code
    cf_headers = {k.lower(): [{"key": k, "value": v}] for k, v in headers.items()}
    event = {"Records": [{"cf": {"config": {"eventType": "origin-response"}, "response": {"status": "401", "headers": cf_headers}}}]}
    result: dict[str, Any] = space["handler"](event, None)
    return result


def test_sign_in_header_is_restored_for_mcp_clients() -> None:
    challenge = 'Bearer resource_metadata="https://connectors.example.test/.well-known/oauth-protected-resource/discord/mcp"'
    response = edge_response({"x-amzn-Remapped-WWW-Authenticate": challenge, "Content-Type": "application/json"})
    headers = response["headers"]
    assert headers["www-authenticate"] == [{"key": "WWW-Authenticate", "value": challenge}]
    assert "x-amzn-remapped-www-authenticate" not in headers
    assert headers["content-type"] == [{"key": "Content-Type", "value": "application/json"}]
    assert response["status"] == "401"


def test_responses_without_the_header_are_unchanged() -> None:
    assert edge_response({"Content-Type": "text/html"})["headers"] == {
        "content-type": [{"key": "Content-Type", "value": "text/html"}]
    }
    both = edge_response({"WWW-Authenticate": "Bearer a", "x-amzn-remapped-www-authenticate": "Bearer b"})["headers"]
    assert both["www-authenticate"] == [{"key": "WWW-Authenticate", "value": "Bearer a"}]


def test_header_fix_runs_on_error_replies_for_the_mcp_endpoint_only() -> None:
    """Viewer-response functions skip replies of 400 or more, so the fix must be an origin-response Lambda@Edge."""
    assert "EventType: viewer-response" not in TEMPLATE
    assert TEMPLATE.count("LambdaFunctionAssociations:") == 1
    behaviour = re.search(r"- PathPattern: /discord/mcp\n(.*?)\n          (?:#|- )", TEMPLATE, re.S)
    assert behaviour
    assert "{ EventType: origin-response, LambdaFunctionARN: !Ref EdgeAuthHeaderFunction.Version }" in behaviour.group(1)
    assert "FunctionARN: !GetAtt EdgeFunction.FunctionARN" in behaviour.group(1)  # paths and cookies still checked
    assert "Architectures: [x86_64]" in TEMPLATE.split("EdgeAuthHeaderFunction:")[1].split("InlineCode:")[0]
