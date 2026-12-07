"""REST routes of the AI design assistant (``/api/agent``): sandbox variants, typed patches, plans with confirmation, ledger.

All logic is in :mod:`refract.agent_api`. There is no delete route for runs, revisions, projects or the library.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/agent", tags=["agent"])


class SandboxBody(BaseModel):
    projectId: str
    fromVariantId: str
    name: str
    note: str | None = None


class PatchBody(BaseModel):
    ops: list[dict] = Field(description="typed operations, see POST /api/agent/variants/{variantId}/patch")
    revisionId: str | None = None  # geometry the patch is validated on (default: the newest ready revision of the sandbox's source)


class ExperimentBody(BaseModel):
    id: str
    hypothesis: str
    kind: str  # "patch" | "sweep"
    ops: list[dict] | None = None
    sweep: dict | None = None  # {parameter, part, values, axis?}
    settings: dict | None = None  # {rays, seed, target_noise, one_channel_per_led, solver, analysis, analysis_rays}


class PlanBody(BaseModel):
    revisionId: str
    variantId: str
    title: str
    experiments: list[ExperimentBody]


class ApproveBody(BaseModel):
    approvedBy: str = "user"


class VerdictBody(BaseModel):
    verdict: str
    note: str | None = None


@router.post("/variants")
def create_sandbox_variant(body: SandboxBody) -> dict:
    """Copy the setup of ``fromVariantId`` into a new agent-owned sandbox variant (the user's variant is never touched).

    -> ``{id, name, projectId, designId, agent: true, note, sourceVariantId, planId, created, revisionIds, geometryRevisionId}``.
    ``geometryRevisionId`` is the revision to use as ``revisionId`` in plans (a sandbox variant has no CAD of its own)."""
    from . import agent_api

    return agent_api.create_sandbox_variant(body.projectId, body.fromVariantId, body.name, body.note)


@router.get("/variants")
def list_sandbox_variants(projectId: str) -> dict:
    """The agent-owned variants of a project: ``{variants: [...]}`` (same item shape as the create response)."""
    from . import agent_api

    return {"variants": agent_api.list_sandbox_variants(projectId)}


@router.post("/variants/{variantId}/patch")
def patch_variant(variantId: str, body: PatchBody) -> dict:
    """Apply typed operations to an agent-owned variant (403 for any other variant; all-or-nothing, 400 with a reason on any invalid op).

    Operations (``op`` and its fields):

    * ``set_part_finish``    ``match`` (part pattern, wildcards), ``finish`` (library finish id)
    * ``set_part_material``  ``match``, ``material`` (library material id)
    * ``set_part_offset``    ``match``, ``offset`` ``[x, y, z]`` mm (replaces this pattern's own offset rule; other matching rules still add)
    * ``set_led_drive``      ``state`` (state id or name), ``drive`` ``{key: 0..10}`` merged into the state's drive (keys like ``"led1/*"``)
    * ``add_analysis_group`` ``name``, ``faces`` ``[{part, face?}]``
    * ``set_detector_option`` ``detector`` (id or name), ``key`` in cone_deg | resolution | pass_through | view_el | view_az, ``value``

    -> ``{variantId, projectId, applied, diff: [str], warnings: [str], validatedOnRevisionId}``."""
    from . import agent_api

    return agent_api.patch_variant(variantId, body.ops, body.revisionId)


@router.post("/plans")
def propose_plan(body: PlanBody) -> dict:
    """Validate a batch of experiments against an agent-owned baseline variant and store it as ``proposed``. Nothing runs.

    -> ``{planId, status: "proposed", title, projectId, revisionId, variantId,
    experiments: [{id, hypothesis, kind, changes: [str], runs, rays (per channel), channels, raysTotal, estSeconds, warnings}],
    totals: {runs, rays (traced in total), estSeconds}, caps: {...}}``. 400 when a cap is exceeded or anything is invalid."""
    from . import agent_api

    return agent_api.propose_plan(body.revisionId, body.variantId, body.title, [e.model_dump(exclude_none=True) for e in body.experiments])


@router.get("/plans/{planId}")
def get_plan(planId: str) -> dict:
    """The stored plan. ``status``: proposed | approved | running | done | cancelled. Each experiment has ``status``
    (proposed | running | done | failed | cancelled), ``childVariantId``, ``runIds`` and ``runStatuses: [{runId, name, status, error, progress}]``."""
    from . import agent_api

    return agent_api.get_plan(planId)


@router.post("/plans/{planId}/approve")
def approve_plan(planId: str, body: ApproveBody | None = None) -> dict:
    """The human confirmation step (proposed -> approved). -> ``{planId, status, approved: {by, at}}``."""
    from . import agent_api

    return agent_api.approve_plan(planId, (body or ApproveBody()).approvedBy)


@router.post("/plans/{planId}/run")
def run_plan(planId: str) -> dict:
    """Execute an approved plan (409 unless approved, or while another plan executes; 403 if the baseline is not a sandbox).
    -> the plan as in ``GET /plans/{planId}`` with ``status: "running"`` and the run ids."""
    from . import agent_api

    return agent_api.run_plan(planId)


@router.post("/plans/{planId}/cancel")
def cancel_plan(planId: str) -> dict:
    """Cancel a proposed, approved or running plan and the (agent-owned) runs it started. -> ``{planId, status, cancelledRuns}``."""
    from . import agent_api

    return agent_api.cancel_plan(planId)


@router.get("/ledger")
def get_ledger(projectId: str) -> dict:
    """The experiment ledger of a project, oldest first: ``{entries: [{id, planId, planTitle, experimentId, hypothesis, changes,
    baselineVariantId, variantId, revisionId, runIds, created, verdict, note}]}``."""
    from . import agent_api

    return {"entries": agent_api.ledger(projectId)}


@router.post("/ledger/{entryId}/verdict")
def record_verdict(entryId: str, body: VerdictBody) -> dict:
    """Record the conclusion for a ledger entry. -> the updated entry."""
    from . import agent_api

    return agent_api.record_verdict(entryId, body.verdict, body.note)
