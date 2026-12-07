"""AI design assistant, server side of the experiment workflow (sandbox variants, typed patches, plans, ledger).

The assistant (an MCP client) never edits the user's setup and never starts a run directly:

1. ``create_sandbox_variant`` copies the setup of a variant into an agent-owned variant (``variant["agent"] = True``).
2. ``patch_variant`` changes only agent-owned variants, with a short list of typed operations that are validated
   against the setup rules and a preflight scene build (nothing is saved when anything is invalid).
3. ``propose_plan`` validates a batch of experiments and stores it (status ``proposed``). Nothing runs.
4. ``approve_plan`` is the human confirmation step; ``run_plan`` executes only an approved plan, inside the caps below.
5. Every experiment of an executed plan is appended to the project's ledger (``<project>/agent/experiments.json``), and the
   assistant records its verdict there.

There is deliberately no delete operation here. Everything this module writes lives in the project folder (project.json,
setups/, agent/) except the run folders, which the normal run machinery creates under the revision, as for a run started in the UI.

Runs of a sandbox variant are traced on an existing revision's geometry (the ``revisionId`` of the plan) with the sandbox's
setup, snapshotted into the run like any other run. The run document carries ``variantId`` (the sandbox child variant) and
``agent: {planId, experimentId}``.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from . import store

# -- caps (enforced when a plan is proposed and again when it is run) -------------------------------------------------
MAX_RUNS_PER_PLAN = 12
MAX_TOTAL_RAYS_PER_PLAN = 400_000_000  # rays traced in all runs of a plan: runs x rays per channel x channels
MAX_EXPERIMENTS_PER_PLAN = 12
MAX_OPS_PER_PATCH = 40
MAX_RAYS_PER_CHANNEL = 50_000_000  # (the app's own limit for any run)
CAPS = {
    "maxRunsPerPlan": MAX_RUNS_PER_PLAN,
    "maxTotalRaysPerPlan": MAX_TOTAL_RAYS_PER_PLAN,
    "maxExperimentsPerPlan": MAX_EXPERIMENTS_PER_PLAN,
    "maxOpsPerPatch": MAX_OPS_PER_PATCH,
    "onePlanExecutingAtATime": True,
}

# fallback speeds (rays traced per second, all channels together) when no earlier run of the revision has timing
DEFAULT_RAYS_PER_SECOND = {"cpu": 160_000.0, "gpu": 1_200_000.0}
RUN_OVERHEAD_SECONDS = 3.0  # scene build and result writing per run

# settings an experiment may override (anything else is rejected)
ALLOWED_SETTINGS = {"rays", "seed", "target_noise", "one_channel_per_led", "solver", "analysis", "analysis_rays"}

DETECTOR_OPTIONS = {"cone_deg", "resolution", "pass_through", "view_el", "view_az"}
TERMINAL = ("ready", "failed", "cancelled")

_lock = threading.RLock()


# -- lookups ----------------------------------------------------------------------------------------------------------
def _bad(msg: str, code: int = 400) -> HTTPException:
    return HTTPException(code, msg)


def get_project(pid: str) -> dict:
    try:
        project = store.load_project(str(pid))
    except ValueError:
        project = None
    if project is None:
        raise _bad("Project not found", 404)
    return project


def find_variant_anywhere(vid: str) -> tuple[dict, dict]:
    """-> (project, variant) for a variant id (variant ids are unique across projects in practice)."""
    if not str(vid).isalnum():
        raise _bad("Variant not found", 404)
    for project in store.list_projects():
        variant = store.find_variant(project, vid)
        if variant is not None:
            return project, variant
    raise _bad("Variant not found", 404)


def agent_dir(pid: str) -> Path:
    return store.project_dir(pid) / "agent"


def _mark_agent(pid: str, vid: str, **fields) -> dict:
    project = store.load_project(pid)
    variant = store.find_variant(project, vid)
    variant["agent"] = True
    variant.update({k: v for k, v in fields.items() if v is not None})
    store.save_project(project)
    return variant


def _variant_summary(project: dict, variant: dict) -> dict:
    revs = [m["id"] for m in store.variant_revisions(project, variant["id"])]
    return {
        "id": variant["id"],
        "name": variant.get("name"),
        "projectId": project["id"],
        "designId": variant.get("designId"),
        "agent": bool(variant.get("agent")),
        "note": variant.get("agentNote"),
        "sourceVariantId": variant.get("agentSourceVariantId"),
        "planId": variant.get("agentPlanId"),
        "created": variant.get("created"),
        "revisionIds": revs,
    }


def geometry_revision(project: dict, variant: dict, revision_id: str | None = None) -> dict:
    """The revision (CAD geometry) that a variant's setup is validated and traced on; a ready revision meta, or raises."""
    if revision_id:
        try:
            meta = store.load_rev(revision_id)
        except ValueError:
            meta = None
        if meta is None or meta.get("projectId") != project["id"]:
            raise _bad("Revision not found in this project", 404)
        return meta
    seen: set[str] = set()
    v: dict | None = variant
    while v is not None and v["id"] not in seen:
        seen.add(v["id"])
        revs = [m for m in store.variant_revisions(project, v["id"]) if m.get("status") == "ready"]
        if revs:
            return revs[-1]
        v = store.find_variant(project, v.get("agentSourceVariantId"))
    metas = [m for m in (store.load_rev(r) for r in project.get("revisions", [])) if m and m.get("status") == "ready"]
    if not metas:
        raise _bad("The project has no imported revision to validate against", 409)
    metas.sort(key=lambda m: m.get("created", 0))
    return metas[-1]


