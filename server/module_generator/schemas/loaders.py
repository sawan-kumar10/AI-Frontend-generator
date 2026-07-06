"""
Reconstruct the shared dataclasses from the JSON artifacts that sit between
stages. Stage 1/2 write `context_bundle.json` and `module_spec.json`; Stage 3
and the orchestrator need to load them back into typed objects.

Kept separate from models.py so the model definitions stay declaration-only.
"""

from __future__ import annotations
from typing import Dict, Any

from schemas.models import (
    ContextBundle, RepoContext, DesignSystemContext, ApiManifest,
    RouteInfo, ComponentInfo, DesignToken, DesignComponent, ExamplePage,
    ApiEndpoint, ApiField,
    ModuleSpec, UISection, DataMapping, RouteSpec,
    FieldSpec, InteractionSpec, FilterSpec, SummaryMetricSpec,
    CoverageReport, MappingCoverage, CoverageGap,
)


def repo_from_dict(d: Dict[str, Any]) -> RepoContext:
    return RepoContext(**{
        **d,
        "routes": [RouteInfo(**r) for r in d.get("routes", [])],
        "components": [ComponentInfo(**c) for c in d.get("components", [])],
    })


def design_system_from_dict(d: Dict[str, Any]) -> DesignSystemContext:
    return DesignSystemContext(**{
        **d,
        "tokens": [DesignToken(**t) for t in d.get("tokens", [])],
        "components": [DesignComponent(**c) for c in d.get("components", [])],
        "examples": [ExamplePage(**e) for e in d.get("examples", [])],
    })


def api_from_dict(d: Dict[str, Any]) -> ApiManifest:
    return ApiManifest(**{
        **d,
        "endpoints": [
            ApiEndpoint(**{
                **e,
                "request_fields": [ApiField(**f) for f in e.get("request_fields", [])],
                "path_params": [ApiField(**f) for f in e.get("path_params", [])],
                "query_params": [ApiField(**f) for f in e.get("query_params", [])],
                "headers": [ApiField(**f) for f in e.get("headers", [])],
                "response_fields": [ApiField(**f) for f in e.get("response_fields", [])],
            })
            for e in d.get("endpoints", [])
        ],
    })


def context_bundle_from_dict(d: Dict[str, Any]) -> ContextBundle:
    return ContextBundle(
        repo=repo_from_dict(d["repo"]),
        design_system=design_system_from_dict(d["design_system"]),
        api=api_from_dict(d["api"]),
    )


def _ui_section_from_dict(s: Dict[str, Any]) -> UISection:
    """Rebuild a UISection including its rich (optional) sub-objects. Tolerant of
    older specs that only have id/name/description/design_components/states."""
    return UISection(
        id=s.get("id", ""),
        name=s.get("name", ""),
        description=s.get("description", ""),
        design_components=s.get("design_components", []),
        states=s.get("states", []),
        layout=s.get("layout", ""),
        grouping=s.get("grouping", ""),
        fields=[FieldSpec(**f) for f in s.get("fields", [])],
        interactions=[InteractionSpec(**i) for i in s.get("interactions", [])],
        filters=[FilterSpec(**fl) for fl in s.get("filters", [])],
        summary_metrics=[SummaryMetricSpec(**m) for m in s.get("summary_metrics", [])],
    )


def module_spec_from_dict(d: Dict[str, Any]) -> ModuleSpec:
    return ModuleSpec(
        module_name=d["module_name"],
        description=d.get("description", ""),
        sections=[_ui_section_from_dict(s) for s in d.get("sections", [])],
        data_mappings=[DataMapping(**m) for m in d.get("data_mappings", [])],
        routes=[RouteSpec(**r) for r in d.get("routes", [])],
        open_questions=d.get("open_questions", []),
        page_type=d.get("page_type", ""),
        parent_entity=d.get("parent_entity", ""),
        business_rules=d.get("business_rules", []),
        permissions=d.get("permissions", []),
        raw_requirements=d.get("raw_requirements", ""),
    )


def coverage_report_from_dict(d: Dict[str, Any]) -> CoverageReport:
    report = CoverageReport(
        module_name=d["module_name"],
        mappings=[MappingCoverage(**m) for m in d.get("mappings", [])],
        gaps=[CoverageGap(**g) for g in d.get("gaps", [])],
        counts=d.get("counts", {}),
        requires_human_approval=d.get("requires_human_approval", False),
        notes=d.get("notes", []),
    )
    return report
