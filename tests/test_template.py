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
    assert deny["Condition"] == {"ForAnyValue:StringEquals": {"dynamodb:LeadingKeys": ["approved-server", "blocked-user", "unapproved-servers", "access-reminder"]}}


def test_operator_page_only_reaches_its_three_lists() -> None:
    allowed = {}
    for s in _statements("AdminFunction"):
        assert s["Effect"] == "Allow"
        for action in _actions(s):
            if action.startswith("dynamodb:"):
                assert s["Condition"]["Null"] == {"dynamodb:LeadingKeys": "false"}
                allowed[action] = set(s["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"])
    assert allowed == {
        "dynamodb:Query": {"approved-server", "server-request", "blocked-user", "unapproved-servers", "access-reminder"},
        "dynamodb:PutItem": {"approved-server", "blocked-user"},
        "dynamodb:DeleteItem": {"approved-server", "server-request", "blocked-user"},
    }


def test_clean_up_can_only_write_its_own_records() -> None:
    writes = [s for s in _statements("CleanupFunction") if _actions(s) & WRITES]
    [write] = writes
    assert _actions(write) == {"dynamodb:PutItem"} and write["Condition"] == {
        "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["unapproved-servers", "access-reminder"]},
        "Null": {"dynamodb:LeadingKeys": "false"},
    }


def test_alarms_can_reach_the_operator() -> None:
    """CloudWatch can't publish to a topic encrypted with the AWS-managed SNS key, and fails without saying so."""
    alarms = {n: r["Properties"] for n, r in RESOURCES.items() if r["Type"] == "AWS::CloudWatch::Alarm"}
    assert "KmsMasterKeyId" not in RESOURCES["AlertsTopic"]["Properties"] and 5 <= len(alarms) <= 10  # ten are free
    for alarm in alarms.values():
        assert alarm["AlarmActions"] == [{"Ref": "AlertsTopic"}] and alarm["TreatMissingData"] == "notBreaching"
    tools = alarms["ToolErrorsAlarm"]  # must match what usage.py writes
    assert (tools["Namespace"], tools["MetricName"]) == ("DiscordMCP", "Calls")
    assert tools["Dimensions"] == [{"Name": "Outcome", "Value": "error"}]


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


def _paths(statement: dict[str, Any]) -> set[str]:
    """URI path prefixes a WAF scope-down statement matches."""
    if "OrStatement" in statement:
        return {p for s in statement["OrStatement"]["Statements"] for p in _paths(s)}
    match = statement["ByteMatchStatement"]
    assert match["FieldToMatch"] == {"UriPath": {}} and match["PositionalConstraint"] == "STARTS_WITH"
    assert match["TextTransformations"] == [{"Priority": 0, "Type": "LOWERCASE"}]
    return {match["SearchString"]}


def test_firewall_limits_browser_pages_but_never_the_mcp_endpoint() -> None:
    """Claude and ChatGPT reach /mcp and /token from shared company servers, so limits by address stay off there."""
    firewall = RESOURCES["Firewall"]["Properties"]
    assert firewall["Scope"] == "CLOUDFRONT" and firewall["DefaultAction"] == {"Allow": {}}
    rules = {r["Name"]: r for r in firewall["Rules"]}
    assert len(rules) <= 5  # CloudFront's free plan allows 5
    browser = {"/discord/authorize", "/discord/consent", "/discord/auth/callback", "/discord/request-access", "/discord/admin"}
    limited = rules["browser-pages-per-address"]["Statement"]["RateBasedStatement"]
    assert _paths(limited["ScopeDownStatement"]) == browser and limited["Limit"] == 100
    register = rules["app-registrations-per-address"]["Statement"]["RateBasedStatement"]
    assert _paths(register["ScopeDownStatement"]) == {"/discord/register"} and register["Limit"] == 20
    reputation = rules["known-bad-addresses"]["Statement"]["ManagedRuleGroupStatement"]
    assert _paths(reputation["ScopeDownStatement"]) == browser | {"/discord/register"}
    for rule in rules.values():
        for path in ("/discord/mcp", "/discord/token", "/discord/revoke", "/.well-known/"):
            assert all(not path.startswith(p) for p in _paths(_scope(rule))), (rule["Name"], path)


def _scope(rule: dict[str, Any]) -> dict[str, Any]:
    statement = rule["Statement"]
    inner = statement.get("RateBasedStatement") or statement.get("ManagedRuleGroupStatement")
    assert inner
    scope: dict[str, Any] = inner["ScopeDownStatement"]
    return scope


def test_firewall_keeps_no_request_samples() -> None:
    """Sign-in URLs can hold one-time codes."""
    firewall = RESOURCES["Firewall"]["Properties"]
    configs = [firewall["VisibilityConfig"], *(r["VisibilityConfig"] for r in firewall["Rules"])]
    assert all(c["SampledRequestsEnabled"] is False for c in configs)


def test_both_functions_only_answer_requests_from_cloudfront() -> None:
    config = RESOURCES["Distribution"]["Properties"]["DistributionConfig"]
    assert config["WebACLId"] == {"Fn::GetAtt": ["Firewall", "Arn"]}
    origins = [config["Origins"][0], config["Origins"][1]["Fn::If"][1]]
    for o in origins:
        [header] = o["OriginCustomHeaders"]
        assert header["HeaderName"] == "x-origin-verify"
        assert header["HeaderValue"] == {"Fn::Sub": "{{resolve:secretsmanager:${OriginSecret}:SecretString}}"}
    for function in ("Function", "AdminFunction"):
        variables = RESOURCES[function]["Properties"]["Environment"]["Variables"]
        assert variables["DISCORD_MCP_ORIGIN_SECRET_ID"] == {"Fn::If": ["HasDomain", {"Ref": "OriginSecret"}, ""]}
        readable = [r for s in _statements(function) if "secretsmanager:GetSecretValue" in _actions(s) for r in s["Resource"]]
        assert {"Fn::If": ["HasDomain", {"Ref": "OriginSecret"}, {"Ref": "AWS::NoValue"}]} in readable


def test_only_the_operator_page_can_start_the_clean_up_function() -> None:
    """It can post in servers and leave them, so nothing public may start it."""
    invoke = {n: [s for s in _statements(n) if any(a.startswith("lambda:") for a in _actions(s))]
              for n, r in RESOURCES.items() if r["Type"] == "AWS::Serverless::Function" and "Policies" in r["Properties"]}
    [statement] = invoke.pop("AdminFunction")
    assert statement["Action"] == "lambda:InvokeFunction" and statement["Resource"] == {"Fn::GetAtt": ["CleanupFunction", "Arn"]}
    assert not any(invoke.values()) and "FunctionUrlConfig" not in RESOURCES["CleanupFunction"]["Properties"]
    name = RESOURCES["AdminFunction"]["Properties"]["Environment"]["Variables"]["DISCORD_MCP_CLEANUP_FUNCTION"]
    assert name == RESOURCES["CleanupFunction"]["Properties"]["FunctionName"]
