"""Spatial understanding tools (read-only): scene layout, geometry hints, ray position profile, 3D snapshots.

They let an agent reason about the 3D design: what parts sit where, where light is lost along the pipe, which faces
to look at for CAD changes, and a picture of the model from named cameras.
"""

from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from .client import get_client
from .tools_read import READ_ONLY, _png_content, finish

SLOW_S = 180.0  # replays and first-time renders can take a few seconds to a minute


def register(mcp: FastMCP) -> None:
    api = get_client

    @mcp.tool(annotations=READ_ONLY)
    def get_scene_layout(run: str | None = None, revision: str | None = None, variant: str | None = None) -> Any:
        """Plain-language and numeric layout of the 3D design: parts grouped by role (LED, light pipe, reflector, housing,
        PCB), bounding boxes, the long axis, where each LED sits and faces, which parts touch the light pipe and on which
        side, and the exit surfaces. Read the `summary` sentences first.

        Use this to ground advice in space ("the housing wall on the +y side of the pipe") before suggesting CAD changes.
        Give either a run id or a revision id.

        Args:
            run: run id (uses the run's own setup, preferred).
            revision: revision id (geometry plus the setup of `variant`, or the revision's own variant).
            variant: optional variant id, only with `revision`.
        """
        if run:
            return finish(api().get_json(f"/api/runs/{run}/layout", timeout=SLOW_S))
        if not revision:
            raise ValueError("Give a run id or a revision id.")
        return finish(api().get_json(f"/api/revisions/{revision}/layout", {"variant": variant}, timeout=SLOW_S))

    @mcp.tool(annotations=READ_ONLY)
    def get_geometry_hints(run: str, state: str | None = None, top: int = 10) -> Any:
        """Ranked places to look at for 3D geometry changes: the faces and parts that absorb the most light, with part
        path, face id, centroid, normal, area, share of the loss, what feeds them, which side of the pipe they are on, a
        hypothesis (`reason`) and a design lever (`suggestion`), plus suggested offset probes to test the ideas.

        Everything is a hypothesis to test, not a proven cause: check `untagged_pipe` hints first (they mean the 'comes
        from' numbers are unreliable), then confirm ideas with an experiment (propose_experiments).

        Args:
            run: run id.
            state: optional drive state id.
            top: number of hints (1-50, default 10).
        """
        return finish(api().get_json(f"/api/runs/{run}/geometry-hints", {"state": state, "top": top}, timeout=SLOW_S))

    @mcp.tool(annotations=READ_ONLY)
    def get_ray_profile(run: str, axis: str = "auto", bins: int = 12, state: str | None = None, count: int = 20000, seed: int = 1, pipe: str | None = None) -> Any:
        """Where along the light pipe the light goes: per position bin, how much leaves through the pipe sides, how much
        exits, and which bodies absorb it; plus per-body position spread, bounces before absorption and which body the
        absorbed light touched first. Answers "is the housing loss near the LEDs or spread along the bar?".

        Replays a flux-weighted ray sample (a few seconds). Fractions are of emitted flux. Read `notes` and `truncated`.

        Args:
            run: run id.
            axis: 'auto' (pipe's long axis), 'x', 'y' or 'z'.
            bins: position bins along the axis (2-200, default 12).
            state: optional drive state id.
            count: rays to replay (500-60000, default 20000). More is slower and less noisy.
            seed: sampling seed (same seed gives the same sample).
            pipe: optional part path/name of the pipe if the automatic choice is wrong.
        """
        return finish(api().get_json(f"/api/runs/{run}/ray-profile", {"axis": axis, "bins": bins, "state": state, "count": count, "seed": seed, "pipe": pipe}, timeout=SLOW_S))

    @mcp.tool(annotations=READ_ONLY)
    def get_view_image(
        run: str | None = None,
        revision: str | None = None,
        camera: str = "iso",
        paint: str = "roles",
        state: str | None = None,
        parts: str | None = None,
        hide: str | None = None,
        highlight: str | None = None,
        section: str | None = None,
        rays: int = 0,
        outcome: str | None = None,
        labels: bool = True,
        width: int = 960,
        height: int = 640,
    ) -> Image:
        """A picture of the 3D model for vision-capable models. Parts are coloured by role, or painted by light:
        'absorbed', 'incident', 'reflected' or 'transmitted' (flux density per mm2, with a colour bar). Optionally hide
        parts (e.g. the housing) to see the pipe, cut a section, outline one part or face, and overlay ray paths.

        Pair it with get_view_info (same arguments) to convert pixels to world coordinates. Orthographic; named cameras
        assume +Z up, and 'axis' looks along the assembly's long axis.

        Args:
            run: run id (needed for any paint other than roles/none).
            revision: revision id (geometry only, paint roles/none).
            camera: iso, top, bottom, front, back, left, right or axis.
            paint: roles, absorbed, incident, reflected, transmitted or none.
            state: optional drive state id (for painted views).
            parts: comma list of part path/name substrings to show only.
            hide: comma list of part substrings to hide.
            highlight: part substring or 'path#face' to outline in magenta.
            section: 'axis:mm:keep', e.g. 'z:-40:+' keeps z >= -40.
            rays: number of ray paths to draw (0-200).
            outcome: with rays: exit, absorbed, escaped or lost.
            labels: draw part names (max 12).
            width: pixels (160-1600). Images are limited to 1024 px on return.
            height: pixels (160-1600).
        """
        params = _view_params(camera, paint, state, parts, hide, highlight, section, rays, outcome, labels, width, height)
        return _png_content(api().get_bytes(_view_path(run, revision, "view.png"), params, timeout=SLOW_S))

    @mcp.tool(annotations=READ_ONLY)
    def get_view_info(
        run: str | None = None,
        revision: str | None = None,
        camera: str = "iso",
        paint: str = "roles",
        state: str | None = None,
        parts: str | None = None,
        hide: str | None = None,
        highlight: str | None = None,
        section: str | None = None,
        rays: int = 0,
        outcome: str | None = None,
        labels: bool = True,
        width: int = 960,
        height: int = 640,
        at: str | None = None,
    ) -> Any:
        """The numbers behind get_view_image (call with the same arguments): camera vectors, scale, bounds, colour-bar
        range, the visible parts with their pixel positions, and the world position, part and face seen at pixels you
        ask about with `at`.

        Args:
            run: run id. revision: revision id. camera, paint, state, parts, hide, highlight, section, rays, outcome,
                labels, width, height: as for get_view_image.
            at: pixels to look up, 'px,py;px,py' (pixels of the full-size image as rendered, before any downscale).
        """
        params = _view_params(camera, paint, state, parts, hide, highlight, section, rays, outcome, labels, width, height)
        params["at"] = at
        return finish(api().get_json(_view_path(run, revision, "view-info"), params, timeout=SLOW_S))


def _view_path(run: str | None, revision: str | None, leaf: str) -> str:
    if run:
        return f"/api/runs/{run}/{leaf}"
    if revision:
        return f"/api/revisions/{revision}/{leaf}"
    raise ValueError("Give a run id or a revision id.")


def _view_params(camera, paint, state, parts, hide, highlight, section, rays, outcome, labels, width, height) -> dict[str, Any]:
    return {
        "camera": camera, "paint": paint, "state": state, "parts": parts, "hide": hide, "highlight": highlight,
        "section": section, "rays": rays or None, "outcome": outcome, "labels": 1 if labels else 0,
        "width": width, "height": height,
    }
