"""Per-body attribution, tag coverage and the tagging change (user groups add to the automatic ones)."""

import numpy as np
import pytest
from fastapi.testclient import TestClient

from conftest import SAMPLES
from refract.engine.scene import build_scene
from test_analysis import _setup_url, _wait
from test_engine_physics import Builder, detector, led, library_with


def _setup(groups=None):
    b = Builder()
    b.add_box("plate", (-60, -60, 10), (60, 60, 13))
    b.add_box("wallL", (-40, -60, -5), (-38, 60, 20))
    b.add_box("wallR", (38, -60, -5), (40, 60, 20))
    setup = {
        "parts": [
            {"match": "*", "finish": "black"},
            {"match": "plate", "material": "glass", "finish": "polished"},
            {"match": "wallL", "finish": "white_diffuse"},
            {"match": "wallR", "finish": "mirror"},
        ],
        "leds": [led((0, 0, 0), "lamb")],
        "detectors": [detector("plate", 5, res=40, cone=90)],
    }
    if groups:
        setup["analysisGroups"] = groups
    opt, doc = b.finish()
    return build_scene(opt, doc, setup, library_with(glass={"n": 1.5, "absorption": 0.0}))


def test_user_group_and_auto_groups_coexist():
    plain = _setup()
    assert len(plain.groups) == 12 and all(g["auto"] for g in plain.groups)
    scene = _setup([{"id": "mine", "name": "Mine", "faces": [{"part": "wallL", "face": 1}]}])
    g0 = scene.groups[0]
    assert g0["name"] == "Mine" and not g0["auto"] and g0["ntri"] == 2
    autos = [g for g in scene.groups if g["auto"]]
    assert len(autos) == 11  # 12 opaque faces, one of them claimed by the user's group
    # every triangle of the user's face belongs to the user's group only; all wall triangles stay tagged, the plate does not
    assert (scene.tri_group == 0).sum() == 2
    is_wall = np.array([scene.bodies[b]["name"].startswith("wall") for b in scene.tri_body])
    assert np.array_equal(scene.tri_group >= 0, is_wall)
    assert not any("wallL" in g["name"] and g["name"].endswith("face 1") for g in autos if g["faces"][0]["face"] == g0["faces"][0]["face"] and g["faces"][0]["instance"] == g0["faces"][0]["instance"])


def test_group_cap_with_user_groups():
    # many boxes: more opaque faces than named groups; the user's group keeps number 0, the rest merges into OTHER
    b = Builder()
    b.add_box("plate", (-60, -60, 10), (60, 60, 13))
    for i in range(12):
        b.add_box(f"w{i}", (-40 + 6 * i, -60, -5), (-38 + 6 * i, 60, 20))
    setup = {
        "parts": [{"match": "*", "finish": "white_diffuse"}, {"match": "plate", "material": "glass", "finish": "polished"}],
        "leds": [led((0, 0, 0), "lamb")], "detectors": [detector("plate", 5)],
        "analysisGroups": [{"id": "u", "name": "U", "faces": [{"part": "w0", "face": 1}]}],
    }
    opt, doc = b.finish()
    scene = build_scene(opt, doc, setup, library_with(glass={"n": 1.5, "absorption": 0.0}))
    assert scene.groups[0]["name"] == "U"
    assert len(scene.groups) <= 63 and sum(1 for g in scene.groups if g.get("other")) == 1
    assert (scene.tri_group[scene.tri_body >= 0] >= 0).sum() >= 12 * 12  # all 72 faces tagged somewhere


@pytest.fixture(scope="module")
def client():
    from refract.app import app

    return TestClient(app)


@pytest.fixture(scope="module")
def run(client):
    with open(SAMPLES / "lightbar_a.step", "rb") as fh:
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_id": "new", "project_name": "Attribution"})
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


def test_body_attribution_sums(client, run):
    cov = client.get(f"/api/runs/{run}/analysis/tag-coverage").json()
    ov = client.get(f"/api/runs/{run}/analysis").json()
    assert ov["groups"]
    # the bodies that own tagged faces
    inst = {f["instance"]: f for g in ov["groups"] for f in g["faces"]}
    scene = client.get(f"/api/runs/{run}/scene").json()
    by_id = {b["path"]: b for b in scene["bodies"]}
    checked = 0
    for g in ov["groups"]:
        path = g["faces"][0]["path"]
        r = client.get(f"/api/runs/{run}/analysis/body", params={"path": path})
        assert r.status_code == 200, r.text
        rep = r.json()
        assert rep["taggedFaces"] > 0 and 0 < rep["coverage"] <= 1.0 + 1e-9
        assert rep["comesFrom"] and rep["goesTo"] and "last TAGGED" in rep["caveat"]
        assert sum(s["fraction"] for s in rep["comesFrom"]) == pytest.approx(1.0, abs=1e-3)
        assert sum(s["ofEmitted"] for s in rep["comesFrom"]) == pytest.approx(rep["taggedInflowOfEmitted"], abs=1e-3)
        assert rep["byLed"] and sum(l["taggedInflowOfEmitted"] for l in rep["byLed"]) == pytest.approx(rep["taggedInflowOfEmitted"], abs=1e-3)
        assert len(rep["faces"]) <= 20
        ab = [f["absorbed"] for f in rep["faces"]]
        assert ab == sorted(ab, reverse=True)
        assert rep["absorbed"] <= rep["incident"] + 1e-6 and sum(ab) <= rep["absorbed"] + 1e-4
        checked += 1
        if checked >= 3:
            break
    assert inst and by_id and checked
    assert client.get(f"/api/runs/{run}/analysis/body", params={"path": "no such body"}).status_code == 404
    assert isinstance(cov["advice"], list)


def test_untagged_part_has_no_attribution_but_absorption(client, run):
    cov = client.get(f"/api/runs/{run}/analysis/tag-coverage").json()
    assert cov["groups"] and all({"index", "name", "auto", "faces", "areaMm2"} <= set(g) for g in cov["groups"])
    assert cov["untaggedParts"], "the clear parts have no opaque face, so nothing is tagged on them"
    assert all({"path", "name", "areaMm2", "material", "finish", "transparent"} <= set(u) for u in cov["untaggedParts"])
    clear = [u for u in cov["untaggedParts"] if u["transparent"]]
    assert clear and any("Tag" in a and clear[0]["name"] in a for a in cov["advice"])
    rep = client.get(f"/api/runs/{run}/analysis/body", params={"path": clear[0]["path"]}).json()
    assert rep["taggedFaces"] == 0 and rep["totalFaces"] > 0 and rep["coverage"] == 0.0
    assert rep["comesFrom"] == [] and rep["goesTo"] == [] and "no tagged faces" in rep["note"]
    assert rep["faces"] and rep["incident"] > 0  # face_t covers untagged faces
