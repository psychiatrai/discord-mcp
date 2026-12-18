"""Permissions and retention in template.yaml that the privacy and security promises rest on."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from cfnlint.decode import cfn_yaml

TEMPLATE: dict[str, Any] = cfn_yaml.load(str(Path(__file__).parent.parent / "template.yaml"))
RESOURCES = TEMPLATE["Resources"]
WRITES = {"dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"}


def _statements(function: str) -> list[dict[str, Any]]:
    return [s for p in RESOURCES[function]["Properties"]["Policies"] for s in p["Statement"]]


def _actions(statement: dict[str, Any]) -> set[str]:
    action = statement["Action"]
    return {action} if isinstance(action, str) else set(action)


def test_public_server_can_never_approve_or_unblock() -> None:
    [deny] = [s for s in _statements("Function") if s["Effect"] == "Deny"]
    assert _actions(deny) == WRITES
    assert deny["Condition"] == {"ForAnyValue:StringEquals": {"dynamodb:LeadingKeys": ["approved-server", "blocked-user"]}}


def test_operator_page_only_reaches_its_three_lists() -> None:
    allowed = {}
    for s in _statements("AdminFunction"):
        assert s["Effect"] == "Allow"
        for action in _actions(s):
            if action.startswith("dynamodb:"):
                assert s["Condition"]["Null"] == {"dynamodb:LeadingKeys": "false"}
                allowed[action] = set(s["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
    assert allowed == {
        "dynamodb:Query": {"approved-server", "server-request", "blocked-user"},
        "dynamodb:PutItem": {"approved-server", "blocked-user"},
        "dynamodb:DeleteItem": {"approved-server", "server-request", "blocked-user"},
    }


def test_only_the_operator_page_can_read_its_signing_key() -> None:
    assert "Name" not in RESOURCES["AdminSessionKey"]["Properties"]  # a discord-mcp-... name could match the public role
    for name, resource in RESOURCES.items():
        if resource["Type"] == "AWS::Serverless::Function":
            assert ("AdminSessionKey" in str(resource)) == (name == "AdminFunction")


def test_every_log_is_kept_30_days() -> None:
    groups = [r["Properties"] for r in RESOURCES.values() if r["Type"] == "AWS::Logs::LogGroup"]
    functions = {r["Properties"]["FunctionName"] for r in RESOURCES.values() if r["Type"] == "AWS::Serverless::Function"}
    functions.remove("discord-mcp-edge-auth-header")  # writes no logs at all (next test)
    assert {g["LogGroupName"] for g in groups} == {f"/aws/lambda/{f}" for f in functions}
    assert {g["RetentionInDays"] for g in groups} == {30}


def test_edge_function_may_not_write_logs_or_anything_else() -> None:
    role = RESOURCES["EdgeAuthHeaderRole"]["Properties"]
    assert set(role) == {"AssumeRolePolicyDocument"}
    assert set(RESOURCES["EdgeAuthHeaderFunction"]["Properties"]) & {"Policies", "Environment"} == set()


@pytest.mark.parametrize("name", ["AdminUrl"])
def test_operator_page_link_follows_the_custom_domain(name: str) -> None:
    assert "https://${CustomDomain}/discord/admin" in str(TEMPLATE["Outputs"][name]["Value"])


def test_one_copy_is_kept_warm_for_quick_sign_in_checks() -> None:
    """MCP apps give up on a connector whose first answer waits for a cold start."""
    function = RESOURCES["Function"]["Properties"]
    assert function["Events"]["KeepWarm"] == {
        "Type": "ScheduleV2",
        "Properties": {"ScheduleExpression": "rate(4 minutes)", "Input": '{"keep_warm": true}'},
    }
    assert "AWS_LWA_PASS_THROUGH_PATH" not in function["Environment"]["Variables"]  # default /events, a 404 in the app
    assert function["MemorySize"] >= 1024
