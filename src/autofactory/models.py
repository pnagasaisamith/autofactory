"""Typed contracts. Agents exchange these validated models, never free-form chat."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PublishingPolicy(StrEnum):
    public_open_source = "public_open_source"
    public_demo_paid_install = "public_demo_paid_install"
    public_template_paid_custom = "public_template_paid_custom"
    private_commercial = "private_commercial"
    private_client_specific = "private_client_specific"


class IdeaIn(BaseModel):
    """Module A intake form. Only `idea` is required: a rough idea must be accepted."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, max_length=120)
    idea: str = Field(min_length=5, max_length=4000)
    problem: str = Field(default="", max_length=4000)
    target_customer: str = Field(default="", max_length=1000)
    solution: str = Field(default="", max_length=4000)
    expected_features: list[str] = Field(default_factory=list, max_length=30)
    preferred_technology: str = Field(default="", max_length=500)
    deployment_environment: str = Field(default="", max_length=500)
    business_objective: str = Field(default="", max_length=1000)
    publishing_preference: PublishingPolicy | None = None
    priority: int = Field(default=3, ge=1, le=5, description="1 = highest, 5 = lowest")

    @field_validator("expected_features")
    @classmethod
    def _feature_len(cls, v: list[str]) -> list[str]:
        cleaned = [f.strip() for f in v if f and f.strip()]
        if any(len(f) > 200 for f in cleaned):
            raise ValueError("each expected feature must be 200 characters or fewer")
        return cleaned


class GeneratedBy(BaseModel):
    """Every artifact says how it was made, so heuristic output is never mistaken for research."""

    method: Literal["heuristic", "template", "llm"]
    provider: str
    model: str | None = None


# ---------------- Requirements (Module A/B) ----------------


class Assumption(BaseModel):
    id: str
    statement: str
    basis: str
    reversible: bool = True


class Integration(BaseModel):
    name: str
    purpose: str
    official_api_required: bool = True
    status: Literal["unconfigured", "configured", "blocked"] = "unconfigured"


class CredentialNeed(BaseModel):
    name: str
    for_integration: str
    note: str = ""  # where to get it; never a value


class CostItem(BaseModel):
    item: str
    kind: Literal["free", "usage_based", "subscription", "one_time", "unknown"]
    note: str


class Feasibility(BaseModel):
    verdict: Literal["feasible", "feasible_with_blockers", "needs_clarification"]
    reasons: list[str]


