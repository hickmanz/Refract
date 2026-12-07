"""Read-only tools. Every tool here only issues GET requests (``estimate_run_cost`` is a POST that computes, stores nothing).

Pattern for adding a tool module (e.g. experiments in phase 2): create ``tools_<name>.py`` with
``def register(mcp: FastMCP) -> None`` that decorates its functions with ``@mcp.tool(annotations=...)`` and calls
``client.get_client()``; then add the module to ``TOOL_MODULES`` in ``server.py``. Wrap results in ``finish(...)``.
"""

from __future__ import annotations

import io
import json
from typing import Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from .client import RefractError, get_client

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
MAX_LIST = 40  # longest list returned as is
MAX_ARRAY = 24  # a list of numbers longer than this is summarised as min/max/mean (never raw map arrays)
MAX_CHARS = 40000  # whole-response budget; a second, harder pass is made above this
MAX_IMAGE_PX = 1024


# -- compaction ------------------------------------------------------------------------------------------------------
def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _flat_numbers(v: list) -> list[float] | None:
    """All numbers of a (possibly nested) list if it is purely numeric (None values allowed), else None."""
    out: list[float] = []
    stack = [v]
    while stack:
        cur = stack.pop()
        for x in cur:
            if x is None:
                continue
            if _is_num(x):
                out.append(x)
            elif isinstance(x, list):
                stack.append(x)
            else:
                return None
    return out


def compact(obj: Any, notes: list[str], path: str = "", max_list: int = MAX_LIST, max_array: int = MAX_ARRAY) -> Any:
    """Shrink a JSON value: summarise numeric arrays, cut long lists, cut long strings; every cut is noted in ``notes``."""
    if isinstance(obj, dict):
        return {k: compact(v, notes, f"{path}.{k}" if path else str(k), max_list, max_array) for k, v in obj.items()}
    if isinstance(obj, list):
        nums = _flat_numbers(obj) if obj else None
        if nums is not None and len(nums) > max_array:
            notes.append(f"{path or 'value'}: numeric array of {len(nums)} values replaced by a summary")
            return {"_array": len(nums), "min": min(nums), "max": max(nums), "mean": sum(nums) / len(nums)} if nums else {"_array": 0}
        if len(obj) > max_list:
            notes.append(f"{path or 'value'}: list cut from {len(obj)} to {max_list} items")
            return [compact(v, notes, path + "[]", max_list, max_array) for v in obj[:max_list]]
        return [compact(v, notes, path + "[]", max_list, max_array) for v in obj]
    if isinstance(obj, str) and len(obj) > 1500:
        notes.append(f"{path or 'value'}: text cut from {len(obj)} characters")
        return obj[:1500] + "..."
    return obj


def finish(data: Any, extra_notes: list[str] | None = None, max_list: int = MAX_LIST) -> Any:
    """Compact a response and attach a ``truncated`` note when anything was cut."""
    notes: list[str] = list(extra_notes or [])
    out = compact(data, notes, max_list=max_list)
    if len(json.dumps(out, default=str)) > MAX_CHARS:
        notes.append("response was still large: lists cut harder")
        out = compact(data, notes, max_list=10, max_array=12)
    if notes:
        uniq = list(dict.fromkeys(notes))[:12]
        if isinstance(out, dict):
            out["truncated"] = uniq
        else:
            out = {"result": out, "truncated": uniq}
    return out


def _png_content(png: bytes) -> Image:
    try:
        from PIL import Image as PILImage

        im = PILImage.open(io.BytesIO(png))
        if max(im.size) > MAX_IMAGE_PX:
            im.thumbnail((MAX_IMAGE_PX, MAX_IMAGE_PX))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            png = buf.getvalue()
    except Exception:
        pass
    return Image(data=png, format="png")


def _slim_summary(summary: Any) -> Any:
    """Keep a run summary small in listings (full detail comes from get_run_digest)."""
    if not isinstance(summary, dict):
        return summary
    return {k: v for k, v in summary.items() if k != "loss"} if len(json.dumps(summary, default=str)) > 3000 else summary


