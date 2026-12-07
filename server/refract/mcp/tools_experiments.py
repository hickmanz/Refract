"""Experiment tools: sandbox variants, typed setup patches, propose / approve+run plans, ledger.

Nothing here can change the user's own setup (patches only apply to agent-owned sandbox variants, the server enforces it)
and nothing runs until a plan is approved. ``approve_and_run_plan`` asks the user directly through MCP elicitation when the
client supports it; otherwise the agent must pass ``user_confirmed=True`` after really asking the user in the chat.
No tool deletes anything.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from .client import RefractError, get_client
from .tools_read import finish

WRITES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
STARTS_RUNS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False, title="Approve and start a simulation plan")
MAX_WAIT_S = 110.0


class _Confirm(BaseModel):
    approve: bool = Field(description="Start these simulation runs?")


def _plan_summary(plan: dict) -> str:
    totals = plan.get("totals", {})
    lines = [f"Plan '{plan.get('title', '')}': {totals.get('runs', '?')} run(s), about {round(totals.get('estSeconds', 0) / 60.0, 1)} min of compute."]
    for e in plan.get("experiments", []):
        lines.append(f"- {e.get('id')}: {e.get('hypothesis', '')} ({e.get('runs', 1)} run(s); " + "; ".join(e.get("changes", [])[:3]) + ")")
    return "\n".join(lines)


def register(mcp: FastMCP) -> None:
    api = get_client

    @mcp.tool(annotations=WRITES)
    def create_sandbox_variant(project: str, from_variant: str, name: str, note: str | None = None) -> Any:
        """Create an agent-owned sandbox copy of a variant's setup. Experiments run on sandboxes, never on the user's setup.

        Args:
            project: project id (list_projects).
            from_variant: the variant whose setup to copy (the baseline you analysed).
            name: short name for the sandbox, e.g. "AI: reflective housing".
            note: optional reason, shown to the user.
        Returns the sandbox variant, including `geometryRevisionId`, the revision id to pass to propose_experiments.
        """
        return finish(api().post_json("/api/agent/variants", {"projectId": project, "fromVariantId": from_variant, "name": name, "note": note}))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def list_sandbox_variants(project: str) -> Any:
        """List the agent-owned sandbox variants of a project."""
        return finish(api().get_json("/api/agent/variants", {"projectId": project}))

    @mcp.tool(annotations=WRITES)
    def patch_sandbox(variant: str, ops: list[dict], revision: str | None = None) -> Any:
        """Apply typed setup changes to a SANDBOX variant (all or nothing; the server rejects non-sandbox variants).

        Each op is a dict. Allowed ops:
          {"op":"set_part_finish","match":"<part pattern>","finish":"<finish id>"}
          {"op":"set_part_material","match":"<part pattern>","material":"<material id>"}
          {"op":"set_part_offset","match":"<part pattern>","offset":[x,y,z]}   (mm)
          {"op":"set_led_drive","state":"<state id or name>","drive":{"led1/R":0..10}}
          {"op":"add_analysis_group","name":"...","faces":[{"part":"<pattern>","face":<int, optional>}]}
          {"op":"set_detector_option","detector":"<id or name>","key":"cone_deg|resolution|pass_through|view_el|view_az","value":...}
        Look up valid part patterns, finish and material ids with get_setup / list_library first.

        Args:
            variant: sandbox variant id (create_sandbox_variant).
            ops: the operations (at most 40).
            revision: optional geometry revision to validate against (default: the sandbox source's newest).
        Returns a human-readable diff and warnings. Nothing is simulated by this call.
        """
        return finish(api().post_json(f"/api/agent/variants/{variant}/patch", {"ops": ops, "revisionId": revision}))

    @mcp.tool(annotations=WRITES)
    def propose_experiments(revision: str, variant: str, title: str, experiments: list[dict]) -> Any:
        """Propose a batch of experiments. This validates and costs them but starts NOTHING.

        Each experiment: {"id":"short-id","hypothesis":"what you expect and why","kind":"patch"|"sweep",
        "ops":[...patch ops as in patch_sandbox...] (kind patch; empty ops re-runs the baseline),
        "sweep":{"parameter":"tio2_wt_pct|diameter_um|mus|offset_mm","part":"<pattern>","values":[...],"axis":"x|y|z"} (kind sweep),
        "settings":{"rays":..., "seed":..., "target_noise":..., "solver":"cpu|gpu", "analysis":true}}.
        Rules of thumb: change ONE thing per experiment; include a baseline re-run with the same rays and seed if the previous run
        used different settings; use fewer rays to screen, then confirm winners at full rays.

        Args:
            revision: geometry revision id (the sandbox's `geometryRevisionId`).
            variant: the sandbox variant used as the baseline for the plan.
            title: short plan title.
            experiments: the experiments (at most 12 runs in total).
        Returns the plan with per-experiment run counts and estimated seconds, and the caps. Show this to the user, then call
        approve_and_run_plan only after they agree.
        """
        plan = api().post_json("/api/agent/plans", {"revisionId": revision, "variantId": variant, "title": title, "experiments": experiments})
        return finish(plan)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def get_plan(plan: str) -> Any:
        """Status of a plan: per experiment the child variant, run ids and run statuses (queued, running, done, failed)."""
        return finish(api().get_json(f"/api/agent/plans/{plan}"))

    @mcp.tool(annotations=STARTS_RUNS)
    async def approve_and_run_plan(plan: str, ctx: Context, user_confirmed: bool = False) -> Any:
        """Approve a proposed plan and start its runs. Only call this after showing the plan to the user and getting their OK.

        If the client supports it, the user is asked directly to confirm. Otherwise `user_confirmed` must be True, which you may
        only set after the user has explicitly agreed in the conversation.

        Args:
            plan: plan id from propose_experiments.
            user_confirmed: explicit confirmation from the user (used when the client cannot ask).
        """
        client = api()
        current = client.get_json(f"/api/agent/plans/{plan}")
        if current.get("status") not in ("proposed", "approved"):
            raise RefractError(f"Plan {plan} is '{current.get('status')}', so it cannot be started.")
        approved = False
        try:
            res = await ctx.elicit(message=_plan_summary(current) + "\nStart these runs?", schema=_Confirm)
            if res.action != "accept" or not getattr(res.data, "approve", False):
                return {"started": False, "reason": "The user did not approve the plan.", "planId": plan}
            approved = True
        except Exception:  # the client cannot ask: fall back to the explicit flag
            approved = False
        if not approved and not user_confirmed:
            return {
                "started": False,
                "reason": "This client cannot ask the user to confirm. Show the plan to the user, and call again with user_confirmed=true only after they agree.",
                "plan": finish(current),
            }
        if current.get("status") == "proposed":
            client.post_json(f"/api/agent/plans/{plan}/approve", {"approvedBy": "user"})
        return finish(client.post_json(f"/api/agent/plans/{plan}/run", {}))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def wait_for_plan(plan: str, timeout_s: float = 90.0) -> Any:
        """Wait (up to ~110 s per call) until a running plan is done, then return its status. Call again if it is still running.

        Args:
            plan: plan id.
            timeout_s: how long to wait in this call (capped at 110).
        """
        deadline = time.monotonic() + max(1.0, min(float(timeout_s), MAX_WAIT_S))
        client = api()
        while True:
            cur = client.get_json(f"/api/agent/plans/{plan}")
            if cur.get("status") not in ("running", "approved"):
                return finish(cur)
            if time.monotonic() >= deadline:
                out = finish(cur)
                if isinstance(out, dict):
                    out["stillRunning"] = True
                return out
            await asyncio.sleep(3.0)

    @mcp.tool(annotations=WRITES)
    def cancel_plan(plan: str) -> Any:
        """Cancel a plan and stop its runs (only runs started by that plan)."""
        return finish(api().post_json(f"/api/agent/plans/{plan}/cancel", {}))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def get_experiment_ledger(project: str) -> Any:
        """The experiments the agent has run in a project: hypothesis, changes, run ids and any recorded verdict."""
        return finish(api().get_json("/api/agent/ledger", {"projectId": project}))

    @mcp.tool(annotations=WRITES)
    def record_verdict(entry: str, verdict: str, note: str | None = None) -> Any:
        """Record the conclusion of an experiment (after comparing its run with the baseline via compare_runs).

        Args:
            entry: ledger entry id (get_experiment_ledger).
            verdict: short conclusion, e.g. "helped: +9 points efficiency, significant" (1 to 200 characters).
            note: optional longer note.
        """
        return finish(api().post_json(f"/api/agent/ledger/{entry}/verdict", {"verdict": verdict, "note": note}))
