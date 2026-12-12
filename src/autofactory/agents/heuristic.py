"""Offline, free, deterministic agents. Rule-based: they structure what the owner wrote and flag gaps.

They do NOT research anything and do not know current prices or platform rules. Every artifact they emit
says `method: heuristic`.
"""

from __future__ import annotations

from ..models import (
    AcceptanceCriterion,
    Assumption,
    CostItem,
    CredentialNeed,
    Feasibility,
    Feature,
    GeneratedBy,
    Integration,
    MvpScope,
    ProductBrief,
    RequirementsSpec,
    UserFlow,
)
from . import AgentContext, HandlerResult, Usage, idea_text
from .knowledge import FEATURE_HINTS, INTEGRATIONS, PERSONAL_DATA_WORDS

GEN = GeneratedBy(method="heuristic", provider="heuristic", model=None)


def detect_integrations(text: str) -> list[str]:
    padded = f" {text} "
    return [key for key, d in INTEGRATIONS.items() if any(k in padded for k in d["kw"])]


def _shorten(s: str, n: int = 160) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _is_vague(ctx: AgentContext, found: list[str]) -> bool:
    if ctx.answer:  # the one question is only ever asked once
        return False
    idea = ctx.idea
    words = idea.idea.split()
    return len(words) < 4 or (not idea.problem and not idea.solution and not found)


def run_requirements(ctx: AgentContext) -> HandlerResult:
    idea = ctx.idea
    text = idea_text(idea, ctx.answer)
    found = detect_integrations(text)
    vague = _is_vague(ctx, found)

    confirmed: list[str] = [f"[owner:idea] {_shorten(idea.idea, 300)}"]
    for label, value in (
        ("problem", idea.problem),
        ("target_customer", idea.target_customer),
        ("solution", idea.solution),
        ("preferred_technology", idea.preferred_technology),
        ("deployment_environment", idea.deployment_environment),
        ("business_objective", idea.business_objective),
    ):
        if value:
            confirmed.append(f"[owner:{label}] {_shorten(value, 300)}")
    confirmed += [f"[owner:feature] {f}" for f in idea.expected_features]
    if ctx.answer:
        confirmed.append(f"[owner:answer] {_shorten(ctx.answer, 300)}")

    assumptions: list[Assumption] = []
    missing: list[str] = []

    def assume(statement: str, basis: str) -> None:
        assumptions.append(Assumption(id=f"A{len(assumptions) + 1}", statement=statement, basis=basis))

    if not idea.target_customer:
        missing.append("Target customer is not stated.")
        assume("The first customer is a small business owner with no technical staff.", "default; replace when known")
    if not idea.problem:
        missing.append("The concrete problem and who has it is not stated.")
    if not idea.solution:
        missing.append("The intended behaviour of the solution is not stated.")
        assume("The smallest useful version handles one input type and returns one structured result.", "default MVP rule")
    if not idea.preferred_technology:
        assume("Python 3 with FastAPI and tests (the factory default); no paid services required to build it.", "no technology preference given")
    if not idea.deployment_environment:
        assume("Runs locally or in a container first; no production deployment in version 1.", "no environment given; keeps cost at zero")
    if not idea.business_objective:
        missing.append("Business objective (lead magnet, paid install, client project) is not stated.")
    if not idea.publishing_preference:
        assume("Nothing is published publicly until the owner approves; publishing policy defaults to private.", "safe default")
    assume("English-language input and output only.", "default; reversible")

    integrations = [
        Integration(name=INTEGRATIONS[k]["name"], purpose=INTEGRATIONS[k]["purpose"]) for k in found
    ]
    creds = [
        CredentialNeed(name=n, for_integration=INTEGRATIONS[k]["name"], note=note)
        for k in found
        for n, note in INTEGRATIONS[k]["creds"]
    ]
    costs = [CostItem(item=INTEGRATIONS[k]["cost"][0], kind=INTEGRATIONS[k]["cost"][1], note=INTEGRATIONS[k]["cost"][2]) for k in found]
    if not costs:
        costs = [CostItem(item="Build and local run", kind="free", note="Runs on the owner's machine with no paid service.")]

    security = [
        "Treat every inbound payload, message and web page as untrusted data: validate it, never execute it.",
        "Keep keys and tokens in environment variables or a secret store; never in code, logs, examples or generated repos.",
    ]
    if any(w in text for w in PERSONAL_DATA_WORDS):
        security.append(
            "End-customer personal data is involved: collect only what is needed, mask it in logs, define retention, and get consent where messaging or calling is involved."
        )
    for k in found:
        security += INTEGRATIONS[k]["security"]

    score = len(found) + (2 if "voice" in found else 0) + len(idea.expected_features) // 4
    complexity = "low" if score <= 2 else "medium" if score <= 5 else "high"

    reasons: list[str] = []
    if vague:
        verdict = "needs_clarification"
        reasons.append("The idea is too thin to scope safely without one answer from the owner.")
    elif creds:
        verdict = "feasible_with_blockers"
        reasons.append("A mock-first build is possible now; live testing is blocked until the credentials listed above exist.")
        reasons.append("Nothing about provider capabilities is assumed to work until it is tested against that provider.")
    else:
        verdict = "feasible"
        reasons.append("No external credentials are needed for a local version.")

    core = idea.solution or idea.idea
    v1 = (
        f"One end-to-end flow: {_shorten(core, 200)} Run locally with synthetic data and mocked integrations, "
        "with unit tests and a README. Live integrations stay BLOCKED until their credentials are provided."
    )

    question = None
    if vague:
        question = "In one sentence: who is the first customer, and what single task should this do for them?"

    summary = _shorten(f"{idea.title or idea.idea}: {core}", 300)
    spec = RequirementsSpec(
        generated_by=GEN,
        summary=summary,
        confirmed_requirements=confirmed,
        assumptions=assumptions,
        missing_requirements=missing,
        integrations=integrations,
        feasibility=Feasibility(verdict=verdict, reasons=reasons),
        operating_costs=costs,
        security_privacy=security,
        required_credentials=creds,
        complexity=complexity,
        smallest_useful_v1=v1,
        blocking_question=question,
    )
    return HandlerResult(spec, Usage(provider="heuristic", usd=0.0, estimated=False))


