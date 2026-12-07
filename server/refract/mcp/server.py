"""Builds the Refract MCP server (FastMCP, stdio)."""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from . import guide, tools_experiments, tools_read, tools_spatial

# Add new tool modules here (each exposes ``register(mcp)``).
TOOL_MODULES = [tools_read, tools_experiments, tools_spatial]

INSTRUCTIONS = (
    "Tools to inspect LED light-pipe simulations in a running Refract app. Read the refract://guide resource first "
    "(metric definitions, pitfalls, playbook) or use the design_review prompt. Refract must be running on this machine."
)


def create_server() -> FastMCP:
    mcp = FastMCP("refract", instructions=INSTRUCTIONS)
    for module in TOOL_MODULES:
        module.register(mcp)

    @mcp.resource("refract://guide", name="refract_guide", title="Refract guide", mime_type="text/markdown",
                  description="How to read Refract metrics, pitfalls, a light-pipe design playbook and the analysis loop.")
    def refract_guide() -> str:
        return guide.GUIDE

    @mcp.prompt(name="design_review", title="Design review", description="Review a light-pipe design: baseline, hypotheses, experiments, advice.")
    def design_review(project: str | None = None, focus: str | None = None) -> str:
        return guide.design_review_text(project, focus)

    return mcp


def main() -> None:
    create_server().run(transport="stdio")
