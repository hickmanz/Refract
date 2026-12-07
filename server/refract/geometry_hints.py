"""Ranked places to look at for 3D design changes, from a finished run (for the AI design assistant).

The agent cannot edit CAD, so this turns the run's attribution data into hypotheses: which faces / parts absorb the most light,
where they sit relative to the light pipe, where the exit surface has hot or dark spots, and where attribution is blind (an
untagged pipe). Every sentence is phrased as something to test, never as a cause. Nothing here writes anything.

The ordering of the hints uses a heuristic ``score`` (the emitted-light share for absorbers; fixed or ratio-based values for the
other kinds), documented in the response.
"""

from __future__ import annotations

import posixpath

import numpy as np

from .engine.scene import name_matches
from .layout import AXES, NEAR_MM, LayoutModel, _r, _rl, axis_label
from .setup_suggest import esc

MIN_FACE_VALUE = 0.002  # faces absorbing less than 0.2 % of the emitted light are not worth a hint
MIN_PART_VALUE = 0.005
MAX_FACES_PER_PART = 3
PROBE_MM = 0.5


def _pct(x: float, nd: int = 1) -> str:
    return f"{100.0 * x:.{nd}f}%"


def _sources(entries: list[dict] | None, n: int = 3) -> list[dict]:
    out = []
    for e in (entries or [])[:n]:
        if e.get("fraction", 0) < 0.03:
            continue
        out.append({"name": e["name"], "fraction": round(float(e["fraction"]), 3)})
    return out


def _sources_text(src: list[dict]) -> str:
    if not src:
        return ""
    return "; by the last tagged surface it touched, it mostly arrives from " + ", ".join(f"{s['name']} ({_pct(s['fraction'], 0)})" for s in src)


def _rel_to_pipe(model: LayoutModel, point, normal) -> dict:
    rel = model.pipe_relation(point) if model.pipes else None
    if rel is None:
        return {"side": None, "distanceToPipeMm": None, "facesPipe": None}
    faces = None
    if normal is not None and not rel["inside"]:
        n = np.asarray(normal, dtype=float)
        faces = bool(float(np.dot(n / max(np.linalg.norm(n), 1e-12), rel["towards"])) > 0.5)
    return {"side": rel["side"], "distanceToPipeMm": _r(rel["distanceMm"]), "facesPipe": faces}


def _nearest_led(model: LayoutModel, point) -> tuple[str, float] | None:
    if not model.leds:
        return None
    d = [(float(np.linalg.norm(np.asarray(l["pos"]) - np.asarray(point))), l["name"]) for l in model.leds]
    dist, name = min(d)
    return name, dist


def _face_suggestion(role: str, finish: str | None, rel: dict, value: float) -> str:
    pct = _pct(value)
    gap, side, faces = rel["distanceToPipeMm"], rel["side"], rel["facesPipe"]
    if role == "pcb":
        return f"Hypothesis: a lighter solder mask / a reflective finish on this board area, or less exposed board near the LEDs, could return part of these {pct}; test a reflective finish as an upper bound."
    if role == "led":
        return "Light re-entering the LED package is usually hard to avoid; hypothesis: little to gain here unless the package finish is much darker than the real part."
    if faces and gap is not None and gap < NEAR_MM:
        return (
            f"Surface faces the pipe {gap:.1f} mm away on its {side} side and absorbs {pct} of the emitted light (finish: {finish or 'unknown'}): "
            "try a reflective finish, an air gap or a step-back here, and compare with a probe that moves it by +/-0.5 mm."
        )
    if faces is False and gap is not None and gap < NEAR_MM:
        return f"Close to the pipe ({gap:.1f} mm, {side} side) but not facing it; hypothesis: it catches light that already left the pipe. Test a reflective finish as an upper bound before changing the shape."
    return f"Hypothesis: a lighter finish or a shape change here could return some of these {pct}; test a reflective finish as an upper bound first to see whether this surface matters."


def _part_suggestion(role: str, transparent: bool, rel: dict, value: float) -> str:
    pct = _pct(value)
    if transparent:
        return f"{pct} is absorbed inside the material (bulk): hypothesis that a shorter path, a lower-absorption material or a thinner section would help; test the material first."
    if role == "pcb":
        return f"The board absorbs {pct}: hypothesis that a lighter board finish or covering exposed areas near the LEDs would help; test a reflective finish as an upper bound."
    gap, side = rel["distanceToPipeMm"], rel["side"]
    where = f" It lies {gap:.1f} mm from the pipe on its {side} side." if gap is not None else ""
    return f"This part absorbs {pct}.{where} Hypothesis: a reflective finish, an air gap or a small step-back of its walls could return some of it; run a reflective-finish upper bound and the offset probes below."


