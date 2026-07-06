"""
API Analyzer Agent (Stage 1).

Parses a Markdown API reference (the "## Module" / "### `METHOD /path`" style
document, as produced by the Service Hub API_REFERENCE.md) into a normalized
ApiManifest. This is deliberately structure-driven rather than LLM-driven:
the doc has a consistent enough format that regex/markdown parsing is more
reliable (and cheaper) than asking a model to read 150KB of markdown.

If your API docs come from a different source (OpenAPI/Swagger JSON), use
`from_openapi()` instead of `from_markdown()`.
"""

from __future__ import annotations
import re
import json
from pathlib import Path
from typing import List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import ApiManifest, ApiEndpoint, ApiField

MODULE_HEADER_RE = re.compile(r"^##\s+[^\w]*\s*(.+?)\s*$", re.M)
ENDPOINT_HEADER_RE = re.compile(r"^###\s+`(GET|POST|PUT|PATCH|DELETE)\s+([^`]+)`\s*$", re.M)
AUTH_RATE_RE = re.compile(r"\*\*Auth:\*\*\s*([^·\n]+?)\s*(?:·\s*\*\*Rate limit:\*\*\s*([^\n]+))?$", re.M)
DESC_RE = re.compile(r">\s*\*\*Description:\*\*\s*(.+?)(?:\n\n|\n>)", re.S)
RESPONSE_RE = re.compile(r"\*\*Response:\*\*\s*(.+?)(?:\n\n|\n\*\*)", re.S)
ERRORS_RE = re.compile(r"\*\*Errors:\*\*\s*(.+?)(?:\n\n|$)", re.S)
DATA_TOUCHED_RE = re.compile(r"\*\*Data touched:\*\*\s*(.+?)\.\s")
TABLE_ROW_RE = re.compile(r"^\|\s*`?([A-Za-z0-9_.\[\]]+)`?\s*\|\s*([^|]+)\|\s*(yes|no)\s*\|\s*([^|]+)\|\s*$", re.M | re.I)


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _parse_request_fields(block: str) -> List[ApiField]:
    fields = []
    for m in TABLE_ROW_RE.finditer(block):
        name, ftype, required, desc = m.groups()
        if name.lower() in ("field", "---", "name"):
            continue
        fields.append(ApiField(
            name=name.strip(),
            type=ftype.strip(),
            required=(required.strip().lower() == "yes"),
            description=_normalize_ws(desc),
        ))
    return fields


from schemas.models import ApiManifest, ApiEndpoint


def empty_api_manifest() -> ApiManifest:
    """Used when no API reference file was uploaded."""
    return ApiManifest(
        notes=["No API reference file was provided — the UI will use inferred fields only."],
    )


