"""Technical architecture agent (template-based). Chooses a template, or blocks honestly when none fits."""

from __future__ import annotations

from .. import templates
from ..models import (
    ApiContract,
    Component,
    GeneratedBy,
    IntegrationStatus,
    TechnicalDesign,
)
from . import AgentContext, BlockedError, HandlerResult, Usage, idea_text

GEN = GeneratedBy(method="template", provider="template", model=None)


def run_design(ctx: AgentContext) -> HandlerResult:
    spec = ctx.prior["requirements"]
    brief = ctx.prior["research_prd"]
    text = idea_text(ctx.idea, ctx.answer) + " " + spec["summary"].lower()
    tpl = templates.find(text)
    if tpl is None:
        raise BlockedError(
            "No generation template matches this idea. Free-form code generation needs an LLM provider, which is not "
            f"built or configured yet. Available templates: {', '.join(templates.REGISTRY) or 'none'}."
        )
    d = tpl.design
    integration_status = [
        IntegrationStatus(
            name=i["name"],
            state="not_implemented",
            note="Not built in this package. Live use is blocked until credentials exist: "
            + (", ".join(c["name"] for c in spec["required_credentials"] if c["for_integration"] == i["name"]) or "none listed"),
        )
        for i in spec["integrations"]
        if "LLM" not in i["name"]
    ]
    assumptions = [a["statement"] for a in spec["assumptions"]] + [
        "The package only drafts replies; a human sends them. This is a deliberate safe default, not a technical limit."
    ]
    design = TechnicalDesign(
        generated_by=GEN,
        template_id=tpl.id,
        template_version=tpl.version,
        rationale=(
            f"Template '{tpl.title}' matched the idea. It is chosen over a larger stack because the smallest useful version "
            f"in the requirements is one end-to-end flow: {spec['smallest_useful_v1'][:200]}"
        ),
        components=[Component(name=n, responsibility=r) for n, r in d["components"]],
        data_flow=d["data_flow"],
        api_contracts=[ApiContract(**c) for c in d["api_contracts"]],
        data_model=d["data_model"],
        auth=d["auth"],
        error_handling=d["error_handling"],
        rate_limits=d["rate_limits"],
        external_dependencies=d["external_dependencies"],
        deployment_topology=d["deployment_topology"],
        testing_strategy=d["testing_strategy"],
        cost_estimate="No cost to build or run locally. Third-party provider costs listed in the requirements are not estimated here.",
        integration_status=integration_status,
        assumptions=assumptions,
    )
    _ = brief
    return HandlerResult(design, Usage(provider="heuristic", usd=0.0, estimated=False))
