"""Where along the design does the light go: ``GET /api/runs/{runid}/ray-profile`` (see ``ray_profile``).

The app helpers are imported inside the handler (this module is included by ``app``).
"""

from __future__ import annotations

import fastapi
from fastapi import HTTPException

router = fastapi.APIRouter()


@router.get("/api/runs/{runid}/ray-profile")
def run_ray_profile(runid: str, state: str | None = None, axis: str = "auto", bins: int = 12, count: int = 20000, seed: int = 1, pipe: str | None = None) -> dict:
    import numpy as np

    from . import app as _app
    from . import ray_profile

    if axis not in ("auto", "x", "y", "z"):
        raise HTTPException(400, "axis must be auto, x, y or z")
    ra = _app._run_analysis(runid)
    run = _app._get_run(runid)
    sid = _app._ana_state(ra, state)
    count = int(np.clip(count, 500, 60000))
    scene, srcs, cache = _app._replay_scene(runid, run)
    key = ("rayprofile", sid, count, int(seed))
    ev = cache.get(key)
    if ev is None:
        try:
            ev = ray_profile.build_events(ra, scene, srcs, sid, count, int(seed))
        except (FileNotFoundError, KeyError, ValueError) as exc:  # (a GPU run on a machine without the GPU solver is a ValueError)
            raise HTTPException(400, f"The rays of this run cannot be traced again here: {exc}")
        for k in [k for k in cache if isinstance(k, tuple) and k and k[0] == "rayprofile"]:
            cache.pop(k)  # keep only the latest sample
        cache[key] = ev
    try:
        out = ray_profile.profile(scene, ev, axis, bins, pipe)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0]))
    out["state"] = sid
    return out
