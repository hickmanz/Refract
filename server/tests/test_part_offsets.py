"""Moving parts: the offsets of a setup are applied to the optical mesh, to face references and to sweeps."""

from __future__ import annotations

import numpy as np
import pytest

from refract import sweep
from refract.engine import faceref, sources, tracer
from refract.engine.scene import apply_part_offsets, build_scene, parse_offset, resolve_part
from test_engine_physics import Builder, detector, led, library_with


def _two_boxes():
    b = Builder()
    b.add_box("plate", (-60, -60, 10), (60, 60, 13))
    b.add_box("block", (0, 0, 20), (5, 5, 25))
    return b.finish()


def test_offsets_of_all_matching_rules_add_up():
    opt, doc = _two_boxes()
    inst = doc["instances"][0]
    rules = [{"match": "*", "offset": [1, 0, 0]}, {"match": "plate", "offset": [0.5, 2, -1]}, {"match": "block", "offset": [9, 9, 9]}]
    assert resolve_part(inst, rules)["offset"] == [1.5, 2.0, -1.0]
    assert resolve_part(inst, [{"match": "*"}])["offset"] == [0.0, 0.0, 0.0]


def test_parse_offset_rejects_bad_values():
    assert parse_offset([1, "2", 3.5]) == [1.0, 2.0, 3.5]
    for bad in ([1, 2], "abc", [1, 2, float("nan")], [0, 0, 5000], None):
        with pytest.raises(ValueError):
            parse_offset(bad)


def test_apply_offsets_moves_only_the_matched_instance():
    opt, doc = _two_boxes()
    setup = {"parts": [{"match": "block", "offset": [0, 3, -4]}]}
    opt2, doc2 = apply_part_offsets(opt, doc, setup)
    a, b = doc["instances"]
    nv0 = b["triOffset"] * 3
    assert np.array_equal(opt2["verts"][:nv0], opt["verts"][:nv0])  # the plate stays
    assert np.allclose(opt2["verts"][nv0:], opt["verts"][nv0:] + np.array([0, 3, -4], dtype=np.float32))
    assert doc2["instances"][1]["bbox"] == [[0, 3, 16], [5, 8, 21]]
    assert doc2["instances"][0]["bbox"] == a["bbox"]
    assert doc["instances"][1]["bbox"] == [[0, 0, 20], [5, 5, 25]]  # the inputs are untouched
    assert np.allclose(opt["verts"].max(axis=0), [60, 60, 25])
    assert doc2["bbox"][1][1] == 60 and doc2["bbox"][0][2] == 10
    assert apply_part_offsets(opt2, doc2, setup)[0] is opt2  # applying twice does not move it twice


def test_no_offsets_returns_the_inputs():
    opt, doc = _two_boxes()
    assert apply_part_offsets(opt, doc, {"parts": [{"match": "*", "finish": "black"}]}) == (opt, doc)
    assert apply_part_offsets(opt, doc, {"parts": [{"match": "block", "offset": [0, 0, 0]}]})[0] is opt


def test_face_references_survive_a_move():
    """Signatures are stored in the design frame: a moved part still resolves its faces without a re-match warning."""
    b = Builder()
    b.add_box("part", (0, 0, 0), (4, 4, 4))
    opt, doc = b.finish()
    inst = doc["instances"][0]
    sigs = [faceref.face_signature(opt, inst, f) for f in range(6)]
    setup = {"parts": [{"match": "part", "offset": [30, -20, 7]}]}
    opt2, doc2 = apply_part_offsets(opt, doc, setup)
    inst2 = doc2["instances"][0]
    warnings: list[str] = []
    for f in range(6):
        assert faceref.resolve_face(opt2, inst2, f, sigs[f], doc2["diagonal"], "x", warnings) == f
        assert faceref.face_signature(opt2, inst2, f)["centroid"] == pytest.approx(sigs[f]["centroid"])
    assert warnings == []


def _transmission(offset):
    b = Builder()
    b.add_box("plate", (-60, -60, 10), (60, 60, 13))
    opt, doc = b.finish()
    setup = {
        "parts": [{"match": "*", "finish": "black"}, {"match": "plate", "material": "glass", "finish": "polished"}],
        "leds": [led((0, 0, 0))],
        "detectors": [detector("plate", 5)],
    }
    if offset is not None:
        setup["parts"].append({"match": "plate", "offset": offset})
    library = library_with(glass={"n": 1.5, "absorption": 0.0})
    opt, doc = apply_part_offsets(opt, doc, setup)
    scene = build_scene(opt, doc, setup, library)
    srcs = sources.build_channel_sources(setup, doc, scene, opt, library)
    n = 20_000
    t = tracer.trace_channel(scene, srcs[0], n, seed=3)
    return t.det_pow[0] / t.n_rays


def test_moving_the_plate_changes_the_simulation():
    base = _transmission(None)
    assert base > 0.9
    assert _transmission([0, 0, 15]) == pytest.approx(base, abs=0.02)  # further along the beam: the same
    assert _transmission([200, 0, 0]) == 0.0  # sideways out of the narrow beam: nothing arrives


def test_offset_sweep_builds_one_setup_per_value():
    _, doc = _two_boxes()
    setup = {"parts": [{"match": "*", "finish": "black"}]}
    lib = {"materials": {}}
    out = sweep.build_variants(setup, lib, doc["instances"], {"parameter": "offset_mm", "part": "block", "axis": "Y", "values": [0, 1.5, 3]})
    assert [v["value"] for v in out] == [0, 1.5, 3]
    assert out[1]["setup"]["parts"][-1] == {"match": "block", "offset": [0, 1.5, 0]}
    assert setup["parts"] == [{"match": "*", "finish": "black"}]  # the given setup is untouched
    assert "Part offset" in out[2]["label"] and "Y" in out[2]["label"]
    # a pattern may match several parts: they move together
    many = sweep.build_variants(setup, lib, doc["instances"], {"parameter": "offset_mm", "part": "*", "axis": "z", "values": [1, 2]})
    assert many[0]["setup"]["parts"][-1]["offset"] == [0, 0, 1]


@pytest.mark.parametrize(
    "spec",
    [
        {"part": "block", "values": [0, 1]},  # no axis
        {"part": "block", "axis": "w", "values": [0, 1]},
        {"part": "nothing", "axis": "x", "values": [0, 1]},
        {"part": "block", "axis": "x", "values": [0, 5000]},
        {"part": "", "axis": "x", "values": [0, 1]},
    ],
)
def test_offset_sweep_rejects_bad_specs(spec):
    _, doc = _two_boxes()
    with pytest.raises(ValueError):
        sweep.build_variants({"parts": []}, {"materials": {}}, doc["instances"], {"parameter": "offset_mm", **spec})
