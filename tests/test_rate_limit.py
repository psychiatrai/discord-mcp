"""Shared post limit. Uses a fake DynamoDB client; never calls AWS."""

from __future__ import annotations

from typing import Any

import pytest

from discord_mcp.rate_limit import DynamoDBRateLimiter, MemoryRateLimiter, RateLimited


class FakeDynamo:
    class exceptions:  # noqa: N801 - mirrors boto3's client.exceptions
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def update_item(self, **kw: Any) -> None:
        self.calls.append(kw)
        key = (kw["Key"]["collection"]["S"], kw["Key"]["key"]["S"])
        item = self.items.setdefault(key, {})
        limit = int(kw["ExpressionAttributeValues"][":limit"]["N"])
        if item.get("n", 0) >= limit:
            raise self.exceptions.ConditionalCheckFailedException()
        item["n"] = item.get("n", 0) + 1
        item["ttl"] = int(kw["ExpressionAttributeValues"][":ttl"]["N"])


async def test_shared_counter_between_copies() -> None:
    db = FakeDynamo()
    a = DynamoDBRateLimiter("t", "us-east-1", 3, client=db)
    b = DynamoDBRateLimiter("t", "us-east-1", 3, client=db)  # a second running copy
    await a.hit("700000000000000001")
    await b.hit("700000000000000001")
    await a.hit("700000000000000001")
    with pytest.raises(RateLimited):
        await b.hit("700000000000000001")
    await b.hit("700000000000000002")  # other people unaffected


async def test_counter_stores_ids_only_and_expires() -> None:
    db = FakeDynamo()
    await DynamoDBRateLimiter("t", "us-east-1", 3, client=db).hit("700000000000000001")
    call = db.calls[0]
    assert call["Key"]["collection"]["S"] == "post-rate"
    assert call["Key"]["key"]["S"].startswith("700000000000000001:")
    assert set(call["ExpressionAttributeValues"]) == {":one", ":limit", ":ttl"}


async def test_memory_limiter() -> None:
    lim = MemoryRateLimiter(2)
    await lim.hit("u")
    await lim.hit("u")
    with pytest.raises(RateLimited):
        await lim.hit("u")


async def test_read_counter_uses_its_own_collection() -> None:
    db = FakeDynamo()
    await DynamoDBRateLimiter("t", "us-east-1", 3, client=db, collection="read-rate").hit("700000000000000001")
    assert db.calls[0]["Key"]["collection"]["S"] == "read-rate"


async def test_daily_window_counts_per_day(monkeypatch: pytest.MonkeyPatch) -> None:
    from discord_mcp import rate_limit

    now = [86_400.0 * 100]
    monkeypatch.setattr(rate_limit.time, "time", lambda: now[0])
    db = FakeDynamo()
    lim = DynamoDBRateLimiter("t", "us-east-1", 1, client=db, collection="request-rate", window_seconds=86_400)
    await lim.hit("700000000000000001")
    now[0] += 3600
    with pytest.raises(RateLimited):
        await lim.hit("700000000000000001")
    now[0] += 86_400
    await lim.hit("700000000000000001")
    assert all(item["ttl"] - now[0] <= 2 * 86_400 for item in db.items.values())
