"""AI design assistant API: sandbox variants, typed patches, plans (propose / approve / run), caps and the experiment ledger."""

import time

import pytest
from fastapi.testclient import TestClient

from conftest import SAMPLES
from refract import agent_api, store


@pytest.fixture(scope="module")
def client():
    from refract.app import app

    return TestClient(app)


def _wait(client, url, done=("ready", "failed", "cancelled"), timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        meta = client.get(url).json()
        if meta["status"] in done:
            return meta
        time.sleep(0.3)
    raise AssertionError(f"timeout waiting for {url}")


@pytest.fixture(scope="module")
def project(client):
    with open(SAMPLES / "lightbar_a.step", "rb") as fh:
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_name": "AgentTest"})
    assert res.status_code == 200, res.text
    rid, pid = res.json()["id"], res.json()["projectId"]
    assert _wait(client, f"/api/revisions/{rid}")["status"] == "ready"
    sug = client.post(f"/api/revisions/{rid}/suggest-setup").json()
    setup = {k: sug[k] for k in ("parts", "leds", "detectors", "states")}
    base = client.get(f"/api/projects/{pid}").json()["variants"][0]["id"]
    assert client.put(f"/api/projects/{pid}/variants/{base}/setup", json=setup).status_code == 200
    doc = store.read_json(store.rev_dir(rid) / "optical.json")
    yield {"pid": pid, "rid": rid, "base": base, "setup": setup, "parts": [i["name"] for i in doc["instances"]], "doc": doc}
    client.delete(f"/api/projects/{pid}")


@pytest.fixture()
def sandbox(client, project):
    res = client.post("/api/agent/variants", json={"projectId": project["pid"], "fromVariantId": project["base"], "name": "AI sandbox", "note": "test"})
    assert res.status_code == 200, res.text
    return res.json()


def _plan(client, project, sandbox, experiments, title="Test plan"):
    return client.post("/api/agent/plans", json={"revisionId": project["rid"], "variantId": sandbox["id"], "title": title, "experiments": experiments})


def _patch_exp(eid="e1", ops=None, rays=2000, **kw):
    return {"id": eid, "hypothesis": "h " + eid, "kind": "patch", "ops": ops if ops is not None else [], "settings": {"rays": rays}, **kw}


def _finish_all_runs(client, plan_id, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        plan = client.get(f"/api/agent/plans/{plan_id}").json()
        if plan["status"] != "running":
            return plan
        time.sleep(0.4)
    raise AssertionError("plan did not finish")


@pytest.fixture(autouse=True)
def _no_running_plan_left(client):
    yield
    for plan in agent_api._all_plans():  # one plan at a time: never leak a running plan into the next test
        if plan.get("status") in ("running", "approved", "proposed"):
            try:
                client.post(f"/api/agent/plans/{plan['id']}/cancel")
            except Exception:
                pass


# -- sandbox variants ---------------------------------------------------------------------
def test_sandbox_is_a_copy_marked_agent_owned(client, project, sandbox):
    assert sandbox["agent"] and sandbox["sourceVariantId"] == project["base"] and sandbox["note"] == "test"
    assert sandbox["geometryRevisionId"] == project["rid"]
    assert client.get(f"/api/projects/{project['pid']}/variants/{sandbox['id']}/setup").json() == project["setup"]
    listed = client.get("/api/agent/variants", params={"projectId": project["pid"]}).json()["variants"]
    assert sandbox["id"] in [v["id"] for v in listed] and project["base"] not in [v["id"] for v in listed]
    assert client.post("/api/agent/variants", json={"projectId": project["pid"], "fromVariantId": "nope", "name": "x"}).status_code == 404
    assert client.post("/api/agent/variants", json={"projectId": "nope", "fromVariantId": "x", "name": "x"}).status_code == 404


# -- patch ----------------------------------------------------------------------------------
def test_patch_ops_apply_and_report_a_diff(client, project, sandbox):
    part = project["parts"][0]
    state = project["setup"]["states"][0]["id"]
    det = project["setup"]["detectors"][0]["id"]
    ops = [
        {"op": "set_part_finish", "match": "*", "finish": "white_diffuse"},
        {"op": "set_part_offset", "match": part, "offset": [0, 0, 0.25]},
        {"op": "set_led_drive", "state": state, "drive": {"*": 0.5}},
        {"op": "set_detector_option", "detector": det, "key": "cone_deg", "value": 20},
        {"op": "add_analysis_group", "name": "Wall", "faces": [{"part": part, "face": 1}]},
    ]
    res = client.post(f"/api/agent/variants/{sandbox['id']}/patch", json={"ops": ops})
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["applied"] == 5 and len(out["diff"]) == 5 and isinstance(out["warnings"], list)
    saved = client.get(f"/api/projects/{project['pid']}/variants/{sandbox['id']}/setup").json()
    assert {"match": "*", "finish": "white_diffuse"} in saved["parts"]
    assert any(r.get("offset") == [0.0, 0.0, 0.25] for r in saved["parts"])
    assert saved["detectors"][0]["cone_deg"] == 20 and saved["analysisGroups"][0]["name"] == "Wall"
    assert next(s for s in saved["states"] if s["id"] == state)["drive"]["*"] == 0.5
    # the user's own variant is untouched
    assert client.get(f"/api/projects/{project['pid']}/variants/{project['base']}/setup").json() == project["setup"]
    # setting the same finish again replaces the rule instead of piling up
    client.post(f"/api/agent/variants/{sandbox['id']}/patch", json={"ops": [{"op": "set_part_finish", "match": "*", "finish": "black"}]})
    saved = client.get(f"/api/projects/{project['pid']}/variants/{sandbox['id']}/setup").json()
    assert [r for r in saved["parts"] if r.get("match") == "*" and r.get("finish") == "white_diffuse"] == []


@pytest.mark.parametrize(
    "op",
    [
        {"op": "delete_everything"},
        {"op": "set_part_finish", "match": "*", "finish": "not_a_finish"},
        {"op": "set_part_finish", "match": "no such part*xyz", "finish": "black"},
        {"op": "set_part_material", "match": "*", "material": "not_a_material"},
        {"op": "set_part_offset", "match": "*", "offset": [0, 0]},
        {"op": "set_part_offset", "match": "*", "offset": [0, 0, 5000]},
        {"op": "set_led_drive", "state": "nope", "drive": {"*": 1}},
        {"op": "set_led_drive", "state": "all", "drive": {"*": -1}},
        {"op": "set_detector_option", "detector": "nope", "key": "cone_deg", "value": 20},
        {"op": "set_detector_option", "detector": "exit", "key": "origin", "value": [0, 0, 0]},
        {"op": "set_detector_option", "detector": "exit", "key": "cone_deg", "value": 500},
        {"op": "add_analysis_group", "name": "G", "faces": []},
    ],
)
def test_invalid_ops_are_rejected_and_nothing_is_saved(client, project, sandbox, op):
    good = {"op": "set_part_finish", "match": "*", "finish": "white_diffuse"}
    res = client.post(f"/api/agent/variants/{sandbox['id']}/patch", json={"ops": [good, op]})
    assert res.status_code == 400, res.text
    assert client.get(f"/api/projects/{project['pid']}/variants/{sandbox['id']}/setup").json() == project["setup"]  # all or nothing


def test_patch_of_a_variant_that_is_not_agent_owned_is_forbidden(client, project):
    ops = [{"op": "set_part_finish", "match": "*", "finish": "black"}]
    assert client.post(f"/api/agent/variants/{project['base']}/patch", json={"ops": ops}).status_code == 403
    assert client.post("/api/agent/variants/nope/patch", json={"ops": ops}).status_code == 404
    assert client.get(f"/api/projects/{project['pid']}/variants/{project['base']}/setup").json() == project["setup"]


# -- plans ----------------------------------------------------------------------------------
def test_propose_validates_and_starts_nothing(client, project, sandbox):
    before = len(client.get(f"/api/revisions/{project['rid']}/runs").json())
    exps = [
        _patch_exp("white", [{"op": "set_part_finish", "match": "*", "finish": "white_diffuse"}], rays=5000, hypothesis="reflective walls help"),
        {"id": "shift", "hypothesis": "move it", "kind": "sweep", "sweep": {"parameter": "offset_mm", "part": project["parts"][0], "axis": "z", "values": [-0.2, 0.2]}, "settings": {"rays": 3000}},
    ]
    res = _plan(client, project, sandbox, exps)
    assert res.status_code == 200, res.text
    plan = res.json()
    assert plan["status"] == "proposed" and plan["planId"]
    e1, e2 = plan["experiments"]
    assert (e1["id"], e1["runs"], e1["rays"]) == ("white", 1, 5000) and e1["changes"] and e1["estSeconds"] > 0
    assert e2["runs"] == 2 and e2["raysTotal"] == 2 * 3000 * e2["channels"]
    assert plan["totals"]["runs"] == 3 and plan["totals"]["rays"] == e1["raysTotal"] + e2["raysTotal"]
    assert plan["caps"]["maxRunsPerPlan"] == agent_api.MAX_RUNS_PER_PLAN
    assert len(client.get(f"/api/revisions/{project['rid']}/runs").json()) == before  # nothing ran
    assert len(client.get("/api/agent/ledger", params={"projectId": project["pid"]}).json()["entries"]) == 0
    stored = client.get(f"/api/agent/plans/{plan['planId']}").json()
    assert stored["status"] == "proposed" and stored["experiments"][0]["runIds"] == []
    assert client.get("/api/agent/plans/nope").status_code == 404


def test_propose_rejects_bad_input(client, project, sandbox):
    assert _plan(client, project, {"id": project["base"]}, [_patch_exp()]).status_code == 403  # baseline is not a sandbox
    assert _plan(client, project, sandbox, []).status_code == 400
    assert _plan(client, project, sandbox, [_patch_exp("a"), _patch_exp("a")]).status_code == 400  # duplicate ids
    assert _plan(client, project, sandbox, [_patch_exp(ops=[{"op": "bogus"}])]).status_code == 400
    assert _plan(client, project, sandbox, [_patch_exp(settings={"rays": 2000, "max_bounces": 1})]).status_code == 400  # not an allowed setting
    assert _plan(client, project, sandbox, [{"id": "s", "hypothesis": "h", "kind": "sweep", "settings": {"rays": 2000}}]).status_code == 400
    assert _plan(client, project, sandbox, [{**_patch_exp(), "hypothesis": ""}]).status_code == 400


def test_run_requires_approval_then_launches_runs_and_fills_the_ledger(client, project, sandbox):
    plan = _plan(client, project, sandbox, [
        _patch_exp("white", [{"op": "set_part_finish", "match": "*", "finish": "white_diffuse"}]),
        {"id": "shift", "hypothesis": "move", "kind": "sweep", "sweep": {"parameter": "offset_mm", "part": project["parts"][0], "axis": "z", "values": [-0.1, 0.1]}, "settings": {"rays": 2000}},
    ]).json()
    pid_ = plan["planId"]
    assert client.post(f"/api/agent/plans/{pid_}/run").status_code == 409  # not approved yet
    assert client.post(f"/api/agent/plans/{pid_}/approve", json={"approvedBy": "user"}).json()["status"] == "approved"
    assert client.post(f"/api/agent/plans/{pid_}/approve", json={"approvedBy": "user"}).status_code == 409  # only once

    res = client.post(f"/api/agent/plans/{pid_}/run")
    assert res.status_code == 200, res.text
    running = res.json()
    assert running["status"] == "running"
    assert [len(e["runIds"]) for e in running["experiments"]] == [1, 2]
    assert client.post(f"/api/agent/plans/{pid_}/run").status_code == 409  # not run twice

    done = _finish_all_runs(client, pid_)
    assert done["status"] == "done"
    assert all(e["status"] == "done" and all(s["status"] == "ready" for s in e["runStatuses"]) for e in done["experiments"])
    # runs are agent runs of the child sandbox variants; the user's variant and the sandbox setup are unchanged
    run = client.get(f"/api/runs/{done['experiments'][0]['runIds'][0]}").json()
    child = done["experiments"][0]["childVariantId"]
    assert run["variantId"] == child and run["agent"] == {"planId": pid_, "experimentId": "white"}
    assert client.get(f"/api/projects/{project['pid']}/variants/{child}/setup").json()["parts"][-1] == {"match": "*", "finish": "white_diffuse"}
    assert client.get(f"/api/projects/{project['pid']}/variants/{sandbox['id']}/setup").json() == project["setup"]
    assert client.get(f"/api/projects/{project['pid']}/variants/{project['base']}/setup").json() == project["setup"]
    variants = {v["id"]: v for v in client.get("/api/agent/variants", params={"projectId": project["pid"]}).json()["variants"]}
    assert child in variants and variants[child]["planId"] == pid_

    entries = client.get("/api/agent/ledger", params={"projectId": project["pid"]}).json()["entries"]
    mine = [e for e in entries if e["planId"] == pid_]
    assert [e["experimentId"] for e in mine] == ["white", "shift"] and [len(e["runIds"]) for e in mine] == [1, 2]
    assert all(e["verdict"] is None and e["hypothesis"] and e["variantId"] for e in mine)
    res = client.post(f"/api/agent/ledger/{mine[0]['id']}/verdict", json={"verdict": "better", "note": "+3% efficiency"})
    assert res.status_code == 200 and res.json()["verdict"] == "better" and res.json()["note"] == "+3% efficiency"
    again = client.get("/api/agent/ledger", params={"projectId": project["pid"]}).json()["entries"]
    assert [e["verdict"] for e in again if e["planId"] == pid_] == ["better", None]
    assert client.post("/api/agent/ledger/nope/verdict", json={"verdict": "x"}).status_code == 404


def test_caps_are_enforced(client, project, sandbox):
    many = [_patch_exp(f"e{i}") for i in range(agent_api.MAX_RUNS_PER_PLAN + 1)]
    res = _plan(client, project, sandbox, many)
    assert res.status_code == 400 and "too many" in res.json()["detail"].lower()
    sweep = {"id": "s", "hypothesis": "h", "kind": "sweep", "sweep": {"parameter": "offset_mm", "part": project["parts"][0], "axis": "z", "values": [i * 0.01 for i in range(13)]}, "settings": {"rays": 2000}}
    assert _plan(client, project, sandbox, [sweep]).status_code == 400
    res = _plan(client, project, sandbox, [_patch_exp("big", rays=50_000_000)] * 1 + [_patch_exp(f"b{i}", rays=50_000_000) for i in range(1, 6)])
    assert res.status_code == 400 and "rays" in res.json()["detail"].lower()
    # an edited plan file does not get around the caps at run time
    plan = _plan(client, project, sandbox, [_patch_exp()]).json()
    client.post(f"/api/agent/plans/{plan['planId']}/approve", json={"approvedBy": "user"})
    stored = agent_api.load_plan(plan["planId"])
    stored["experiments"][0]["runs"] = agent_api.MAX_RUNS_PER_PLAN + 5
    agent_api._save_plan(stored)
    assert client.post(f"/api/agent/plans/{plan['planId']}/run").status_code == 400


def test_run_refuses_a_baseline_that_is_not_a_sandbox(client, project, sandbox):
    plan = _plan(client, project, sandbox, [_patch_exp()]).json()
    client.post(f"/api/agent/plans/{plan['planId']}/approve", json={"approvedBy": "user"})
    stored = agent_api.load_plan(plan["planId"])
    stored["variantId"] = project["base"]  # tampered: the user's own variant
    agent_api._save_plan(stored)
    assert client.post(f"/api/agent/plans/{plan['planId']}/run").status_code == 403


def test_only_one_plan_executes_at_a_time_and_cancel_stops_it(client, project, sandbox):
    first = _plan(client, project, sandbox, [_patch_exp("a", rays=200_000)], title="first").json()["planId"]
    second = _plan(client, project, sandbox, [_patch_exp("b")], title="second").json()["planId"]
    for p in (first, second):
        client.post(f"/api/agent/plans/{p}/approve", json={"approvedBy": "user"})
    assert client.post(f"/api/agent/plans/{first}/run").status_code == 200
    busy = client.post(f"/api/agent/plans/{second}/run")
    assert busy.status_code == 409 and "executing" in busy.json()["detail"]
    res = client.post(f"/api/agent/plans/{first}/cancel")
    assert res.status_code == 200 and res.json()["status"] == "cancelled"
    assert client.get(f"/api/agent/plans/{first}").json()["status"] == "cancelled"
    assert client.post(f"/api/agent/plans/{first}/cancel").status_code == 409
    # the slot is free again
    assert client.post(f"/api/agent/plans/{second}/run").status_code == 200
    assert _finish_all_runs(client, second)["status"] == "done"


def test_there_is_no_delete_route_under_agent(client):
    paths = client.get("/api/openapi.json").json()["paths"]
    assert not [p for p, ops in paths.items() if p.startswith("/api/agent") and "delete" in ops]


def test_estimate_uses_prior_run_timing_and_defaults(client, project):
    rid = project["rid"]
    fresh = store.new_id()  # a revision without any earlier run: the defaults apply
    default = agent_api.estimate_seconds(fresh, {"rays": 1_600_000, "solver": "cpu"}, channels=1)
    assert default == pytest.approx(1_600_000 / 160_000 + agent_api.RUN_OVERHEAD_SECONDS, abs=0.2)
    assert agent_api.estimate_seconds(fresh, {"rays": 1_200_000, "solver": "gpu"}, 1) == pytest.approx(1.0 + agent_api.RUN_OVERHEAD_SECONDS, abs=0.2)
    res = client.post(f"/api/revisions/{rid}/runs", json={"settings": {"rays": 20_000}})
    runid = res.json()["id"]
    assert _wait(client, f"/api/runs/{runid}")["status"] == "ready"
    rps = store.load_run(rid, runid)["timing"]["raysPerSecond"]
    assert agent_api.estimate_seconds(rid, {"rays": rps * 10, "solver": "cpu"}, 1) == pytest.approx(10 + agent_api.RUN_OVERHEAD_SECONDS, abs=0.2)
