"""Scene layout summary and geometry hints."""

import time

import numpy as np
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
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_id": "new", "project_name": "Layout"})
    assert res.status_code == 200, res.text
    rid, pid = res.json()["id"], res.json()["projectId"]
    assert _wait(client, f"/api/revisions/{rid}")["status"] == "ready"
    sug = client.post(f"/api/revisions/{rid}/suggest-setup").json()
    setup = {k: sug[k] for k in ("parts", "leds", "detectors", "states")}
    vid = client.get(f"/api/projects/{pid}").json()["variants"][0]["id"]
    assert client.put(f"/api/projects/{pid}/variants/{vid}/setup", json=setup).status_code == 200
    yield {"pid": pid, "rid": rid, "vid": vid, "setup": setup}
    client.delete(f"/api/projects/{pid}")


@pytest.fixture(scope="module")
def runid(client, project):
    res = client.post(f"/api/revisions/{project['rid']}/runs", json={"settings": {"rays": 60_000, "seed": 1}})
    assert res.status_code == 200, res.text
    rid = res.json()["id"]
    assert _wait(client, f"/api/runs/{rid}")["status"] == "ready"
    return rid


def _check_layout(j, n_leds):
    assert j["units"] == "mm"
    a = j["assembly"]
    size = np.subtract(a["bbox"][1], a["bbox"][0])
    assert a["size"] == pytest.approx(size.tolist(), abs=0.02) and a["longAxis"] == "xyz"[int(np.argmax(size))]
    assert a["center"] == pytest.approx(np.mean(a["bbox"], axis=0).tolist(), abs=0.02)
    roles = {r["role"]: r for r in j["roles"]}
    assert "light_pipe" in roles and roles["light_pipe"]["parts"][0]["transparent"] is True
    assert roles["led"]["count"] == n_leds
    for r in j["roles"]:
        assert r["role"] in ("led", "light_pipe", "reflector", "housing", "pcb", "other")
        assert len(r["parts"]) <= 12 and r["count"] >= len(r["parts"])
        for p in r["parts"]:
            assert set(p) >= {"path", "name", "bbox", "size", "center", "material", "finish", "transparent"}
    led0 = roles["led"]["parts"][0]
    assert len(led0["position"]) == 3 and len(led0["facing"]) == 3
    rel = j["relations"]
    assert len(rel["ledToPipe"]) == n_leds
    for it in rel["ledToPipe"]:
        assert it["side"][0] in "+-" and it["side"][1] in "xyz" and it["distanceMm"] >= 0 and isinstance(it["overlaps"], bool)
    gaps = [n["gapMm"] for n in rel["pipeNeighbours"]]
    assert all(g <= 3.0 + 1e-6 for g in gaps)
    pipe_paths = {p["path"] for p in roles["light_pipe"]["parts"]}
    for n in rel["pipeNeighbours"]:
        assert n["pipe"] in pipe_paths and n["path"] not in pipe_paths and n["side"][1] in "xyz"
    assert j["exitSurfaces"] and j["exitSurfaces"][0]["areaMm2"] > 0 and len(j["exitSurfaces"][0]["normal"]) == 3
    assert isinstance(j["summary"], list) and 3 <= len(j["summary"])
    assert any("light pipe" in s for s in j["summary"]) and any("LED" in s for s in j["summary"])
    assert all(isinstance(s, str) and len(s) < 400 for s in j["summary"])


def test_revision_layout(client, project):
    res = client.get(f"/api/revisions/{project['rid']}/layout")
    assert res.status_code == 200, res.text
    j = res.json()
    _check_layout(j, len(project["setup"]["leds"]))
    res = client.get(f"/api/revisions/{project['rid']}/layout", params={"variant": project["vid"]})
    assert res.status_code == 200 and res.json()["summary"] == j["summary"]
    assert client.get(f"/api/revisions/{project['rid']}/layout", params={"variant": "nope"}).status_code == 404
    assert client.get("/api/revisions/doesnotexist/layout").status_code == 404


