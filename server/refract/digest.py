"""Compact, token-sized summaries of finished runs for the AI design assistant (and anything else that wants numbers, not maps).

Three building blocks, all pure functions over :class:`results.RunData` / run documents (the HTTP routes live in ``routes_digest.py``):

* :func:`build_digest`: one run (one state) in a few hundred lines of JSON: settings, efficiency, uniformity, colour, noise trust,
  hotspots, the grouped loss budget, plain-language notes.
  On top of those headline numbers the digest carries a verification layer (all additive, no arrays, numbers to 4 significant digits):

  - per detector ``views``: mean luminance, min/max, cv, flux in the cone and share of the exit light at several viewing cone
    half angles (10, 15, 20, 30, 45, 60 deg inside the detector's cone range, plus the traced one) without tracing again, plus
    ``exitance`` (all directions) and an ``angular`` summary (peak / centroid angle, half-intensity angle, share within 30 / 60 deg);
  - ``checks``: [{id, status pass|warn|fail, message, detail?}] (loss budget, mesh errors, noise, pass-through, analysis, tag coverage,
    LED estimates, cone sensitivity, hotspot noise) so the reader sees what was verified;
  - ``nextChecks``: 2-5 plain suggestions derived from the warn / fail checks.
* :func:`estimate_run`: how long a run with given settings will take, from the timing of earlier runs.
* :func:`compare_summary`: two runs side by side, each metric flagged as a real change or within run-to-run noise.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

TOP_PARTS = 15  # absorbed parts listed individually; the rest is rolled up into "other"
NOISE_TRUSTED = 0.10  # median relative map noise at or below which maps are trusted even without a target
DEFAULT_RAYS_PER_SECOND = {"cpu": 160_000, "gpu": 1_200_000}  # conservative, used before any run of the project has been timed
ANALYSIS_CPU_FACTOR = 1.4  # a CPU run with the analysis on is about 40 % slower (see simrun.py)
Z_SIGNIFICANT = 3.0  # a difference counts as real beyond this many standard errors
VARIANCE_INFLATION = 1.5  # Monte Carlo weights (roulette, spectra) make the real error larger than the binomial one


def _r(x: Any, nd: int = 4):
    return None if x is None else round(float(x), nd)


def _pct(x: float, nd: int = 1) -> str:
    return f"{x * 100:.{nd}f} %"


def settings_of(run: dict) -> dict:
    from .simrun import DEFAULT_SETTINGS

    return {**DEFAULT_SETTINGS, **(run.get("settings") or {})}


def driven_channels(data, state_id: str) -> int:
    """Number of channels that carry light in the state."""
    try:
        w = data.weights(data._state(state_id))
        return max(1, int((np.asarray(w) > 0).sum()))
    except Exception:
        return max(1, len(data.scene.get("channels", [])))


# -- digest -------------------------------------------------------------------------------------------------------
def _noise_block(det: dict) -> dict:
    n = det.get("noise")
    if not n:
        return {"median": None, "target": None, "trusted": False}
    med, target = float(n["median"]), float(n.get("target") or 0.0)
    out = {"median": med, "target": target, "trusted": bool(med <= NOISE_TRUSTED or (target > 0 and med <= target))}
    if n.get("p90") is not None:
        out["p90"] = n["p90"]
    if n.get("raysForTarget"):
        out["raysForTarget"] = n["raysForTarget"]
    return out


def _hotspots(det: dict, n: int = 5) -> list[dict]:
    ue, ve = det.get("uExtentMm"), det.get("vExtentMm")
    out = []
    for h in (det.get("hotspots") or [])[:n]:
        item = {"u": h["u"], "v": h["v"], "ratio": h["ratio"]}
        if ue is not None and ve is not None:
            item["uMm"], item["vMm"] = _r(h["u"] * ue, 2), _r(h["v"] * ve, 2)  # from the map's (u=0, v=0) corner
        if h.get("world") is not None:
            item["worldMm"] = h["world"]
        out.append(item)
    return out


def loss_block(res: dict, dets: list[dict]) -> dict:
    """The loss budget of a ``state_result``: exit, absorbed (top parts + rollup), escaped, errors; handles pass-through exits."""
    loss = res.get("loss", [])
    exit_items = [x for x in loss if x["kind"] == "exit"]
    goes_on = any(d["kind"] == "receiver" or d["through"] for d in dets)
    pass_through = not exit_items and goes_on
    if exit_items:
        exit_frac = float(exit_items[0]["fraction"])
    else:  # no 'exit' item: take the detectors' own efficiency (the light that passed the exit surface, which also carries on)
        exit_frac = float(sum(d["efficiency"] for d in dets if d["kind"] == "exit"))
    absorbed = sorted((x for x in loss if x["kind"] == "absorbed"), key=lambda x: -x["fraction"])
    parts = [
        {"name": x["name"], "path": x.get("path"), "fraction": _r(x["fraction"], 5), "volume": _r(x.get("volume", 0), 5), "surface": _r(x.get("surface", 0), 5)}
        for x in absorbed[:TOP_PARTS]
    ]
    rest = absorbed[TOP_PARTS:]
    if rest:
        parts.append(
            {
                "name": f"other ({len(rest)} parts)",
                "path": None,
                "fraction": _r(sum(x["fraction"] for x in rest), 5),
                "volume": _r(sum(x.get("volume", 0) for x in rest), 5),
                "surface": _r(sum(x.get("surface", 0) for x in rest), 5),
            }
        )
    return {
        "exit": _r(exit_frac, 5),
        "absorbedTotal": _r(sum(x["fraction"] for x in absorbed), 5),
        "escaped": _r(sum(x["fraction"] for x in loss if x["kind"] == "escaped"), 5),
        "errors": _r(sum(abs(x["fraction"]) for x in loss if x["kind"] == "error"), 5),
        "passThrough": pass_through,
        "parts": parts,
    }


def build_digest(data, run: dict, res: dict, detector: int | None = None, *, extra_warnings: list[str] | None = None) -> dict:
    """Digest of one state of a run. ``res`` is ``data.state_result(state, ..., with_led_maps=False)``."""
    st = settings_of(run)
    all_dets = res["detectors"]
    sel = [(i, d) for i, d in enumerate(all_dets) if detector is None or i == detector]
    dets_out = []
    notes: list[str] = []
    for i, d in sel:
        stats = d.get("stats") or {}
        col = d.get("color")
        dets_out.append(
            {
                "index": i,
                "name": d["name"],
                "kind": d["kind"],
                "through": bool(d["through"]),
                "efficiency": d["efficiency"],
                "exitLm": d["exitLm"],
                "uniformity": {"minOverMax": stats.get("minOverMax"), "cv": stats.get("cv"), "meanLuminance": stats.get("mean"), "unit": d.get("unit")},
                "color": {"cct": col["cct"], "maxDuv": col["maxDuv"]} if col else None,
                "noise": _noise_block(d),
                "hotspots": _hotspots(d),
            }
        )
    loss = loss_block(res, all_dets)
    emitted = res["emitted"]["lm"]
    verification = add_views(data, res, dets_out)  # adds views / exitance / angular to every detector entry; failures are reported as a check, never raised
    if loss["passThrough"]:
        notes.append(
            "The exit surface lets light go on (pass-through) or only receivers are present: light that crosses it is not an outcome of the rays, "
            "so it is also counted in escaped/absorbed below; the 'exit' number is the detector efficiency and is NOT part of the loss budget sum."
        )
    elif any(d["kind"] == "receiver" or d["through"] for d in all_dets):
        notes.append("A receiver or pass-through detector is present: light that arrives on it continues and is also counted in later outcomes.")
    for d in dets_out:
        n = d["noise"]
        if not n["trusted"]:
            if n["median"] is None:
                notes.append(f"Detector {d['index']} ({d['name']}) has no noise estimate; treat its map statistics with care.")
            else:
                msg = f"Detector {d['index']} ({d['name']}): map noise {_pct(n['median'])} is high; uniformity, hotspots and colour are not reliable"
                if n.get("raysForTarget"):
                    msg += f" (about {n['raysForTarget']:,} rays per channel would reach the target)"
                notes.append(msg + ".")
        if d["kind"] == "receiver":
            notes.append(f"Detector {d['index']} ({d['name']}) is a receiver: its efficiency is the light arriving on it, not light leaving the part.")
        if d["efficiency"] == 0 and emitted > 0 and d["kind"] == "exit":
            notes.append(f"No light reached detector {d['index']} ({d['name']}) in this state.")
    if loss["errors"] and loss["errors"] > 1e-4:
        notes.append(f"Tracing-error rows (mesh leaks, bounce limit, medium tracking) hold {_pct(loss['errors'], 2)} of the light; check the mesh or raise the bounce limit.")
    if any(x["kind"] == "noise" for x in res["loss"]):
        notes.append("A 'roulette noise' row is present: Russian roulette adds a small net statistical offset; more rays shrink it.")
    if abs(res.get("lossSum", 1.0) - 1.0) > 0.01 and not loss["passThrough"]:
        notes.append(f"The loss rows sum to {_pct(res.get('lossSum', 0.0))}, not 100 %.")
    if not run.get("hasAnalysis"):
        notes.append("The run was made without analysis data: face-level tools (attribution, hit maps) are unavailable until it is run again with analysis on.")
    if st.get("one_channel_per_led"):
        notes.append("Quick-look run (one channel per LED): colour and absolute luminance are not representative.")
    if st.get("target_noise") and run.get("raysTraced") and int(run["raysTraced"]) < int(st["rays"]):
        notes.append(f"The run stopped early at its noise target after {int(run['raysTraced']):,} of {int(st['rays']):,} rays per channel.")
    warnings = list(dict.fromkeys([*data.scene.get("warnings", []), *(run.get("warnings") or []), *(extra_warnings or [])]))
    checks = build_checks(data, run, res, dets_out, loss, verification)
    return {
        "runId": run["id"],
        "name": run.get("name"),
        "revisionId": run["revisionId"],
        "variantId": run.get("variantId"),
        "state": res["state"],
        "settings": {
            "rays": st["rays"],
            "raysTraced": run.get("raysTraced"),
            "solver": run.get("solver") or st["solver"],
            "seed": st["seed"],
            "max_bounces": st["max_bounces"],
            "target_noise": st["target_noise"],
            "analysis": bool(st["analysis"]),
        },
        "emittedLm": emitted,
        "hasAnalysis": bool(run.get("hasAnalysis")),
        "detectors": dets_out,
        "loss": loss,
        "notes": notes,
        "warnings": warnings,
        "checks": checks,
        "nextChecks": next_checks(checks, dets_out, st, run),
    }


# -- verification layer ---------------------------------------------------------------------------------------------
STANDARD_CONES = (10.0, 15.0, 20.0, 30.0, 45.0, 60.0)
CONE_RATIO_WARN = 2.0  # mean luminance may change by this factor between the smallest and the largest cone before the result is "cone dependent"
UNIFORMITY_SPREAD_WARN = 0.25  # ... or min/max may move by this much (absolute) across cones
HOTSPOT_NOISE = 0.20  # a hotspot pixel with more relative noise than this is not a trustworthy hotspot
LED_FLUX_UNCERTAINTY = 0.40
ERR_PASS, ERR_WARN = 1e-4, 5e-3  # tracing-error fraction of the light
ACCOUNTING_WARN, ACCOUNTING_FAIL = 1e-4, 1e-2


def _sig(x: Any, nd: int = 4):
    """Round to ``nd`` significant digits (None passes through)."""
    if x is None:
        return None
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return x if math.isfinite(x) else None
    return round(x, nd - 1 - int(math.floor(math.log10(abs(x)))))


def cone_angles(rng: list[float] | None, traced: float) -> list[float]:
    """The cone half angles to report: the standard ones inside the detector's cone range, plus the traced one."""
    out = {round(float(traced), 3)}
    if rng:
        lo, hi = float(rng[0]), float(rng[1])
        out |= {c for c in STANDARD_CONES if lo - 1e-9 <= c <= hi + 1e-9}
    return sorted(out)