def _pname(model: LayoutModel, p: dict) -> str:
    return model.label(p) if p["role"] == "light_pipe" else p["name"]


def _unique_pattern(model: LayoutModel, part: dict) -> str:
    return esc(part["path"])


def _probe_axis(model: LayoutModel, part: dict) -> tuple[str, str]:
    """Axis to move a part along (the direction towards/away from the pipe if known, else its thinnest dimension) and why."""
    n = model.neighbour_of(part["path"])
    if n and n["sides"]:
        sd = n["side"]
        return sd[1], f"it sits on the pipe's {sd} side {n['gapMm']:.1f} mm away; moving it along {sd[1]} changes that gap"
    size = part["bbox"][1] - part["bbox"][0]
    i = int(np.argmin(size))
    return AXES[i], f"its thinnest dimension is along {AXES[i]} ({size[i]:.1f} mm), the likely wall normal"


def _led_board_probe(model: LayoutModel) -> dict | None:
    parts = [l["part"] for l in model.leds if l["part"] is not None]
    if not parts:
        return None
    parents = {posixpath.dirname(p["path"]) for p in parts}
    parent = posixpath.commonpath(list(parents)) if len(parents) > 1 else (next(iter(parents)) if parents else "")
    pattern = None
    if parent and "/" in parent:
        cand = esc(parent) + "/*"
        hits = [p for p in model.parts if name_matches(cand, p["inst"])]
        if hits and all(p["role"] != "light_pipe" for p in hits):
            pattern, n = cand, len(hits)
    if pattern is None:
        pattern, n = _unique_pattern(model, parts[0]), 1
    led = next((l for l in model.leds if l["normal"] is not None), None)
    if led is None:
        return None
    axis = AXES[int(np.argmax(np.abs(led["normal"])))]
    return {
        "parameter": "offset_mm", "part": pattern, "axis": axis, "values": [-PROBE_MM, PROBE_MM], "matches": n,
        "why": f"The LEDs emit along {axis_label(led['normal'])}; moving the LED assembly ({n} parts matched) along {axis} changes how far the emitters are from the pipe and shows how sensitive the result is to that distance.",
    }


def _dark_region(det: dict, sdet: dict | None) -> dict | None:
    """Darkest ~2 mm patch of an exit map when it is clearly below the mean: ``{u, v, ratio, world}``."""
    try:
        from scipy.ndimage import uniform_filter

        m = np.asarray(det["map"], dtype=np.float64)
        ok = np.asarray(det["valid"], dtype=bool) & np.asarray(det["mask"], dtype=bool)
    except Exception:  # noqa: BLE001
        return None
    if m.size == 0 or ok.sum() < 20:
        return None
    nv, nu = m.shape
    pix = max(float(det.get("uExtentMm") or 1.0) / nu, 1e-6)
    k = int(max(1, min(round(2.0 / pix), min(nu, nv))))
    w = ok.astype(np.float64)
    num, den = uniform_filter(np.where(ok, m, 0.0), size=k, mode="constant"), uniform_filter(w, size=k, mode="constant")
    with np.errstate(divide="ignore", invalid="ignore"):
        sm = np.where(den > 0.8, num / den, np.inf)
    if not np.isfinite(sm).any():
        return None
    y, x = np.unravel_index(int(np.argmin(sm)), sm.shape)
    mean = float(m[ok].mean())
    ratio = float(sm[y, x] / mean) if mean > 0 else 1.0
    u, v = (x + 0.5) / nu, (y + 0.5) / nv
    world = None
    if sdet is not None and int(sdet.get("mode", 0)) == 0:
        e = sdet["ext"]
        world = (np.asarray(sdet["origin"]) + (e[0] + u * (e[1] - e[0])) * np.asarray(sdet["u"]) + (e[2] + v * (e[3] - e[2])) * np.asarray(sdet["v"])).tolist()
    return {"u": round(u, 4), "v": round(v, 4), "ratio": ratio, "world": world}


