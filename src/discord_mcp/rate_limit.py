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


class SlowModeActive(Exception):
    def __init__(self, wait_seconds: int) -> None:
        super().__init__(f"wait {wait_seconds}s")
        self.wait_seconds = wait_seconds


class SlowMode(Protocol):
    async def claim(self, user_id: str, channel_id: str, seconds: int) -> float:
        """Start the person's wait here and return when it ends. Raise SlowModeActive if one is running."""

    async def release(self, user_id: str, channel_id: str, until: float) -> None:
        """Undo the claim that returned `until`, because nothing was posted."""


class MemorySlowMode:
    """For tests and single-process self-hosting."""

    def __init__(self) -> None:
        self._until: dict[tuple[str, str], float] = {}

    async def claim(self, user_id: str, channel_id: str, seconds: int) -> float:
        now = time.monotonic()
        until = self._until.get((user_id, channel_id), 0.0)
        if until > now:
            raise SlowModeActive(int(until - now) + 1)
        self._until[(user_id, channel_id)] = now + seconds
        return now + seconds

    async def release(self, user_id: str, channel_id: str, until: float) -> None:
        if self._until.get((user_id, channel_id)) == until:
            del self._until[(user_id, channel_id)]


class DynamoDBSlowMode:
    """Discord's slow mode, applied per person to posts made through the shared bot.

    One record per person and channel: the user ID, channel ID and the time they may post again.
    It expires with the wait (DynamoDB deletes it within a few days). No message content.
    """

    COLLECTION = "slow-mode"

    def __init__(self, table: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("dynamodb", region_name=region)
        self._client = client
        self._table = table

    def _claim_sync(self, user_id: str, channel_id: str, seconds: int) -> int:
        now = int(time.time())
        try:
            self._client.put_item(
                TableName=self._table,
                Item={
                    "collection": {"S": self.COLLECTION},
                    "key": {"S": f"{user_id}:{channel_id}"},
                    "until": {"N": str(now + seconds)},
                    "ttl": {"N": str(now + seconds + 60)},
                },
                ConditionExpression="attribute_not_exists(#u) OR #u <= :now",
                ExpressionAttributeNames={"#u": "until"},
                ExpressionAttributeValues={":now": {"N": str(now)}},
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
        except self._client.exceptions.ConditionalCheckFailedException as exc:
            old = getattr(exc, "response", {}).get("Item", {}).get("until", {}).get("N")
            wait = max(1, int(old) - now) if old and str(old).isdigit() else seconds
            raise SlowModeActive(wait) from None
        return now + seconds

    def _release_sync(self, user_id: str, channel_id: str, until: float) -> None:
        try:
            self._client.delete_item(
                TableName=self._table,
                Key={"collection": {"S": self.COLLECTION}, "key": {"S": f"{user_id}:{channel_id}"}},
                ConditionExpression="#u = :until",
                ExpressionAttributeNames={"#u": "until"},
                ExpressionAttributeValues={":until": {"N": str(int(until))}},
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            pass  # a newer post has started its own wait: leave it

    async def claim(self, user_id: str, channel_id: str, seconds: int) -> float:
        return await asyncio.to_thread(self._claim_sync, user_id, channel_id, seconds)

    async def release(self, user_id: str, channel_id: str, until: float) -> None:
        await asyncio.to_thread(self._release_sync, user_id, channel_id, until)
