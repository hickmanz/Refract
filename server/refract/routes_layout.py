"""HTTP routes for the scene layout summary and the geometry hints (see ``layout.py`` and ``geometry_hints.py``).

App helpers are imported inside the handlers: ``app.py`` includes this router, so a module-level import would be circular.
"""

from __future__ import annotations

import fastapi
from fastapi import HTTPException

router = fastapi.APIRouter()
_MODELS: dict[str, tuple[float, object]] = {}


def _load_opt(rid: str):
    from . import store
    from .optical_mesh import load_optical

    try:
        return load_optical(store.rev_dir(rid) / "optical.npz")
    except Exception:  # noqa: BLE001 - the layout still works from bounding boxes
        return None


def _opt_doc(rid: str) -> dict:
    from . import store

    doc = store.read_json(store.rev_dir(rid) / "optical.json")
    if doc is None:
        raise HTTPException(404, "The optical mesh is not ready yet")
    return doc


def _run_model(runid: str):
    """(run, LayoutModel) from the run's own setup snapshot, library and scene."""
    from . import app as A
    from . import layout, store
    from . import library as lib

    run = A._get_run(runid)
    rid = run["revisionId"]
    rdir = store.run_dir(rid, runid)
    scene_path = rdir / "scene.json"
    stamp = scene_path.stat().st_mtime if scene_path.exists() else 0.0
    hit = _MODELS.get(runid)
    if hit and hit[0] == stamp:
        return run, hit[1]
    scene = store.read_json(scene_path)
    if scene is None:
        raise HTTPException(404, "The run has no scene yet")
    setup = store.read_json(rdir / "setup.json") or run.get("setup") or {}
    library = store.read_json(rdir / "library.json") or lib.get_library()
    model = layout.build_model(_opt_doc(rid), setup, library, _load_opt(rid), scene)
    if len(_MODELS) > 3:
        _MODELS.pop(next(iter(_MODELS)))
    _MODELS[runid] = (stamp, model)  # a run's setup, library and scene never change, so the layout can be reused
    return run, model


@router.get("/api/revisions/{rid}/layout")
def revision_layout(rid: str, variant: str | None = None) -> dict:
    """Spatial summary of a revision with the setup of ``variant`` (default: the revision's own variant): roles, relations, exit surfaces, sentences."""
    from . import app as A
    from . import layout, store
    from . import library as lib

    meta = A._get_rev(rid)
    doc = _opt_doc(rid)
    pid = meta.get("projectId")
    setup: dict = {}
    if variant:
        project = store.load_project(pid) if pid else None
        if project is None or store.find_variant(project, variant) is None:
            raise HTTPException(404, "Variant not found")
        setup = store.load_setup(pid, variant) or {}
    elif pid:
        setup = store.load_setup_for_rev(meta) or {}
    return layout.build_layout(doc, setup, lib.get_library(), _load_opt(rid))


@router.get("/api/runs/{runid}/layout")
def run_layout(runid: str) -> dict:
    """The same summary for what a run was simulated with (its setup snapshot, library and scene)."""
    return _run_model(runid)[1].to_json()


@router.get("/api/runs/{runid}/geometry-hints")
def run_geometry_hints(runid: str, state: str | None = None, top: int = 10) -> dict:
    """Ranked places to look at for 3D changes (absorbing faces / parts, hot and dark spots, untagged pipe) and offset probes to test them."""
    from . import app as A
    from . import geometry_hints

    if not 1 <= top <= 50:
        raise HTTPException(400, "top must be between 1 and 50")
    data = A._run_data(runid)
    ra = A._run_analysis(runid)
    sid = state or data.state_ids()[0]
    if sid not in data.state_ids():
        raise HTTPException(404, "State not found")
    _, model = _run_model(runid)
    res = data.state_result(sid, None, with_led_maps=False)
    out = geometry_hints.build_hints(model, ra, res, sid, top)
    out["runId"] = runid
    return out
