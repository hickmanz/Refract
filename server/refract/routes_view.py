"""Server-side 3D snapshots for the AI design assistant (PNG a vision model can read, plus a JSON companion with the pixel <-> world mapping).

GET /api/runs/{runid}/view.png        GET /api/runs/{runid}/view-info
GET /api/revisions/{rid}/view.png     GET /api/revisions/{rid}/view-info     (plain geometry; roles only)

See view_render.py for the renderer. Query parameters (all optional): camera (iso|top|bottom|front|back|left|right|axis), azimuth,
elevation (deg, instead of camera), up (x|y|z, default z), paint (roles|absorbed|incident|reflected|transmitted|none; the light
quantities need a run with analysis data), scale (log|linear), state, parts (comma list of part path/name substrings to show),
hide (comma list to hide), highlight (part substring or part#face), section (axis:position_mm:keep, e.g. z:-40:+), rays (0..200),
outcome (exit|absorbed|escaped|lost: ray filter), seed, width, height (160..1600), labels (0|1), frame (shown|all), detectors (0|1),
at (view-info: "px,py;px,py" -> the world point seen there).
"""

from __future__ import annotations

import io
import threading

import fastapi
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

router = fastapi.APIRouter()

_CACHE: dict[tuple, tuple[bytes, dict]] = {}
_CACHE_LOCK = threading.Lock()
LED_COLORS = [(230, 120, 0), (200, 0, 120), (0, 140, 200), (90, 170, 0), (130, 70, 200)]
OUTCOMES = ("exit", "absorbed", "escaped", "lost")
OUTCOME_COLORS = {"exit": (20, 160, 80), "absorbed": (215, 35, 35), "escaped": (50, 110, 220), "lost": (170, 60, 200)}


def _int(q, key: str, default: int, lo: int, hi: int) -> int:
    raw = q.get(key)
    if raw in (None, ""):
        return default
    try:
        v = int(float(raw))
    except ValueError:
        raise HTTPException(400, f"{key} must be an integer") from None
    if not lo <= v <= hi:
        raise HTTPException(400, f"{key} must be between {lo} and {hi}")
    return v


def _float(q, key: str) -> float | None:
    raw = q.get(key)
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except ValueError:
        raise HTTPException(400, f"{key} must be a number") from None


def _parse_at(raw: str | None) -> list[tuple[float, float]]:
    out = []
    for item in (raw or "").split(";"):
        if not item.strip():
            continue
        try:
            a, b = item.split(",")
            out.append((float(a), float(b)))
        except ValueError:
            raise HTTPException(400, "at must look like 512,300 (several: 512,300;100,80)") from None
    return out[:20]


def _stored_rays(run: dict, rid: str, runid: str, n: int) -> list[dict]:
    from . import store

    doc = store.read_json(store.run_dir(rid, runid) / "paths.json") or {}
    paths = doc.get("paths") or []
    if not paths or n <= 0:
        return []
    k = min(n, len(paths))
    idx = [int(i * len(paths) / k) for i in range(k)]
    leds: dict[str, int] = {}
    out = []
    for i in idx:
        p = paths[i]
        li = leds.setdefault(str(p.get("led")), len(leds))
        out.append({"points": p["points"], "color": LED_COLORS[li % len(LED_COLORS)]})
    return out


def _replayed_rays(A, runid: str, run: dict, n: int, outcome: str, state: str | None, seed: int) -> list[dict]:
    """Rays chosen by outcome (exit / absorbed / escaped / lost) with the analysis tools and traced again."""
    import numpy as np

    from .engine.replay import replay

    ra = A._run_analysis(runid)  # noqa: SLF001
    sid = A._ana_state(ra, state)  # noqa: SLF001
    sel = ra.choose_rays(sid, "cone", {"outcome": outcome} if outcome else {}, n, seed)
    scene, srcs, _ = A._replay_scene(runid, run)  # noqa: SLF001
    chans = ra.meta["channels"]
    by_ch: dict[int, list[int]] = {}
    for ci, rid_, _w in sel["rays"]:
        by_ch.setdefault(ci, []).append(rid_)
    out = []
    for ci, ids in by_ch.items():
        meta_ch = chans[ci]
        res = replay(scene, srcs[meta_ch["key"]], meta_ch["seed"], ids, ra.meta["rrThreshold"], ra.meta["maxBounces"], 256, ra.meta.get("solver", "cpu"))
        for r in res:
            evs = [int(e) for e in r["event"]]
            ev = 8 if 8 in evs else (7 if 7 in evs else -1)  # exit / absorbed events of the path
            color = OUTCOME_COLORS.get(outcome) or ((20, 160, 80) if ev == 8 else ((215, 35, 35) if ev == 7 else (235, 150, 0)))
            out.append({"points": np.asarray(r["points"], dtype=float), "color": color, "event": ev})
    return out[:n]


