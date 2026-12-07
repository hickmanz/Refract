"""Knowledge for the agent: the ``refract://guide`` resource and the ``design_review`` prompt."""

from __future__ import annotations

GUIDE = """\
# Refract guide for AI assistants

Refract is a Monte-Carlo ray-tracing simulator for LED light pipes, light bars and diffusers. You read results through
this server; you cannot edit CAD. Geometry advice must be given as **named faces/regions with coordinates** for the user
to change in their CAD tool.

## 1. How to read the numbers

**Efficiency** = light through the exit surface / light emitted by the LEDs (fractions of emitted flux).

**Pass-through exits.** With pass-through on, light that crosses the exit surface *carries on* and may be counted again
later as escaped or absorbed elsewhere. The loss bar therefore *excludes* pass-through light, so efficiency + loss rows
can look like more than 100 % if you add them naively. Always check whether pass-through was on (digest settings).

**"Comes from" / "goes to"** = the last *tagged* surface before the light arrived (or the next tagged one). Untagged,
clear parts (the pipe itself is the typical one) are invisible. So "housing A is the source of housing B" usually means
the light travelled through the untagged pipe from A to B. Call `get_tag_coverage` before trusting any attribution.

**Loss rows.**
- *Absorbed (volume)*: absorbed inside a bulk material (dye, filler, long path in lossy plastic).
- *Absorbed (surface)*: absorbed at a surface hit (housing, PCB, absorbing finish, imperfect mirror).
- *Escaped*: left the model into the environment without reaching the exit (e.g. through the pipe sides).
- *Leaked (mesh holes)*: rays that slipped through gaps in the mesh. This is a model-quality problem, not physics:
  fix the CAD/mesh before drawing conclusions.
- *Bounce limit*: rays stopped at the maximum bounce count (raise the limit if large).
- *Roulette*: energy removed by Russian roulette; statistically unbiased, only noise.

**Noise.** Maps carry per-pixel Monte-Carlo noise (map noise in the digest). Only trust differences larger than the noise.
Use low-ray *screening* runs to rank ideas, then confirm the winner with a full-ray run. Never over-interpret a
difference reported as "within noise" by `compare_runs`.

**LED data** are estimates from datasheets (about +/-40 % on absolute flux/intensity). Trust relative changes between
runs of the same model far more than absolute lumens.

## 2. Playbook: light-pipe levers and typical effects

- **Fresnel losses**: about 4-5 % per air/plastic boundary crossing (about 8-9 % for an in+out pair). Avoid extra
  boundaries; index-matched or bonded coupling removes them.
- **Total internal reflection**: polycarbonate n~1.585 has a critical angle of about 39 deg from the surface normal.
  A ray hitting a pipe side wall at less than 39 deg incidence (i.e. travelling steeply, more than ~51 deg off a straight
  pipe's axis) leaks out of the side. Light entering a flat end face from air is refracted to within ~39 deg of the axis
  and stays guided in a straight pipe; leaks come from bends, tapers, slanted or curved entry faces, LEDs embedded in or
  index-coupled to the plastic, and scatter/extraction features. Acrylic (n~1.49) has a ~42 deg critical angle.
- **Walls**: reflective or air-gapped walls recycle escaping light back into the pipe. An absorbing housing next to the
  pipe is a loss: it turns every escaping ray into heat. A white/reflective housing is the usual upper-bound test.
- **Diffuser loading (TiO2 etc.)** trades efficiency against uniformity. Heavy loading scatters strongly and wastes light by
  back-scatter and absorption; a real project went from 21 % to 40 % efficiency going from TiO2 to clear. Try the lowest
  loading that still meets the uniformity target; compare loading steps with a sweep.
- **Coupling**: LED-to-pipe distance and the entry face. A smaller gap and a larger entry face catch more of the LED's
  emission; a lens or a shaped entry changes the angular spread inside the pipe (narrower is better for TIR).
- **Extraction features** (texture, dots, notches, taper) set uniformity along the pipe; place them where the run shows
  low exitance, and expect them to cost some efficiency.
- **LED count / drive**: more LEDs or higher drive raise brightness but not efficiency. They help only if the target is
  luminance, and spacing governs uniformity (hot spots near the LEDs).

## 3. Analysis loop

1. **Baseline first.** `get_run_digest` of the baseline run. Check, in order: noise trust, pass-through, tag coverage,
   mesh leaks. Fix interpretation before hypothesising.
2. **Hypotheses with evidence.** For each, name the numbers that support it (loss row, face, coordinates) and the playbook
   lever it points to. Use `get_body_attribution`, `get_hit_map`, `get_flow`, `get_guidance`, `get_image`.
3. **Experiments.** When experiment tools exist, *propose a plan with its cost and wait for the user's explicit
   confirmation* before anything runs. Change one thing per experiment. Use fewer rays for screening and a full run to
   confirm. Always compare against the *same* baseline with `compare_runs`. Check `estimate_run_cost` first.
4. **Report.** Conclusions with evidence and noise caveats, then geometry advice as named faces/regions with
   coordinates (part path, face id, position), and what each change should do. Say clearly what is a measured result,
   what is a hypothesis, and what could not be tested.

## 3b. Verification protocol (do not skip)

`get_run_digest` carries the verification for you; do not conclude from the headline efficiency alone.
- Read `checks` (pass/warn/fail) and `nextChecks` first. Any warn/fail must be addressed or stated in your report.
- Per detector, `views` give luminance, uniformity and flux at several viewing cones, `exitance` the total exit
  quantity and `angular` the angular spread. Efficiency does not depend on the cone; luminance and uniformity do. A
  conclusion about brightness or uniformity must hold across the cones the user cares about (see `cone_sensitivity`).
- A before/after claim needs: same baseline, `compare_runs` marks the difference real, noise is trusted at the
  detector you quote, and efficiency (total exit) and luminance (cone) are both reported, not one of them.
- When a result looks surprising, re-check with `get_view_image` (see the geometry) before theorising.

## 3c. Seeing the 3D design

You cannot see the CAD, but you can get a spatial picture:
- `get_scene_layout`: parts by role, bounding boxes, LED positions and facing, which parts touch the pipe and on which
  side. Start with its `summary` sentences.
- `get_ray_profile`: where along the pipe the light leaves, exits or is absorbed, and which body absorbs it.
- `get_geometry_hints`: ranked faces/parts with coordinates, reasons (hypotheses) and probes.
- `get_view_image` + `get_view_info`: pictures of the model (by role, or painted by absorbed/incident light, with parts
  hidden, sections, highlights, rays) and a pixel-to-world lookup. Use the 'axis' camera with a section to look down the
  pipe, and hide the housing to see the pipe. Roles are a name-based heuristic; check labels.
Always quote geometry advice with part path, face id and coordinates taken from these tools, and mark it as a hypothesis
until an experiment confirms it.

## 4. Tool hints
- Responses are compact on purpose; lists are cut and marked with a `truncated` note. Ask for a narrower view
  (a state, a body, a detector) instead of more rows.
- `get_image` is only worth calling when you can look at images; pick a luminance map for uniformity, `render` for a
  picture of the exit surface.
- Ids come from `list_projects`, `get_project_overview` and `list_runs`.
"""


