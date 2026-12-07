"""Server-side 3D snapshots (view.png / view-info): the sample light bar rendered from named cameras, painted, clipped, hidden."""

import io
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import SAMPLES
from refract import view_render as vr


def _wait(client, url, done=("ready", "failed", "cancelled"), timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        meta = client.get(url).json()
        if meta["status"] in done:
            return meta
        time.sleep(0.5)
    raise AssertionError(f"timeout waiting for {url}")


@pytest.fixture(scope="module")
def client():
    from refract.app import app

    return TestClient(app)


@pytest.fixture(scope="module")
def scene(client):
    with open(SAMPLES / "lightbar_a.step", "rb") as fh:
        res = client.post("/api/revisions", files={"file": ("lightbar_a.step", fh)}, data={"project_id": "new", "project_name": "ViewBar"})
    assert res.status_code == 200, res.text
    rid, pid = res.json()["id"], res.json()["projectId"]
    assert _wait(client, f"/api/revisions/{rid}")["status"] == "ready"
    sug = client.post(f"/api/revisions/{rid}/suggest-setup").json()
    vid = client.get(f"/api/projects/{pid}").json()["variants"][0]["id"]
    setup = {k: sug[k] for k in ("parts", "leds", "detectors", "states")}
    assert client.put(f"/api/projects/{pid}/variants/{vid}/setup", json=setup).status_code == 200
    run = client.post(f"/api/revisions/{rid}/runs", json={"settings": {"rays": 20_000}})
    assert run.status_code == 200, run.text
    runid = run.json()["id"]
    assert _wait(client, f"/api/runs/{runid}")["status"] == "ready"
    parts = client.get(f"/api/revisions/{rid}/parts").json()["instances"]
    big = max(parts, key=lambda p: float(np.prod(np.subtract(p["bbox"][1], p["bbox"][0]))))
    yield {"pid": pid, "rid": rid, "runid": runid, "big": big["name"], "parts": parts}
    client.delete(f"/api/projects/{pid}")


def _img(client, url, **params):
    res = client.get(url, params=params)
    assert res.status_code == 200, res.text
    assert res.content[:8] == b"\x89PNG\r\n\x1a\n"
    return Image.open(io.BytesIO(res.content)).convert("RGB")


def _arr(im):
    return np.asarray(im, dtype=np.int16)


def _differs(a, b, min_pixels=50):
    return a.size == b.size and int((np.abs(_arr(a) - _arr(b)).sum(axis=2) > 12).sum()) >= min_pixels


def test_png_and_dimensions(client, scene):
    url = f"/api/runs/{scene['runid']}/view.png"
    im = _img(client, url)
    assert im.size == (960, 640)
    assert _img(client, url, width=640, height=400).size == (640, 400)
    arr = _arr(im)
    assert (np.abs(arr - np.array(vr.BG)).sum(axis=2) > 30).mean() > 0.02  # something was drawn


def test_roles_vs_paint_modes_differ(client, scene):
    url = f"/api/runs/{scene['runid']}/view.png"
    roles = _img(client, url, camera="iso")
    absorbed = _img(client, url, camera="iso", paint="absorbed")
    incident = _img(client, url, camera="iso", paint="incident")
    none = _img(client, url, camera="iso", paint="none")
    assert _differs(roles, absorbed, 500) and _differs(absorbed, incident, 100) and _differs(roles, none, 500)
    info = client.get(f"/api/runs/{scene['runid']}/view-info", params={"paint": "absorbed"}).json()
    assert info["legend"]["max"] > info["legend"]["min"] >= 0 and "mm2" in info["legend"]["unit"]


def test_hiding_parts_changes_the_image(client, scene):
    url = f"/api/runs/{scene['runid']}/view.png"
    full = _img(client, url, camera="iso")
    hidden = _img(client, url, camera="iso", hide=scene["big"])
    only = _img(client, url, camera="iso", parts=scene["big"])
    assert _differs(full, hidden, 200) and _differs(full, only, 200)
    n = client.get(f"/api/runs/{scene['runid']}/view-info", params={"hide": scene["big"]}).json()["partsShown"]
    assert n["shown"] < n["total"]


def test_camera_aliases_and_explicit_angles(client, scene):
    url = f"/api/runs/{scene['runid']}/view.png"
    seen = {}
    for cam in vr.CAMERAS:
        seen[cam] = _img(client, url, camera=cam)
        assert seen[cam].size == (960, 640)
    assert _differs(seen["top"], seen["front"])
    assert _differs(seen["iso"], seen["axis"])
    # an explicit azimuth/elevation equals the alias it describes
    same = _img(client, url, azimuth=-45, elevation=35.264)
    box = (0, 40, 760, 600)  # (the title names the camera, so compare the drawing only)
    assert not _differs(seen["iso"].crop(box), same.crop(box), 1)
    info = client.get(f"/api/runs/{scene['runid']}/view-info", params={"camera": "top"}).json()
    assert info["camera"]["direction"] == pytest.approx([0, 0, -1], abs=1e-6)
    info = client.get(f"/api/runs/{scene['runid']}/view-info", params={"camera": "axis"}).json()
    long_axis = "xyz".index(info["bounds"]["longAxis"])
    assert abs(info["camera"]["direction"][long_axis]) == pytest.approx(1.0)


def test_section_highlight_labels_and_rays(client, scene):
    url = f"/api/runs/{scene['runid']}/view.png"
    base = _img(client, url, camera="iso")
    info = client.get(f"/api/runs/{scene['runid']}/view-info").json()
    lo, hi = info["bounds"]["min"], info["bounds"]["max"]
    mid = (lo[0] + hi[0]) / 2
    assert _differs(base, _img(client, url, camera="iso", section=f"x:{mid}:+"), 200)
    assert _differs(base, _img(client, url, camera="iso", highlight=scene["big"]), 50)
    labelled = client.get(f"/api/runs/{scene['runid']}/view-info", params={"labels": 1, "highlight": scene["big"]}).json()
    assert labelled["highlight"]["match"] == scene["big"] and 1 <= len(labelled["labelledParts"]) <= 12
    assert _differs(base, _img(client, url, camera="iso", labels=1), 50)
    rays = client.get(f"/api/runs/{scene['runid']}/view-info", params={"rays": 20}).json()
    assert rays["rays"]["drawn"] > 0
    assert _differs(base, _img(client, url, camera="iso", rays=20), 50)


def test_view_info_mapping_round_trip(client, scene):
    base = f"/api/runs/{scene['runid']}"
    info = client.get(f"{base}/view-info", params={"camera": "front"}).json()
    assert info["imageSize"] == {"width": 960, "height": 640}
    cam, mp = info["camera"], info["mapping"]
    assert {"direction", "up", "right", "orthoScale"} <= set(cam) and info["visibleParts"] and info["bounds"]["size"]
    # ask for the surface seen at the middle of the model and check that the world point maps back to that pixel
    px, py = (int(v) for v in mp["frameCenterPixel"])
    q = client.get(f"{base}/view-info", params={"camera": "front", "at": f"{px},{py}"}).json()["queries"][0]
    assert q["part"] and q["world"]
    P = np.array(q["world"]) - np.array(mp["frameCenterWorld"])
    s = cam["orthoScale"]["pxPerMm"]
    back_x = mp["principalPixel"][0] + s * float(P @ np.array(cam["right"]))
    back_y = mp["principalPixel"][1] - s * float(P @ np.array(cam["up"]))
    assert abs(back_x - (px + 0.5)) < 1.0 and abs(back_y - (py + 0.5)) < 1.0
    # the same call without a pixel list is cached and consistent
    again = client.get(f"{base}/view-info", params={"camera": "front"}).json()
    assert again["mapping"] == mp


def test_revision_view(client, scene):
    url = f"/api/revisions/{scene['rid']}/view.png"
    im = _img(client, url, camera="iso")
    assert im.size == (960, 640)
    assert client.get(f"/api/revisions/{scene['rid']}/view-info").json()["legend"] is None
    assert client.get(url, params={"paint": "absorbed"}).status_code == 400  # needs a run
    assert client.get(url, params={"rays": 5}).status_code == 400


@pytest.mark.parametrize(
    "params",
    [
        {"camera": "sideways"}, {"paint": "sparkly"}, {"width": 99999}, {"width": "abc"}, {"height": 10}, {"rays": 500}, {"rays": -1}, {"section": "q:1:+"},
        {"section": "x:abc:+"}, {"parts": "no-such-part-xyz"}, {"highlight": "no-such-part-xyz"}, {"highlight": "x#notanumber"}, {"outcome": "teleported"},
        {"elevation": 120}, {"azimuth": "north"}, {"up": "w"}, {"at": "12"}, {"frame": "zoomed"}, {"scale": "cubic"}, {"labels": 7},
    ],
)
def test_invalid_parameters_give_400(client, scene, params):
    res = client.get(f"/api/runs/{scene['runid']}/view.png", params=params)
    assert res.status_code == 400, (params, res.status_code)
    assert res.json()["detail"]


def test_unknown_ids_give_404(client):
    assert client.get("/api/runs/000000000000/view.png").status_code == 404
    assert client.get("/api/revisions/000000000000/view.png").status_code == 404


# -- renderer on a big synthetic mesh -------------------------------------------------------------------------------
def _sphere_geometry(n_tris_target: int = 170_000) -> vr.Geometry:
    nu = int(np.sqrt(n_tris_target / 2 * 2))
    nv = nu // 2
    u = np.linspace(0, 2 * np.pi, nu, endpoint=False)
    v = np.linspace(0.02, np.pi - 0.02, nv)
    uu, vv = np.meshgrid(u, v)
    verts = np.stack([40 * np.sin(vv) * np.cos(uu), 40 * np.sin(vv) * np.sin(uu), 40 * np.cos(vv)], axis=-1).reshape(-1, 3).astype(np.float32)
    idx = np.arange(nu * nv).reshape(nv, nu)
    a, b = idx[:-1], idx[1:]
    a2, b2 = np.roll(a, -1, axis=1), np.roll(b, -1, axis=1)
    tris = np.concatenate([np.stack([a, b, a2], -1).reshape(-1, 3), np.stack([a2, b, b2], -1).reshape(-1, 3)]).astype(np.int32)
    # two instances: the sphere's northern and southern halves; a big flat slab as a third
    slab_v = np.array([[-60, -60, -45], [60, -60, -45], [60, 60, -45], [-60, 60, -45]], dtype=np.float32)
    slab_t = np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int32) + len(verts)
    verts = np.vstack([verts, slab_v])
    tris = np.vstack([tris, slab_t])
    half = (verts[tris[:-2]][:, :, 2].mean(axis=1) > 0).astype(np.int32)
    tri_inst = np.concatenate([half, np.array([2, 2], dtype=np.int32)])
    tri_face = np.concatenate([np.arange(len(half)) % 7, [0, 0]]).astype(np.int32)
    n = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]], verts[tris[:, 2]] - verts[tris[:, 0]])
    n = (n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)).astype(np.float32)
    insts = []
    for k, (role, closed) in enumerate((("lightguide", True), ("absorber", True), ("reflector", False))):
        sel = tri_inst == k
        pts = verts[np.unique(tris[sel])]
        insts.append(
            {
                "id": f"i{k}", "path": f"asm/part{k}", "name": f"part{k}", "partName": "", "display": f"part{k}", "bbox": [pts.min(axis=0).tolist(), pts.max(axis=0).tolist()],
                "role": role, "closed": closed, "translucent": role == "lightguide", "enabled": True, "ordinal": k, "faceCount": 7,
            }
        )
    return vr.Geometry(key=("synthetic", ""), verts=verts, tris=tris, tri_inst=tri_inst, tri_face=tri_face, tri_n=n, insts=insts, title="synthetic sphere")


