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


def load() -> Secrets:
    """Read the secret at runtime with the Lambda role's own permissions."""
    import boto3

    client = boto3.client("secretsmanager", region_name=config.AWS_REGION)
    response = client.get_secret_value(SecretId=config.SECRET_ID)
    return parse(response["SecretString"])


def load_or_env() -> Secrets:
    # Local runs may inject the JSON through the environment (e.g. via asm-exec).
    local = os.environ.get("DISCORD_MCP_SECRETS_JSON")
    return parse(local) if local else load()