def test_run_layout_matches_setup(client, project, runid):
    res = client.get(f"/api/runs/{runid}/layout")
    assert res.status_code == 200, res.text
    j = res.json()
    _check_layout(j, len(project["setup"]["leds"]))
    assert client.get("/api/runs/doesnotexist/layout").status_code == 404
    # the LED position of the run equals the placed face (same emitting point either way)
    rev = client.get(f"/api/revisions/{project['rid']}/layout").json()
    a = {x["led"]: x["position"] for x in rev["relations"]["ledToPipe"]}
    b = {x["led"]: x["position"] for x in j["relations"]["ledToPipe"]}
    for k in a:
        assert a[k] == pytest.approx(b[k], abs=0.05)


def test_part_offset_moves_layout(client, project):
    """A setup offset shows up in the part boxes (and so in the gaps and sentences)."""
    from refract import layout, store
    from refract import library as lib
    from refract.optical_mesh import load_optical

    doc = store.read_json(store.rev_dir(project["rid"]) / "optical.json")
    opt = load_optical(store.rev_dir(project["rid"]) / "optical.npz")
    base = layout.build_layout(doc, project["setup"], lib.get_library(), opt)
    pipe = base["roles"][[r["role"] for r in base["roles"]].index("light_pipe")]["parts"][0]
    moved_setup = {**project["setup"], "parts": project["setup"]["parts"] + [{"match": pipe["name"], "offset": [0, 0, 7.0]}]}
    moved = layout.build_layout(doc, moved_setup, lib.get_library(), opt)
    mp = next(p for r in moved["roles"] if r["role"] == "light_pipe" for p in r["parts"] if p["path"] == pipe["path"])
    assert mp["bbox"][0][2] == pytest.approx(pipe["bbox"][0][2] + 7.0, abs=0.02)
    assert mp["offsetMm"] == [0.0, 0.0, 7.0]


def test_layout_without_mesh_uses_boxes():
    """No mesh: the relations still work from bounding boxes; pipes, walls and LEDs are classified from synthetic data."""
    from refract import layout

    def inst(i, name, lo, hi, closed=True):
        return {"ordinal": i, "id": f"i{i}", "path": f"ASM/{name}", "name": name, "partName": name, "bbox": [lo, hi], "closed": closed}

    doc = {"instances": [
        inst(0, "LIGHT-PIPE", [0, 0, 0], [100, 8, 6]),
        inst(1, "LED1", [10, 0, -1.5], [12, 2, -0.2]),
        inst(2, "HOUSING-A", [-5, 8.2, -5], [105, 10, 10]),
        inst(3, "HOUSING-B", [-5, -2, -5], [105, -0.4, 10]),
        inst(4, "PCB1", [0, -1, -3], [100, 9, -1.6]),
        inst(5, "FAR", [0, 40, 0], [5, 45, 5]),
    ]}
    lib = {"materials": {"pc": {"id": "pc", "name": "PC", "n": 1.58}}, "finishes": {"black": {"id": "black", "type": "opaque", "rdiff": 0.0, "rspec": 0.0}}}
    setup = {"parts": [{"match": "*", "finish": "black"}, {"match": "LIGHT-PIPE", "material": "pc"}],
             "leds": [{"id": "led1", "name": "LED 1", "placement": {"type": "face", "part": "LED1", "face": 0, "sig": {"centroid": [11, 1, -0.2], "normal": [0, 0, 1], "area": 1.0}}}],
             "detectors": []}
    j = layout.build_layout(doc, setup, lib, None)
    roles = {r["role"]: r for r in j["roles"]}
    assert roles["light_pipe"]["parts"][0]["name"] == "LIGHT-PIPE" and roles["led"]["count"] == 1 and roles["pcb"]["count"] == 1
    assert j["assembly"]["longAxis"] == "x"
    led = j["relations"]["ledToPipe"][0]
    assert led["side"] == "-z" and led["distanceMm"] == pytest.approx(0.2, abs=0.01) and led["facesPipe"] is True and led["overlaps"] is False
    nb = {n["part"]: n for n in j["relations"]["pipeNeighbours"]}
    assert "FAR" not in nb
    assert nb["HOUSING-A"]["gapMm"] == pytest.approx(0.2, abs=0.01) and nb["HOUSING-A"]["side"] == "+y"
    assert nb["HOUSING-B"]["gapMm"] == pytest.approx(0.4, abs=0.01) and nb["HOUSING-B"]["side"] == "-y"
    text = " ".join(j["summary"])
    assert "100 x 8.0 x 6.0 mm bar along x" in text and "1 LED" in text and "-z side" in text
    assert "touch 'LIGHT-PIPE' on +y and -y" in text