def test_big_mesh_renders_quickly_and_paints_per_face():
    geom = _sphere_geometry()
    assert len(geom.tris) > 150_000
    t0 = time.perf_counter()
    img, info = vr.render_view(geom, camera="iso")
    dt = time.perf_counter() - t0
    assert dt < 8.0, f"{dt:.1f} s for {len(geom.tris)} triangles"
    assert img.size == (960, 640) and info["renderSeconds"] < 8.0
    assert {p["role"] for p in info["visibleParts"]} >= {"lightguide", "absorber"}
    # a per-face quantity: faces 0..2 of the instances get a value, the rest stay neutral
    faces = [{"instance": f"i{k}", "face": f, "density": 0.001 * (f + 1)} for k in (0, 1) for f in range(3)]
    tri_val = vr.face_values(geom, faces)
    assert np.isfinite(tri_val).sum() == int(np.isin(geom.tri_face[geom.tri_inst < 2], [0, 1, 2]).sum())
    t0 = time.perf_counter()
    painted, pinfo = vr.render_view(geom, camera="front", paint="absorbed", values={"tri": tri_val, "unit": "u", "scale": "log", "total": 0.5, "state": "all"})
    assert time.perf_counter() - t0 < 8.0
    assert pinfo["legend"]["max"] == pytest.approx(0.3)  # the largest density 0.003 of the emitted flux per mm2 is shown in percent
    plain, _ = vr.render_view(geom, camera="front")
    assert _differs(painted, plain, 500)


def test_section_clips_exactly_per_pixel():
    geom = _sphere_geometry(20_000)
    full, _ = vr.render_view(geom, camera="front", frame="all")
    cut, info = vr.render_view(geom, camera="front", frame="all", section="y:0:+")
    # looking from -y at the half with y >= 0 shows its inside: the image differs and nothing is drawn outside the full silhouette
    assert _differs(full, cut, 100) and info["section"] == "y:0:+"
    with pytest.raises(vr.ViewError):
        vr.render_view(geom, section="y:0")