def require_agent_variant(vid: str) -> tuple[dict, dict]:
    project, variant = find_variant_anywhere(vid)
    if not variant.get("agent"):
        raise _bad("This variant is not agent-owned. The assistant may only change sandbox variants it created.", 403)
    return project, variant


# -- sandbox variants -------------------------------------------------------------------------------------------------
def create_sandbox_variant(project_id: str, from_variant_id: str, name: str, note: str | None = None) -> dict:
    project = get_project(project_id)
    src = store.find_variant(project, from_variant_id)
    if src is None:
        raise _bad("Source variant not found", 404)
    name = (name or "").strip()
    if not name:
        raise _bad("A sandbox variant needs a name")
    with _lock:
        new = store.create_variant(project["id"], name[:80], src.get("designId"), src["id"])
        if store.load_setup(project["id"], new["id"]) is None:  # the source had no setup yet: start from an empty one
            store.save_setup(project["id"], {"parts": [], "leds": [], "states": [], "detectors": []}, new["id"])
        _mark_agent(project["id"], new["id"], agentSourceVariantId=src["id"], agentNote=(note or "").strip()[:500] or None)
    project = store.load_project(project["id"])
    out = _variant_summary(project, store.find_variant(project, new["id"]))
    try:
        out["geometryRevisionId"] = geometry_revision(project, store.find_variant(project, new["id"]))["id"]
    except HTTPException:
        out["geometryRevisionId"] = None
    return out


def list_sandbox_variants(project_id: str) -> list[dict]:
    project = get_project(project_id)
    return [_variant_summary(project, v) for v in project.get("variants", []) if v.get("agent")]


# -- typed patch operations -------------------------------------------------------------------------------------------
def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and abs(x) != float("inf")


def _need_str(op: dict, key: str, i: int) -> str:
    v = op.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"ops[{i}] ({op.get('op')}): '{key}' must be a non-empty string")
    return v.strip()


def _check_part_pattern(pattern: str, instances: list[dict] | None, i: int) -> None:
    from .engine.scene import name_matches

    if instances is not None and not any(name_matches(pattern, inst) for inst in instances):
        raise ValueError(f"ops[{i}]: the part pattern {pattern!r} matches no part of the model")


def _drop_key_from_exact_rules(rules: list[dict], match: str, key: str) -> list[dict]:
    out = []
    for r in rules:
        if r.get("match") == match and key in r:
            r = {k: v for k, v in r.items() if k != key}
            if set(r) <= {"match"}:
                continue
        out.append(r)
    return out


