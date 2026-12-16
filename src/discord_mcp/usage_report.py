"""Usage figures for the operator page, worked out from the log lines usage.py writes.

Only the operator page's own function may run these queries. They return counts and server IDs: no message
content exists in the logs, and no user IDs are asked for. Logs are kept 30 days, so figures go back that far.
"""

from __future__ import annotations

import asyncio
import datetime
import time
from dataclasses import dataclass, field
from typing import Any

DAYS = 30  # how long the logs are kept
DAILY_ROWS = 7
WAIT_SECONDS = 6.0  # the page also shows approvals, so don't hold it up for long
CACHE_SECONDS = 60.0

_COUNTS = (
    "count(*) as calls, count_distinct(user) as people, "
    "sum(Outcome in ['denied', 'rejected']) as refused, sum(Outcome = 'error') as errors"
)
QUERIES = {
    "total": (DAYS, f"filter event = 'tool_call' | stats {_COUNTS}"),
    "servers": (
        DAYS,
        f"filter event = 'tool_call' and ispresent(ServerId) | stats {_COUNTS}, max(@timestamp) as last_used "
        "by ServerId | sort calls desc | limit 100",
    ),
    "tools": (DAYS, f"filter event = 'tool_call' | stats {_COUNTS} by Tool | sort calls desc"),
    "days": (DAILY_ROWS, f"filter event = 'tool_call' | stats {_COUNTS} by bin(1d) as day | sort day desc"),
}


@dataclass(frozen=True)
class Row:
    label: str
    calls: int = 0
    people: int = 0
    refused: int = 0
    errors: int = 0
    last_used: str = ""


@dataclass(frozen=True)
class Report:
    total: Row
    servers: list[Row] = field(default_factory=list)
    tools: list[Row] = field(default_factory=list)
    days: list[Row] = field(default_factory=list)


class UsageUnavailable(Exception):
    pass


def _row(fields: dict[str, str], label: str) -> Row:
    def number(name: str) -> int:
        return int(float(fields.get(name) or 0))

    return Row(
        label=fields.get(label, "")[:100], calls=number("calls"), people=number("people"), refused=number("refused"),
        errors=number("errors"), last_used=fields.get("last_used", "")[:16],
    )


class UsageReport:
    def __init__(self, log_group: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3
            from botocore.config import Config

            quick = Config(connect_timeout=2, read_timeout=4, retries={"total_max_attempts": 2})
            client = boto3.client("logs", region_name=region, config=quick)
        self._client = client
        self._log_group = log_group
        self._cached: tuple[float, Report] | None = None

    async def get(self) -> Report:
        if self._cached and 0 <= time.time() - self._cached[0] < CACHE_SECONDS:
            return self._cached[1]
        now = datetime.datetime.now(datetime.UTC)
        names = list(QUERIES)
        results = dict(zip(names, await asyncio.gather(*(self._run(n, now) for n in names)), strict=True))
        seen = {f.get("day", "")[:10]: _row({**f, "day": f.get("day", "")[:10]}, "day") for f in results["days"]}
        dates = [(now - datetime.timedelta(days=i)).date().isoformat() for i in range(DAILY_ROWS)]
        total = results["total"]
        report = Report(
            total=_row(total[0], "") if total else Row(""),
            servers=[_row(f, "ServerId") for f in results["servers"]],
            tools=[_row(f, "Tool") for f in results["tools"]],
            days=[seen.get(d) or Row(d) for d in dates],  # quiet days show as 0
        )
        self._cached = (time.time(), report)
        return report

    async def _run(self, name: str, now: datetime.datetime) -> list[dict[str, str]]:
        days, query = QUERIES[name]
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = midnight - datetime.timedelta(days=days - 1)  # whole days, today included
        started = await asyncio.to_thread(
            self._client.start_query, logGroupName=self._log_group, startTime=int(start.timestamp()),
            endTime=int(now.timestamp()), queryString=query,
        )
        deadline = time.monotonic() + WAIT_SECONDS
        while True:
            result = await asyncio.to_thread(self._client.get_query_results, queryId=started["queryId"])
            status = result.get("status")
            if status == "Complete":
                return [{c["field"]: c["value"] for c in row if "value" in c} for row in result["results"]]
            if status not in ("Scheduled", "Running") or time.monotonic() > deadline:
                raise UsageUnavailable(f"{name}: {status}")
            await asyncio.sleep(0.3)
