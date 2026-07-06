"""
Stage 1 / Stage 2 shared data models.

These are deliberately plain dataclasses (not pydantic) so the prototype has
zero hard dependencies beyond the standard library. Every model has
to_dict()/from_dict() so it can be serialized to the JSON artifacts that sit
between pipeline stages (and that a human reviews at the Stage-3 gate later).
"""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import List, Dict, Optional, Any
import json


# ---------------------------------------------------------------------------
# Stage 1 — Context Bundle
# ---------------------------------------------------------------------------

@dataclass
class RouteInfo:
    path: str
    file: str
    kind: str = "page"  # page | layout | api-route


@dataclass
class ComponentInfo:
    name: str
    file: str
    exports: List[str] = field(default_factory=list)
    props: List[str] = field(default_factory=list)


@dataclass
class RepoContext:
    """What Stage 1's Repo Analyzer Agent produces."""
    root: str
    framework: str = "unknown"          # e.g. next, react, vite-react
    language: str = "unknown"           # ts | js | mixed
    package_manager: str = "unknown"
    routing_style: str = "unknown"      # file-based | react-router | unknown
    state_management: List[str] = field(default_factory=list)
    routes: List[RouteInfo] = field(default_factory=list)
    components: List[ComponentInfo] = field(default_factory=list)
    reusable_dirs: List[str] = field(default_factory=list)
    naming_conventions: Dict[str, str] = field(default_factory=dict)
    # Ranked, symbol-level map of the codebase (Stage 1 upgrade, adapted from
    # Aider's repo map). Lets Stage 4 reuse existing components/hooks/services.
    repo_map: Dict[str, Any] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DesignToken:
    name: str
    value: str
    category: str = "other"  # color | spacing | typography | radius | shadow | other


@dataclass
class DesignComponent:
    name: str
    file: str
    variants: List[str] = field(default_factory=list)
    props: List[str] = field(default_factory=list)
    description: str = ""
    # The actual component implementation (source), so downstream stages can
    # reproduce its exact styling instead of guessing from the name alone.
    source: str = ""


@dataclass
class ExamplePage:
    """One real example page/screen from the design system, kept with its
    metadata so a retriever can pick the most RELEVANT example for a given
    request instead of always using the first one. Design-system agnostic:
    metadata comes from whatever manifest/kit the imported DS ships."""
    name: str = ""          # e.g. "Connect 360 — Reporting & CRM Portal"
    section: str = ""       # manifest section/group ("Connect 360", "Email", ...)
    subtitle: str = ""      # short description from the manifest
    kind: str = "screen"    # screen | kit | card
    path: str = ""          # source path within the DS
    html: str = ""          # captured markup (truncated)


@dataclass
class DesignSystemContext:
    """What Stage 1's Design System Agent produces."""
    root: str
    tokens: List[DesignToken] = field(default_factory=list)
    components: List[DesignComponent] = field(default_factory=list)
    typography: Dict[str, Any] = field(default_factory=dict)
    layout_patterns: List[str] = field(default_factory=list)
    accessibility_rules: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    # The GLOBAL, do-not-change layer captured verbatim from the design system:
    # the full token/base stylesheet (colors, typography, spacing, radii,
    # shadows, base element styles) and a real example page for composition.
    stylesheet: str = ""
    example_html: str = ""      # kept for back-compat (== examples[0].html if any)
    # ALL captured example pages, with metadata, so Stage 4 can retrieve the
    # most relevant one(s) for the page being built rather than a fixed default.
    examples: List[ExamplePage] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ApiField:
    name: str
    type: str
    required: bool = False
    description: str = ""


@dataclass
class ApiEndpoint:
    """One normalized endpoint, parsed from API_REFERENCE.md, the JSON template, or OpenAPI."""
    method: str
    path: str
    module: str = ""
    summary: str = ""
    auth: str = ""
    rate_limit: str = ""
    request_fields: List[ApiField] = field(default_factory=list)   # body fields
    path_params: List[ApiField] = field(default_factory=list)
    query_params: List[ApiField] = field(default_factory=list)
    headers: List[ApiField] = field(default_factory=list)
    response_shape: str = ""
    # Structured output fields parsed from exampleSuccessResponse / response docs.
    response_fields: List[ApiField] = field(default_factory=list)
    # Full example success payload (JSON string) for mock data and codegen.
    example_response: str = ""
    http_status: Optional[int] = None
    errors: List[str] = field(default_factory=list)
    data_touched: List[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.method} {self.path}"