def build_hints(model: LayoutModel, ra, res: dict, state: str, top: int = 10) -> dict:
    """The hints of one state of a run. ``ra`` is a ``RunAnalysis``, ``res`` the ``state_result`` of that state, ``model`` the run's layout."""
    loss = res.get("loss", [])
    total_loss = float(sum(x["fraction"] for x in loss if x["kind"] in ("absorbed", "escaped")))
    exit_items = [x for x in loss if x["kind"] == "exit"]
    exit_frac = float(exit_items[0]["fraction"]) if exit_items else float(sum(d["efficiencyRadiometric"] for d in res["detectors"] if d["kind"] == "exit"))
    denom = max(total_loss, 1e-9)
    hints: list[dict] = []
    notes: list[str] = []
    part_val = {x["path"]: x for x in loss if x["kind"] == "absorbed" and x.get("path")}

    # -- absorbing parts ----------------------------------------------------------------------------------------
    for path, x in sorted(part_val.items(), key=lambda kv: -kv[1]["fraction"])[:6]:
        value = float(x["fraction"])
        p = model.by_path.get(path)
        if value < MIN_PART_VALUE or p is None or p["role"] == "led":
            continue
        centre = p["bbox"].mean(axis=0)
        rel = _rel_to_pipe(model, centre, None)
        nb = model.neighbour_of(path)  # the measured gap to the pipe surface is better than the bounding-box distance
        if nb:
            rel.update({"side": nb["side"], "distanceToPipeMm": nb["gapMm"]})
        src = []
        try:
            rep = ra.body_report(state, path, top=1)
            src = _sources(rep.get("comesFrom"))
            if not rep.get("taggedFaces"):
                notes.append(f"'{_pname(model, p)}' has no tagged faces, so the sources of its absorption are unknown.")
        except Exception:  # noqa: BLE001
            pass
        reason = f"'{_pname(model, p)}' ({p['role'].replace('_', ' ')}, finish {p['finish']}) absorbs {_pct(value)} of the emitted light, {_pct(value / denom, 0)} of everything lost" + _sources_text(src) + "."
        hints.append(
            {"kind": "absorbing_part", "score": value, "part": _pname(model, p), "path": path, "face": None, "centroid": _rl(centre), "normal": None, "areaMm2": None,
             "valueOfEmitted": round(value, 5), "share": round(value / denom, 4), "mainSources": src, **rel, "reason": reason,
             "suggestion": _part_suggestion(p["role"], p["transparent"], rel, value)}
        )

    # -- absorbing faces --------------------------------------------------------------------------------------------
    hm = ra.hit_map(state, "absorbed")
    faces = sorted(hm["faces"], key=lambda f: -f["value"])
    per_part: dict[str, int] = {}
    for f in faces[:60]:
        if f["value"] < MIN_FACE_VALUE:
            break
        p = model.by_id.get(f["instance"])
        if p is None or p["role"] == "led" or per_part.get(p["path"], 0) >= MAX_FACES_PER_PART:
            continue
        per_part[p["path"]] = per_part.get(p["path"], 0) + 1
        g = model.face_geom(f["instance"], f["face"])
        centre = g["centroid"] if g else p["bbox"].mean(axis=0).tolist()
        normal = g["normal"] if g else None
        rel = _rel_to_pipe(model, centre, normal)
        src = []
        gface = ra.gface_of(f["instance"], f["face"])
        if gface is not None:
            try:
                src = _sources(ra.face_report(state, gface).get("comesFrom"))
            except Exception:  # noqa: BLE001
                src = []
        value = float(f["value"])
        reason = f"Face {f['face']} of '{_pname(model, p)}' ({f['areaMm2']:g} mm2) absorbs {_pct(value)} of the emitted light ({_pct(value / denom, 0)} of everything lost)"
        if rel["distanceToPipeMm"] is not None:
            reason += f"; it is {rel['distanceToPipeMm']:.1f} mm from the pipe's bounding box on its {rel['side']} side" + (", facing the pipe" if rel["facesPipe"] else (", not facing the pipe" if rel["facesPipe"] is False else ""))
        reason += (_sources_text(src) if src else " (no source data: the face is not tagged)") + "."
        hints.append(
            {"kind": "absorbing_face", "score": value * 0.999, "part": _pname(model, p), "path": p["path"], "face": int(f["face"]), "centroid": _rl(centre), "normal": _rl(normal, 3) if normal else None,
             "areaMm2": round(float(f["areaMm2"]), 2), "valueOfEmitted": round(value, 5), "share": round(value / denom, 4), "mainSources": src, **rel, "reason": reason,
             "suggestion": _face_suggestion(p["role"], p["finish"], rel, value)}
        )

    # -- untagged pipe ----------------------------------------------------------------------------------------------
    for pipe in model.pipes[:4]:
        try:
            rep = ra.body_report(state, pipe["path"], top=1)
        except Exception:  # noqa: BLE001
            continue
        if rep.get("taggedFaces", 0) == 0:
            hints.append(
                {"kind": "untagged_pipe", "score": 1.0, "part": model.label(pipe), "path": pipe["path"], "face": None, "centroid": _rl(pipe["bbox"].mean(axis=0)), "normal": None,
                 "areaMm2": rep.get("totalAreaMm2"), "valueOfEmitted": rep.get("incident"), "share": None, "mainSources": [], "side": None, "distanceToPipeMm": None, "facesPipe": None,
                 "reason": f"The light pipe '{model.label(pipe)}' has no tagged faces, so 'comes from / goes to' attribution cannot see inside it: light that crossed the pipe is credited to the surface before it, which can make sources look wrong.",
                 "suggestion": "Tag the pipe's faces (entry face and main walls) as groups and run again before trusting source attribution; the per-face absorbed totals above stay valid."}
            )

    # -- exit-surface hotspots and dark regions -------------------------------------------------------------------------
    exits = {e["id"]: e for e in model.exit_surfaces}
    sdets = {d["id"]: d for d in (model.scene or {}).get("detectors", [])}
    for det in res["detectors"]:
        ex = exits.get(det["id"])
        part_name = model.by_path[ex["part"]]["name"] if ex and ex.get("part") in model.by_path else det["name"]
        part_path = ex.get("part") if ex else None
        for h in (det.get("hotspots") or [])[:2]:
            w = h.get("world")
            near = _nearest_led(model, w) if w else None
            hints.append(
                {"kind": "hotspot", "score": min(0.1, 0.02 * max(h["ratio"] - 1.0, 0.0)), "part": part_name, "path": part_path, "face": None, "centroid": w, "normal": ex["normal"] if ex else None, "areaMm2": None,
                 "valueOfEmitted": None, "share": None, "mainSources": [], "side": None, "distanceToPipeMm": None, "facesPipe": None, "detector": det["name"],
                 "reason": f"'{det['name']}' has a local brightness maximum {h['ratio']:.2f}x the mean at u={h['u']:.2f}, v={h['v']:.2f}" + (f" (nearest LED: {near[0]}, {near[1]:.1f} mm away)" if near else "") + ".",
                 "suggestion": "Hypothesis: a single LED or one facet behind this spot dominates it; compare the one-LED states or the per-LED maps, and test a small offset of the LED row or the part behind the spot."}
            )
        dark = _dark_region(det, sdets.get(det["id"])) if det.get("kind") == "exit" else None
        if dark is not None and dark["ratio"] < 0.6:
            w = dark["world"]
            near = _nearest_led(model, w) if w else None
            hints.append(
                {"kind": "dark_region", "score": min(0.1, 0.05 * (0.6 - dark["ratio"])), "part": part_name, "path": part_path, "face": None, "centroid": _rl(w) if w else None, "normal": ex["normal"] if ex else None, "areaMm2": None,
                 "valueOfEmitted": None, "share": None, "mainSources": [], "side": None, "distanceToPipeMm": None, "facesPipe": None, "detector": det["name"],
                 "reason": f"The darkest ~2 mm patch of '{det['name']}' (u={dark['u']:.2f}, v={dark['v']:.2f}) is {_pct(dark['ratio'], 0)} of the mean" + (f"; the nearest LED is {near[0]}, {near[1]:.1f} mm away" if near else "") + ".",
                 "suggestion": "Hypothesis: little light is routed here; look at the walls and gaps between this spot and the nearest LEDs (see the absorbing hints) and test moving the LED row or a neighbouring wall."}
            )

    hints.sort(key=lambda h: -h["score"])
    out_hints = []
    for k, h in enumerate(hints[: max(1, int(top))], start=1):
        h.pop("score", None)
        out_hints.append({"rank": k, **h})

    # -- probes ----------------------------------------------------------------------------------------------------------
    probes: list[dict] = []
    seen: set[str] = set()
    for h in hints:  # (hints is sorted; part hints give the 3 largest absorbers)
        if len(probes) >= 3:
            break
        if h["kind"] != "absorbing_part" or h["path"] in seen:
            continue
        p = model.by_path[h["path"]]
        if p["role"] in ("light_pipe", "led"):
            continue
        seen.add(h["path"])
        axis, why = _probe_axis(model, p)
        probes.append({"parameter": "offset_mm", "part": _unique_pattern(model, p), "axis": axis, "values": [-PROBE_MM, PROBE_MM], "matches": 1,
                       "why": f"'{_pname(model, p)}' absorbs {_pct(h['valueOfEmitted'])}; {why}. A +/-{PROBE_MM} mm sweep shows how much this wall's position matters (a hypothesis test, not a fix)."})
    board = _led_board_probe(model)
    if board:
        probes.append(board)

    return {
        "state": state,
        "exitFraction": round(exit_frac, 4),
        "totalLossFraction": round(total_loss, 4),
        "hints": out_hints,
        "suggestedProbes": probes,
        "notes": notes,
        "caveat": (
            "Hints are hypotheses to test, not causes. Shares are fractions of all absorbed + escaped light. 'mainSources' name the last TAGGED surface the light touched "
            "before arriving (the LED when none), so untagged parts (e.g. a clear pipe) hide the true path. Hints are ordered by the light involved for absorbers; "
            "an untagged pipe is listed first, hot/dark spots after the big absorbers. 'distanceToPipeMm' is to the pipe's bounding box; probes fit the sweep spec "
            "(parameter offset_mm; the part pattern is the escaped full path)."
        ),
    }
