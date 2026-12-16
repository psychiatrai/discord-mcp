"""Per-person limits on posts, reads and access requests.

The hosted server runs as several copies at once, so the count must be shared:
DynamoDBRateLimiter keeps one counter per Discord user per minute (per day for access requests) in the sign-in table.
Each counter holds only a user ID, a count and an expiry time. It expires after two
periods at most, and DynamoDB deletes it within a few days. No message content is stored.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Any, Protocol


class RateLimited(Exception):
    pass


class RateLimiter(Protocol):
    async def hit(self, user_id: str) -> None:
        """Count one call; raise RateLimited when over the limit."""


class MemoryRateLimiter:
    """For tests and single-process self-hosting."""

    def __init__(self, per_minute: int) -> None:
        self._per_minute = per_minute
        self._recent: defaultdict[str, deque[float]] = defaultdict(deque)

    async def hit(self, user_id: str) -> None:
        now = time.monotonic()
        recent = self._recent[user_id]
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= self._per_minute:
            raise RateLimited()
        recent.append(now)


class DynamoDBRateLimiter:
    """Shared across all running copies: one atomic counter per user per clock minute (or other window)."""

    def __init__(
        self,
        table: str,
        region: str,
        limit: int,
        client: Any = None,
        *,
        collection: str = "post-rate",
        window_seconds: int = 60,
    ) -> None:
        if client is None:
            import boto3

            client = boto3.client("dynamodb", region_name=region)
        self._client = client
        self._table = table
        self._limit = limit
        self._window = window_seconds
        self._collection = collection

    def _hit_sync(self, user_id: str) -> None:
        period = int(time.time() // self._window)
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"collection": {"S": self._collection}, "key": {"S": f"{user_id}:{period}"}},
                UpdateExpression="ADD n :one SET #ttl = :ttl",
                ConditionExpression="attribute_not_exists(n) OR n < :limit",
                ExpressionAttributeNames={"#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":one": {"N": "1"},
                    ":limit": {"N": str(self._limit)},
                    ":ttl": {"N": str((period + 2) * self._window)},
                },
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            raise RateLimited() from None

    async def hit(self, user_id: str) -> None:
        await asyncio.to_thread(self._hit_sync, user_id)