def apply_ops(setup: dict, ops: list[dict], library: dict, instances: list[dict] | None = None) -> tuple[dict, list[str]]:
    """Apply typed operations to a copy of ``setup`` -> (new setup, human readable change lines). Raises ValueError."""
    from .engine.scene import parse_offset

    if not isinstance(ops, list):
        raise ValueError("ops must be a list")
    if len(ops) > MAX_OPS_PER_PATCH:
        raise ValueError(f"at most {MAX_OPS_PER_PATCH} operations per patch")
    new = copy.deepcopy(setup) if setup else {}
    for k in ("parts", "leds", "states", "detectors"):
        new.setdefault(k, [])
    lines: list[str] = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"ops[{i}] must be an object")
        kind = op.get("op")
        if kind in ("set_part_finish", "set_part_material"):
            key = "finish" if kind == "set_part_finish" else "material"
            match = _need_str(op, "match", i)
            value = _need_str(op, key, i)
            table = library.get("finishes" if key == "finish" else "materials") or {}
            if value not in table:
                raise ValueError(f"ops[{i}]: {key} {value!r} is not in the library (known: {', '.join(sorted(table)[:40])})")
            _check_part_pattern(match, instances, i)
            new["parts"] = _drop_key_from_exact_rules(list(new["parts"]), match, key) + [{"match": match, key: value}]
            lines.append(f"Part {match}: {key} -> {value}")
        elif kind == "set_part_offset":
            match = _need_str(op, "match", i)
            try:
                off = parse_offset(op.get("offset"))
            except ValueError as exc:
                raise ValueError(f"ops[{i}]: {exc}") from None
            _check_part_pattern(match, instances, i)
            for r in new["parts"]:
                if r.get("match") == match and r.get("offset") is not None:
                    r["offset"] = off
                    break
            else:
                new["parts"].append({"match": match, "offset": off})
            lines.append(f"Part {match}: offset -> [{off[0]:g}, {off[1]:g}, {off[2]:g}] mm")
        elif kind == "set_led_drive":
            sid = _need_str(op, "state", i)
            drive = op.get("drive")
            if not isinstance(drive, dict) or not drive:
                raise ValueError(f"ops[{i}]: 'drive' must be a non-empty object like {{\"led1/*\": 0.5}}")
            for k, v in drive.items():
                if not isinstance(k, str) or not k.strip() or not _is_num(v) or not 0.0 <= float(v) <= 10.0:
                    raise ValueError(f"ops[{i}]: drive values must be numbers between 0 and 10 (got {k!r}: {v!r})")
            state = next((s for s in new["states"] if s.get("id") == sid or s.get("name") == sid), None)
            if state is None:
                raise ValueError(f"ops[{i}]: the setup has no state {sid!r} (states: {', '.join(str(s.get('id')) for s in new['states'])})")
            state["drive"] = {**(state.get("drive") or {}), **{k: float(v) for k, v in drive.items()}}
            lines.append(f"State {state.get('id')}: drive " + ", ".join(f"{k}={float(v):g}" for k, v in drive.items()))
        elif kind == "add_analysis_group":
            name = _need_str(op, "name", i)
            faces = op.get("faces")
            if not isinstance(faces, list) or not faces:
                raise ValueError(f"ops[{i}]: 'faces' must be a non-empty list of {{part, face}}")
            clean = []
            for f in faces:
                if not isinstance(f, dict) or not isinstance(f.get("part"), str) or not f["part"].strip():
                    raise ValueError(f"ops[{i}]: every face needs a 'part' pattern")
                _check_part_pattern(f["part"].strip(), instances, i)
                entry = {"part": f["part"].strip()}
                if f.get("face") is not None:
                    if not isinstance(f["face"], int) or isinstance(f["face"], bool) or f["face"] < 0:
                        raise ValueError(f"ops[{i}]: 'face' must be a non-negative integer id")
                    entry["face"] = f["face"]
                clean.append(entry)
            groups = list(new.get("analysisGroups") or [])
            if any(str(g.get("name", "")).lower() == name.lower() for g in groups):
                raise ValueError(f"ops[{i}]: an analysis group named {name!r} already exists")
            base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "group"
            gid, n = base, 2
            while any(g.get("id") == gid for g in groups):
                gid, n = f"{base}_{n}", n + 1
            groups.append({"id": gid, "name": name, "faces": clean})
            new["analysisGroups"] = groups
            lines.append(f"Analysis group {name!r}: {len(clean)} face selection(s)")
        elif kind == "set_detector_option":
            ref = _need_str(op, "detector", i)
            key = op.get("key")
            if key not in DETECTOR_OPTIONS:
                raise ValueError(f"ops[{i}]: detector option {key!r} is not allowed (allowed: {', '.join(sorted(DETECTOR_OPTIONS))})")
            value = op.get("value")
            if key == "pass_through":
                if not isinstance(value, bool):
                    raise ValueError(f"ops[{i}]: pass_through must be true or false")
            elif not _is_num(value):
                raise ValueError(f"ops[{i}]: {key} must be a number")
            else:
                lo, hi = {"cone_deg": (1.0, 90.0), "resolution": (20, 1000), "view_el": (5.0, 175.0), "view_az": (-360.0, 360.0)}[key]
                if not lo <= value <= hi:
                    raise ValueError(f"ops[{i}]: {key} must be between {lo:g} and {hi:g}")
                if key == "resolution":
                    if int(value) != value:
                        raise ValueError(f"ops[{i}]: resolution must be a whole number")
                    value = int(value)
            det = next((d for d in new["detectors"] if d.get("id") == ref or d.get("name") == ref), None)
            if det is None:
                raise ValueError(f"ops[{i}]: the setup has no detector {ref!r} (detectors: {', '.join(str(d.get('id')) for d in new['detectors'])})")
            old = det.get(key)
            det[key] = value
            lines.append(f"Detector {det.get('id')}: {key} {old if old is not None else '(default)'} -> {value}")
        else:
            raise ValueError(f"ops[{i}]: unknown operation {kind!r} (allowed: set_part_finish, set_part_material, set_part_offset, set_led_drive, add_analysis_group, set_detector_option)")
    return new, lines


