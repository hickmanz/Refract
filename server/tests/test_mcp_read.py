"""MCP read-only server: registration, annotations, compact output, error handling, loopback enforcement."""

import asyncio
import base64
import json
import re

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

from refract.mcp import client as rclient
from refract.mcp.server import create_server

EXPERIMENT_TOOLS = {
    "create_sandbox_variant", "list_sandbox_variants", "patch_sandbox", "propose_experiments", "get_plan", "approve_and_run_plan",
    "wait_for_plan", "cancel_plan", "get_experiment_ledger", "record_verdict",
}
EXPECTED = {
    "list_projects", "get_project_overview", "list_runs", "get_run_digest", "get_body_attribution", "get_tag_coverage",
    "get_face_report", "get_hit_map", "get_flow", "get_families", "get_guidance", "compare_runs", "estimate_run_cost",
    "get_setup", "list_library", "get_image",
    "get_scene_layout", "get_geometry_hints", "get_ray_profile", "get_view_image", "get_view_info",
}

# 1x1 PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _json(obj):
    return 200, "application/json", json.dumps(obj).encode()


class FakeApp:
    """Transport that answers a few routes with canned data and sends the rest to the real FastAPI app."""

    def __init__(self):
        from refract.app import app

        self.tc = TestClient(app)
        self.calls: list[tuple[str, str]] = []
        self.stub: dict[str, object] = {}

    def __call__(self, method, url, body, timeout):
        m = re.match(r"http://127\.0\.0\.1:\d+(/[^?]*)\??(.*)", url)
        path, query = m.group(1), m.group(2)
        self.calls.append((method, path))
        if path in self.stub:
            val = self.stub[path]
            return val if isinstance(val, tuple) else _json(val)
        r = self.tc.request(method, path + ("?" + query if query else ""), content=body, headers={"Content-Type": "application/json"} if body else None)
        return r.status_code, r.headers.get("content-type", ""), r.content


@pytest.fixture()
def fake(monkeypatch):
    monkeypatch.delenv("REFRACT_URL", raising=False)
    fa = FakeApp()
    real_probe_ports = rclient.PORT_RANGE
    monkeypatch.setattr(rclient, "PORT_RANGE", range(8780, 8782))
    cl = rclient.RefractClient(transport=fa)
    old = rclient._client
    rclient.set_client(cl)
    yield fa
    rclient.set_client(old)
    monkeypatch.setattr(rclient, "PORT_RANGE", real_probe_ports)


def run_mcp(coro_fn):
    async def go():
        async with create_connected_server_and_client_session(create_server()._mcp_server) as session:
            return await coro_fn(session)

    return asyncio.run(go())


def test_tools_registered_and_read_only():
    async def check(s):
        return (await s.list_tools()).tools

    from refract.mcp import tools_experiments  # noqa: F401  (its tools are registered too, but are not read-only)

    tools = [t for t in run_mcp(check) if t.name not in EXPERIMENT_TOOLS]
    assert {t.name for t in tools} == EXPECTED
    for t in tools:
        assert t.annotations is not None and t.annotations.readOnlyHint is True, t.name
        assert t.annotations.destructiveHint is False
        assert len(t.description or "") > 80, f"{t.name} needs a real docstring"


def test_guide_resource_and_prompt():
    async def check(s):
        res = await s.read_resource("refract://guide")
        prompt = await s.get_prompt("design_review", {"project": "Light Bar", "focus": "uniformity"})
        return res, prompt

    res, prompt = run_mcp(check)
    text = res.contents[0].text
    for needle in ("pass-through", "tagged", "noise", "TiO2", "39 deg", "+/-40"):
        assert needle in text
    msg = prompt.messages[0].content.text
    assert "Light Bar" in msg and "uniformity" in msg and "WAIT" in msg


def test_app_not_running_gives_actionable_error(monkeypatch):
    monkeypatch.delenv("REFRACT_URL", raising=False)
    monkeypatch.setattr(rclient, "PORT_RANGE", range(8780, 8783))

    def refuse(method, url, body, timeout):
        raise ConnectionRefusedError("nothing here")

    old = rclient._client
    rclient.set_client(rclient.RefractClient(transport=refuse))
    try:
        async def check(s):
            return await s.call_tool("list_projects", {})

        res = run_mcp(check)
    finally:
        rclient.set_client(old)
    assert res.isError
    assert "Start Refract, then retry" in res.content[0].text