def run_product_brief(ctx: AgentContext) -> HandlerResult:
    idea = ctx.idea
    spec = ctx.prior["requirements"]
    text = idea_text(idea, ctx.answer)
    found = detect_integrations(text)

    features: list[Feature] = []
    for f in idea.expected_features:
        features.append(Feature(id=f"F{len(features) + 1}", name=f, priority="must", source="owner"))
    padded = f" {text} "
    seen = {f.name for f in features}
    for kws, name in FEATURE_HINTS:
        if any(k in padded for k in kws) and name not in seen:
            features.append(Feature(id=f"F{len(features) + 1}", name=name, priority="should", source="inferred"))
            seen.add(name)
    if not features:
        features.append(Feature(id="F1", name="Accept a validated input and return one structured result", priority="must"))
    for name in (
        "Log events without sensitive data",
        "Configure through environment variables with a safe example file",
    ):
        features.append(Feature(id=f"F{len(features) + 1}", name=name, priority="must"))

    must = [f.name for f in features if f.priority == "must"]
    later = [f.name for f in features if f.priority != "must"]
    mvp = MvpScope(
        in_scope=must + [spec["smallest_useful_v1"]],
        out_of_scope=later + ["Live production deployment", "Any message, call or post to a real person"],
    )

    flows = [
        UserFlow(
            name="Primary flow",
            steps=[
                "Input arrives (form, API call or webhook).",
                "System validates the payload and rejects bad input with a clear error.",
                f"System performs the core task: {_shorten(idea.solution or idea.idea, 140)}",
                "System returns or stores a structured result.",
                "Failures are logged without sensitive data and surfaced for review.",
            ],
        )
    ]
    if "whatsapp" in found:
        flows.append(
            UserFlow(
                name="Inbound WhatsApp message",
                steps=[
                    "Webhook request arrives; signature is verified.",
                    "Duplicate deliveries are detected and ignored.",
                    "Conversation is looked up or created.",
                    "Reply is drafted; sent only through the official API once credentials exist.",
                ],
            )
        )

    criteria = [
        AcceptanceCriterion(id="AC1", statement="A valid sample input produces a result that matches the output schema.", how_to_verify="Unit test with a synthetic payload."),
        AcceptanceCriterion(id="AC2", statement="Invalid or oversized input is rejected with a clear error and no side effects.", how_to_verify="Unit tests with malformed payloads."),
        AcceptanceCriterion(id="AC3", statement="No secret or personal data appears in logs or the repository.", how_to_verify="Secret scan plus a log-output test."),
        AcceptanceCriterion(id="AC4", statement="Every external integration is labelled mocked or live; none is reported live without a live test.", how_to_verify="Review of the test report status labels."),
    ]
    if "whatsapp" in found:
        criteria.append(
            AcceptanceCriterion(id=f"AC{len(criteria) + 1}", statement="A repeated webhook delivery does not create a duplicate reply.", how_to_verify="Idempotency unit test.")
        )

    problem = idea.problem or "Not stated by the owner."
    solution = idea.solution or "Not stated by the owner."
    if idea.problem and idea.solution:
        value = f"For {idea.target_customer or 'the target customer (not yet stated)'}: {_shorten(idea.solution, 160)} Today: {_shorten(idea.problem, 160)}"
    else:
        value = "A customer-value statement cannot be written yet: the owner has not stated both the problem and the solution."

    brief = ProductBrief(
        generated_by=GEN,
        research_status="not_performed",
        research_note=(
            "No market or competitor research was performed (offline heuristic mode, no web research configured). "
            "The list below is what to investigate, not findings. No customers, metrics or testimonials are asserted."
        ),
        intended_user=idea.target_customer or "Not stated (see assumptions in the requirements).",
        problem_statement=f"Problem: {problem} Proposed solution: {solution}",
        use_cases=[_shorten(idea.idea, 200)] + [f"Works with: {INTEGRATIONS[k]['name']}" for k in found],
        to_investigate=[
            "Existing alternatives and what customers use today",
            "How this differs from those alternatives (a hypothesis until checked)",
            "Current pricing and policy of every third-party service involved",
            "Legal, privacy and platform-policy constraints in the customer's country",
        ],
        features=features,
        mvp_scope=mvp,
        user_flows=flows,
        acceptance_criteria=criteria,
        test_plan=[
            "Syntax/compile, lint and type checks",
            "Unit tests with synthetic data",
            "Integration tests with mocks or sandboxes; label results 'Tested locally' or 'Tested against a sandbox'",
            "Secret and dependency scan before any release",
            "Smoke test of the documented run command",
        ],
        deployment_plan=[
            "Version 1: runs locally or in a container; no production deployment",
            "Production deployment only after owner approval, with credentials owned by the client",
        ],
        customer_value=value,
    )
    return HandlerResult(brief, Usage(provider="heuristic", usd=0.0, estimated=False))