def _angular_summary(dirh: np.ndarray) -> dict | None:
    """Peak / centroid polar angle, half-intensity angle and light shares from the stored polar histogram (``dirh``, lm per bin, from the normal)."""
    flux = np.asarray(dirh, dtype=float)[:, 1]
    tot = float(flux.sum())
    n = len(flux)
    if n < 3 or not np.isfinite(tot) or tot <= 0:
        return None
    edges = np.linspace(0.0, 90.0, n + 1)
    centres = 0.5 * (edges[:-1] + edges[1:])
    omega = 2.0 * np.pi * (np.cos(np.radians(edges[:-1])) - np.cos(np.radians(edges[1:])))
    inten = flux / omega
    sm = np.convolve(np.pad(inten, 1, mode="edge"), np.ones(3) / 3.0, mode="valid")  # 3-bin smoothing: the first bins hold few rays
    ip = int(np.argmax(sm))
    half = None
    for j in range(ip, n - 1):
        if sm[j + 1] <= 0.5 * sm[ip]:
            f = (sm[j] - 0.5 * sm[ip]) / max(sm[j] - sm[j + 1], 1e-30)
            half = float(centres[j] + f * (centres[j + 1] - centres[j]))
            break
    cum = np.concatenate([[0.0], np.cumsum(flux)]) / tot

    def within(a: float) -> float:
        return float(np.interp(a, edges, cum))

    return {
        "peakDeg": _sig(centres[ip], 3),
        "centroidDeg": _sig(float((centres * flux).sum() / tot), 3),
        "halfIntensityDeg": _sig(half, 3),  # angle from the normal where the intensity has fallen to half the peak (None: never within 90 deg)
        "fwhmDeg": _sig(2.0 * half, 3) if (half is not None and centres[ip] <= 2.0 * (edges[1] - edges[0])) else None,  # full width when the peak is on the normal
        "shareWithin30": _sig(within(30.0)),
        "shareWithin60": _sig(within(60.0)),
        "note": "polar angle from the surface normal, all exit light",
    }


