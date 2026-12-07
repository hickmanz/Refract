"""Run digest, cost estimate and noise-aware compare summary."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from conftest import SAMPLES



@pytest.fixture(scope="module")
def client():
    from refract.app import app

    return TestClient(app)


def _wait(client, url, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        meta = client.get(url).json()
        if meta["status"] in ("ready", "failed", "cancelled"):
            return meta
        time.sleep(0.5)
    raise AssertionError(f"timeout waiting for {url}")


@pytest.fixture(scope="module")
def project(client):
    with open(SAMPLES / "lightbar_a.step", "rb") as fh:
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_id": "new", "project_name": "Digest"})
    assert res.status_code == 200, res.text
    rid, pid = res.json()["id"], res.json()["projectId"]
    assert _wait(client, f"/api/revisions/{rid}")["status"] == "ready"
    sug = client.post(f"/api/revisions/{rid}/suggest-setup").json()
    setup = {k: sug[k] for k in ("parts", "leds", "detectors", "states")}
    vid = client.get(f"/api/projects/{pid}").json()["variants"][0]["id"]
    assert client.put(f"/api/projects/{pid}/variants/{vid}/setup", json=setup).status_code == 200
    yield {"pid": pid, "rid": rid}
    client.delete(f"/api/projects/{pid}")


def _run(client, rid, rays=40_000, seed=1):
    res = client.post(f"/api/revisions/{rid}/runs", json={"settings": {"rays": rays, "seed": seed}})
    assert res.status_code == 200, res.text
    runid = res.json()["id"]
    assert _wait(client, f"/api/runs/{runid}")["status"] == "ready"
    return runid


@pytest.fixture(scope="module")
def runs(client, project):
    est_before = client.post(f"/api/revisions/{project['rid']}/estimate", json={"settings": {"rays": 1_000_000}}).json()
    a = _run(client, project["rid"], seed=1)
    b = _run(client, project["rid"], seed=2)
    return {"a": a, "b": b, "est_before": est_before}


def test_digest_shape_and_size(client, project, runs):
    res = client.get(f"/api/runs/{runs['a']}/digest")
    assert res.status_code == 200, res.text
    d = res.json()
    for key in ("runId", "name", "revisionId", "variantId", "state", "settings", "emittedLm", "hasAnalysis", "detectors", "loss", "notes", "warnings"):
        assert key in d, key
    assert d["runId"] == runs["a"] and d["revisionId"] == project["rid"] and d["variantId"]
    assert d["state"]["id"] == "all"
    assert d["settings"]["rays"] == 40_000 and d["settings"]["solver"] == "cpu" and d["settings"]["analysis"] is True
    det = d["detectors"][0]
    assert det["index"] == 0 and det["kind"] == "exit" and det["through"] is False
    assert 0.05 < det["efficiency"] < 0.9 and det["exitLm"] > 0
    assert 0 < det["uniformity"]["minOverMax"] <= 1 and det["uniformity"]["cv"] >= 0
    assert det["color"]["cct"] > 2000
    assert isinstance(det["noise"]["trusted"], bool) and det["noise"]["median"] is not None
    assert len(det["hotspots"]) <= 5
    loss = d["loss"]
    assert loss["passThrough"] is False
    assert loss["exit"] == pytest.approx(det["efficiency"], abs=0.02)
    assert len(loss["parts"]) <= 16
    assert [p["fraction"] for p in loss["parts"] if not p["name"].startswith("other")] == sorted([p["fraction"] for p in loss["parts"] if not p["name"].startswith("other")], reverse=True)
    assert loss["exit"] + loss["absorbedTotal"] + loss["escaped"] + loss["errors"] == pytest.approx(1.0, abs=0.02)
    assert len(json.dumps(d)) < 20_000  # compact: no map arrays


def _checks(d):
    return {c["id"]: c for c in d["checks"]}


def test_digest_verification_layer(client, runs):
    d = client.get(f"/api/runs/{runs['a']}/digest").json()
    ids = _checks(d)
    for cid in ("loss_budget_sums_to_100", "mesh_errors_near_zero", "noise_ok", "pass_through_double_count", "analysis_available",
                "tag_coverage", "led_library_estimates", "cone_sensitivity", "small_sample_hotspots"):
        assert cid in ids, cid
    assert all(c["status"] in ("pass", "warn", "fail") and c["message"] for c in d["checks"])
    assert ids["loss_budget_sums_to_100"]["status"] == "pass"
    assert ids["mesh_errors_near_zero"]["status"] == "pass"
    assert ids["analysis_available"]["status"] == "pass"
    assert ids["noise_ok"]["status"] in ("pass", "warn") and "rays" in ids["noise_ok"]["message"] or ids["noise_ok"]["status"] == "pass"
    assert 2 <= len(d["nextChecks"]) <= 5 and all(isinstance(s, str) for s in d["nextChecks"])
    det = d["detectors"][0]
    views = det["views"]
    assert views and any(v.get("traced") for v in views)
    assert [v["coneDeg"] for v in views] == sorted(v["coneDeg"] for v in views)
    for v in views:
        for key in ("coneDeg", "meanLuminance", "minOverMax", "cv", "fluxInConeLm", "shareOfExitLight"):
            assert key in v, key
        assert 0 < v["shareOfExitLight"] <= 1.0001
    if len(views) > 1:  # a wider cone holds more light
        assert [v["fluxInConeLm"] for v in views] == sorted(v["fluxInConeLm"] for v in views)
    traced = next(v for v in views if v.get("traced"))
    assert traced["meanLuminance"] == pytest.approx(det["uniformity"]["meanLuminance"], rel=2e-3)
    assert det["exitance"]["exitLm"] == det["exitLm"] and det["exitance"]["meanLmPerM2"] > 0
    ang = det["angular"]
    assert ang and 0 <= ang["peakDeg"] <= 90 and 0 <= ang["centroidDeg"] <= 90
    assert 0 < ang["shareWithin30"] <= ang["shareWithin60"] <= 1.0001
    # same numbers as the results route at another cone
    other = next((v for v in views if not v.get("traced")), None)
    if other:
        r = client.get(f"/api/runs/{runs['a']}/results", params={"cone_deg": other["coneDeg"]}).json()
        rd = r["detectors"][0] if "detectors" in r else r["results"][0]["detectors"][0]
        assert rd["stats"]["mean"] == pytest.approx(other["meanLuminance"], rel=2e-3)


def test_next_checks_and_helpers_unit():
    from refract import digest

    ok = [{"id": "noise_ok", "status": "pass", "message": "x"}]
    nxt = digest.next_checks(ok, [], {"rays": 1000}, {})
    assert 2 <= len(nxt) <= 5
    noisy = [{"id": "noise_ok", "status": "warn", "message": "x", "detail": [{"detector": 0, "raysForTarget": 8000}]}]
    assert "8x" in digest.next_checks(noisy, [], {"rays": 1000}, {})[0]
    assert digest.cone_angles([12.0, 50.0], 30.0) == [15.0, 20.0, 30.0, 45.0]
    assert digest.cone_angles(None, 30.0) == [30.0]
    assert digest._sig(123456.0) == 123500.0 and digest._sig(0.0123456) == 0.01235 and digest._sig(None) is None


def test_digest_state_and_detector_params(client, runs):
    d = client.get(f"/api/runs/{runs['a']}/digest", params={"state": "only_led1", "detector": 0}).json()
    assert d["state"]["id"] == "only_led1" and len(d["detectors"]) == 1
    assert client.get(f"/api/runs/{runs['a']}/digest", params={"state": "nope"}).status_code == 404
    assert client.get(f"/api/runs/{runs['a']}/digest", params={"detector": 9}).status_code == 404
    assert client.get("/api/runs/000000000000/digest").status_code == 404


def test_estimate_default_then_measured(client, project, runs):
    before = runs["est_before"]
    assert before["confidence"] == "default" and before["basedOnRun"] is None
    assert before["rays"] == 1_000_000 and before["channels"] >= 5
    assert before["raysPerSecond"] == 160_000
    assert before["seconds"] == pytest.approx(before["rays"] * before["channels"] / 160_000, rel=0.01)

    after = client.post(f"/api/revisions/{project['rid']}/estimate", json={"settings": {"rays": 2_000_000}}).json()
    assert after["confidence"] == "measured" and after["basedOnRun"] in (runs["a"], runs["b"])
    run = client.get(f"/api/runs/{after['basedOnRun']}").json()
    assert after["raysPerSecond"] == run["timing"]["raysPerSecond"]
    assert after["seconds"] == pytest.approx(after["rays"] * after["channels"] / after["raysPerSecond"], rel=0.02)
    assert client.post(f"/api/revisions/{project['rid']}/estimate", json={"settings": {"rays": 10}}).status_code == 400
    assert client.post(f"/api/revisions/{project['rid']}/estimate").status_code == 200  # no body: defaults


def test_compare_summary_same_scene_is_within_noise(client, runs):
    res = client.get(f"/api/runs/{runs['a']}/compare-summary", params={"other": runs["b"]})
    assert res.status_code == 200, res.text
    c = res.json()
    for key in ("a", "b", "metrics", "lossRows", "verdict"):
        assert key in c
    eff = c["metrics"]["efficiency"]
    for key in ("a", "b", "delta", "relDelta", "significant", "reason"):
        assert key in eff
    assert eff["delta"] == pytest.approx(eff["b"] - eff["a"], abs=1e-5)
    assert eff["significant"] is False  # two seeds of the same scene
    assert c["verdict"] and all(isinstance(v, str) for v in c["verdict"])
    # a run against itself: zero everywhere
    same = client.get(f"/api/runs/{runs['a']}/compare-summary", params={"other": runs["a"]}).json()
    assert same["metrics"]["efficiency"]["delta"] == 0 and not same["metrics"]["efficiency"]["significant"]


def test_compare_summary_flags_a_real_change(client, project, runs):
    # one LED only vs all LEDs: a different state changes the exit lumens, but efficiency per emitted light stays similar;
    # force a real difference through the unit-level rule instead
    from refract import digest

    m = digest.judge("x", 0.20, 0.30, 0.01)
    assert m["significant"] and m["relDelta"] == pytest.approx(0.5)
    m2 = digest.judge("x", 0.20, 0.205, 0.01)
    assert not m2["significant"]
    assert client.get(f"/api/runs/{runs['a']}/compare-summary", params={"other": runs["b"], "detector": 9}).status_code == 400


# (last: a tiny run would otherwise become the timing basis of the estimate test)
def test_digest_tiny_run_warns_on_noise(client, project, runs):
    runid = _run(client, project["rid"], rays=1_000, seed=3)
    d = client.get(f"/api/runs/{runid}/digest").json()
    ids = _checks(d)
    assert ids["noise_ok"]["status"] == "warn" and "rays" in ids["noise_ok"]["message"]
    ref = client.get(f"/api/runs/{runs['a']}/digest").json()
    assert d["detectors"][0]["noise"]["median"] > ref["detectors"][0]["noise"]["median"]  # fewer rays, more noise
    assert any("rays" in s.lower() for s in d["nextChecks"])
    assert len(json.dumps(d)) < 20_000