def _instances(rid: str) -> list[dict] | None:
    doc = store.read_json(store.rev_dir(rid) / "optical.json")
    return doc.get("instances") if doc else None


def _validated_setup(rid: str, setup: dict, ops: list[dict]) -> tuple[dict, list[str], list[str], dict]:
    """-> (patched setup, change lines, warnings, preflight). HTTP 400 when an op or the resulting setup is invalid."""
    from . import library as lib
    from .app import _preflight

    library = lib.get_library()
    try:
        new, lines = apply_ops(setup, ops, library, _instances(rid))
    except ValueError as exc:
        raise _bad(str(exc)) from None
    pre = _preflight(rid, new, library)  # HTTPException(400) for an invalid setup
    return new, lines, list(pre.get("warnings") or []), pre


def patch_variant(vid: str, ops: list[dict], revision_id: str | None = None) -> dict:
    project, variant = require_agent_variant(vid)
    if not ops:
        raise _bad("ops is empty")
    meta = geometry_revision(project, variant, revision_id)
    with _lock:
        setup = store.load_setup(project["id"], vid) or {}
        new, lines, warnings, _ = _validated_setup(meta["id"], setup, ops)
        store.save_setup(project["id"], new, vid)  # the same place the UI saves setups (PUT .../setup)
    return {"variantId": vid, "projectId": project["id"], "applied": len(ops), "diff": lines, "warnings": warnings, "validatedOnRevisionId": meta["id"]}


# -- cost estimate ----------------------------------------------------------------------------------------------------
def estimate_seconds(rid: str, settings: dict, channels: int = 1) -> float:
    """Predicted wall time of one run: rays x channels / (rays per second of the revision's latest finished run).

    Without an earlier run with ``timing`` the defaults are used (CPU 160k rays/s, GPU 1.2M rays/s)."""
    solver = str((settings or {}).get("solver") or "cpu")
    rays = float((settings or {}).get("rays") or 0) * max(int(channels), 1)
    rps = None
    try:
        runs = [r for r in store.list_runs(rid) if r.get("status") == "ready" and (r.get("timing") or {}).get("raysPerSecond")]
    except ValueError:
        runs = []
    same = [r for r in runs if str((r.get("settings") or {}).get("solver") or "cpu") == solver]
    for r in (same or []):  # newest first
        rps = float(r["timing"]["raysPerSecond"])
        break
    if not rps or rps <= 0:
        rps = DEFAULT_RAYS_PER_SECOND.get(solver, DEFAULT_RAYS_PER_SECOND["cpu"])
    return round(rays / rps + RUN_OVERHEAD_SECONDS, 1)


# -- plans ------------------------------------------------------------------------------------------------------------
def _plan_path(pid: str, plan_id: str) -> Path:
    return agent_dir(pid) / "plans" / f"{store._check_id(plan_id)}.json"


def _save_plan(plan: dict) -> None:
    store.write_json(_plan_path(plan["projectId"], plan["id"]), plan)


def load_plan(plan_id: str) -> dict:
    if not str(plan_id).isalnum():
        raise _bad("Plan not found", 404)
    for d in store.projects_dir().iterdir():
        p = d / "agent" / "plans" / f"{plan_id}.json"
        if p.is_file():
            plan = store.read_json(p)
            if plan:
                return plan
    raise _bad("Plan not found", 404)


def _all_plans() -> list[dict]:
    out = []
    for d in store.projects_dir().iterdir():
        pdir = d / "agent" / "plans"
        if pdir.is_dir():
            out += [p for p in (store.read_json(f) for f in pdir.glob("*.json")) if p]
    return out