class RequirementsSpec(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    summary: str
    confirmed_requirements: list[str]  # only what the owner actually said
    assumptions: list[Assumption]  # everything inferred, reversible
    missing_requirements: list[str]
    integrations: list[Integration]
    feasibility: Feasibility
    operating_costs: list[CostItem]
    security_privacy: list[str]
    required_credentials: list[CredentialNeed]
    complexity: Literal["low", "medium", "high"]
    smallest_useful_v1: str
    blocking_question: str | None = None  # at most ONE, only if it cannot be safely assumed


# ---------------- Product brief / PRD (Module B) ----------------


class ResearchFinding(BaseModel):
    claim: str
    source_url: str = Field(min_length=8)  # no source, no finding


class Feature(BaseModel):
    id: str
    name: str
    priority: Literal["must", "should", "could"]
    source: Literal["owner", "inferred"] = "inferred"


class MvpScope(BaseModel):
    in_scope: list[str]
    out_of_scope: list[str]


class UserFlow(BaseModel):
    name: str
    steps: list[str]


class AcceptanceCriterion(BaseModel):
    id: str
    statement: str
    how_to_verify: str


class ProductBrief(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    research_status: Literal["not_performed", "performed"]
    research_note: str
    research_findings: list[ResearchFinding] = []
    intended_user: str
    problem_statement: str
    use_cases: list[str]
    to_investigate: list[str]  # competitors/alternatives to check: questions, not findings
    features: list[Feature]
    mvp_scope: MvpScope
    user_flows: list[UserFlow]
    acceptance_criteria: list[AcceptanceCriterion]
    test_plan: list[str]
    deployment_plan: list[str]
    customer_value: str

    @model_validator(mode="after")
    def _no_findings_without_research(self) -> ProductBrief:
        if self.research_status == "not_performed" and self.research_findings:
            raise ValueError("research findings present although research_status is not_performed")
        return self


# ---------------- Phase 2: design, generation, test, package ----------------


class Component(BaseModel):
    name: str
    responsibility: str


class ApiContract(BaseModel):
    method: str
    path: str
    request_summary: str
    success_response: str
    errors: list[str]


class IntegrationStatus(BaseModel):
    name: str
    state: Literal["not_implemented", "mocked", "blocked", "tested_sandbox", "tested_live"]
    note: str


class TechnicalDesign(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    template_id: str
    template_version: str
    rationale: str
    components: list[Component]
    data_flow: list[str]
    api_contracts: list[ApiContract]
    data_model: list[str]
    auth: str
    error_handling: list[str]
    rate_limits: str
    external_dependencies: list[str]
    deployment_topology: str
    testing_strategy: list[str]
    cost_estimate: str
    integration_status: list[IntegrationStatus]
    assumptions: list[str]


class GeneratedFile(BaseModel):
    path: str
    sha256: str
    bytes: int


class GenerationManifest(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    template_id: str
    template_version: str
    workspace: str
    files: list[GeneratedFile]
    fault_injected: str | None = None  # set only by the demo switch that exercises the repair loop


class CheckResult(BaseModel):
    name: str
    status: Literal["passed", "failed", "skipped", "not_run"]
    detail: str = ""


class RepairRound(BaseModel):
    round: int
    failure_summary: str
    action: str
    files_changed: list[str]


class CriterionResult(BaseModel):
    criterion_id: str
    statement: str
    status: Literal["passed", "failed", "blocked", "not_verified"]
    evidence: str


class TestReport(BaseModel):
    __test__ = False  # not a pytest class
    schema_version: int = 1
    generated_by: GeneratedBy
    status: Literal["passed", "failed_escalated"]
    proof_level: str  # strongest status actually proven, from the brief's ladder
    sandbox: dict
    checks: list[CheckResult]
    tests_run: int
    tests_failed: int
    repair_rounds: list[RepairRound]
    max_repairs: int
    acceptance: list[CriterionResult]
    escalation: str | None = None
    fault_injected: str | None = None


class PackageManifest(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    zip_path: str
    zip_sha256: str
    zip_bytes: int
    files: list[str]
    smoke: list[CheckResult]
    regression: CheckResult
    proof_level: str
    integration_status: list[IntegrationStatus]


# ---------------- Phase 3: quality gate and release ----------------


class QualityReview(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    verdict: Literal["ready", "needs_owner_decision", "not_ready"]
    checks: list[CheckResult]
    disclosures: list[str]  # limitations that must be visible to anyone using the release
    owner_decisions: list[str]  # things only the owner can settle (licence, contact, publishing policy)


class ReleaseRecord(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    status: Literal["PUBLISHED", "READY_TO_PUBLISH"]
    target: Literal["github", "local_remote", "none"]
    repo_name: str
    visibility: Literal["public", "private"]
    local_repo: str
    commit_sha: str
    url: str | None = None
    verified: bool = False
    proof_level: str
    ci_workflow: str
    notes: list[str]
    gates: list[CheckResult]


# ---------------- Phase 4: demo and reel ----------------


class DemoAssets(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    label: Literal["local_demo_of_package"]  # never a live customer deployment
    scenario: str
    captured_output: str  # the real stdout of the package demo
    transcript_path: str
    screenshot_path: str
    screenshot_sha256: str
    package_sha256: str  # ties the demo to the exact package version
    checks: list[CheckResult]


class Scene(BaseModel):
    id: str
    narration: str
    on_screen: str
    claim_source: str  # where the claim is verified from


class ReelPlan(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    scenes: list[Scene]
    caption: str
    caption_variants: list[str]
    hashtags: list[str]
    cta: str
    repo_url: str | None = None
    claims_check: list[CheckResult]


class MediaProbe(BaseModel):
    width: int
    height: int
    fps: float
    duration_s: float
    has_audio: bool
    mean_volume_db: float | None
    black_frames: int
    silence_ratio: float | None
    size_bytes: int


class ReelResult(BaseModel):
    schema_version: int = 1
    generated_by: GeneratedBy
    status: Literal["READY_TO_PUBLISH", "FAILED_QC"]
    plan: ReelPlan
    video_path: str
    video_sha256: str
    script_path: str
    captions_path: str
    voice: dict  # provider, whether it is the owner's voice (it is not unless owner_voice is configured), fallback reason
    probe: MediaProbe
    qc: list[CheckResult]
    package_sha256: str
    content_id: str
    campaign_ref: str
    proof_level: str = "Generated"
    escalation: str | None = None


STAGE_OUTPUT_MODELS: dict[str, type[BaseModel]] = {
    "requirements": RequirementsSpec,
    "research_prd": ProductBrief,
    "design": TechnicalDesign,
    "generation": GenerationManifest,
    "build_test": TestReport,
    "documentation": PackageManifest,
    "quality_review": QualityReview,
    "github_release": ReleaseRecord,
    "demo": DemoAssets,
    "reel": ReelResult,
}
