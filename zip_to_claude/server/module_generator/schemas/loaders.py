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
    RouteInfo, ComponentInfo, DesignToken, DesignComponent,
    ApiEndpoint, ApiField,
    ModuleSpec, UISection, DataMapping, RouteSpec,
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


def module_spec_from_dict(d: Dict[str, Any]) -> ModuleSpec:
    return ModuleSpec(
        module_name=d["module_name"],
        description=d.get("description", ""),
        sections=[UISection(**s) for s in d.get("sections", [])],
        data_mappings=[DataMapping(**m) for m in d.get("data_mappings", [])],
        routes=[RouteSpec(**r) for r in d.get("routes", [])],
        open_questions=d.get("open_questions", []),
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