def test_loopback_only(monkeypatch):
    for bad in ("http://example.com:8780", "http://192.168.1.5:8780", "http://10.0.0.1", "ftp://127.0.0.1"):
        with pytest.raises(rclient.RefractError):
            rclient.check_loopback(bad)
    assert rclient.check_loopback("http://localhost:8781") == "http://localhost:8781"
    assert rclient.check_loopback("127.0.0.1:8790") == "http://127.0.0.1:8790"
    calls = []

    def spy(method, url, body, timeout):
        calls.append(url)
        return _json({"ok": True, "app": "refract"})

    monkeypatch.setenv("REFRACT_URL", "http://evil.example.com:8780")
    with pytest.raises(rclient.RefractError, match="loopback"):
        rclient.RefractClient(transport=spy).base_url()
    assert calls == []  # nothing was sent


def test_discovery_scans_ports(monkeypatch):
    monkeypatch.delenv("REFRACT_URL", raising=False)
    seen = []

    def transport(method, url, body, timeout):
        seen.append(url)
        if ":8783/" in url:
            return _json({"ok": True, "app": "refract"})
        raise ConnectionRefusedError()

    assert rclient.RefractClient(transport=transport).base_url() == "http://127.0.0.1:8783"
    assert seen[0].startswith("http://127.0.0.1:8780")


def test_real_endpoints_through_testclient(fake):
    async def check(s):
        return await s.call_tool("list_projects", {}), await s.call_tool("list_library", {}), await s.call_tool("list_projects", {})

    projects, library, _ = run_mcp(check)
    assert not projects.isError, projects.content
    assert not library.isError, library.content
    assert ("GET", "/api/health") in fake.calls


def test_unknown_id_error_is_readable(fake):
    async def check(s):
        return await s.call_tool("list_runs", {"revision": "does-not-exist"})

    res = run_mcp(check)
    assert res.isError
    assert "404" in res.content[0].text


def test_hit_map_is_trimmed_to_top_faces(fake):
    faces = [{"instance": f"i{k}", "face": k, "value": k / 10000, "areaMm2": 1.0, "density": 0.1} for k in range(2000)]
    fake.stub["/api/runs/r1/analysis/hits"] = {"quantity": "absorbed", "faces": faces, "maxDensity": 0.1, "total": 99.0}

    async def check(s):
        return await s.call_tool("get_hit_map", {"run": "r1"}), await s.call_tool("get_hit_map", {"run": "r1", "top": 5000})

    a, b = run_mcp(check)
    da, db = json.loads(a.content[0].text), json.loads(b.content[0].text)
    assert len(da["faces"]) == 30 and da["faces"][0]["face"] == 1999  # highest first
    assert da["truncated"] and "2000" in da["truncated"][0]
    assert len(db["faces"]) == 100  # capped
    assert da["total"] == 99.0


def test_generic_compaction_never_returns_raw_arrays(fake):
    fake.stub["/api/runs/r1/digest"] = {
        "efficiency": 0.41,
        "map": [[0.1] * 200 for _ in range(200)],
        "profile": list(range(5000)),
        "rows": [{"name": f"row{i}"} for i in range(300)],
        "note": "x" * 5000,
    }

    async def check(s):
        return await s.call_tool("get_run_digest", {"run": "r1"})

    res = run_mcp(check)
    text = res.content[0].text
    assert len(text) < 20000
    d = json.loads(text)
    assert d["efficiency"] == 0.41
    assert d["map"]["_array"] == 40000
    assert d["profile"]["max"] == 4999
    assert len(d["rows"]) == 40
    assert len(d["truncated"]) >= 3


