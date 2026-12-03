"""LightTools binary ray files (LTRF) and how a measured ray set is placed on an LED part.

The ray file fixtures are built here byte by byte, so the layout is pinned down: 4 bytes magic, uint32 version,
eight uint32 flags, float32 total flux, then 28 byte records (x y z l m n flux as float32) and the marker LTRFEND.
"""

import os
import struct
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from refract import library as lib
from refract.engine import rayfile, sources
from refract.engine.scene import build_scene
from test_engine_physics import Builder, detector


# -- the file format --------------------------------------------------------------------------------------
def _rays(n=2000, seed=1, far=3):
    """A cosine weighted ray set around (0.5, -0.25) mm on the plane z = 0, plus ``far`` grazing rays tens of mm away."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0.5, 0.2, n)
    y = rng.normal(-0.25, 0.2, n)
    u, phi = rng.random(n), rng.random(n) * 2 * np.pi
    s = np.sqrt(u)  # sin(theta) for a Lambertian emitter
    d = np.stack([s * np.cos(phi), s * np.sin(phi), np.sqrt(1 - u)], axis=1)
    flux = rng.uniform(0.5e-8, 1.5e-8, n)
    a = np.column_stack([x, y, np.zeros(n), d, flux])
    if far:
        g = np.zeros((far, 7))
        g[:, 0] = 50.0 + np.arange(far)
        g[:, 3], g[:, 5] = 0.999, 0.0447
        g[:, 6] = 1e-8
        a = np.vstack([a, g])
    return a.astype("<f4")


def _ltrf(a, version=2, header_flux=None, footer=True, extra=b""):
    flux = float(a[:, 6].sum(dtype=np.float64)) if header_flux is None else header_flux
    head = b"LTRF" + struct.pack("<I", version) + struct.pack("<8I", 0, 1, 0, 0, 1, 0, 0, 0) + struct.pack("<f", flux)
    assert len(head) == 44
    return head + a.astype("<f4").tobytes() + extra + (b"LTRFEND" if footer else b"")


def test_binary_is_read_and_far_rays_are_dropped():
    a = _rays(2000, far=3)
    raw = _ltrf(a)
    assert rayfile.is_lighttools_binary(raw)
    rays, meta = rayfile.parse_lighttools(raw)
    assert rays.shape == (2000, 8) and rays.dtype == np.float32
    assert meta["fileRays"] == 2003 and meta["droppedRays"] == 3
    assert meta["droppedFraction"] == pytest.approx(3e-8 / a[:, 6].sum(dtype=np.float64), rel=1e-3)
    assert meta["headerFlux"] == pytest.approx(float(a[:, 6].sum(dtype=np.float64)), rel=1e-5)
    assert np.isnan(rays[:, 7]).all()  # no wavelength column in the format
    assert np.allclose(rays[:, :7], a[:2000, :7])
    assert np.allclose(np.linalg.norm(rays[:, 3:6], axis=1), 1.0, atol=1e-5)
    full, meta2 = rayfile.parse_lighttools(raw, max_radius=None)
    assert len(full) == 2003 and meta2["droppedRays"] == 0


@pytest.mark.parametrize(
    "raw, text",
    [
        (_ltrf(_rays(), version=3), "version 3"),
        (_ltrf(_rays(), footer=False), "incomplete"),
        (_ltrf(_rays(), extra=b"\x00\x00\x00"), "unexpected size"),
        (_ltrf(_rays(), header_flux=1.0), "damaged"),
        (_ltrf(_rays(50, far=0)), "At least 100"),
    ],
)
def test_damaged_files_are_refused_with_a_reason(raw, text):
    with pytest.raises(ValueError, match=text):
        rayfile.parse_lighttools(raw)


def test_summary_finds_the_die_spot_and_footprint():
    raw = _ltrf(_rays(20000, far=5))
    info = rayfile.import_lighttools(raw)
    assert info["count"] == 20000 and info["format"] == "lighttools"
    assert info["spot"] == pytest.approx([0.5, -0.25], abs=0.15)
    assert info["centroid"] == pytest.approx([0.5, -0.25], abs=0.02)
    fp = info["footprint"]
    assert fp["center"] == pytest.approx([0.5, -0.25], abs=0.03)
    assert fp["half"][0] == pytest.approx(1.645 * 0.2, rel=0.1)  # 90 % of a normal lies within +-1.645 sd
    m = info["map"]
    assert m["n"] == 24 and len(m["values"]) == 24 * 24 and max(m["values"]) == pytest.approx(1.0)
    # the map is stored row by row in y (the brightest cell is where the spot is: x = +0.5, y = -0.25)
    k = int(np.argmax(m["values"]))
    cell = 2 * m["extent"] / m["n"]
    assert (k % 24 + 0.5) * cell - m["extent"] == pytest.approx(0.5, abs=0.3)
    assert (k // 24 + 0.5) * cell - m["extent"] == pytest.approx(-0.25, abs=0.3)
    stored = rayfile.load(info["file"])
    assert stored.shape == (20000, 8)
    assert rayfile.weights_cdf(info["file"])[-1] == pytest.approx(1.0)


def test_api_imports_binary_and_still_refuses_junk():
    from refract.app import app

    client = TestClient(app)
    res = client.post("/api/library/rays", content=_ltrf(_rays(3000)))
    assert res.status_code == 200, res.text
    info = res.json()
    assert info["count"] == 3000 and info["droppedRays"] == 3 and info["spot"] and info["footprint"]
    bad = client.post("/api/library/rays", content=_ltrf(_rays(3000), footer=False))
    assert bad.status_code == 400 and "incomplete" in bad.json()["detail"]
    junk = client.post("/api/library/rays", content=b"\x00\x01\x02\xff" * 100)
    assert junk.status_code == 400


# -- the frame of a face --------------------------------------------------------------------------------
def _poly(n, r=1.0, ang0=0.0):
    t = ang0 + np.arange(n) * 2 * np.pi / n
    return [(r * np.cos(a), r * np.sin(a), 0.0) for a in t]


def _face_tris(poly):
    """Fan triangulation of a convex polygon in z = 0: (verts, tris, areas)."""
    v = np.asarray(poly, float)
    tris = np.array([[0, k, k + 1] for k in range(1, len(v) - 1)])
    nrm, area = sources.triangle_normals_areas(v, tris)
    return v, tris, area


def test_frame_x_is_right_handed_and_follows_the_given_direction():
    axis = np.array([0.0, 0.0, 1.0])
    ex, ey = sources._frame_x(axis, np.array([1.0, 1.0, 5.0]))  # the part along the axis is ignored
    assert ex == pytest.approx([2**-0.5, 2**-0.5, 0.0])
    assert np.cross(ex, ey) == pytest.approx(axis)
    assert sources._frame_x(axis, axis) is None


def test_rectangular_face_gives_its_edge_directions():
    axis = np.array([0.0, 0.0, 1.0])
    elong = _face_tris([(-2, -1, 0), (2, -1, 0), (2, 1, 0), (-2, 1, 0)])  # 4 x 2: the long side wins
    d = sources._face_x_direction(*elong[:2], elong[2], axis)
    assert abs(d[0]) == pytest.approx(1.0) and abs(d[1]) < 1e-9
    # a nearly square face turned by 30 degrees has no long side: its edge direction, modulo 90 degrees, is used
    c, s = np.cos(np.radians(30)), np.sin(np.radians(30))
    sq = [(c * x - s * y, s * x + c * y, 0.0) for x, y in [(-1, -0.97), (1, -0.97), (1, 0.97), (-1, 0.97)]]
    v, tris, area = _face_tris(sq)
    d = sources._face_x_direction(v, tris, area, axis)
    assert (np.degrees(np.arctan2(d[1], d[0])) - 30.0) % 90.0 == pytest.approx(0.0, abs=1e-6) or (np.degrees(np.arctan2(d[1], d[0])) - 30.0) % 90.0 == pytest.approx(90.0, abs=1e-6)
    # it does not depend on how the face was cut into triangles
    v2, tris2, area2 = v, np.array([[0, 1, 3], [1, 2, 3]]), None
    area2 = sources.triangle_normals_areas(v2, tris2)[1]
    d2 = sources._face_x_direction(v2, tris2, area2, axis)
    assert d2 == pytest.approx(d, abs=1e-9)


def test_round_face_has_no_direction():
    v, tris, area = _face_tris(_poly(64))
    assert sources._face_x_direction(v, tris, area, np.array([0.0, 0.0, 1.0])) is None


# -- placing a ray set on an LED part ---------------------------------------------------------------------
@pytest.fixture(scope="module")
def spot_file():
    """Every ray starts at x = +1 mm, y = 0 and goes straight along +z: the start position shows the frame."""
    n = 400
    a = np.zeros((n, 8), np.float32)
    a[:, 0], a[:, 5], a[:, 6], a[:, 7] = 1.0, 1.0, 1.0, np.nan
    return rayfile.save(a)


def _emitted(spot_file, place=None, source=None, led=None):
    b = Builder()
    b.add_box("body", (-1, -1, 0), (1, 1, 0.5))  # faces: 0 x-, 1 x+, 2 y-, 3 y+, 4 z-, 5 z+ (the top, 2 x 2 mm)
    b.add_box("plate", (-5, -5, 5), (5, 5, 6))
    library = lib.get_library()
    library["leds"]["rayled"] = {
        "id": "rayled",
        "name": "rayled",
        "channels": [
            {
                "id": "c",
                "flux_lm": 10.0,
                "spectrum": {"type": "gaussian", "peak": 550, "fwhm": 20},
                "pattern": {"type": "lambertian", "exponent": 1.0},
                "source": {"type": "rays", "file": spot_file, **(source or {})},
            }
        ],
        "emitter": {"shape": "rect", "size": [2.0, 2.0]},
    }
    placement = {"type": "face", "part": "body", "face": 5, **(place or {})}
    setup = {
        "parts": [{"match": "*", "finish": "black"}],
        "leds": [{"id": "s", "name": "s", "model": "rayled", "placement": placement, **(led or {})}],
        "detectors": [detector("plate", 4)],
    }
    opt, doc = b.finish()
    scene = build_scene(opt, doc, setup, library)
    src = sources.build_channel_sources(setup, doc, scene, opt, library)[0]
    o, d, _, _ = sources.emit(src, 50, 7, 0, scene.eps)
    assert np.allclose(o, o[0]) and np.allclose(d, d[0])  # every ray of this set is the same ray
    return src, o[0], d[0], scene


def test_the_ray_start_follows_the_frame_of_the_face(spot_file):
    src, o, d, _ = _emitted(spot_file)
    assert src.axis == pytest.approx([0, 0, 1]) and src.ex == pytest.approx([1, 0, 0])  # a square top: its +x edge direction
    assert np.cross(src.ex, src.ey) == pytest.approx(src.axis)
    assert o[:2] == pytest.approx([1.0, 0.0], abs=1e-6) and o[2] == pytest.approx(0.5, abs=1e-3)
    assert d == pytest.approx([0, 0, 1])


def test_rotation_turns_the_ray_set_about_the_emission_axis(spot_file):
    for deg, expect in [(90, (0, 1)), (180, (-1, 0)), (270, (0, -1))]:
        src, o, d, _ = _emitted(spot_file, place={"rotation_deg": deg})
        assert o[:2] == pytest.approx(expect, abs=1e-6), deg
        assert np.cross(src.ex, src.ey) == pytest.approx(src.axis)


def test_flip_turns_the_led_over_about_x(spot_file):
    src, o, d, _ = _emitted(spot_file, place={"flip": True})
    assert src.axis == pytest.approx([0, 0, -1])
    assert src.ex == pytest.approx([1, 0, 0]) and src.ey == pytest.approx([0, -1, 0])  # +x stays, +y reverses with the axis
    assert np.cross(src.ex, src.ey) == pytest.approx(src.axis)
    assert o[:2] == pytest.approx([1.0, 0.0], abs=1e-6) and d == pytest.approx([0, 0, -1])


def test_a_picked_side_face_sets_the_x_direction(spot_file):
    for face, expect in [(1, (1, 0)), (3, (0, 1)), (0, (-1, 0)), (2, (0, -1))]:
        src, o, _, _ = _emitted(spot_file, place={"orient_ref": {"part": "body", "face": face}})
        assert o[:2] == pytest.approx(expect, abs=1e-6), face
        assert np.cross(src.ex, src.ey) == pytest.approx(src.axis)
    # the rotation comes on top of the picked direction
    _, o, _, _ = _emitted(spot_file, place={"orient_ref": {"part": "body", "face": 3}, "rotation_deg": 90})
    assert o[:2] == pytest.approx([-1, 0], abs=1e-6)


def test_missing_orientation_face_falls_back_with_a_warning(spot_file):
    _, o, _, scene = _emitted(spot_file, place={"orient_ref": {"part": "nothing", "face": 1}})
    assert o[:2] == pytest.approx([1, 0], abs=1e-6)
    assert any("orientation" in w for w in scene.warnings)


def test_shift_and_nudge_move_the_source(spot_file):
    _, o, _, _ = _emitted(spot_file, source={"shift": [1.0, 0.0]})
    assert o[:2] == pytest.approx([0.0, 0.0], abs=1e-6)  # the set is recentred on the face centre
    _, o, _, _ = _emitted(spot_file, source={"shift": [1.0, 0.0]}, place={"offset_mm": [0.2, -0.1]})
    assert o[:2] == pytest.approx([0.2, -0.1], abs=1e-6)
    # the nudge is along the LED's own axes, so it turns with the LED
    _, o, _, _ = _emitted(spot_file, source={"shift": [1.0, 0.0]}, place={"offset_mm": [0.2, 0.0], "rotation_deg": 90})
    assert o[:2] == pytest.approx([0.0, 0.2], abs=1e-6)


def test_marker_gives_the_spot_in_the_model(spot_file):
    doc = {"spot": [1.0, 0.0], "footprint": {"center": [0.5, 0.0], "half": [0.6, 0.4]}}
    src, o, _, _ = _emitted(spot_file, place={"rotation_deg": 90}, source={**doc, "shift": [0.5, 0.0]})
    mk = sources.source_marker(src, doc)
    # spot at x = 1 - shift 0.5 = 0.5 along ex (which points to +y after the rotation); the face centre is the origin
    assert mk["spot"][:2] == pytest.approx([0.0, 0.5], abs=1e-6)
    assert mk["footprint"]["center"][:2] == pytest.approx([0.0, 0.0], abs=1e-6)
    assert mk["footprint"]["half"] == [0.6, 0.4]
    assert sources.source_marker(src, None) is None


def test_datasheet_leds_keep_their_old_frame():
    """Only ray-set LEDs get the defined +X; a datasheet LED is built exactly as before (flip negates the axis, then the frame follows)."""
    b = Builder()
    b.add_box("body", (-1, -1, 0), (1, 1, 0.5))
    b.add_box("plate", (-5, -5, 5), (5, 5, 6))
    library = lib.get_library()
    library["leds"]["flat"] = {
        "id": "flat", "name": "flat",
        "channels": [{"id": "c", "flux_lm": 10.0, "spectrum": {"type": "gaussian", "peak": 550, "fwhm": 20}, "pattern": {"type": "lambertian", "exponent": 1.0}}],
        "emitter": {"shape": "rect", "size": [2.0, 2.0]},
    }
    setup = {
        "parts": [{"match": "*", "finish": "black"}],
        "leds": [{"id": "s", "name": "s", "model": "flat", "placement": {"type": "face", "part": "body", "face": 5, "flip": True}}],
        "detectors": [detector("plate", 4)],
    }
    opt, doc = b.finish()
    scene = build_scene(opt, doc, setup, library)
    src = sources.build_channel_sources(setup, doc, scene, opt, library)[0]
    ex, ey = sources._frame(np.array([0.0, 0.0, -1.0]), None)
    assert src.axis == pytest.approx([0, 0, -1]) and src.ex == pytest.approx(ex) and src.ey == pytest.approx(ey)


def test_check_payload_helper_finds_the_channel_source(spot_file):
    from refract.app import _channel_source_doc

    doc = {"spot": [1.0, 0.0], "footprint": {"center": [1.0, 0.0], "half": [0.2, 0.2]}, "shift": [0.5, 0.0]}
    src, *_ = _emitted(spot_file, source=doc)
    library = lib.get_library()
    library["leds"]["rayled"] = {"channels": [{"id": "c", "source": {"type": "rays", "file": spot_file, **doc}}]}
    setup = {"leds": [{"id": "s", "name": "s", "model": "rayled"}]}
    assert _channel_source_doc(setup, library, src)["spot"] == [1.0, 0.0]
    assert _channel_source_doc({"leds": []}, library, src) is None


REAL = Path(os.environ.get("REFRACT_TEST_LTST_E183C", r"C:\Users\hickm\Downloads\LTST-E183C"))  # a folder with the three measured .ray files


@pytest.mark.skipif(not REAL.exists(), reason="the LTST-E183C ray files are not on this machine")
def test_real_ltst_e183c_files():
    """The three measured files: about 5 million rays each, dies about 0.3-0.4 mm apart along X, a cosine-like pattern."""
    spots = {}
    for ch in "RGB":
        f = next(REAL.glob(f"*({ch})*.ray"))
        info = rayfile.import_lighttools(f.read_bytes())
        assert 4_900_000 < info["count"] <= 5_000_000
        assert 0.005 < info["droppedFraction"] < 0.03
        assert info["headerFlux"] > 0 and info["spot"] and info["footprint"]
        assert info["backwardFraction"] < 1e-3
        spots[ch] = info["spot"]
    assert spots["R"][0] < spots["G"][0] < spots["B"][0]
    assert 0.2 < spots["G"][0] - spots["R"][0] < 0.6 and 0.2 < spots["B"][0] - spots["G"][0] < 0.6
    assert max(abs(spots["R"][1] - spots["B"][1]), abs(spots["R"][1] - spots["G"][1])) < 0.15
