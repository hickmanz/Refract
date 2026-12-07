"""The experiment tools of the MCP server: registration, annotations, no delete tool, and the confirmation gate."""

from __future__ import annotations

import asyncio
import json

from mcp.shared.memory import create_connected_server_and_client_session

from refract.mcp import client as rclient
from refract.mcp.server import create_server

EXPERIMENT_TOOLS = {
    "create_sandbox_variant", "list_sandbox_variants", "patch_sandbox", "propose_experiments", "get_plan", "approve_and_run_plan",
    "wait_for_plan", "cancel_plan", "get_experiment_ledger", "record_verdict",
}


class FakeApp:
    """Records the calls a tool makes (a stand-in for the HTTP transport)."""

    def __init__(self, plan_status: str = "proposed"):
        self.calls: list[tuple[str, str]] = []
        self.plan_status = plan_status

    def __call__(self, method, url, body, timeout):
        path = url.split("127.0.0.1:8780", 1)[1] if "127.0.0.1:8780" in url else url
        if path.startswith("/api/health"):
            return 200, "application/json", json.dumps({"app": "refract"}).encode()
        self.calls.append((method, path))
        if path.startswith("/api/agent/plans/p1") and method == "GET":
            plan = {"id": "p1", "title": "t", "status": self.plan_status, "totals": {"runs": 1, "estSeconds": 60}, "experiments": [{"id": "e1", "hypothesis": "h", "changes": ["c"], "runs": 1}]}
            return 200, "application/json", json.dumps(plan).encode()
        return 200, "application/json", json.dumps({"ok": True, "status": "running"}).encode()


def _session_run(fn, fake):
    old = rclient._client
    rclient.set_client(rclient.RefractClient(transport=fake))

    async def go():
        async with create_connected_server_and_client_session(create_server()._mcp_server) as session:
            return await fn(session)

    try:
        return asyncio.run(go())
    finally:
        rclient.set_client(old)


def test_experiment_tools_registered_without_delete():
    async def check(s):
        return (await s.list_tools()).tools

    tools = {t.name: t for t in _session_run(check, FakeApp())}
    assert EXPERIMENT_TOOLS <= set(tools)
    assert not [n for n in tools if "delete" in n or "remove" in n]
    for name in EXPERIMENT_TOOLS:
        assert len(tools[name].description or "") > 40, name
        assert tools[name].annotations.destructiveHint is False


def test_run_plan_needs_confirmation_when_client_cannot_ask():
    fake = FakeApp()

    async def check(s):
        return await s.call_tool("approve_and_run_plan", {"plan": "p1"})

    res = _session_run(check, fake)
    body = json.loads(res.content[0].text)
    assert body["started"] is False
    assert ("POST", "/api/agent/plans/p1/run") not in fake.calls
    assert ("POST", "/api/agent/plans/p1/approve") not in fake.calls


def test_run_plan_with_explicit_confirmation_approves_then_runs():
    fake = FakeApp()

    async def check(s):
        return await s.call_tool("approve_and_run_plan", {"plan": "p1", "user_confirmed": True})

    _session_run(check, fake)
    assert fake.calls.index(("POST", "/api/agent/plans/p1/approve")) < fake.calls.index(("POST", "/api/agent/plans/p1/run"))


def test_finished_plan_cannot_be_restarted():
    fake = FakeApp(plan_status="done")

    async def check(s):
        return await s.call_tool("approve_and_run_plan", {"plan": "p1", "user_confirmed": True})

    res = _session_run(check, fake)
    assert res.isError is True
    assert ("POST", "/api/agent/plans/p1/run") not in fake.calls
