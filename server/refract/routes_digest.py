"""HTTP routes for the run digest, cost estimate and noise-aware compare summary (see ``digest.py``).

App helpers are imported inside the handlers: ``app.py`` includes this router, so a module-level import would be circular.
"""

from __future__ import annotations

import fastapi
from fastapi import HTTPException
from pydantic import BaseModel

router = fastapi.APIRouter()


def _state_for(data, state: str | None, fallback: bool = False) -> str:
    ids = data.state_ids()
    if state is None:
        return ids[0]
    if state in ids:
        return state
    if fallback:
        return "all" if "all" in ids else ids[0]
    raise HTTPException(404, "State not found")


def _variant_id(run: dict) -> str | None:
    from . import store

    if run.get("variantId"):
        return run["variantId"]
    rev = store.load_rev(run["revisionId"]) or {}
    return rev.get("variantId")


@router.get("/api/runs/{runid}/digest")
def run_digest(runid: str, state: str | None = None, detector: int | None = None) -> dict:
    """Token-sized summary of a finished run (one state; all detectors, or just ``detector``). Never contains map arrays."""
    from . import app as A
    from . import digest

    data = A._run_data(runid)
    run = {**A._get_run(runid)}
    run["variantId"] = _variant_id(run)
    sid = _state_for(data, state)
    res = data.state_result(sid, None, with_led_maps=False)
    if detector is not None and not 0 <= detector < len(res["detectors"]):
        raise HTTPException(404, "Detector not found")
    out = digest.build_digest(data, run, res, detector)
    out["states"] = [{"id": s["id"], "name": s["name"]} for s in data.scene["states"]]
    return out


class EstimateBody(BaseModel):
    settings: dict | None = None
    states: list[dict] | None = None  # optional: states to trace instead of the variant's (same shape as setup.states)


def _count_channels(rid: str, meta: dict, states: list[dict] | None, settings: dict) -> tuple[int, str | None]:
    """Channels a run of this revision would trace (driven in at least one state), or a fallback with a note."""
    from . import library as lib
    from . import store
    from .engine import sources
    from .engine.scene import apply_part_offsets, build_scene
    from .optical_mesh import load_optical
    from .simrun import effective_states, one_channel_per_led

    setup = store.load_setup_for_rev(meta) or {}
    try:
        mdir = store.rev_dir(rid)
        doc = store.read_json(mdir / "optical.json")
        opt = load_optical(mdir / "optical.npz")
        opt, doc = apply_part_offsets(opt, doc, setup)
        scene = build_scene(opt, doc, setup, lib.get_library(), build_rays=False)
        srcs = sources.build_channel_sources(setup, doc, scene, opt, lib.get_library())
        resolved = [{"id": s["id"], "drive": sources.resolve_state_drive(s, srcs)} for s in (states or effective_states(setup))]
        used = [src for src in srcs if any(st["drive"].get(src.key, 0.0) > 0 for st in resolved)]
        if settings.get("one_channel_per_led"):
            used = one_channel_per_led(used, resolved)
        if used:
            return len(used), None
    except Exception:
        pass
    for r in store.list_runs(rid):  # fall back to the channels of an earlier run of this revision
        scene = store.read_json(store.run_dir(rid, r["id"]) / "scene.json")
        if scene and scene.get("channels"):
            return len(scene["channels"]), "channel count taken from an earlier run (the setup could not be built)"
    return 1, "channel count unknown (assumed 1)"


@router.post("/api/revisions/{rid}/estimate")
def estimate_run(rid: str, body: EstimateBody | None = None) -> dict:
    """Predicted seconds for a run: rays per channel x channels, divided by the measured rays/s of an earlier run (same solver)."""
    from . import app as A
    from . import digest, store

    body = body or EstimateBody()
    meta = A._get_rev(rid)
    settings = A._run_settings(body.settings)
    channels, note = _count_channels(rid, meta, body.states, settings)
    pid = meta.get("projectId")
    revs = [rid]
    project = store.load_project(pid) if pid else None
    if project:
        revs += [r for r in project.get("revisions", []) if r != rid]
    runs = [r for r_id in revs for r in store.list_runs(r_id)]
    # the revision's own runs first: same mesh, same cost per ray
    own = digest.pick_timing_run([r for r in runs if r.get("revisionId") == rid], settings["solver"])
    basis = own or digest.pick_timing_run(runs, settings["solver"])
    out = digest.estimate_seconds(settings, channels, basis)
    if note:
        out["notes"].append(note)
    return out


@router.get("/api/runs/{runid}/compare-summary")
def compare_summary(runid: str, other: str, state: str | None = None, other_state: str | None = None, detector: int = 0) -> dict:
    """Run ``runid`` (A) versus ``other`` (B): per metric {a, b, delta, relDelta, significant, reason}, loss rows and a plain-language verdict.

    The significance rule is documented in ``digest.compare_summary``.
    """
    from . import app as A
    from . import digest

    run_a, run_b = A._get_run(runid), A._get_run(other)
    run_a, run_b = {**run_a, "variantId": _variant_id(run_a)}, {**run_b, "variantId": _variant_id(run_b)}
    da, db = A._run_data(runid), A._run_data(other)
    sa = _state_for(da, state)
    sb = _state_for(db, other_state or state, fallback=True)
    ra = da.state_result(sa, None, with_led_maps=False)
    rb = db.state_result(sb, None, with_led_maps=False)
    if not 0 <= detector < min(len(ra["detectors"]), len(rb["detectors"])):
        raise HTTPException(400, "Detector index out of range")
    return digest.compare_summary(run_a, run_b, da, db, ra, rb, detector)