def _run_status(rid: str, runid: str) -> dict | None:
    run = store.load_run(rid, runid)
    if run is None:
        return None
    from .app import _run_payload

    pay = _run_payload(run)
    return {"runId": runid, "name": run.get("name"), "status": run.get("status"), "error": run.get("error"), "progress": (pay.get("progress") or {}).get("fraction")}


def refresh_plan(plan: dict) -> dict:
    """Update the statuses of a running plan from its runs (and finish it when every run has ended); returns the plan."""
    if plan.get("status") != "running":
        return plan
    all_done = True
    for exp in plan["experiments"]:
        sts = [_run_status(plan["revisionId"], r) for r in exp.get("runIds", [])]
        exp["runStatuses"] = [s for s in sts if s]
        kinds = [s["status"] for s in exp["runStatuses"]]
        if not kinds or any(k not in TERMINAL for k in kinds):
            exp["status"] = "running"
            all_done = False
        elif all(k == "ready" for k in kinds):
            exp["status"] = "done"
        elif any(k == "failed" for k in kinds):
            exp["status"] = "failed"
        else:
            exp["status"] = "cancelled"
    if all_done:
        plan["status"] = "done"
        plan["finished"] = time.time()
    _save_plan(plan)
    return plan


def get_plan(plan_id: str) -> dict:
    with _lock:
        plan = refresh_plan(load_plan(plan_id))
    return plan_view(plan)


def plan_view(plan: dict) -> dict:
    return plan


def _experiment_runs(sweep: dict | None) -> int:
    return len(sweep["values"]) if sweep else 1