@dataclass
class ApiManifest:
    """What Stage 1's API Analyzer Agent produces."""
    base_url: str = ""
    auth_scheme: str = ""
    endpoints: List[ApiEndpoint] = field(default_factory=list)
    modules: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def find(self, keyword: str) -> List[ApiEndpoint]:
        kw = keyword.lower()
        return [
            e for e in self.endpoints
            if kw in e.path.lower() or kw in e.summary.lower() or kw in e.module.lower()
        ]


@dataclass
class ContextBundle:
    """Stage 1 final output — feeds directly into Stage 2."""
    repo: RepoContext
    design_system: DesignSystemContext
    api: ApiManifest

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repo": self.repo.to_dict(),
            "design_system": self.design_system.to_dict(),
            "api": self.api.to_dict(),
        }

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)


# ---------------------------------------------------------------------------
# Stage 2 — Module Spec
# ---------------------------------------------------------------------------

# --- Rich, domain-agnostic building blocks a section can carry -------------
# These let the spec preserve WHAT the page must DO (not just which components
# it names), so the requirement's intent survives into Stage 4. All fields are
# optional with safe defaults, so older specs / the heuristic planner still
# construct a valid UISection. Nothing here is design-system or product specific.

@dataclass
class FieldSpec:
    """A concrete piece of data a section shows or collects."""
    name: str
    label: str = ""
    kind: str = "text"   # text | number | date | datetime | status | priority | user | currency | link | badge


@dataclass
class InteractionSpec:
    """A user action the section supports (create/edit/complete/cancel/...)."""
    action: str                                   # verb slug: "create", "complete", "cancel", "reassign", ...
    label: str = ""                               # button/menu label ("Mark complete")
    inputs: List[str] = field(default_factory=list)  # fields the action collects ("outcome note", "reason")
    result: str = ""                              # post-condition ("status -> completed; outcome stored")
    guard: str = ""                               # precondition / permission ("owner or manager only")


@dataclass
class FilterSpec:
    """A control that narrows what the section displays."""
    field: str
    control: str = "select"   # select | search | date-range | toggle | multiselect
    options_hint: str = ""    # where options come from ("assignees", "High/Medium/Low", "Open/Overdue/Done")


@dataclass
class SummaryMetricSpec:
    """A KPI/summary tile derived from the section's data."""
    label: str
    value_hint: str = ""      # how it's computed ("count of open tasks", "count past due")


@dataclass
class UISection:
    id: str
    name: str
    description: str
    design_components: List[str] = field(default_factory=list)  # ds component names to reuse
    states: List[str] = field(default_factory=list)  # loading | empty | error | success
    # --- richer intent (optional; empty = "not specified") ---
    layout: str = ""          # table | grouped-list | board | detail | form | cards | timeline
    grouping: str = ""        # how rows are grouped, in plain words ("by due bucket: overdue/today/upcoming/done")
    fields: List[FieldSpec] = field(default_factory=list)
    interactions: List[InteractionSpec] = field(default_factory=list)
    filters: List[FilterSpec] = field(default_factory=list)
    summary_metrics: List[SummaryMetricSpec] = field(default_factory=list)


@dataclass
class DataMapping:
    ui_section_id: str
    entity: str
    field: str
    source_endpoint: Optional[str] = None  # "METHOD /path" or None if unmapped
    notes: str = ""


@dataclass
class RouteSpec:
    path: str
    label: str
    parent_nav: str = ""


@dataclass
class ModuleSpec:
    """Stage 2 final output — the reviewable artifact before the Stage 3 gate."""
    module_name: str
    description: str
    sections: List[UISection] = field(default_factory=list)
    data_mappings: List[DataMapping] = field(default_factory=list)
    routes: List[RouteSpec] = field(default_factory=list)
    open_questions: List[str] = field(default_factory=list)
    # --- page shape & rules (optional; empty = "not specified") ---
    page_type: str = ""          # list | entity-detail-tab | dashboard | form | wizard | detail
    parent_entity: str = ""      # for entity-detail-tab: whose detail this sits inside ("Lead", "Project")
    business_rules: List[str] = field(default_factory=list)  # plain-language rules the page must enforce
    permissions: List[str] = field(default_factory=list)     # who-can-do-what statements
    # The ORIGINAL user requirement text, verbatim. Carried untouched so no
    # downstream stage ever has to work from a lossy summary of what was asked.
    raw_requirements: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "module_name": self.module_name,
            "description": self.description,
            "page_type": self.page_type,
            "parent_entity": self.parent_entity,
            "sections": [asdict(s) for s in self.sections],
            "data_mappings": [asdict(d) for d in self.data_mappings],
            "routes": [asdict(r) for r in self.routes],
            "business_rules": self.business_rules,
            "permissions": self.permissions,
            "open_questions": self.open_questions,
            "raw_requirements": self.raw_requirements,
        }

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)