def add_views(data, res: dict, dets_out: list[dict]) -> dict:
    """Add ``views`` (several viewing cones, no new trace), ``exitance`` and ``angular`` to every detector entry of the digest.

    Uses the run's own machinery: ``RunData.detector_maps`` with ``cone_deg`` (``cone_at``: the angle rings tallied during the run), the same
    ROI mask, smoothing and statistics as the main result. Returns {detector index: {"hotspotNoisy": n, "hotspotsChecked": n}} and
    ``{"error": text}`` if it could not be computed (the entries then simply have no views).
    """
    from .results import DEFAULT_ANALYSIS, _smooth

    info: dict = {}
    try:
        comb = data.combine(res["state"]["id"])
    except Exception as exc:  # pragma: no cover - defensive
        return {"error": f"{type(exc).__name__}: {exc}"}
    an0 = dict(DEFAULT_ANALYSIS)
    for d in dets_out:
        k = d["index"]
        full = res["detectors"][k]
        try:
            det = data.scene["detectors"][k]
            traced = float(det["cone_deg"])
            rng = full.get("coneRange")
            views = []
            hot_noisy, hot_total = 0, 0
            for c in cone_angles(rng, traced):
                an = {**an0, "cone_deg": c}
                maps = data.detector_maps(comb, k, an)
                area = maps["area"]
                mask = data.roi_mask(area, an)
                sm = _smooth(maps["lum"], area > 0, float(an["smooth_px"]))
                vals = sm[mask]
                v: dict = {"coneDeg": _sig(maps["coneDeg"], 3)}
                if vals.size and vals.mean() > 0:
                    mean, mx, mn = float(vals.mean()), float(vals.max()), float(vals.min())
                    v.update({"meanLuminance": _sig(mean), "minOverMax": _sig(mn / mx if mx > 0 else 0.0), "cv": _sig(float(vals.std() / mean))})
                else:
                    v.update({"meanLuminance": 0.0, "minOverMax": None, "cv": None})
                cone_lm = float(maps["cone"][..., 1].sum())
                v["fluxInConeLm"] = _sig(cone_lm)
                v["shareOfExitLight"] = _sig(cone_lm / full["exitLm"]) if full["exitLm"] > 0 else None
                if maps["noise"] is not None and mask.any():
                    v["noiseMedian"] = _sig(float(np.median(maps["noise"][mask])), 3)
                if abs(c - traced) < 1e-6:
                    v["traced"] = True
                    if maps["noise"] is not None:  # hotspots sit in the traced-cone map: is their pixel noisy?
                        nv, nu = area.shape
                        nz = maps["noise"]
                        for h in full.get("hotspots") or []:
                            x, y = min(nu - 1, int(h["u"] * nu)), min(nv - 1, int(h["v"] * nv))
                            local = float(nz[max(0, y - 1) : y + 2, max(0, x - 1) : x + 2].mean())
                            hot_total += 1
                            hot_noisy += local > HOTSPOT_NOISE
                views.append(v)
            d["views"] = views
            if hot_total:
                info[k] = {"hotspotNoisy": int(hot_noisy), "hotspotsChecked": int(hot_total)}
            # exitance: all directions
            maps = data.detector_maps(comb, k, an0)
            area = maps["area"]
            mask = data.roi_mask(area, an0)
            se = _smooth(maps["exitance"], area > 0, float(an0["smooth_px"]))[mask]
            d["exitance"] = {
                "exitLm": full["exitLm"],
                "meanLmPerM2": _sig(float(se.mean())) if se.size else None,
                "minOverMax": _sig(float(se.min() / se.max())) if se.size and se.max() > 0 else None,
                "unit": "lx" if d["kind"] == "receiver" else "lm/m2",
            }
            d["angular"] = _angular_summary(comb["dirh"][k])
            if d["kind"] == "receiver":
                d["apparentLuminanceToViewer"] = {"coneDeg": _sig(traced, 3), "meanLuminance": next((v["meanLuminance"] for v in views if v.get("traced")), None), "unit": "cd/m2", "note": "luminance toward the viewing direction (see views for other cones)"}
        except Exception as exc:
            d["views"] = None
            info.setdefault("errors", []).append(f"detector {k}: {type(exc).__name__}: {exc}")
    return info