def test_geometry_hints(client, project, runid):
    res = client.get(f"/api/runs/{runid}/geometry-hints", params={"top": 8})
    assert res.status_code == 200, res.text
    j = res.json()
    assert j["runId"] == runid and j["state"] == "all" and 0 < j["exitFraction"] < 1 and j["totalLossFraction"] > 0
    hints = j["hints"]
    assert 1 <= len(hints) <= 8 and [h["rank"] for h in hints] == list(range(1, len(hints) + 1))
    kinds = {h["kind"] for h in hints}
    assert kinds <= {"absorbing_face", "absorbing_part", "hotspot", "dark_region", "untagged_pipe"} and kinds & {"absorbing_face", "absorbing_part"}
    for h in hints:
        assert set(h) >= {"rank", "kind", "part", "path", "face", "centroid", "normal", "areaMm2", "valueOfEmitted", "share", "mainSources", "side", "reason", "suggestion"}
        assert isinstance(h["reason"], str) and isinstance(h["suggestion"], str) and h["reason"] and h["suggestion"]
        if h["kind"] in ("absorbing_face", "absorbing_part"):
            assert 0 < h["valueOfEmitted"] <= 1 and 0 < h["share"] <= 1.01
            assert all(0 <= s["fraction"] <= 1.0001 and s["name"] for s in h["mainSources"])
        if h["kind"] == "absorbing_face":
            assert isinstance(h["face"], int) and len(h["centroid"]) == 3 and len(h["normal"]) == 3 and h["areaMm2"] > 0
    text = " ".join(h["reason"] + " " + h["suggestion"] for h in hints).lower()
    assert "caused by" not in text and "because" not in text
    assert "hypothes" in j["caveat"].lower()
    vals = [h["valueOfEmitted"] for h in hints if h["kind"] == "absorbing_part"]
    assert vals == sorted(vals, reverse=True)
    # a different state, bad arguments
    assert client.get(f"/api/runs/{runid}/geometry-hints", params={"state": "nope"}).status_code == 404
    assert client.get(f"/api/runs/{runid}/geometry-hints", params={"top": 0}).status_code == 400
    assert client.get("/api/runs/doesnotexist/geometry-hints").status_code == 404


def test_probes_fit_the_sweep_spec(client, project, runid):
    from refract import library as lib
    from refract import store
    from refract import sweep

    j = client.get(f"/api/runs/{runid}/geometry-hints").json()
    probes = j["suggestedProbes"]
    assert 1 <= len(probes) <= 4
    doc = store.read_json(store.rev_dir(project["rid"]) / "optical.json")
    for pr in probes:
        assert pr["parameter"] == "offset_mm" and pr["axis"] in ("x", "y", "z") and pr["values"] == [-0.5, 0.5] and pr["why"]
        out = sweep.build_variants(project["setup"], lib.get_library(), doc["instances"], {"parameter": pr["parameter"], "part": pr["part"], "axis": pr["axis"], "values": pr["values"]})
        assert len(out) == 2