def design_review_text(project: str | None = None, focus: str | None = None) -> str:
    scope = f"Project: {project}." if project else "First call list_projects and ask the user which project if it is not obvious."
    focus_line = f"\nUser's focus: {focus}\n" if focus else ""
    return f"""\
You are a careful optical design assistant for the Refract LED light-pipe simulator. {scope}{focus_line}
Read the `refract://guide` resource first; it defines the metrics and the pitfalls of this tool.

Follow this loop:

1. Baseline. Use get_project_overview and list_runs to find the baseline run, then get_run_digest. Before anything else,
   check: (a) is the map noise small enough to trust, (b) was pass-through on (loss bar excludes pass-through light),
   (c) get_tag_coverage: which parts are untagged, so attribution ("comes from") is only the last tagged surface,
   (d) leaked/mesh-hole and bounce-limit losses. State what you found. List every warn/fail in the digest `checks`, and
   quote luminance at more than one viewing cone (digest `views`) together with total exit efficiency. Then call
   get_scene_layout and get_ray_profile to place the losses in space, and get_geometry_hints for candidate faces.
2. Hypotheses. List 2-4 ranked hypotheses for why efficiency/uniformity is what it is. Each needs evidence from tools
   (numbers and named faces) and the playbook lever it suggests. Do not guess beyond the evidence; say what you cannot see.
3. Experiments. If experiment tools are available: propose a plan with its estimated cost (estimate_run_cost) and WAIT for
   the user to confirm before anything runs. One change per experiment; use fewer rays to screen, a full run to confirm;
   always compare against the same baseline with compare_runs and call out differences within noise as not real.
   After each experiment re-read the new run digest `checks` and compare efficiency AND cone luminance, not one number.
   If no experiment tools exist, suggest the experiments the user could run in Refract (sweeps, finish changes).
4. Report. Give conclusions with evidence and uncertainty, then geometry advice as named faces/regions with coordinates
   (part path, face id, location) because you cannot edit the CAD. Offer the next best experiment.

Guardrails: never present within-noise differences as real; never trust attribution without checking tag coverage; LED
absolute data are +/-40 % estimates; keep tool calls focused and prefer digests over raw detail.
"""