def _check(cid: str, status: str, message: str, detail: Any = None) -> dict:
    c = {"id": cid, "status": status, "message": message}
    if detail is not None:
        c["detail"] = detail
    return c


def _tag_arrays(run: dict) -> tuple[np.ndarray, np.ndarray] | None:
    """(face -> body index, face -> group index or -1) from the analysis file; reads only those two arrays."""
    from . import store
    from .analysis import ANALYSIS_FILE

    path = store.run_dir(run["revisionId"], run["id"]) / ANALYSIS_FILE
    if not path.exists():
        return None
    with np.load(path) as z:
        return np.asarray(z["gface_body"]), np.asarray(z["gface_group"])


def _led_estimates(run: dict, data) -> tuple[list[str], list[str]]:
    """(estimated entries used, all entries used) among the LED library entries the run's channels came from."""
    from . import store

    rdir = store.run_dir(run["revisionId"], run["id"])
    setup = store.read_json(rdir / "setup.json") or run.get("setup") or {}
    lib = (store.read_json(rdir / "library.json") or {}).get("leds") or {}
    used_ids = {ch["led_id"] for ch in data.scene.get("channels", [])}
    est, used = [], []
    for led in setup.get("leds", []):
        if led.get("id") not in used_ids:
            continue
        mid = led.get("model")
        entry = lib.get(mid) or {}
        label = entry.get("name") or mid
        if label in used:
            continue
        used.append(label)
        text = " ".join(str(entry.get(k, "")) for k in ("notes", "description", "source"))
        for ch in entry.get("channels", []) or []:
            text += " " + str(ch.get("notes", ""))
        if "estimated" in text.lower() or str(mid).endswith("_generic") or str(entry.get("name", "")).lower().startswith("generic"):
            est.append(label)
    return est, used