def test_digest_passes_query_through(fake):
    seen = {}
    orig = fake.__call__

    def transport(method, url, body, timeout):
        if "/digest" in url or "/compare-summary" in url or "/estimate" in url:
            seen.setdefault("urls", []).append((method, url, body))
            return _json({"ok": True, "fields": ["unknown", "future"]})
        return orig(method, url, body, timeout)

    rclient.set_client(rclient.RefractClient(transport=transport))

    async def check(s):
        await s.call_tool("get_run_digest", {"run": "r9", "state": "s1", "detector": 1})
        await s.call_tool("compare_runs", {"run": "a", "other": "b"})
        return await s.call_tool("estimate_run_cost", {"revision": "v1", "settings": {"rays": 1000}})

    res = run_mcp(check)
    assert not res.isError
    (m1, u1, _), (m2, u2, _), (m3, u3, b3) = seen["urls"]
    assert "/api/runs/r9/digest" in u1 and "state=s1" in u1 and "detector=1" in u1
    assert "/api/runs/a/compare-summary" in u2 and "other=b" in u2 and "state" not in u2
    assert m3 == "POST" and json.loads(b3) == {"settings": {"rays": 1000}}


def test_get_image_returns_png_content(fake):
    fake.stub["/api/runs/r1/image.png"] = (200, "image/png", PNG)
    fake.stub["/api/runs/r1/render.png"] = (200, "image/png", PNG)

    async def check(s):
        return await s.call_tool("get_image", {"run": "r1"}), await s.call_tool("get_image", {"run": "r1", "kind": "render"})

    a, b = run_mcp(check)
    for res in (a, b):
        assert not res.isError
        assert res.content[0].type == "image" and res.content[0].mimeType == "image/png"
    assert ("GET", "/api/runs/r1/render.png") in fake.calls


def test_library_slim_and_entry(fake):
    fake.stub["/api/library"] = {"materials": [{"id": "pc", "name": "Polycarbonate", "n": 1.585, "spectrum": list(range(500))}, {"id": "pmma", "name": "PMMA"}]}

    async def check(s):
        return await s.call_tool("list_library", {}), await s.call_tool("list_library", {"id": "pc"}), await s.call_tool("list_library", {"id": "nope"})

    lst, one, missing = run_mcp(check)
    assert json.loads(lst.content[0].text) == {"materials": [{"id": "pc", "name": "Polycarbonate"}, {"id": "pmma", "name": "PMMA"}]}
    assert json.loads(one.content[0].text)["entry"]["n"] == 1.585
    assert missing.isError


def test_main_flag_is_wired():
    import inspect

    from refract import __main__ as entry

    assert '"--mcp"' in inspect.getsource(entry.main)

def test_spatial_tools_pass_params(fake):
    fake.stub["/api/runs/r1/layout"] = {"summary": ["The assembly is 10 mm."]}
    fake.stub["/api/runs/r1/ray-profile"] = {"axis": "z", "bins": []}
    fake.stub["/api/runs/r1/view.png"] = (200, "image/png", PNG)

    async def check(s):
        a = await s.call_tool("get_scene_layout", {"run": "r1"})
        b = await s.call_tool("get_ray_profile", {"run": "r1", "bins": 6})
        c = await s.call_tool("get_view_image", {"run": "r1", "camera": "top", "paint": "absorbed"})
        d = await s.call_tool("get_scene_layout", {})
        return a, b, c, d

    a, b, c, d = run_mcp(check)
    assert not a.isError and not b.isError and not c.isError
    assert c.content[0].type == "image"
    assert d.isError  # needs a run or a revision
    assert all(m == "GET" for m, _ in fake.calls)


def test_overview_is_newest_first_and_filterable(fake):
    runs = [{"runId": f"r{i}", "name": f"Run {i}", "created": 1000 + i, "variant": "v", "design": "d", "revision": "Rev"} for i in range(60)]
    fake.stub["/api/projects/p1/overview"] = {"designs": [], "variants": [], "runs": runs}  # server order: oldest first

    async def check(s):
        a = await s.call_tool("get_project_overview", {"project": "p1"})
        b = await s.call_tool("get_project_overview", {"project": "p1", "query": "run 7", "limit": 3})
        return a, b

    a, b = run_mcp(check)
    da, db = json.loads(a.content[0].text), json.loads(b.content[0].text)
    assert [r["runId"] for r in da["runs"]][:2] == ["r59", "r58"]
    assert da["total"] == 60 and da["shown"] == 15
    assert [r["runId"] for r in db["runs"]] == ["r7"] and db["total"] == 1