def from_markdown(path: str) -> ApiManifest:
    with open(path, errors="ignore") as f:
        text = f.read()
    text = text.replace("\r\n", "\n")

    base_url_m = re.search(r"Base URL:\s*([^\s`·]+)", text)
    auth_m = re.search(r"Auth:\s*([^`·\n]+)", text)
    base_url = base_url_m.group(1) if base_url_m else ""
    auth_scheme = auth_m.group(1).strip() if auth_m else ""

    # Split into module sections using "## " headers (skip front-matter sections
    # like Table of Contents / Glossary / Global Conventions).
    module_headers = list(MODULE_HEADER_RE.finditer(text))
    SKIP_TITLES = {
        "table of contents", "how to read this document", "glossary (plain-english terms)",
        "global conventions", "search & advanced query features", "endpoint quick reference",
    }

    endpoints: List[ApiEndpoint] = []
    modules: List[str] = []

    for i, mh in enumerate(module_headers):
        title_raw = mh.group(1)
        title_clean = re.sub(r"[^\w &/().-]", "", title_raw).strip()
        if title_clean.lower() in SKIP_TITLES:
            continue
        start = mh.end()
        end = module_headers[i + 1].start() if i + 1 < len(module_headers) else len(text)
        section = text[start:end]
        modules.append(title_clean)

        ep_headers = list(ENDPOINT_HEADER_RE.finditer(section))
        for j, eh in enumerate(ep_headers):
            method, ep_path = eh.group(1), eh.group(2).strip()
            ep_start = eh.end()
            ep_end = ep_headers[j + 1].start() if j + 1 < len(ep_headers) else len(section)
            block = section[ep_start:ep_end]

            auth_rate_m = AUTH_RATE_RE.search(block)
            auth = auth_rate_m.group(1).strip() if auth_rate_m else ""
            rate_limit = (auth_rate_m.group(2) or "").strip() if auth_rate_m else ""

            desc_m = DESC_RE.search(block)
            summary = _normalize_ws(desc_m.group(1)) if desc_m else ""
            if len(summary) > 240:
                summary = summary[:237] + "..."

            response_m = RESPONSE_RE.search(block)
            response_shape = _normalize_ws(response_m.group(1)) if response_m else ""

            errors_m = ERRORS_RE.search(block)
            errors = []
            if errors_m:
                errors = [e.strip() for e in re.split(r"[;,]", errors_m.group(1)) if e.strip()]

            data_touched_m = DATA_TOUCHED_RE.search(block)
            data_touched = []
            if data_touched_m:
                data_touched = [d.strip(" `") for d in data_touched_m.group(1).split(",") if d.strip()]

            fields = _parse_request_fields(block)

            endpoints.append(ApiEndpoint(
                method=method,
                path=ep_path,
                module=title_clean,
                summary=summary,
                auth=auth,
                rate_limit=rate_limit,
                request_fields=fields,
                response_shape=response_shape,
                errors=errors,
                data_touched=data_touched,
            ))

    notes = []
    if not endpoints:
        notes.append("No endpoints parsed — markdown structure may differ from the expected "
                      "'## Module' / '### `METHOD /path`' pattern. Check MODULE_HEADER_RE / ENDPOINT_HEADER_RE.")

    return ApiManifest(base_url=base_url, auth_scheme=auth_scheme, endpoints=endpoints,
                        modules=modules, notes=notes)


def from_openapi(path: str) -> ApiManifest:
    """Stub for OpenAPI/Swagger JSON input — same pipeline, different parser."""
    with open(path) as f:
        spec = json.load(f)

    base_url = ""
    servers = spec.get("servers") or []
    if servers:
        base_url = servers[0].get("url", "")

    endpoints: List[ApiEndpoint] = []
    modules = set()
    for ep_path, methods in spec.get("paths", {}).items():
        for method, details in methods.items():
            if method.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue
            tags = details.get("tags", ["default"])
            module = tags[0] if tags else "default"
            modules.add(module)

            fields = []
            body = details.get("requestBody", {}).get("content", {})
            json_schema = body.get("application/json", {}).get("schema", {})
            props = json_schema.get("properties", {})
            required = set(json_schema.get("required", []))
            for fname, fschema in props.items():
                fields.append(ApiField(
                    name=fname,
                    type=fschema.get("type", "any"),
                    required=(fname in required),
                    description=fschema.get("description", ""),
                ))

            endpoints.append(ApiEndpoint(
                method=method.upper(),
                path=ep_path,
                module=module,
                summary=details.get("summary", "") or details.get("description", ""),
                request_fields=fields,
                response_shape=str(list(details.get("responses", {}).keys())),
            ))

    return ApiManifest(base_url=base_url, endpoints=endpoints, modules=sorted(modules))


def _infer_json_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _fields_from_example_value(
    value: Any,
    prefix: str = "",
    depth: int = 0,
    out: Optional[List[ApiField]] = None,
) -> List[ApiField]:
    """Walk an example JSON value and collect ApiField entries (one level of nesting)."""
    if out is None:
        out = []
    if depth > 2:
        return out

    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("success", "code", "message", "status", "count", "errors"):
                continue
            name = f"{prefix}.{key}" if prefix else key
            ftype = _infer_json_type(child)
            if name not in {f.name for f in out}:
                out.append(ApiField(name=name, type=ftype, required=False, description=""))
            if isinstance(child, list) and child and isinstance(child[0], dict):
                _fields_from_example_value(child[0], name, depth + 1, out)
            elif isinstance(child, dict) and depth < 2:
                _fields_from_example_value(child, name, depth + 1, out)
    elif isinstance(value, list) and value:
        _fields_from_example_value(value[0], prefix, depth + 1, out)
    return out