def build_checks(data, run: dict, res: dict, dets_out: list[dict], loss: dict, verification: dict) -> list[dict]:
    """The automatic verification checklist: [{id, status: pass|warn|fail, message, detail?}]."""
    checks: list[dict] = []
    # 1. loss budget
    acc = run.get("maxAccountingError")
    loss_sum = float(res.get("lossSum", 0.0))
    detail = {"lossSum": _sig(loss_sum, 5), "maxAccountingError": _sig(acc, 3)}
    if loss["passThrough"]:
        status = "pass"
        msg = "Pass-through / receiver-only run: the loss rows are not expected to sum to 100 % (the exit is counted by the detector, not as an outcome)."
        detail["lossSum"] = None
    elif abs(loss_sum - 1.0) <= 0.01:
        status, msg = "pass", f"Loss rows (exit + absorbed + escaped + errors) sum to {_pct(loss_sum, 2)}."
    elif abs(loss_sum - 1.0) <= 0.03:
        status, msg = "warn", f"Loss rows sum to {_pct(loss_sum, 2)}, not 100 %."
    else:
        status, msg = "fail", f"Loss rows sum to {_pct(loss_sum, 2)}: energy is not conserved, do not trust the budget."
    if acc is not None:
        if acc > ACCOUNTING_FAIL:
            status, msg = "fail", msg + f" Per-channel accounting error up to {acc:.2g}."
        elif acc > ACCOUNTING_WARN and status == "pass":
            status, msg = "warn", msg + f" Per-channel accounting error up to {acc:.2g}."
    checks.append(_check("loss_budget_sums_to_100", status, msg, detail))
    # 2. mesh errors
    err_rows = [{"name": x["name"], "fraction": _sig(x["fraction"])} for x in res["loss"] if x["kind"] == "error"]
    err = loss["errors"] or 0.0
    if err <= ERR_PASS:
        checks.append(_check("mesh_errors_near_zero", "pass", f"Leaked / bounce-limit / medium-tracking rows hold {_pct(err, 3)} of the light."))
    else:
        s = "warn" if err <= ERR_WARN else "fail"
        checks.append(_check("mesh_errors_near_zero", s, f"Tracing-error rows hold {_pct(err, 2)} of the light (mesh holes, bounce limit or medium tracking).", err_rows))
    # 3. noise
    bad = []
    for d in dets_out:
        n = d["noise"]
        if not n["trusted"]:
            bad.append({"detector": d["index"], "name": d["name"], "median": _sig(n["median"], 3), "target": n.get("target"), "raysForTarget": n.get("raysForTarget")})
    rays = res.get("rays")
    if not bad:
        med = max((d["noise"]["median"] or 0.0 for d in dets_out), default=0.0)
        checks.append(_check("noise_ok", "pass", f"Map noise is at or below the trusted level on every detector (worst median {_pct(med)})."))
    else:
        parts = []
        for b in bad:
            if b["median"] is None:
                parts.append(f"detector {b['detector']} has no noise estimate")
            else:
                parts.append(f"detector {b['detector']} median noise {_pct(b['median'])}" + (f", about {b['raysForTarget']:,} rays per channel needed for the {_pct(b['target'])} target (now {rays:,})" if b["raysForTarget"] and rays else ""))
        checks.append(_check("noise_ok", "warn", "Noisy maps: " + "; ".join(parts) + ". Uniformity, hotspots and colour are not reliable.", bad))
    # 4. pass-through
    recv = [d["index"] for d in dets_out if d["kind"] == "receiver" or d["through"]]
    if loss["passThrough"] or recv:
        checks.append(_check("pass_through_double_count", "pass", "Info: receivers / pass-through detectors let the light go on, so light counted on them is also counted in later outcomes (absorbed / escaped / exit). Do not add their lumens to the loss budget.", {"detectors": recv}))
    else:
        checks.append(_check("pass_through_double_count", "pass", "No receiver or pass-through detector: the loss budget has no double counting."))
    # 5. analysis
    if run.get("hasAnalysis"):
        checks.append(_check("analysis_available", "pass", "Analysis data (ray log) is available: attribution, hit maps and tag coverage can be queried."))
    else:
        checks.append(_check("analysis_available", "warn", "No analysis data: where the light comes from / goes to cannot be checked. Run again with analysis on."))
    # 6. tag coverage
    checks.append(_tag_coverage_check(data, run, res, loss))
    # 7. LED library
    try:
        est, used = _led_estimates(run, data)
    except Exception:
        est, used = [], []
    if est:
        checks.append(_check("led_library_estimates", "warn", f"{len(est)} of {len(used)} LED entries are estimates from datasheets or generic models (flux uncertainty about +/-{LED_FLUX_UNCERTAINTY * 100:.0f} %): absolute lumens and luminance are indicative; relative results (efficiency, uniformity) are more reliable.", est[:6]))
    else:
        checks.append(_check("led_library_estimates", "pass", "The LED entries used are not marked as estimates." if used else "No LED entry information available."))
    # 8. cone sensitivity
    sens, worst = [], None
    for d in dets_out:
        v = [x for x in (d.get("views") or []) if x.get("meanLuminance")]
        if len(v) < 2:
            continue
        lum = [x["meanLuminance"] for x in v]
        ratio = max(lum) / min(lum)
        mm = [x["minOverMax"] for x in v if x.get("minOverMax") is not None]
        spread = (max(mm) - min(mm)) if mm else 0.0
        item = {"detector": d["index"], "luminanceRatio": _sig(ratio, 3), "minOverMaxRange": [_sig(min(mm), 3), _sig(max(mm), 3)] if mm else None, "coneRangeDeg": [v[0]["coneDeg"], v[-1]["coneDeg"]]}
        if ratio > CONE_RATIO_WARN or spread > UNIFORMITY_SPREAD_WARN:
            sens.append(item)
        worst = max(worst or 0.0, ratio)
    if sens:
        checks.append(_check("cone_sensitivity", "warn", "The result depends on the viewing cone: " + "; ".join(f"detector {s['detector']} mean luminance changes {s['luminanceRatio']}x and min/max moves between {s['minOverMaxRange'][0]} and {s['minOverMaxRange'][1]} across {s['coneRangeDeg'][0]}-{s['coneRangeDeg'][1]} deg" for s in sens if s["minOverMaxRange"]) + ". State the cone with any luminance or uniformity number.", sens))
    elif worst is not None:
        checks.append(_check("cone_sensitivity", "pass", f"Mean luminance and uniformity are stable across the available viewing cones (luminance changes at most {worst:.2f}x)."))
    else:
        checks.append(_check("cone_sensitivity", "pass", "Only the traced cone is available for this run, so cone sensitivity could not be tested."))
    # 9. hotspots
    noisy = {k: v for k, v in verification.items() if isinstance(k, int) and v["hotspotNoisy"]}
    if noisy:
        n_bad = sum(v["hotspotNoisy"] for v in noisy.values())
        n_all = sum(v["hotspotsChecked"] for v in verification.values() if isinstance(v, dict) and "hotspotsChecked" in v)
        checks.append(_check("small_sample_hotspots", "warn", f"{n_bad} of {n_all} hotspots sit in pixels with more than {_pct(HOTSPOT_NOISE, 0)} noise: they may be statistical spikes, not real hot spots.", {"detectors": sorted(noisy)}))
    else:
        checks.append(_check("small_sample_hotspots", "pass", "No hotspot sits in a noisy pixel." if any(isinstance(k, int) for k in verification) else "No hotspots to check."))
    if verification.get("error") or verification.get("errors"):
        checks.append(_check("views_computed", "warn", "The multi-cone views could not be computed for every detector.", verification.get("errors") or [verification["error"]]))
    return checks


