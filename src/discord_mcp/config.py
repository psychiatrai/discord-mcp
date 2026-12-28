"""Deployment settings. None of these are secrets.

Each deployment (our hosted one, or a self-hosted copy) sets them as environment
variables. Secrets (bot token, OAuth client secret, signing keys) never go here;
they're read from AWS Secrets Manager at start-up (see app_secrets.py).
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit


def _ids(raw: str) -> frozenset[str]:
    return frozenset(x.strip() for x in raw.split(",") if x.strip())


def url_path(url: str) -> str:
    """The path part of a public URL without a trailing slash: "" for https://host, "/discord" for https://host/discord."""
    return urlsplit(url).path.rstrip("/")


# Discord application ID (also the OAuth2 client ID). Public value.
DISCORD_CLIENT_ID: str = os.environ.get("DISCORD_CLIENT_ID", "")

# Public HTTPS URL of this server, without a trailing slash. It may include a path, such as
# https://connectors.example.com/discord; everything is then served under that path.
BASE_URL: str = os.environ.get("DISCORD_MCP_BASE_URL", "")

# Shown on every page and in the server's description (about.py). Only our own hosted copy says who runs it.
HOSTED_HOST = "connectors.psychiatr.ai"
HOSTED_ABOUT = (
    "An independent, open-source developer tool run by psychiatrai. It is not part of the psychiatrai "
    "mental-health platform or any clinic on it, and has no access to their systems or patient records. "
    "It isn't meant for health information. Not affiliated with Discord, Anthropic or OpenAI."
)
SELF_HOSTED_ABOUT = "An independent, open-source developer tool. Not affiliated with Discord, Anthropic or OpenAI."


def access_note(base_url: str, by_request: bool) -> str:
    """Tells people that a Discord server must be approved before the connector works in it. Shown wherever the
    connector describes itself: to the AI app, on the page where people connect, and when it has nothing to show."""
    if not by_request:  # a fixed list (DISCORD_MCP_ALLOWED_GUILD_IDS), so there is no page to ask on
        return "This connector works only in Discord servers chosen by the people who run it."
    return (
        "Access needed first: this connector works only in Discord servers that have been approved. Someone who owns or "
        f"manages the server asks at {base_url}/request-access. Adding the bot to a server isn't enough."
    )


def is_hosted(public_url: str) -> bool:
    """Whether this is our own hosted copy, the only one that says psychiatrai runs it and shows its logo."""
    return urlsplit(public_url).hostname == HOSTED_HOST


def about(public_url: str) -> str:
    return HOSTED_ABOUT if is_hosted(public_url) else SELF_HOSTED_ABOUT


# Optional, for self-hosting: the Discord servers this copy serves. When empty, servers must be
# approved one by one in the DynamoDB table (scripts/approve_server.py). Unapproved servers get nothing.
ALLOWED_GUILD_IDS: frozenset[str] = _ids(os.environ.get("DISCORD_MCP_ALLOWED_GUILD_IDS", ""))

# Where FastMCP keeps OAuth sign-in records (encrypted, expiring) and per-minute post counters.
# No message data is stored.
DYNAMODB_TABLE: str = os.environ.get("DISCORD_MCP_TABLE", "discord-mcp-oauth")
AWS_REGION: str = os.environ.get("AWS_REGION", "us-east-1")

# Optional SNS topic that emails the operator when a server admin requests access.
REQUESTS_TOPIC_ARN: str = os.environ.get("DISCORD_MCP_REQUESTS_TOPIC_ARN", "")

# The operator page (admin.py), which runs as a separate function: its public URL without a trailing
# slash, and the Discord user IDs that may use it. With no IDs, there is no page.
ADMIN_BASE_URL: str = os.environ.get("DISCORD_MCP_ADMIN_BASE_URL", "")
OPERATOR_USER_IDS: frozenset[str] = _ids(os.environ.get("DISCORD_MCP_OPERATOR_USER_IDS", ""))
# The clean-up function, which the operator page asks to tell a server it was approved. Empty: the next daily run tells it.
CLEANUP_FUNCTION: str = os.environ.get("DISCORD_MCP_CLEANUP_FUNCTION", "")
# The public server's log group, which the operator page counts usage from. Empty hides the usage section.
USAGE_LOG_GROUP: str = os.environ.get("DISCORD_MCP_USAGE_LOG_GROUP", "")

# Secrets Manager secret holding the JSON keys listed in app_secrets.py.
SECRET_ID: str = os.environ.get("DISCORD_MCP_SECRET_ID", "discord-mcp")
# The operator page's own signing key, in a secret the public server can't read.
ADMIN_KEY_SECRET_ID: str = os.environ.get("DISCORD_MCP_ADMIN_KEY_SECRET_ID", "")
# Secret holding the header value CloudFront adds (origin.py). Empty when there is no CloudFront in front.
ORIGIN_SECRET_ID: str = os.environ.get("DISCORD_MCP_ORIGIN_SECRET_ID", "")

# Read limits. MAX_RESULT_CHARS keeps each result well under Claude's ~150k character cap.
MAX_MESSAGES_PER_CALL = 100
MAX_SEARCH_SCAN = 1000
MAX_CONTENT_CHARS = 4000
MAX_SERVERS_CHECKED = 100  # servers listed per call
POSTS_PER_MINUTE = 10  # per person, shared across all running copies
ACCESS_REQUESTS_PER_DAY = 5  # per person, on the Request access page
READS_PER_MINUTE = 60  # per person; protects the bot's shared Discord allowance
MAX_RESULT_CHARS = 100_000  # total message text per tool result
