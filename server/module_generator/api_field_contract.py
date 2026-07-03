"""
API-faithful UI contract (optional API reference mode).

When an API file is provided, the generated UI must show the fields documented
on each endpoint — not invented column names. This module builds the structured
contract the planner and generator consume.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Set

from schemas.models import (
    ApiEndpoint,
    ApiManifest,
    ContextBundle,
    CoverageReport,
    ModuleSpec,
    VERDICT_ADAPTER,
    VERDICT_DIRECT,
)


def api_is_enabled(bundle: ContextBundle) -> bool:
    return bool(bundle.api and bundle.api.endpoints)


def _tokenize(text: str) -> Set[str]:
    return {t for t in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", text or "") if len(t) > 1}


def extract_response_field_names(response_shape: str) -> List[str]:
    """Best-effort field names from an endpoint's response_shape blob."""
    raw = (response_shape or "").strip()
    if not raw:
        return []
    # Structured JSON object/array in the doc
    if raw.startswith("{") or raw.startswith("["):
        try:
            obj = json.loads(raw)
            return _fields_from_json_shape(obj)
        except Exception:
            pass
    # Quoted keys in pseudo-JSON
    quoted = re.findall(r'"([a-zA-Z_][a-zA-Z0-9_]*)"\s*:', raw)
    if quoted:
        return list(dict.fromkeys(quoted))
    # camelCase / snake_case tokens (filter noise)
    stop = {"the", "and", "for", "with", "array", "object", "string", "number", "boolean", "null"}
    tokens = [t for t in _tokenize(raw) if t.lower() not in stop]
    return list(dict.fromkeys(tokens))[:40]


def _fields_from_json_shape(obj: Any, prefix: str = "", depth: int = 0) -> List[str]:
    if depth > 4:
        return []
    names: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("type", "format", "description", "example", "items", "properties"):
                if k == "properties" and isinstance(v, dict):
                    names.extend(_fields_from_json_shape(v, prefix, depth + 1))
                continue
            path = f"{prefix}.{k}" if prefix else k
            names.append(path)
            names.extend(_fields_from_json_shape(v, path, depth + 1))
    elif isinstance(obj, list) and obj:
        names.extend(_fields_from_json_shape(obj[0], prefix, depth + 1))
    return list(dict.fromkeys(names))


def endpoint_catalog_entry(endpoint: ApiEndpoint) -> Dict[str, Any]:
    resp_fields = extract_response_field_names(endpoint.response_shape)
    req_fields = [f.name for f in endpoint.request_fields]
    query_fields = [f.name for f in endpoint.query_params]
    path_fields = [f.name for f in endpoint.path_params]
    return {
        "id": endpoint.id,
        "method": endpoint.method,
        "path": endpoint.path,
        "module": endpoint.module,
        "summary": endpoint.summary,
        "response_fields": resp_fields,
        "request_fields": req_fields,
        "query_params": query_fields,
        "path_params": path_fields,
        "data_touched": list(endpoint.data_touched or []),
        "response_shape_excerpt": (endpoint.response_shape or "")[:1200],
    }


def build_endpoint_catalog(api: ApiManifest, cap: int = 80) -> List[Dict[str, Any]]:
    return [endpoint_catalog_entry(e) for e in (api.endpoints or [])[:cap]]


def build_section_api_bindings(
    spec: ModuleSpec,
    coverage: CoverageReport,
    bundle: ContextBundle,
) -> List[Dict[str, Any]]:
    """Per UI section: which endpoint backs it and which API fields must appear."""
    index: Dict[str, ApiEndpoint] = {}
    for e in bundle.api.endpoints:
        index[e.id] = e
        index[f"{e.method} {e.path}".upper()] = e

    by_section: Dict[str, Dict[str, Any]] = {}
    for s in spec.sections:
        by_section[s.id] = {
            "section_id": s.id,
            "section_name": s.name,
            "layout": s.layout,
            "spec_fields": [f.name for f in s.fields],
            "endpoint": None,
            "api_response_fields": [],
            "mapped_fields": [],
            "verdicts": [],
        }

    for m in coverage.mappings:
        sec = by_section.get(m.ui_section_id)
        if not sec:
            continue
        sec["mapped_fields"].append(m.field)
        sec["verdicts"].append(m.verdict)
        ep_id = m.matched_endpoint_id or m.source_endpoint
        if ep_id and not sec["endpoint"]:
            sec["endpoint"] = ep_id
            ep = index.get(ep_id) or index.get((ep_id or "").upper())
            if ep:
                sec["api_response_fields"] = extract_response_field_names(ep.response_shape)
                if not sec["api_response_fields"]:
                    sec["api_response_fields"] = [f.name for f in ep.request_fields]

    # Sections with fields but no mapping — use spec field names as minimum contract
    for sec in by_section.values():
        if not sec["spec_fields"] and sec["mapped_fields"]:
            sec["spec_fields"] = list(dict.fromkeys(sec["mapped_fields"]))
    return list(by_section.values())


def planner_api_faithful_addon() -> str:
    return (
        "\n\n=== API-FAITHFUL MODE (API reference provided) ===\n"
        "The API manifest is the SOURCE OF TRUTH for data fields on screen.\n"
        "- Every section.fields[].name MUST be a field documented on the mapped endpoint "
        "(response shape, request body, or query params).\n"
        "- data_mappings.field MUST use the exact API field name.\n"
        "- Do NOT invent column names (no generic id/title/status unless the API uses them).\n"
        "- Prefer endpoints whose response_shape lists the fields the UI needs.\n"
    )


def build_api_ui_contract_block(
    spec: ModuleSpec,
    coverage: CoverageReport,
    bundle: ContextBundle,
) -> str:
    if not api_is_enabled(bundle):
        return ""
    bindings = build_section_api_bindings(spec, coverage, bundle)
    catalog = build_endpoint_catalog(bundle.api)
    wired = [
        b for b in bindings
        if any(v in (VERDICT_DIRECT, VERDICT_ADAPTER) for v in b.get("verdicts", []))
    ]
    return (
        "=== API-FAITHFUL UI CONTRACT (MANDATORY) ===\n"
        "An API reference was provided. The UI MUST display these API fields — not "
        "generic placeholders. Mock row objects MUST use these exact property names.\n"
        "- Table columns, form inputs, detail rows, and filters must map 1:1 to the "
        "field names below.\n"
        "- Do NOT add visible data fields that are not listed for that section.\n"
        "- Do NOT rename API fields for display (use the API name as the data key; "
        "labels may humanize it).\n"
        "- Sample/mock values must look realistic but keys MUST match the contract.\n"
        "No live fetch is required in preview — structurally correct mock data only.\n\n"
        f"SECTION BINDINGS:\n{json.dumps(bindings, indent=2)}\n\n"
        f"ENDPOINT FIELD CATALOG:\n{json.dumps(catalog[:40], indent=2)}\n"
        f"({len(wired)} section(s) wired to documented endpoints.)\n"
    )
