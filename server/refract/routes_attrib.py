"""Attribution routes: where the light of a body comes from / goes to, and which parts the analysis cannot see (untagged).

New routes only; the app helpers are imported inside the handlers (this module is included by ``app``).
"""

from __future__ import annotations

import fastapi
from fastapi import HTTPException

router = fastapi.APIRouter()


@router.get("/api/runs/{runid}/analysis/body")
def run_analysis_body(runid: str, path: str, state: str | None = None, top: int = 20) -> dict:
    from . import app as _app

    ra = _app._run_analysis(runid)
    try:
        return ra.body_report(_app._ana_state(ra, state), path, max(1, min(200, top)))
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0]))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/runs/{runid}/analysis/tag-coverage")
def run_analysis_tag_coverage(runid: str, state: str | None = None) -> dict:
    from . import app as _app

    ra = _app._run_analysis(runid)
    sid = _app._ana_state(ra, state)
    try:
        parts = {p["path"]: p for p in _app.run_parts(runid, sid)["parts"]}
    except HTTPException:
        parts = {}
    gb = ra.arr("gface_body")
    area = ra.arr("gface_area")
    tagged = ra.arr("gface_group") >= 0
    groups = [
        {"index": int(g["index"]), "name": g["name"], "auto": bool(g["auto"]), "faces": len(g["faces"]), "areaMm2": round(float(g["area"]), 3)}
        for g in ra.groups
    ]
    n_auto = sum(1 for g in groups if g["auto"])
    untagged = []
    for b in ra.meta["bodies"]:
        sel = gb == int(b["index"])
        if not sel.any() or tagged[sel].any():
            continue
        p = parts.get(b["path"]) or {}
        fin = p.get("finish") or {}
        mat = p.get("material") or {}
        untagged.append(
            {
                "path": b["path"], "name": b["name"], "areaMm2": round(float(area[sel].sum()), 3),
                "material": mat.get("name") or mat.get("id"), "finish": fin.get("name") or fin.get("id"),
                "transparent": bool(p.get("kind") == "volume"),
            }
        )
    untagged.sort(key=lambda r: (not r["transparent"], -r["areaMm2"]))
    advice: list[str] = []
    for u in untagged:
        if u["transparent"]:
            advice.append(
                f"'{u['name']}' is transparent and has no tagged face: light that crosses it is invisible to the analysis and is attributed to the tagged surface "
                f"before it. Tag its faces (Groups tab) and re-run to see light that crosses it."
            )
    others = [u for u in untagged if not u["transparent"]]
    if others:
        names = ", ".join(u["name"] for u in others[:5]) + (" ..." if len(others) > 5 else "")
        advice.append(f"{len(others)} non-transparent part(s) have no tagged face ({names}); their absorption is still reported per face, but they never appear as a source or destination.")
    if not groups:
        advice.append("No analysis groups exist in this run: comes-from/goes-to attribution is unavailable. Define groups or re-run with automatic tagging.")
    elif n_auto == 0:
        advice.append("This run only has user-defined groups (older runs disable the automatic groups when any group is defined; new runs add them). Re-run to refresh.")
    advice = list(dict.fromkeys(advice))  # (several instances of one part give one line)
    if not advice:
        advice.append("Every part has at least one tagged face.")
    return {"groups": groups, "untaggedParts": untagged, "advice": advice}