def _clean_settings(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object")
    unknown = sorted(set(raw) - ALLOWED_SETTINGS)
    if unknown:
        raise ValueError(f"settings not allowed: {', '.join(unknown)} (allowed: {', '.join(sorted(ALLOWED_SETTINGS))})")
    return dict(raw)


def _build_experiment(rid: str, base_setup: dict, exp: dict, i: int) -> dict:
    """Validate one proposed experiment (without running anything) -> the stored experiment."""
    from . import library as lib
    from . import sweep as sweep_mod
    from .app import _run_settings

    if not isinstance(exp, dict):
        raise _bad(f"experiments[{i}] must be an object")
    eid = str(exp.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", eid):
        raise _bad(f"experiments[{i}]: 'id' must be 1-40 characters of letters, digits, '_', '.', '-'")
    kind = exp.get("kind")
    if kind not in ("patch", "sweep"):
        raise _bad(f"experiment {eid}: kind must be 'patch' or 'sweep'")
    hypothesis = str(exp.get("hypothesis") or "").strip()
    if not hypothesis:
        raise _bad(f"experiment {eid}: a hypothesis is required")
    ops = exp.get("ops") or []
    sweep = exp.get("sweep")
    if kind == "patch" and sweep:
        raise _bad(f"experiment {eid}: a patch experiment has no 'sweep'")
    if kind == "sweep":
        if not isinstance(sweep, dict):
            raise _bad(f"experiment {eid}: a sweep experiment needs a 'sweep' {{parameter, part, values, axis?}}")
        sweep = {"parameter": sweep.get("parameter"), "part": sweep.get("part"), "values": sweep.get("values"), "axis": sweep.get("axis")}
        if not isinstance(sweep["values"], list):
            raise _bad(f"experiment {eid}: sweep.values must be a list of numbers")
        if len(sweep["values"]) > MAX_RUNS_PER_PLAN:
            raise _bad(f"experiment {eid}: a sweep may have at most {MAX_RUNS_PER_PLAN} values in an agent plan")
    try:
        settings = _clean_settings(exp.get("settings"))
    except ValueError as exc:
        raise _bad(f"experiment {eid}: {exc}") from None
    settings = _run_settings(settings)  # HTTP 400 for bad rays / solver / target_noise
    library = lib.get_library()
    try:
        setup, lines, warnings, pre = _validated_setup(rid, base_setup, ops)
    except HTTPException as exc:
        raise _bad(f"experiment {eid}: {exc.detail}", exc.status_code) from None
    if kind == "sweep":
        try:
            variants = sweep_mod.build_variants(setup, library, store.read_json(store.rev_dir(rid) / "optical.json")["instances"], sweep, min_values=1)
            from .app import _preflight

            for v in variants:
                _preflight(rid, v["setup"], v["library"])
        except ValueError as exc:
            raise _bad(f"experiment {eid}: {exc}") from None
        info = sweep_mod.PARAMETERS[sweep["parameter"]]
        axis = f" along {sweep['axis']}" if sweep.get("axis") else ""
        lines = lines + [f"Sweep {info['label']} of {sweep['part']}{axis}: " + ", ".join(f"{v:g}" for v in map(float, sweep["values"])) + f" {info['unit']}"]
    nruns = _experiment_runs(sweep)
    channels = len(pre["channels"])
    if settings.get("one_channel_per_led"):
        channels = len({c["ledId"] for c in pre["channels"]}) or channels
    rays = int(settings["rays"])
    raw_total = nruns * rays * channels
    return {
        "id": eid,
        "hypothesis": hypothesis,
        "kind": kind,
        "ops": ops,
        "sweep": sweep,
        "settings": {k: settings[k] for k in settings if k in ALLOWED_SETTINGS},
        "changes": lines or ["(no setup change: the baseline setup is re-run)"],
        "runs": nruns,
        "rays": rays,
        "channels": channels,
        "raysTotal": raw_total,
        "estSeconds": round(nruns * estimate_seconds(rid, settings, channels), 1),
        "warnings": warnings,
        "status": "proposed",
        "runIds": [],
    }


def _totals(experiments: list[dict]) -> dict:
    return {
        "runs": sum(e["runs"] for e in experiments),
        "rays": sum(e["raysTotal"] for e in experiments),
        "estSeconds": round(sum(e["estSeconds"] for e in experiments), 1),
    }


def _check_caps(totals: dict, n_experiments: int) -> None:
    if n_experiments < 1:
        raise _bad("A plan needs at least one experiment")
    if n_experiments > MAX_EXPERIMENTS_PER_PLAN:
        raise _bad(f"Too many experiments: {n_experiments} (cap {MAX_EXPERIMENTS_PER_PLAN})")
    if totals["runs"] > MAX_RUNS_PER_PLAN:
        raise _bad(f"Too many runs: the plan needs {totals['runs']} (cap {MAX_RUNS_PER_PLAN}). Split it into several plans.")
    if totals["rays"] > MAX_TOTAL_RAYS_PER_PLAN:
        raise _bad(f"Too many rays: the plan traces {totals['rays']:,} (cap {MAX_TOTAL_RAYS_PER_PLAN:,}). Use fewer rays per run or fewer runs.")


def propose_plan(revision_id: str, variant_id: str, title: str, experiments: list[dict]) -> dict:
    """Validate a batch of experiments against an agent-owned baseline variant. Starts nothing."""
    from .app import _get_rev

    meta = _get_rev(revision_id)
    if meta.get("status") != "ready":
        raise _bad("The revision is not imported yet", 409)
    project, variant = require_agent_variant(variant_id)
    if meta.get("projectId") != project["id"]:
        raise _bad("The revision and the variant belong to different projects")
    title = (title or "").strip()
    if not title:
        raise _bad("A plan needs a title")
    if not isinstance(experiments, list):
        raise _bad("experiments must be a list")
    if len(experiments) > MAX_EXPERIMENTS_PER_PLAN:
        raise _bad(f"Too many experiments: {len(experiments)} (cap {MAX_EXPERIMENTS_PER_PLAN})")
    base_setup = store.load_setup(project["id"], variant_id)
    if not base_setup:
        raise _bad("The baseline variant has no setup yet")
    # the cheap cap check first, so an oversized plan is refused before any scene is built
    pre_runs = 0
    for e in experiments:
        if isinstance(e, dict):
            vals = (e.get("sweep") or {}).get("values") if e.get("kind") == "sweep" and isinstance(e.get("sweep"), dict) else None
            pre_runs += len(vals) if isinstance(vals, list) else 1
    if pre_runs > MAX_RUNS_PER_PLAN:
        raise _bad(f"Too many runs: the plan needs {pre_runs} (cap {MAX_RUNS_PER_PLAN}). Split it into several plans.")
    built = [_build_experiment(revision_id, base_setup, e, i) for i, e in enumerate(experiments)]
    ids = [e["id"] for e in built]
    if len(set(ids)) != len(ids):
        raise _bad("Experiment ids must be unique within a plan")
    totals = _totals(built)
    _check_caps(totals, len(built))
    plan = {
        "id": store.new_id(),
        "projectId": project["id"],
        "revisionId": revision_id,
        "variantId": variant_id,
        "title": title[:120],
        "status": "proposed",
        "created": time.time(),
        "approved": None,
        "started": None,
        "finished": None,
        "experiments": built,
        "totals": totals,
        "caps": CAPS,
    }
    _save_plan(plan)
    return propose_view(plan)


def propose_view(plan: dict) -> dict:
    return {
        "planId": plan["id"],
        "status": plan["status"],
        "title": plan["title"],
        "projectId": plan["projectId"],
        "revisionId": plan["revisionId"],
        "variantId": plan["variantId"],
        "experiments": [
            {k: e[k] for k in ("id", "hypothesis", "kind", "changes", "runs", "rays", "channels", "raysTotal", "estSeconds", "warnings")}
            for e in plan["experiments"]
        ],
        "totals": plan["totals"],
        "caps": plan["caps"],
    }


def approve_plan(plan_id: str, approved_by: str) -> dict:
    approved_by = (approved_by or "").strip()
    if not approved_by:
        raise _bad("approvedBy is required")
    with _lock:
        plan = load_plan(plan_id)
        if plan["status"] != "proposed":
            raise _bad(f"The plan is {plan['status']}; only a proposed plan can be approved", 409)
        plan["status"] = "approved"
        plan["approved"] = {"by": approved_by[:80], "at": time.time()}
        _save_plan(plan)
    return {"planId": plan["id"], "status": plan["status"], "approved": plan["approved"]}


# -- ledger -----------------------------------------------------------------------------------------------------------
def _ledger_path(pid: str) -> Path:
    return agent_dir(pid) / "experiments.json"


def ledger(project_id: str) -> list[dict]:
    get_project(project_id)
    return store.read_json(_ledger_path(project_id), []) or []


def _ledger_append(pid: str, entries: list[dict]) -> None:
    data = store.read_json(_ledger_path(pid), []) or []
    store.write_json(_ledger_path(pid), data + entries)


def record_verdict(entry_id: str, verdict: str, note: str | None) -> dict:
    verdict = (verdict or "").strip()
    if not verdict or len(verdict) > 200:
        raise _bad("verdict must be 1-200 characters")
    if not str(entry_id).isalnum():
        raise _bad("Ledger entry not found", 404)
    with _lock:
        for d in store.projects_dir().iterdir():
            path = d / "agent" / "experiments.json"
            data = store.read_json(path, None) if path.is_file() else None
            for e in data or []:
                if e.get("id") == entry_id:
                    e["verdict"] = verdict
                    e["note"] = (note or "").strip()[:4000] or None
                    e["verdictAt"] = time.time()
                    store.write_json(path, data)
                    return e
    raise _bad("Ledger entry not found", 404)


# -- running a plan ---------------------------------------------------------------------------------------------------
def _executing_plan() -> dict | None:
    for p in _all_plans():
        if p.get("status") == "running":
            p = refresh_plan(p)
            if p["status"] == "running":
                return p
    return None


def run_plan(plan_id: str) -> dict:
    from . import library as lib
    from . import sweep as sweep_mod
    from .app import _get_rev, _launch_run, _preflight, _run_payload, _run_settings

    with _lock:
        plan = load_plan(plan_id)
        if plan["status"] != "approved":
            raise _bad(f"The plan is {plan['status']}; only an approved plan can run. Propose it, then have the user approve it.", 409)
        busy = _executing_plan()
        if busy is not None:
            raise _bad(f"Another plan is still executing ({busy['id']}: {busy['title']}). Wait for it or cancel it.", 409)
        pid = plan["projectId"]
        project = get_project(pid)
        base = store.find_variant(project, plan["variantId"])
        if base is None or not base.get("agent"):
            raise _bad("The baseline variant is not an agent-owned sandbox; refusing to run.", 403)
        meta = _get_rev(plan["revisionId"])
        if meta.get("status") != "ready" or meta.get("projectId") != pid:
            raise _bad("The revision is not ready or not in this plan's project", 409)
        # re-check the caps against what the stored plan says (a plan file is data, not a promise)
        _check_caps(_totals(plan["experiments"]), len(plan["experiments"]))
        base_setup = store.load_setup(pid, plan["variantId"])
        if not base_setup:
            raise _bad("The baseline variant has no setup")
        library = lib.get_library()
        rid = plan["revisionId"]
        doc = store.read_json(store.rev_dir(rid) / "optical.json")

        # 1. build and validate everything first: nothing is launched when any experiment is invalid
        prepared = []
        for exp in plan["experiments"]:
            try:
                setup, _lines = apply_ops(base_setup, exp.get("ops") or [], library, doc.get("instances") if doc else None)
            except ValueError as exc:
                raise _bad(f"experiment {exp['id']}: {exc}") from None
            _preflight(rid, setup, library)
            settings = _run_settings(_clean_settings(exp.get("settings")))
            if exp["kind"] == "sweep":
                try:
                    variants = sweep_mod.build_variants(setup, library, doc["instances"], exp["sweep"], min_values=1)
                    for v in variants:
                        _preflight(rid, v["setup"], v["library"])
                except ValueError as exc:
                    raise _bad(f"experiment {exp['id']}: {exc}") from None
            else:
                variants = [{"value": None, "label": None, "setup": setup, "library": library}]
            prepared.append((exp, setup, settings, variants))

        # 2. create (or reuse) the per-experiment child sandbox variants and launch
        entries = []
        for exp, setup, settings, variants in prepared:
            child_id = exp.get("childVariantId")
            if not child_id or store.find_variant(store.load_project(pid), child_id) is None:
                child = store.create_variant(pid, f"{plan['title']}: {exp['id']}"[:80], base.get("designId"), base["id"])
                child_id = child["id"]
                _mark_agent(pid, child_id, agentSourceVariantId=base["id"], agentPlanId=plan["id"], agentNote=exp["hypothesis"][:500])
                exp["childVariantId"] = child_id
            store.save_setup(pid, setup, child_id)
            agent_info = {"planId": plan["id"], "experimentId": exp["id"]}
            runs = []
            sweep_id = store.new_id() if exp["kind"] == "sweep" else None
            for k, v in enumerate(variants):
                if exp["kind"] == "sweep":
                    info = sweep_mod.PARAMETERS[exp["sweep"]["parameter"]]
                    label = info["label"]
                    extra = {"variantId": child_id, "agent": agent_info,
                             "sweep": {"id": sweep_id, "name": label, "parameter": exp["sweep"]["parameter"], "label": label, "unit": info["unit"], "value": v["value"], "index": k, "part": exp["sweep"]["part"], "axis": exp["sweep"].get("axis")}}
                    name = f"[AI] {exp['id']} - {v['label']}"
                else:
                    extra = {"variantId": child_id, "agent": agent_info}
                    name = f"[AI] {exp['id']}"
                run = _launch_run(rid, meta, v["setup"], v["library"], settings, name, extra)
                runs.append(_run_payload(run)["id"])
            exp["runIds"] = runs
            exp["sweepId"] = sweep_id
            exp["status"] = "running"
            entries.append(
                {
                    "id": store.new_id(),
                    "planId": plan["id"],
                    "planTitle": plan["title"],
                    "experimentId": exp["id"],
                    "hypothesis": exp["hypothesis"],
                    "changes": exp["changes"],
                    "baselineVariantId": base["id"],
                    "variantId": child_id,
                    "revisionId": rid,
                    "runIds": runs,
                    "created": time.time(),
                    "verdict": None,
                    "note": None,
                }
            )
            exp["ledgerEntryId"] = entries[-1]["id"]
        plan["status"] = "running"
        plan["started"] = time.time()
        _save_plan(plan)
        _ledger_append(pid, entries)
        return refresh_plan(plan)


def cancel_plan(plan_id: str) -> dict:
    from .app import jobs

    with _lock:
        plan = refresh_plan(load_plan(plan_id))
        if plan["status"] not in ("proposed", "approved", "running"):
            raise _bad(f"The plan is {plan['status']}; nothing to cancel", 409)
        cancelled = []
        for exp in plan["experiments"]:
            for runid in exp.get("runIds", []):
                run = store.load_run(plan["revisionId"], runid)
                if not run or (run.get("agent") or {}).get("planId") != plan["id"]:
                    continue  # only runs this plan started
                if jobs.cancel(("sim", plan["revisionId"], runid)):
                    cancelled.append(runid)
        plan["status"] = "cancelled"
        plan["finished"] = time.time()
        for exp in plan["experiments"]:
            exp["status"] = "cancelled" if exp.get("status") != "done" else "done"
            exp["runStatuses"] = [s for s in (_run_status(plan["revisionId"], r) for r in exp.get("runIds", [])) if s]
        _save_plan(plan)
    return {"planId": plan["id"], "status": plan["status"], "cancelledRuns": cancelled}