def _tag_coverage_check(data, run: dict, res: dict, loss: dict) -> dict:
    if not run.get("hasAnalysis"):
        return _check("tag_coverage", "warn", "Tag coverage was not checked: the run has no analysis data.")
    try:
        arrs = _tag_arrays(run)
    except Exception as exc:
        return _check("tag_coverage", "warn", f"Tag coverage could not be read ({type(exc).__name__}).")
    if arrs is None:
        return _check("tag_coverage", "warn", "Tag coverage was not checked: the analysis file is missing.")
    gb, gg = arrs
    tagged_body = {int(b) for b in np.unique(gb[gg >= 0])}
    if not tagged_body:
        return _check("tag_coverage", "warn", "No face is tagged in this run: comes-from / goes-to attribution is not available.")
    bodies = data.scene["bodies"]
    absorbed = {x.get("path"): float(x["fraction"]) for x in res["loss"] if x["kind"] == "absorbed"}
    tot_abs = sum(absorbed.values())
    untagged = [b for b in bodies if int(b["index"]) not in tagged_body]
    untagged_abs = sum(absorbed.get(b["path"], 0.0) for b in untagged)
    transp = list(dict.fromkeys(b["name"] for b in untagged if b.get("transparent")))
    share = untagged_abs / tot_abs if tot_abs > 0 else 0.0
    detail = {"untaggedBodies": len(untagged), "absorbedShareOnUntagged": _sig(share, 3), "transparentUntagged": transp[:5]}
    if share > 0.25 or transp:
        why = []
        if share > 0.25:
            why.append(f"{_pct(share, 0)} of the absorbed light lands on parts without a tagged face")
        if transp:
            why.append(f"transparent part(s) without a tagged face ({', '.join(transp[:3])}): light that crosses them is invisible to attribution")
        return _check("tag_coverage", "warn", "; ".join(why).capitalize() + ".", detail)
    return _check("tag_coverage", "pass", f"Tagged faces cover the parts that absorb light ({_pct(1 - share, 0)} of the absorbed light is on tagged parts).", detail)


def next_checks(checks: list[dict], dets_out: list[dict], st: dict, run: dict) -> list[str]:
    """2-5 plain suggestions of what to verify next, derived from the warn / fail checks."""
    by = {c["id"]: c for c in checks}
    out: list[str] = []

    def bad(cid: str) -> bool:
        return cid in by and by[cid]["status"] != "pass"

    if bad("loss_budget_sums_to_100") or bad("mesh_errors_near_zero"):
        out.append("Fix the geometry first: look for mesh holes or a bounce limit being hit (raise max_bounces, check the optical mesh) and rerun; the budget is not trustworthy until the error rows are near zero.")
    if bad("noise_ok"):
        need = [b["raysForTarget"] for b in by["noise_ok"].get("detail") or [] if b.get("raysForTarget")]
        rays = int(st.get("rays") or 0)
        if need and rays and max(need) > 20 * rays:
            out.append(f"The noise target needs about {max(need):,} rays per channel ({max(need) / rays:.0f}x the current): instead use a coarser detector map, a larger noise target, or only trust the averaged numbers (efficiency, mean luminance) and not per-pixel ones.")
        elif need and rays:
            out.append(f"Rerun with about {max(2, math.ceil(max(need) / rays))}x the rays (about {max(need):,} per channel) before reading uniformity, hotspots or colour; or set a noise target.")
        else:
            out.append("Rerun with 4x the rays (or a noise target) before reading uniformity, hotspots or colour.")
    if bad("cone_sensitivity"):
        sens = by["cone_sensitivity"].get("detail") or []
        d0 = next((d for d in dets_out if sens and d["index"] == sens[0]["detector"]), None)
        cone = None
        if d0 and d0.get("views"):
            vs = [v for v in d0["views"] if v.get("minOverMax") is not None]
            if vs:
                cone = min(vs, key=lambda v: abs(v["coneDeg"] - 15.0))["coneDeg"]
        out.append(f"Look at luminance and uniformity at {cone or 15:g} deg and at the cone the customer will actually view from: the numbers change with the cone, so quote the cone with them.")
    if bad("small_sample_hotspots"):
        out.append("Do not act on the reported hotspots yet: rerun with more rays and see whether they stay in the same place.")
    if bad("tag_coverage"):
        out.append("Tag the faces of the untagged (especially transparent) parts and rerun, so attribution can show where light is lost or leaves.")
    if bad("analysis_available"):
        out.append("Run again with the analysis on to enable attribution and hit maps.")
    if bad("led_library_estimates"):
        out.append("Treat absolute lumens as +/-40 %: replace the estimated LED entries with measured data (or scale the LEDs to the bin you will buy) before signing off absolute values.")
    if not out:
        out.append("All automatic checks pass: compare against another variant with compare-summary to see which differences are real.")
        out.append("Confirm the result at the viewing cone that matters (the views list gives 10-60 deg) before reporting it.")
    return out[:5]