def _make(kind: str, ident: str, request: Request) -> tuple[bytes, dict]:
    from . import app as A
    from . import view_render as vr

    q = request.query_params
    key = (kind, ident, tuple(sorted((k, v) for k, v in q.items() if k != "at")))
    at = _parse_at(q.get("at"))
    if not at:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit:
            return hit
    width, height = _int(q, "width", 960, vr.MIN_SIZE, vr.MAX_SIZE), _int(q, "height", 640, vr.MIN_SIZE, vr.MAX_SIZE)
    n_rays = _int(q, "rays", 0, 0, 200)
    paint = (q.get("paint") or "roles").lower()
    if paint not in vr.PAINT_MODES:
        raise HTTPException(400, f"paint must be one of {', '.join(vr.PAINT_MODES)}")
    outcome = (q.get("outcome") or "").lower()
    if outcome and outcome not in OUTCOMES:
        raise HTTPException(400, f"outcome must be one of {', '.join(OUTCOMES)}")
    scale_kind = (q.get("scale") or "log").lower()
    if scale_kind not in ("log", "linear"):
        raise HTTPException(400, "scale must be log or linear")
    camera = (q.get("camera") or "iso").lower()
    az, el = _float(q, "azimuth"), _float(q, "elevation")
    seed = _int(q, "seed", 1, 0, 1_000_000)
    state = q.get("state") or None
    flags = {"labels": _int(q, "labels", 0, 0, 1), "detectors": _int(q, "detectors", 1, 0, 1)}

    if kind == "run":
        run = A._get_run(ident)  # noqa: SLF001
        rid, runid = run["revisionId"], ident
    else:
        A._get_rev(ident)  # noqa: SLF001
        rid, runid, run = ident, None, None
        if paint not in ("roles", "none"):
            raise HTTPException(400, f"paint={paint} needs a run (use /api/runs/<runid>/view.png)")
        if n_rays or outcome:
            raise HTTPException(400, "rays need a run (use /api/runs/<runid>/view.png)")
    try:
        geom = vr.load_geometry(rid, runid)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None

    values = None
    if paint not in ("roles", "none"):
        ra = A._run_analysis(runid)  # noqa: SLF001
        sid = A._ana_state(ra, state)  # noqa: SLF001
        hm = ra.hit_map(sid, paint)
        values = {
            "tri": vr.face_values(geom, hm["faces"], "density"), "unit": "fraction of emitted flux per mm2", "scale": scale_kind,
            "total": hm["total"], "state": sid, "quantity": paint,
        }
    rays, note = None, ""
    if n_rays:
        got_src = ""
        stored = _stored_rays(run, rid, runid, n_rays)
        if outcome or n_rays > len(stored):
            try:
                rays = _replayed_rays(A, runid, run, n_rays, outcome, state, seed)
                got_src = "replayed" + (f", outcome={outcome}" if outcome else "")
            except HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001 - no analysis data / GPU solver missing: use the stored sample
                if outcome:
                    raise HTTPException(400, f"cannot pick rays by outcome: {exc}") from None
                rays = None
        if rays is None:
            rays, got_src = stored, "stored sample"
        note = f"{len(rays)} rays ({got_src})"
    try:
        img, info = vr.render_view(
            geom, camera=camera, azimuth=az, elevation=el, up=(q.get("up") or "z"), paint=paint, values=values, parts=q.get("parts"), hide=q.get("hide"),
            highlight=q.get("highlight"), section=q.get("section"), rays=rays, ray_note=note, width=width, height=height, labels=bool(flags["labels"]),
            frame=(q.get("frame") or "shown"), at=at, detectors=bool(flags["detectors"]) and kind == "run",
        )
    except vr.ViewError as exc:
        raise HTTPException(400, str(exc)) from None
    info["source"] = {"kind": kind, "id": ident, "revision": rid, "run": runid}
    if info["rays"]["drawn"] == 0 and n_rays:
        info["rays"]["note"] = "no ray paths available for this run"
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False, compress_level=3)
    result = (buf.getvalue(), info)
    if not at:
        with _CACHE_LOCK:
            if len(_CACHE) >= 24:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = result
    return result


def _png(kind: str, ident: str, request: Request) -> Response:
    png, _ = _make(kind, ident, request)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-cache"})


def _info(kind: str, ident: str, request: Request) -> JSONResponse:
    _, info = _make(kind, ident, request)
    return JSONResponse(info)


@router.get("/api/runs/{runid}/view.png")
def run_view_png(runid: str, request: Request) -> Response:
    """A 3D snapshot of the run's model (roles or painted with absorbed/incident/reflected/transmitted light, optional rays)."""
    return _png("run", runid, request)


@router.get("/api/runs/{runid}/view-info")
def run_view_info(runid: str, request: Request) -> JSONResponse:
    """Camera, visible parts, legend and world <-> pixel mapping of the matching view.png (same query parameters; ``at=px,py`` queries pixels)."""
    return _info("run", runid, request)


@router.get("/api/revisions/{rid}/view.png")
def revision_view_png(rid: str, request: Request) -> Response:
    """A plain geometry snapshot of a revision (parts coloured by role from the project's setup)."""
    return _png("revision", rid, request)


@router.get("/api/revisions/{rid}/view-info")
def revision_view_info(rid: str, request: Request) -> JSONResponse:
    return _info("revision", rid, request)
