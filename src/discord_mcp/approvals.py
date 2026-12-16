"""Which Discord servers may use this deployment, and which people are blocked.

A server admin asks for access; the operator approves the server ID with
scripts/approve_server.py. Servers that aren't approved get no access, even if the bot
was added to them. After a misuse report, the operator can also block one person's
Discord user ID. Only IDs and dates are stored, nothing else.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from typing import Any, Protocol

COLLECTION = "approved-server"
BLOCKED_USERS = "blocked-user"
CACHE_SECONDS = 60.0


class Approvals(Protocol):
    async def is_approved(self, guild_id: str) -> bool: ...

    async def is_blocked_user(self, user_id: str) -> bool: ...


class StaticApprovals:
    """A fixed list, for tests and for self-hosters who set DISCORD_MCP_ALLOWED_GUILD_IDS."""

    def __init__(self, guild_ids: Iterable[str], blocked_user_ids: Iterable[str] = ()) -> None:
        self._ids = frozenset(guild_ids)
        self._blocked = frozenset(blocked_user_ids)

    async def is_approved(self, guild_id: str) -> bool:
        return guild_id in self._ids

    async def is_blocked_user(self, user_id: str) -> bool:
        return user_id in self._blocked


class DynamoDBApprovals:
    """Approved server IDs kept in the sign-in table. Answers are kept in memory for a minute."""

    def __init__(self, table: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("dynamodb", region_name=region)
        self._client = client
        self._table = table
        self._cache: dict[tuple[str, str], tuple[float, bool]] = {}

    @staticmethod
    def _key(collection: str, id_: str) -> dict[str, Any]:
        return {"collection": {"S": collection}, "key": {"S": id_}}

    def _get_sync(self, collection: str, id_: str) -> bool:
        item = self._client.get_item(TableName=self._table, Key=self._key(collection, id_), ConsistentRead=False)
        return "Item" in item

    async def _exists(self, collection: str, id_: str) -> bool:
        now = time.monotonic()
        cached = self._cache.get((collection, id_))
        if cached and now - cached[0] < CACHE_SECONDS:
            return cached[1]
        found = await asyncio.to_thread(self._get_sync, collection, id_)
        self._cache[(collection, id_)] = (now, found)
        return found

    async def is_approved(self, guild_id: str) -> bool:
        return await self._exists(COLLECTION, guild_id)

    async def is_blocked_user(self, user_id: str) -> bool:
        return await self._exists(BLOCKED_USERS, user_id)

    # --- operator actions (scripts/approve_server.py) ---

    def add(self, collection: str, id_: str, date: str) -> None:
        """date is when it was added (YYYY-MM-DD); nothing else is stored."""
        self._client.put_item(TableName=self._table, Item={**self._key(collection, id_), "added_on": {"S": date}})

    def remove(self, collection: str, id_: str) -> None:
        self._client.delete_item(TableName=self._table, Key=self._key(collection, id_))

    def list_ids(self, collection: str) -> list[str]:
        out: list[str] = []
        kwargs: dict[str, Any] = {
            "TableName": self._table,
            "KeyConditionExpression": "#c = :c",
            "ExpressionAttributeNames": {"#c": "collection"},
            "ExpressionAttributeValues": {":c": {"S": collection}},
        }
        while True:
            page = self._client.query(**kwargs)
            out += [i["key"]["S"] for i in page.get("Items", [])]
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