# -- cost estimate ------------------------------------------------------------------------------------------------
def pick_timing_run(runs: list[dict], solver: str) -> dict | None:
    """The best earlier run to extrapolate from: same solver, finished, timed; prefers big runs (small ones are dominated by set-up time), then recent."""
    ok = [
        r
        for r in runs
        if r.get("status") == "ready" and (r.get("timing") or {}).get("raysPerSecond") and (r.get("solver") or (r.get("settings") or {}).get("solver") or "cpu") == solver
    ]
    if not ok:
        return None
    big = [r for r in ok if (r["timing"].get("raysTotal") or 0) >= 1_000_000]
    pool = big or ok
    return max(pool, key=lambda r: r.get("created", 0))


def estimate_seconds(settings: dict, channels: int, basis: dict | None) -> dict:
    solver = str(settings.get("solver") or "cpu")
    rays = int(settings["rays"])
    total = rays * channels
    analysis = bool(settings.get("analysis", True))
    notes = []
    if basis:
        rps = float(basis["timing"]["raysPerSecond"])
        basis_analysis = bool((basis.get("settings") or {}).get("analysis", True))
        if solver == "cpu" and analysis != basis_analysis:
            rps = rps / ANALYSIS_CPU_FACTOR if analysis else rps * ANALYSIS_CPU_FACTOR
            notes.append("rate adjusted for the analysis setting (CPU is about 40 % slower with it on)")
        confidence = "measured"
    else:
        rps = float(DEFAULT_RAYS_PER_SECOND.get(solver, DEFAULT_RAYS_PER_SECOND["cpu"]))
        confidence = "default"
        notes.append("no earlier timed run on this solver: conservative default rate")
    extra = 0
    if analysis and solver == "cpu" and float(settings.get("target_noise") or 0) > 0:
        extra = min(rays, int(settings.get("analysis_rays") or 0)) * channels  # the extra analysis pass of a CPU run with a noise target
        total_work = total + extra
    else:
        total_work = total
    seconds = total_work / max(rps, 1.0)
    if float(settings.get("target_noise") or 0) > 0:
        notes.append("rays is a maximum (the run stops at its noise target), so seconds is an upper bound")
    return {
        "seconds": round(seconds, 1),
        "rays": rays,
        "channels": channels,
        "raysTotal": total,
        "raysPerSecond": round(rps),
        "basedOnRun": basis["id"] if basis else None,
        "confidence": confidence,
        "upperBound": float(settings.get("target_noise") or 0) > 0,
        "notes": notes,
    }


# -- noise-aware compare ------------------------------------------------------------------------------------------
def _rel_se_fraction(p: float, n_rays: int) -> float:
    """Relative standard error of a fraction p of the emitted light estimated from n_rays rays (binomial, inflated for weighted rays)."""
    if p <= 0 or n_rays <= 0:
        return 0.0
    return VARIANCE_INFLATION * math.sqrt(max(1.0 - p, 0.0) / (p * n_rays))


def judge(name: str, a: float | None, b: float | None, se_abs: float, unit: str = "", *, floor_abs: float = 0.0) -> dict:
    """{a,b,delta,relDelta,significant,reason} for one metric given the standard error of the difference."""
    if a is None or b is None:
        return {"a": a, "b": b, "delta": None, "relDelta": None, "significant": False, "reason": "not available in both runs"}
    delta = b - a
    rel = delta / a if a else None
    se = max(se_abs, floor_abs)
    sig = bool(abs(delta) > Z_SIGNIFICANT * se) if se > 0 else bool(delta != 0)
    reason = (
        f"|delta| {abs(delta):.4g}{unit} is {'above' if sig else 'within'} {Z_SIGNIFICANT:g} x the noise (standard error of the difference {se:.3g}{unit})"
        if se > 0
        else "no noise estimate; any difference is reported as real"
    )
    return {"a": _r(a, 6), "b": _r(b, 6), "delta": _r(delta, 6), "relDelta": _r(rel, 4), "significant": sig, "reason": reason}


