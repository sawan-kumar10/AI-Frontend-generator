"""
API-faithful UI contract (optional API reference mode).

When an API file is provided, the generated UI must show the fields documented
on each endpoint — not invented column names. This module builds the structured
contract the planner and generator consume.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from schemas.models import (
    ApiEndpoint,
    ApiField,
    ApiManifest,
    ContextBundle,
    CoverageReport,
    DataMapping,
    FieldSpec,
    FilterSpec,
    ModuleSpec,
    UISection,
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
    if raw.startswith("{") or raw.startswith("["):
        try:
            obj = json.loads(raw)
            return _fields_from_json_shape(obj)
        except Exception:
            pass
    quoted = re.findall(r'"([a-zA-Z_][a-zA-Z0-9_]*)"\s*:', raw)
    if quoted:
        return list(dict.fromkeys(quoted))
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


def get_endpoint_output_fields(endpoint: ApiEndpoint) -> List[ApiField]:
    """Structured output fields — prefer parsed response_fields from the template."""
    if endpoint.response_fields:
        return list(endpoint.response_fields)
    names = extract_response_field_names(endpoint.response_shape)
    if not names and endpoint.example_response:
        try:
            names = _fields_from_json_shape(json.loads(endpoint.example_response))
        except Exception:
            pass
    return [ApiField(name=n, type="unknown") for n in names]


def get_endpoint_input_fields(endpoint: ApiEndpoint) -> List[ApiField]:
    """Query, path, and body fields the page must supply when calling the endpoint."""
    out: List[ApiField] = []
    seen: Set[str] = set()
    for coll in (endpoint.query_params, endpoint.path_params, endpoint.request_fields):
        for f in coll:
            if f.name and f.name not in seen:
                out.append(f)
                seen.add(f.name)
    return out


def _field_kind_from_api_field(af: ApiField) -> str:
    name = (af.name or "").lower()
    ftype = (af.type or "").lower()
    if "date" in name or "datetime" in name or ftype in ("date", "datetime"):
        return "datetime" if "time" in name or "datetime" in name else "date"
    if "status" in name or name.endswith("_class"):
        return "status"
    if "amount" in name or "currency" in name or ftype == "currency":
        return "currency"
    if "link" in name or "url" in name or "token_link" in name:
        return "link"
    if "priority" in name:
        return "priority"
    if ftype == "array" or name.endswith("[]") or name.endswith("_history"):
        return "text"
    if ftype in ("integer", "number"):
        return "number"
    if "user" in name or name.endswith("_user"):
        return "user"
    if "badge" in name or name.endswith("_class"):
        return "badge"
    return "text"


def _humanize_field_name(name: str) -> str:
    base = name.split(".")[-1]
    return re.sub(r"[_-]+", " ", base).strip().title()


def _score_endpoint_for_description(endpoint: ApiEndpoint, description: str) -> int:
    """Higher score = more relevant to the user's page description."""
    text = " ".join([
        description,
        endpoint.module,
        endpoint.summary,
        endpoint.path,
        " ".join(f.name for f in get_endpoint_output_fields(endpoint)),
    ]).lower()
    words = set(re.findall(r"[a-zA-Z]{3,}", description.lower()))
    score = 0
    for w in words:
        if w in endpoint.path.lower():
            score += 3
        if w in endpoint.module.lower():
            score += 2
        if w in (endpoint.summary or "").lower():
            score += 2
        for f in get_endpoint_output_fields(endpoint):
            if w in f.name.lower():
                score += 1
    # Boost when description domain words match endpoint domain
    for hint in ("invoice", "lead", "client", "payment", "order", "task"):
        if hint in description.lower() and hint in text:
            score += 2
    return score


def pick_relevant_endpoints(api: ApiManifest, description: str, limit: int = 5) -> List[ApiEndpoint]:
    scored: List[Tuple[int, ApiEndpoint]] = []
    for ep in api.endpoints:
        s = _score_endpoint_for_description(ep, description)
        if s > 0:
            scored.append((s, ep))
    scored.sort(key=lambda x: -x[0])
    if scored:
        return [ep for _, ep in scored[:limit]]
    return list(api.endpoints[:limit])


