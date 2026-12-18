"""Load runtime secrets from AWS Secrets Manager (never from code or deploy files)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

from discord_mcp import config


@dataclass(frozen=True)
class Secrets:
    bot_token: str
    client_secret: str
    jwt_signing_key: str
    storage_encryption_key: str


_KEYS = ("bot_token", "client_secret", "jwt_signing_key", "storage_encryption_key")


def parse(raw: str) -> Secrets:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("secret must be a JSON object")
    values: dict[str, str] = {}
    for key in _KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"secret is missing {key}")
        values[key] = value
    return Secrets(**values)


def _read(secret_id: str) -> str:
    """Read a secret at runtime with the Lambda role's own permissions."""
    import boto3

    client = boto3.client("secretsmanager", region_name=config.AWS_REGION)
    response = client.get_secret_value(SecretId=secret_id)
    return str(response["SecretString"])


def load() -> Secrets:
    return parse(_read(config.SECRET_ID))


def load_or_env() -> Secrets:
    # Local runs may inject the JSON through the environment (e.g. via asm-exec).
    local = os.environ.get("DISCORD_MCP_SECRETS_JSON")
    return parse(local) if local else load()


def load_admin_key() -> str:
    """The operator page's own signing key. AWS makes it at deploy time, and only that page's role can read it."""
    key = os.environ.get("DISCORD_MCP_ADMIN_SIGNING_KEY")  # local runs
    if not key:
        if not config.ADMIN_KEY_SECRET_ID:
            raise RuntimeError("DISCORD_MCP_ADMIN_KEY_SECRET_ID must be set")
        key = _read(config.ADMIN_KEY_SECRET_ID)
    if len(key) < 32:
        raise ValueError("the operator page's signing key is too short")
    return key


def load_origin_secret() -> str | None:
    """The header value CloudFront adds to every request (origin.py), or None without CloudFront in front."""
    local = os.environ.get("DISCORD_MCP_ORIGIN_SECRET")  # local runs
    if local:
        return local
    return _read(config.ORIGIN_SECRET_ID) if config.ORIGIN_SECRET_ID else None
