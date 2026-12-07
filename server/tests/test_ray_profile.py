"""Where along the design the light goes: the replayed-ray profile (ray_profile.py, GET /api/runs/{id}/ray-profile)."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import SAMPLES
from test_analysis import _setup_url, _wait


@pytest.fixture(scope="module")
def client():
    from refract.app import app

    return TestClient(app)


@pytest.fixture(scope="module")
def run(client):
    with open(SAMPLES / "lightbar_a.step", "rb") as fh:
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_id": "new", "project_name": "RayProfile"})
    rid, pid = res.json()["id"], res.json()["projectId"]
    assert _wait(client, f"/api/revisions/{rid}")["status"] == "ready"
    sug = client.post(f"/api/revisions/{rid}/suggest-setup").json()
    setup = {k: sug[k] for k in ("parts", "leds", "detectors", "states")}
    assert client.put(_setup_url(client, pid), json=setup).status_code == 200
    runid = client.post(f"/api/revisions/{rid}/runs", json={"settings": {"rays": 40_000}}).json()["id"]
    meta = _wait(client, f"/api/runs/{runid}")
    assert meta["status"] == "ready", meta.get("error")
    yield runid
    client.delete(f"/api/projects/{pid}")


def _get(client, run, **params):
    r = client.get(f"/api/runs/{run}/ray-profile", params={"count": 6000, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_shape_and_fractions(client, run):
    p = _get(client, run, bins=10)
    assert p["axis"] in "xyz" and len(p["range"]) == 2 and p["range"][1] > p["range"][0]
    assert p["pipe"] and p["notes"] and p["sampled"]["rays"] > 0 and 0 < p["sampled"]["fluxFraction"] <= 1.0 + 1e-9
    assert len(p["bins"]) == 10
    # the bins tile the range
    assert p["bins"][0]["from"] == pytest.approx(p["range"][0], abs=2e-3) and p["bins"][-1]["to"] == pytest.approx(p["range"][1], abs=2e-3)
    for a, b in zip(p["bins"], p["bins"][1:]):
        assert a["to"] == pytest.approx(b["from"], abs=2e-3)
    for b in p["bins"]:
        for k in ("emitted", "leavesPipe", "exits", "absorbedTotal"):
            assert 0.0 <= b[k] <= 1.0 + 1e-6, (k, b)
        assert sum(x["fraction"] for x in b["absorbedAt"]) <= b["absorbedTotal"] + 1e-4
        assert len(b["absorbedAt"]) <= 5
    tot = p["totals"]
    assert 0.0 <= tot["exits"] <= 1.0 + 1e-6 and 0.0 <= tot["absorbed"] <= 1.0 + 1e-6
    assert sum(b["exits"] for b in p["bins"]) <= tot["exits"] + 1e-4
    assert 0.0 <= p["truncated"]["rayFraction"] <= 1.0
    assert p["firstContact"]["ofAbsorbed"] is not None
    assert sum(x["share"] for x in p["firstContact"]["ofAbsorbed"]) <= 1.0 + 1e-3


def test_by_body_consistent_with_run_absorption(client, run):
    p = _get(client, run, count=20000, bins=8)
    assert 1 <= len(p["byBody"]) <= 8
    absd = [b["absorbed"] for b in p["byBody"]]
    assert absd == sorted(absd, reverse=True)
    res = client.get(f"/api/runs/{run}/results").json()
    loss = {x["path"]: x["fraction"] for x in res["loss"] if x.get("kind") == "absorbed"}
    assert loss, "the run reports its absorption per body"
    assert any(b["path"] in loss and loss[b["path"]] > 0.03 for b in p["byBody"])  # the comparison below is not vacuous
    for b in p["byBody"]:
        assert b["positionP10"] <= b["positionP90"]
        assert len(b["byRegion"]) == 8 and all(0.0 <= v <= 1.0 + 1e-6 for v in b["byRegion"])
        assert sum(b["byRegion"]) <= b["absorbed"] + 1e-4
        assert b["meanBouncesBeforeAbsorption"] >= 0.0
        if b["path"] in loss and loss[b["path"]] > 0.03:
            # within the sampling error of 20000 rays (and the documented folding of the last piece's volume loss)
            assert b["absorbed"] == pytest.approx(loss[b["path"]], abs=0.03 + 0.15 * loss[b["path"]]), b["name"]
    # what the sample places in bodies is of the order of what the run absorbed in total
    run_total = sum(loss.values())
    assert p["totals"]["absorbed"] == pytest.approx(run_total, abs=0.05 + 0.2 * run_total)


def test_deterministic_and_axes(client, run):
    a = _get(client, run, seed=3, bins=6)
    b = _get(client, run, seed=3, bins=6)
    assert a == b  # (the second answer comes from the cached sample: the same numbers)
    c = _get(client, run, seed=4, bins=6)
    assert c["range"] == a["range"] and c["sampled"]["rays"] > 0
    for ax in ("x", "y", "z"):
        d = _get(client, run, axis=ax, bins=5)
        assert d["axis"] == ax and len(d["bins"]) == 5
    assert client.get(f"/api/runs/{run}/ray-profile", params={"axis": "w"}).status_code == 400
    assert client.get(f"/api/runs/{run}/ray-profile", params={"pipe": "no such body"}).status_code == 404
