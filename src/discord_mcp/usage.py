"""Usage totals for the operator's dashboard: counts only, never message content.

Each tool call writes one line in CloudWatch's embedded metric format. CloudWatch turns it
into call counts by tool and outcome, and by server. The line carries IDs only: the server ID,
and the caller's Discord user ID (not a metric), so the dashboard can count active people per
server. Server names are never logged. Logs are kept for 30 days.
"""

from __future__ import annotations

import json
import sys
import time

NAMESPACE = "DiscordMCP"


def record(tool: str, outcome: str, user_id: str | None, server_id: str | None) -> None:
    dimensions: list[list[str]] = [["Tool", "Outcome"]]
    line: dict[str, object] = {"event": "tool_call", "Tool": tool, "Outcome": outcome, "Calls": 1}
    if user_id:
        line["user"] = user_id
    if server_id:
        line["ServerId"] = server_id
        dimensions.append(["ServerId"])
    line["_aws"] = {
        "Timestamp": int(time.time() * 1000),
        "CloudWatchMetrics": [
            {"Namespace": NAMESPACE, "Dimensions": dimensions, "Metrics": [{"Name": "Calls", "Unit": "Count"}]}
        ],
    }
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()