def enrich_module_spec_from_api(
    spec: ModuleSpec,
    bundle: ContextBundle,
    description: str = "",
) -> ModuleSpec:
    """
    Merge API-documented input/output fields into the module spec.

    When an API reference is uploaded, page fields and data mappings are seeded
    from the endpoint contract so the UI reflects what the API actually exposes.
    """
    if not api_is_enabled(bundle):
        return spec

    desc = description or spec.raw_requirements or spec.description
    endpoints = pick_relevant_endpoints(bundle.api, desc)
    if not endpoints:
        return spec

    primary = endpoints[0]
    output_fields = get_endpoint_output_fields(primary)
    input_fields = get_endpoint_input_fields(primary)

    # Flat top-level columns for table/list layouts (skip nested dotted paths for main grid)
    display_fields = [f for f in output_fields if "." not in f.name]

    section_id = "main-list"
    if spec.sections:
        section_id = spec.sections[0].id
        section = spec.sections[0]
    else:
        section = UISection(
            id=section_id,
            name=primary.module or spec.module_name,
            description=primary.summary or spec.description,
            layout="table",
            states=["loading", "empty", "error", "success"],
        )
        spec.sections = [section]

    if not section.layout:
        section.layout = "table"

    # Merge API output fields into section.fields (API names win; keep user-added extras)
    existing_names = {f.name for f in section.fields}
    merged_fields: List[FieldSpec] = list(section.fields)
    for af in display_fields:
        if af.name not in existing_names:
            merged_fields.append(FieldSpec(
                name=af.name,
                label=_humanize_field_name(af.name),
                kind=_field_kind_from_api_field(af),
            ))
            existing_names.add(af.name)
    if merged_fields:
        section.fields = merged_fields

    # Required query/path params become filters the page must support
    existing_filter_fields = {fl.field for fl in section.filters}
    for inf in input_fields:
        if inf.required and inf.name not in existing_filter_fields:
            control = "search" if inf.type == "string" else "select"
            section.filters.append(FilterSpec(
                field=inf.name,
                control=control,
                options_hint=inf.description or f"Required API input ({inf.type})",
            ))

    # Ensure data_mappings exist for every displayed field
    mapped_keys = {(m.ui_section_id, m.field) for m in spec.data_mappings}
    for af in display_fields:
        key = (section_id, af.name)
        if key not in mapped_keys:
            spec.data_mappings.append(DataMapping(
                ui_section_id=section_id,
                entity=primary.module or "record",
                field=af.name,
                source_endpoint=primary.id,
                notes=f"From API response field ({af.type})" if af.type else "From API response",
            ))
            mapped_keys.add(key)

    # Map required inputs
    for inf in input_fields:
        key = (section_id, inf.name)
        if key not in mapped_keys:
            spec.data_mappings.append(DataMapping(
                ui_section_id=section_id,
                entity=primary.module or "record",
                field=inf.name,
                source_endpoint=primary.id,
                notes=f"API input ({inf.type})" + (" — required" if inf.required else ""),
            ))
            mapped_keys.add(key)

    return spec


def endpoint_catalog_entry(endpoint: ApiEndpoint) -> Dict[str, Any]:
    output = get_endpoint_output_fields(endpoint)
    inputs = get_endpoint_input_fields(endpoint)
    return {
        "id": endpoint.id,
        "method": endpoint.method,
        "path": endpoint.path,
        "module": endpoint.module,
        "summary": endpoint.summary,
        "auth": endpoint.auth,
        "input_fields": [
            {"name": f.name, "type": f.type, "required": f.required, "description": f.description}
            for f in inputs
        ],
        "output_fields": [
            {"name": f.name, "type": f.type, "description": f.description}
            for f in output
        ],
        "data_touched": list(endpoint.data_touched or []),
        "has_example_response": bool(endpoint.example_response),
        "response_description": (endpoint.response_shape or "")[:800]
        if not endpoint.example_response
        else "(see example_response in manifest)",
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
            "api_input_fields": [],
            "api_response_fields": [],
            "mapped_fields": [],
            "verdicts": [],
            "example_response_excerpt": None,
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
                sec["api_response_fields"] = [f.name for f in get_endpoint_output_fields(ep)]
                sec["api_input_fields"] = [
                    {"name": f.name, "required": f.required, "type": f.type}
                    for f in get_endpoint_input_fields(ep)
                ]
                if ep.example_response:
                    try:
                        ex = json.loads(ep.example_response)
                        sec["example_response_excerpt"] = ex
                    except Exception:
                        sec["example_response_excerpt"] = ep.example_response[:2000]

    for sec in by_section.values():
        if not sec["spec_fields"] and sec["mapped_fields"]:
            sec["spec_fields"] = list(dict.fromkeys(sec["mapped_fields"]))
    return list(by_section.values())


def planner_api_faithful_addon() -> str:
    return (
        "\n\n=== API-FAITHFUL MODE (API reference provided) ===\n"
        "The uploaded API JSON is the SOURCE OF TRUTH for page data.\n"
        "- Use output_fields from the ENDPOINT FIELD CATALOG as section.fields[].name "
        "(table columns, detail rows, cards).\n"
        "- Use input_fields (query/path/body) for filters, route params, and form inputs.\n"
        "- data_mappings.field MUST use the exact API field name from input_fields or output_fields.\n"
        "- data_mappings.source_endpoint MUST be the endpoint id (e.g. 'GET /v2/clientlead-invoices').\n"
        "- Do NOT invent column names. If the API returns invoice_no, use invoice_no — not title or name.\n"
        "- Nested arrays (e.g. payment_history) may be a sub-table or expandable row — use the dotted field names.\n"
        "- Match page purpose to endpoints whose module/summary/path align with the module description.\n"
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
    examples_block = ""
    for ep in bundle.api.endpoints[:10]:
        if ep.example_response:
            try:
                ex = json.loads(ep.example_response)
                examples_block += (
                    f"\n--- Example response for {ep.id} ---\n"
                    f"{json.dumps(ex, indent=2)[:4000]}\n"
                )
            except Exception:
                pass

    return (
        "=== API-FAITHFUL UI CONTRACT (MANDATORY) ===\n"
        "An API reference was uploaded. Build the page from its documented inputs and outputs.\n"
        "- Display output_fields as table columns / detail fields using exact API property names.\n"
        "- Required input_fields must be collected (route param, filter, or hidden context).\n"
        "- Mock/sample row data MUST match example_response shape when provided.\n"
        "- Do NOT add visible data fields not listed in output_fields for that endpoint.\n"
        "- Do NOT rename API fields for data keys (labels may humanize).\n\n"
        f"SECTION BINDINGS:\n{json.dumps(bindings, indent=2)}\n\n"
        f"ENDPOINT FIELD CATALOG:\n{json.dumps(catalog[:40], indent=2)}\n"
        f"({len(wired)} section(s) wired to documented endpoints.)\n"
        f"{examples_block}"
    )