def _slim_library(lib: dict) -> dict:
    out: dict[str, Any] = {}
    for kind, items in lib.items():
        if isinstance(items, list):
            out[kind] = [
                {k: it[k] for k in ("id", "name", "kind", "category", "description") if isinstance(it, dict) and k in it} if isinstance(it, dict) else it
                for it in items
            ]
        else:
            out[kind] = items
    return out


def register(mcp: FastMCP) -> None:
    api = get_client

    @mcp.tool(annotations=READ_ONLY)
    def list_projects() -> Any:
        """List the Refract projects (id, name, revisions, variants, designs).

        Start here to get a project id. Then call get_project_overview(project) to see its finished runs.
        """
        return finish(api().get_json("/api/projects"))

    @mcp.tool(annotations=READ_ONLY)
    def get_project_overview(project: str, query: str | None = None, limit: int = 15, offset: int = 0) -> Any:
        """Finished runs of a project with their stored summary, NEWEST FIRST, plus the designs and variants.

        Use it to find the latest run, the baseline and to compare variants at a glance. It gives run ids and revision
        ids for the other tools. `total` says how many runs match; if more than `limit`, page with `offset` or narrow
        with `query`. Do not assume the list is complete: check `total` and `shown`.

        Args:
            project: project id from list_projects.
            query: optional text; keeps runs whose name, variant, design or revision name contains it (case-insensitive).
            limit: runs to return (1-60, default 15).
            offset: runs to skip (for paging).
        """
        data = api().get_json(f"/api/projects/{project}/overview")
        runs = sorted(data.get("runs") or [], key=lambda r: r.get("created") or 0, reverse=True)
        if query:
            q = query.lower()
            runs = [r for r in runs if any(q in str(r.get(k) or "").lower() for k in ("name", "variant", "design", "revision", "runId", "revisionId"))]
        total = len(runs)
        limit = max(1, min(int(limit), 60))
        page = runs[max(0, offset): max(0, offset) + limit]
        slim = [{**r, "summary": _slim_summary(r.get("summary"))} for r in page]
        out = {**data, "runs": slim, "total": total, "shown": len(slim), "offset": offset, "order": "newest first"}
        return finish(out, max_list=60)

    @mcp.tool(annotations=READ_ONLY)
    def list_runs(revision: str, query: str | None = None, limit: int = 20) -> Any:
        """List the simulation runs of one revision, newest first (id, name, status, created, summary).

        Args:
            revision: revision id (from get_project_overview or list_projects).
            query: optional text to match in the run name or id (case-insensitive).
            limit: runs to return (1-60, default 20); `total` gives the full count.
        """
        data = api().get_json(f"/api/revisions/{revision}/runs")
        runs = data if isinstance(data, list) else (data.get("runs") or [])
        runs = sorted(runs, key=lambda r: r.get("created") or 0, reverse=True)
        if query:
            q = query.lower()
            runs = [r for r in runs if q in str(r.get("name") or "").lower() or q in str(r.get("id") or "").lower()]
        limit = max(1, min(int(limit), 60))
        return finish({"order": "newest first", "total": len(runs), "shown": min(limit, len(runs)), "runs": runs[:limit]}, max_list=60)

    @mcp.tool(annotations=READ_ONLY)
    def get_run_digest(run: str, state: str | None = None, detector: int | None = None) -> Any:
        """Compact summary of one run: the best first call to understand a run.

        Contains settings (rays, solver, pass-through, drive state), efficiency, uniformity, colour, map-noise trust,
        the grouped loss budget, top absorbers, hotspots and warnings. Check noise trust, pass-through and warnings
        before drawing conclusions (see refract://guide).

        Args:
            run: run id.
            state: optional drive state id (default: the first state).
            detector: optional detector index (default 0).
        """
        return finish(api().get_json(f"/api/runs/{run}/digest", {"state": state, "detector": detector}))

    @mcp.tool(annotations=READ_ONLY)
    def get_body_attribution(run: str, path: str, state: str | None = None) -> Any:
        """Where the light reaching one body (part) comes from, where it goes next, and which of its faces absorb it.

        'Comes from' / 'goes to' are the last / next TAGGED surface only: untagged clear parts (e.g. the pipe) are
        invisible, so call get_tag_coverage too. Gives per-face absorbed/incident shares for the body.

        Args:
            run: run id.
            path: body path, id or name (a unique substring works; an ambiguous one returns the candidates).
            state: optional drive state id.
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/body", {"path": path, "state": state}))

    @mcp.tool(annotations=READ_ONLY)
    def get_tag_coverage(run: str) -> Any:
        """Which parts have tagged faces and which do not, plus the caveat on what 'comes from' means.

        Use before trusting any attribution: parts without tagged faces cannot appear as a source or destination.

        Args:
            run: run id.
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/tag-coverage"))

    @mcp.tool(annotations=READ_ONLY)
    def get_face_report(run: str, instance: str, face: int, state: str | None = None) -> Any:
        """Report for one CAD face of one part instance: light arriving, absorbed, reflected, transmitted; sources.

        Args:
            run: run id.
            instance: part instance id (as shown in get_hit_map or get_body_attribution).
            face: face number within that instance.
            state: optional drive state id.
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/face", {"instance": instance, "face": face, "state": state}))

    @mcp.tool(annotations=READ_ONLY)
    def get_hit_map(run: str, quantity: str = "absorbed", top: int = 30, state: str | None = None) -> Any:
        """The CAD faces that receive or absorb the most light (top N only, as fractions of emitted flux).

        Use quantity 'absorbed' to find where light is lost and 'incident' to see where it arrives. Each face has
        instance, face, value (share of emitted flux), areaMm2 and density (value per mm2). The full face list is
        never returned (it is huge); ask for a bigger `top` (max 100) if needed.

        Args:
            run: run id.
            quantity: 'incident', 'absorbed', 'reflected' or 'transmitted'.
            top: how many faces to return, highest value first (1-100, default 30).
            state: optional drive state id.
        """
        top = max(1, min(int(top), 100))
        data = api().get_json(f"/api/runs/{run}/analysis/hits", {"quantity": quantity, "state": state})
        faces = sorted(data.get("faces") or [], key=lambda f: f.get("value", 0), reverse=True)
        notes = []
        if len(faces) > top:
            notes.append(f"faces: top {top} of {len(faces)} by {quantity} value")
        shown = faces[:top]
        out = {k: v for k, v in data.items() if k != "faces"}
        out["faces"] = shown
        out["shownFaces"] = len(shown)
        out["shownShare"] = sum(f.get("value", 0) for f in shown)
        return finish(out, notes, max_list=max(top, MAX_LIST))

    @mcp.tool(annotations=READ_ONLY)
    def get_flow(run: str, state: str | None = None, view: str | None = None, detector: int = 0, bands: int = 4) -> Any:
        """How light travels along the part: flow through the model in bands, by family of ray paths.

        Args:
            run: run id.
            state: optional drive state id.
            view: 'cone' (default, rays inside the detector cone) or 'all'.
            detector: detector index (default 0).
            bands: number of bands along the path (2-8, default 4).
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/flow", {"state": state, "view": view, "detector": detector, "bands": bands}))

    @mcp.tool(annotations=READ_ONLY)
    def get_families(run: str, state: str | None = None, view: str | None = None) -> Any:
        """Ray families: groups of rays that took a similar route (e.g. direct, via housing, via TIR) with their share.

        Args:
            run: run id.
            state: optional drive state id.
            view: 'cone' (default) or 'all'.
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/families", {"state": state, "view": view}))

    @mcp.tool(annotations=READ_ONLY)
    def get_guidance(run: str, state: str | None = None, view: str | None = None, detector: int = 0, target: float | None = None) -> Any:
        """The app's own guidance for a run: suggestions on what limits efficiency/uniformity, computed from the rays.

        Args:
            run: run id.
            state: optional drive state id.
            view: 'cone' (default) or 'all'.
            detector: detector index (default 0).
            target: optional target value (as the app's guidance panel uses it, e.g. a uniformity or efficiency goal).
        """
        return finish(api().get_json(f"/api/runs/{run}/analysis/guidance", {"state": state, "view": view, "detector": detector, "target": target}))

    @mcp.tool(annotations=READ_ONLY)
    def compare_runs(run: str, other: str, state: str | None = None, detector: int | None = None) -> Any:
        """Noise-aware comparison of two runs: which differences are real and which are within noise.

        Put the baseline in `run` and the experiment in `other`. Only report differences marked real; always compare
        against the same baseline.

        Args:
            run: baseline run id.
            other: run id to compare against the baseline.
            state: optional drive state id.
            detector: optional detector index (default 0).
        """
        return finish(api().get_json(f"/api/runs/{run}/compare-summary", {"other": other, "state": state, "detector": detector}))

    @mcp.tool(annotations=READ_ONLY)
    def estimate_run_cost(revision: str, settings: dict[str, Any] | None = None) -> Any:
        """Estimate how long a run with the given settings would take (from the previous run's measured speed).

        This only computes an estimate; nothing is started or stored.

        Args:
            revision: revision id.
            settings: run settings, same keys as a run's settings (e.g. rays, channels, solver). Omit for defaults.
        """
        return finish(api().post_json(f"/api/revisions/{revision}/estimate", {"settings": settings or {}}))

    @mcp.tool(annotations=READ_ONLY)
    def get_setup(project: str, variant: str) -> Any:
        """The simulation setup of a variant: LEDs, materials, finishes, detectors, analysis groups. Long lists are cut.

        Args:
            project: project id.
            variant: variant id (from list_projects).
        """
        return finish(api().get_json(f"/api/projects/{project}/variants/{variant}/setup"))

    @mcp.tool(annotations=READ_ONLY)
    def list_library(id: str | None = None) -> Any:
        """The material / LED / surface library. Names and ids only; pass an id to get that entry in full.

        Args:
            id: optional library entry id (or exact name) to return in full.
        """
        lib = api().get_json("/api/library")
        if not id:
            return finish(_slim_library(lib if isinstance(lib, dict) else {"entries": lib}))
        found = []
        groups = lib.items() if isinstance(lib, dict) else [("entries", lib)]
        for kind, items in groups:
            if isinstance(items, list):
                found += [{"kind": kind, "entry": it} for it in items if isinstance(it, dict) and id in (it.get("id"), it.get("name"))]
        if not found:
            raise RefractError(f"No library entry with id or name '{id}'. Call list_library() for the available ids.")
        return finish(found[0] if len(found) == 1 else found)

    @mcp.tool(annotations=READ_ONLY)
    def get_image(run: str, kind: str = "luminance", state: str | None = None, detector: int = 0, scale: int = 2) -> Image:
        """A picture of a run for vision-capable models: a map of the exit surface or the rendered picture.

        Args:
            run: run id.
            kind: 'luminance' (brightness map, shows uniformity), 'exitance', 'duv' (colour deviation map),
                'appearance' (as it would look), or 'render' (the rendered picture, only if one was made).
            state: optional drive state id (not used for 'render').
            detector: detector index (default 0, not used for 'render').
            scale: pixels per map cell (1-8, default 2). Images are limited to 1024 px.
        """
        if kind == "render":
            png = api().get_bytes(f"/api/runs/{run}/render.png")
        else:
            png = api().get_bytes(f"/api/runs/{run}/image.png", {"state": state, "detector": detector, "kind": kind, "scale": max(1, min(int(scale), 8))})
        return _png_content(png)