def _parse_example_response_fields(example: Any) -> List[ApiField]:
    """Extract displayable fields from exampleSuccessResponse (envelope-aware)."""
    if not isinstance(example, dict):
        return []
    data = example.get("data")
    if isinstance(data, list) and data:
        return _fields_from_example_value(data[0])
    if isinstance(data, dict):
        return _fields_from_example_value(data)
    return _fields_from_example_value(example)


def from_json_template(path: str) -> ApiManifest:
    """
    Parses the structured API_REFERENCE_TEMPLATE.json schema — a richer,
    purpose-built alternative to the markdown doc, with path/query params,
    headers, and body fields already separated out instead of needing regex
    table-scraping.
    """
    with open(path) as f:
        data = json.load(f)

    api_info = data.get("api", {})
    base_url = api_info.get("baseUrl", "") or ""
    auth_schemes = api_info.get("authSchemes", []) or []
    auth_scheme = ", ".join(auth_schemes) if isinstance(auth_schemes, list) else str(auth_schemes)

    def parse_field_list(raw_list, default_required=False) -> List[ApiField]:
        out = []
        for item in (raw_list or []):
            if not isinstance(item, dict) or not item.get("name"):
                continue
            out.append(ApiField(
                name=item.get("name", ""),
                type=item.get("type", "") or "",
                required=bool(item.get("required", default_required)),
                description=item.get("note", "") or item.get("description", "") or "",
            ))
        return out

    endpoints: List[ApiEndpoint] = []
    modules: List[str] = []

    for module in data.get("modules", []):
        module_name = module.get("name", "") or ""
        if not module_name and not module.get("endpoints"):
            continue
        modules.append(module_name)

        for ep in module.get("endpoints", []):
            method = (ep.get("method") or "").upper()
            ep_path = ep.get("path") or ""
            if not method or not ep_path:
                continue  # skip empty template placeholders

            body = ep.get("body") or {}
            body_fields = parse_field_list(body.get("fields"))

            response = ep.get("response", "")
            if isinstance(response, (dict, list)):
                response = json.dumps(response)

            example = ep.get("exampleSuccessResponse")
            example_response = ""
            response_fields: List[ApiField] = []
            if isinstance(example, dict) and example:
                example_response = json.dumps(example)
                response_fields = _parse_example_response_fields(example)
                if not response and example:
                    response = example_response

            data_touched = ep.get("dataTouched", []) or []
            if isinstance(data_touched, str):
                data_touched = [data_touched]

            endpoints.append(ApiEndpoint(
                method=method,
                path=ep_path,
                module=module_name,
                summary=ep.get("description", "") or "",
                auth=ep.get("auth", "") or "",
                rate_limit=ep.get("rateLimit", "") or "",
                request_fields=body_fields,
                path_params=parse_field_list(ep.get("pathParams"), default_required=True),
                query_params=parse_field_list(ep.get("query")),
                headers=parse_field_list(ep.get("headers")),
                response_shape=str(response) if response else "",
                response_fields=response_fields,
                example_response=example_response,
                http_status=ep.get("httpStatus"),
                data_touched=list(data_touched),
            ))

    notes = []
    if not endpoints:
        notes.append("No endpoints parsed — every module/endpoint in this JSON file looked like an "
                      "empty template placeholder (missing method/path). Fill in the template with "
                      "real endpoint data and re-run.")

    return ApiManifest(base_url=base_url, auth_scheme=auth_scheme, endpoints=endpoints,
                        modules=modules, notes=notes)


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("path")
    p.add_argument("--format", choices=["markdown", "openapi", "json_template"], default="markdown")
    args = p.parse_args()
    if args.format == "markdown":
        manifest = from_markdown(args.path)
    elif args.format == "openapi":
        manifest = from_openapi(args.path)
    else:
        manifest = from_json_template(args.path)
    print(json.dumps(manifest.to_dict(), indent=2))