# ---------------------------------------------------------------------------
# Stage 5 — Validation Report
# ---------------------------------------------------------------------------

CHECK_PASS = "pass"
CHECK_FAIL = "fail"
CHECK_SKIPPED = "skipped"
CHECK_WARN = "warn"


@dataclass
class CheckResult:
    name: str                       # install | build | typecheck | lint | test | design_system | a11y
    status: str = CHECK_SKIPPED     # pass | fail | warn | skipped
    gating: bool = False            # if True, a fail blocks delivery
    summary: str = ""
    command: str = ""
    output: str = ""                # captured (truncated) stdout/stderr tail


@dataclass
class ValidationReport:
    """Stage 5 output. `passed` is False if any gating check failed."""
    module_name: str
    checks: List[CheckResult] = field(default_factory=list)
    passed: bool = False
    feedback: str = ""              # concatenated failures, fed back to Stage 4 on retry
    notes: List[str] = field(default_factory=list)

    def recompute(self) -> None:
        gating_fail = any(c.gating and c.status == CHECK_FAIL for c in self.checks)
        self.passed = not gating_fail
        fails = [c for c in self.checks if c.status == CHECK_FAIL]
        if fails:
            self.feedback = "\n\n".join(
                f"[{c.name}] {c.summary}\n{c.output[-1500:]}" for c in fails)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "module_name": self.module_name,
            "passed": self.passed,
            "checks": [asdict(c) for c in self.checks],
            "feedback": self.feedback,
            "notes": self.notes,
        }

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)


# ---------------------------------------------------------------------------
# Stage 3 — Coverage Report (the gate artifact)
# ---------------------------------------------------------------------------

# Verdict vocabulary for a single data mapping. Kept as plain strings (not an
# Enum) so the artifact stays trivially JSON-serializable, matching the rest of
# this module.
VERDICT_DIRECT = "direct"        # endpoint returns/accepts the shape the UI needs
VERDICT_ADAPTER = "adapter"      # reachable, but needs reshaping / joining
VERDICT_NO_SOURCE = "no_source"  # nothing in the manifest backs it


@dataclass
class MappingCoverage:
    """Stage 3's verdict for one Stage 2 DataMapping."""
    ui_section_id: str
    entity: str
    field: str
    source_endpoint: Optional[str] = None   # the "METHOD /path" Stage 2 proposed
    verdict: str = VERDICT_NO_SOURCE        # direct | adapter | no_source
    matched_endpoint_id: Optional[str] = None  # the real endpoint id we matched, if any
    reasoning: str = ""
    missing_fields: List[str] = field(default_factory=list)  # fields the endpoint doesn't cover
    confidence: str = "heuristic"           # heuristic | llm


@dataclass
class CoverageGap:
    """An unresolved data need — reported, never invented into a fake endpoint."""
    ui_section_id: str
    entity: str
    field: str
    description: str = ""
    suggestion: str = ""


@dataclass
class CoverageReport:
    """
    Stage 3 final output — the artifact a human reviews at the approval gate.

    `requires_human_approval` is True whenever at least one mapping is
    `no_source`: per the "never wire what doesn't exist" rule, code generation
    must not proceed on an unresolved mapping without an explicit human decision.
    """
    module_name: str
    mappings: List[MappingCoverage] = field(default_factory=list)
    gaps: List[CoverageGap] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)  # verdict -> count
    requires_human_approval: bool = False
    notes: List[str] = field(default_factory=list)

    def recompute_counts(self) -> None:
        counts = {VERDICT_DIRECT: 0, VERDICT_ADAPTER: 0, VERDICT_NO_SOURCE: 0}
        for m in self.mappings:
            counts[m.verdict] = counts.get(m.verdict, 0) + 1
        self.counts = counts
        self.requires_human_approval = counts.get(VERDICT_NO_SOURCE, 0) > 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "module_name": self.module_name,
            "mappings": [asdict(m) for m in self.mappings],
            "gaps": [asdict(g) for g in self.gaps],
            "counts": self.counts,
            "requires_human_approval": self.requires_human_approval,
            "notes": self.notes,
        }

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(), f, indent=2)