def compare_summary(
    run_a: dict,
    run_b: dict,
    data_a,
    data_b,
    res_a: dict,
    res_b: dict,
    detector: int = 0,
) -> dict:
    """Which differences between run A and run B (``b - a``) are real and which are Monte Carlo noise.

    Significance rule (z = 3, i.e. |delta| must exceed 3 standard errors of the difference):

    * efficiency, mean luminance, each loss row (fractions p of the emitted light): binomial standard error from the rays traced,
      ``se = 1.5 * sqrt(p (1 - p) / N)`` with ``N = rays per channel x driven channels`` (the 1.5 covers roulette/weighted rays);
      se of the difference = sqrt(se_a^2 + se_b^2). For mean luminance the relative error is that of the exit efficiency.
    * uniformity (min/max) and cv: use the median per-pixel relative map noise ``n`` of each run (``mapNoise`` /
      ``detector.noise.median``): se = sqrt(2) * n * value for min/max (a ratio of two noisy pixels); se(cv) = sqrt(n_a^2 + n_b^2) / 2.
      Without a noise estimate any difference is reported as real.
    * CCT: colour is noisier than luminance (one wavelength per ray): relative se = max(1 %, 5 x the efficiency relative se).
    """
    da, db = res_a["detectors"][detector], res_b["detectors"][detector]
    na_rays = int(res_a.get("rays") or 0) * driven_channels(data_a, res_a["state"]["id"])
    nb_rays = int(res_b.get("rays") or 0) * driven_channels(data_b, res_b["state"]["id"])

    def se_frac(pa: float, pb: float) -> float:
        sa = _rel_se_fraction(pa, na_rays) * pa
        sb = _rel_se_fraction(pb, nb_rays) * pb
        return math.hypot(sa, sb)

    ea, eb = float(da["efficiency"]), float(db["efficiency"])
    metrics: dict[str, dict] = {}
    metrics["efficiency"] = judge("efficiency", ea, eb, se_frac(ea, eb))
    sa_, sb_ = da.get("stats") or {}, db.get("stats") or {}
    rel_a, rel_b = _rel_se_fraction(ea, na_rays), _rel_se_fraction(eb, nb_rays)
    ma, mb = sa_.get("mean"), sb_.get("mean")
    if ma is not None and mb is not None:
        metrics["meanLuminance"] = judge("meanLuminance", ma, mb, math.hypot(rel_a * ma, rel_b * mb))
        metrics["meanLuminance"]["unit"] = da.get("unit")
    na, nb = (da.get("noise") or {}).get("median"), (db.get("noise") or {}).get("median")
    if sa_.get("minOverMax") is not None and sb_.get("minOverMax") is not None:
        if na is None or nb is None:
            se_u = 0.0
        else:
            se_u = math.sqrt(2.0) * math.hypot(na * sa_["minOverMax"], nb * sb_["minOverMax"])
        metrics["uniformity"] = judge("uniformity", sa_["minOverMax"], sb_["minOverMax"], se_u)
        se_cv = 0.0 if (na is None or nb is None) else math.hypot(na, nb) / 2.0
        metrics["cv"] = judge("cv", sa_.get("cv"), sb_.get("cv"), se_cv)
    ca, cb = (da.get("color") or {}).get("cct"), (db.get("color") or {}).get("cct")
    if ca and cb:
        rel = max(0.01, 5.0 * math.hypot(rel_a, rel_b))
        metrics["cct"] = judge("cct", ca, cb, rel * (ca + cb) / 2.0, " K")

    # loss rows by path (name when there is no path)
    def rows(res: dict) -> dict[str, dict]:
        out = {}
        for x in res["loss"]:
            if x["kind"] == "exit":
                continue
            out[x.get("path") or x["name"]] = x
        return out

    ra, rb = rows(res_a), rows(res_b)
    loss_rows = []
    for key in sorted(set(ra) | set(rb), key=lambda k: -max(abs((ra.get(k) or {}).get("fraction", 0)), abs((rb.get(k) or {}).get("fraction", 0)))):
        pa, pb = float((ra.get(key) or {}).get("fraction", 0.0)), float((rb.get(key) or {}).get("fraction", 0.0))
        if max(abs(pa), abs(pb)) < 1e-3:
            continue
        item = {"name": (rb.get(key) or ra.get(key))["name"], "path": (rb.get(key) or ra.get(key)).get("path"), "kind": (rb.get(key) or ra.get(key))["kind"]}
        item.update(judge(key, pa, pb, se_frac(max(pa, 0.0), max(pb, 0.0))))
        loss_rows.append(item)
        if len(loss_rows) >= 25:
            break

    # plain-language verdict
    verdict: list[str] = []
    warn: list[str] = []
    if res_a["state"]["id"] != res_b["state"]["id"]:
        warn.append(f"The runs are compared at different states ({res_a['state']['name']} vs {res_b['state']['name']}).")
    if abs(res_a["emitted"]["lm"] - res_b["emitted"]["lm"]) > 0.02 * max(res_a["emitted"]["lm"], 1e-9):
        warn.append(f"Emitted flux differs ({res_a['emitted']['lm']} lm vs {res_b['emitted']['lm']} lm): absolute luminance and lumens are not directly comparable, efficiency is.")
    for lbl, d in (("A", da), ("B", db)):
        n = d.get("noise")
        if n is None or float(n["median"]) > NOISE_TRUSTED:
            warn.append(f"Run {lbl} map noise is {'unknown' if n is None else _pct(float(n['median']))}: uniformity and colour comparisons are unreliable.")
    e = metrics["efficiency"]
    verdict.append(
        f"Efficiency {_pct(ea)} -> {_pct(eb)} ({(eb - ea) * 100:+.2f} points): "
        + ("a real change." if e["significant"] else "within noise, no evidence of a difference.")
    )
    for nm, label in (("meanLuminance", "Mean luminance"), ("uniformity", "Uniformity (min/max)"), ("cv", "Uniformity spread (cv)"), ("cct", "CCT")):
        m = metrics.get(nm)
        if m and m["delta"] is not None:
            verdict.append(f"{label} {m['a']:.4g} -> {m['b']:.4g}: " + ("real change." if m["significant"] else "within noise."))
    real_rows = [r for r in loss_rows if r["significant"]]
    for r in real_rows[:5]:
        verdict.append(f"Loss row '{r['name']}' {_pct(r['a'])} -> {_pct(r['b'])} ({r['delta'] * 100:+.2f} points): real.")
    if not any(m["significant"] for m in metrics.values()) and not real_rows:
        verdict.append("Nothing changed by more than run-to-run noise. Use more rays or a larger change before drawing conclusions.")
    verdict.extend(warn)

    def brief(run: dict, res: dict, d: dict) -> dict:
        return {"runId": run["id"], "name": run.get("name"), "revisionId": run["revisionId"], "variantId": run.get("variantId"), "state": res["state"], "emittedLm": res["emitted"]["lm"], "rays": res.get("rays"), "detector": d["name"]}

    return {
        "a": brief(run_a, res_a, da),
        "b": brief(run_b, res_b, db),
        "detector": detector,
        "metrics": metrics,
        "lossRows": loss_rows,
        "verdict": verdict,
        "rule": f"significant when |b - a| > {Z_SIGNIFICANT:g} x standard error (binomial from rays traced; map noise for uniformity)",
    }
