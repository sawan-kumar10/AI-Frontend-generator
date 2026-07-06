"""
Coverage Agent (Stage 3) — the gate.

Takes the Stage 2 ModuleSpec and the Stage 1 ContextBundle and, for every
DataMapping, checks the proposed `source_endpoint` against the *real*
ApiEndpoint in the manifest, then assigns a verdict:

  - direct     the endpoint returns/accepts the shape the UI section needs
  - adapter    the endpoint is reachable but needs reshaping or joining
  - no_source  nothing in the manifest backs it -> reported as a gap

The output is a typed CoverageReport (see schemas/models.py). This is the
artifact a human reviews at the orchestrator's approval gate. The core is fully
deterministic (no API key required); an optional LLM refinement pass can sharpen
the direct-vs-adapter reasoning when a key is available.

Design discipline (per the approach doc): we NEVER invent an endpoint. If a UI
need has no plausible backing endpoint, it becomes a CoverageGap — never a
fabricated mapping.
"""

from __future__ import annotations
import os
import re
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import (
    ContextBundle, ModuleSpec, ApiEndpoint, ApiManifest,
    CoverageReport, MappingCoverage, CoverageGap,
    VERDICT_DIRECT, VERDICT_ADAPTER, VERDICT_NO_SOURCE,
)
from schemas.loaders import context_bundle_from_dict, module_spec_from_dict


# ---------------------------------------------------------------------------
# Endpoint matching
# ---------------------------------------------------------------------------

def _normalize_ref(ref: str) -> Tuple[str, str]:
    """'get /leads/{id}' -> ('GET', '/leads/{id}'). Tolerant of extra spaces."""
    ref = (ref or "").strip()
    parts = ref.split(None, 1)
    if len(parts) == 2:
        method, path = parts[0].upper(), parts[1].strip()
    else:
        method, path = "", ref
    if path and not path.startswith("/"):
        path = "/" + path
    return method, path


def _path_shape(path: str) -> str:
    """Collapse path params so '/leads/{leadId}' and '/leads/{id}' compare equal."""
    shape = re.sub(r"\{[^}]*\}", "{}", path.rstrip("/"))
    return shape or "/"


def _build_endpoint_index(api: ApiManifest) -> Dict[str, ApiEndpoint]:
    """Two lookup keys per endpoint: exact 'METHOD /path' and 'METHOD shape'."""
    index: Dict[str, ApiEndpoint] = {}
    for e in api.endpoints:
        method = e.method.upper().strip()
        index[f"{method} {e.path.rstrip('/') or '/'}"] = e
        index[f"{method} ~{_path_shape(e.path)}"] = e
    return index


def _find_endpoint(source_endpoint: Optional[str],
                   index: Dict[str, ApiEndpoint]) -> Optional[ApiEndpoint]:
    if not source_endpoint:
        return None
    method, path = _normalize_ref(source_endpoint)
    if not method or not path:
        return None
    exact = index.get(f"{method} {path.rstrip('/') or '/'}")
    if exact is not None:
        return exact
    return index.get(f"{method} ~{_path_shape(path)}")


# ---------------------------------------------------------------------------
# Field coverage
# ---------------------------------------------------------------------------

_PLACEHOLDER_FIELD_RE = re.compile(r"unspecified|heuristic|placeholder|\(", re.I)


def _tokenize(name: str) -> List[str]:
    """Split camelCase / snake_case / kebab-case into lowercase word tokens."""
    if not name:
        return []
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [t for t in re.split(r"[^a-zA-Z0-9]+", spaced.lower()) if t]


def _endpoint_field_names(e: ApiEndpoint) -> List[str]:
    names: List[str] = []
    for coll in (e.request_fields, e.path_params, e.query_params):
        names.extend(f.name for f in coll)
    names.extend(e.data_touched)
    try:
        from api_field_contract import get_endpoint_output_fields
        names.extend(f.name for f in get_endpoint_output_fields(e))
    except ImportError:
        pass
    return names


def _field_is_covered(field_name: str, e: ApiEndpoint) -> bool:
    """
    True when the mapping's field plausibly appears in the endpoint's response
    shape, structured response_fields, request/query/path params, or data touched.
    """
    field_tokens = set(_tokenize(field_name))
    if not field_tokens:
        return False

    try:
        from api_field_contract import get_endpoint_output_fields
        for rf in get_endpoint_output_fields(e):
            if field_tokens & set(_tokenize(rf.name)):
                return True
            if field_name == rf.name or field_name.endswith("." + rf.name.split(".")[-1]):
                return True
    except ImportError:
        pass

    resp = (e.response_shape or "").lower()
    if field_tokens & set(_tokenize(resp)):
        return True

    endpoint_tokens = set()
    for n in _endpoint_field_names(e):
        endpoint_tokens.update(_tokenize(n))
    if field_tokens & endpoint_tokens:
        return True

    return False


def _assess_one(mapping, index: Dict[str, ApiEndpoint]) -> MappingCoverage:
    endpoint = _find_endpoint(mapping.source_endpoint, index)

    if endpoint is None:
        return MappingCoverage(
            ui_section_id=mapping.ui_section_id,
            entity=mapping.entity,
            field=mapping.field,
            source_endpoint=mapping.source_endpoint,
            verdict=VERDICT_NO_SOURCE,
            matched_endpoint_id=None,
            reasoning=(
                "No proposed endpoint." if not mapping.source_endpoint
                else f"Proposed endpoint '{mapping.source_endpoint}' is not present "
                     "in the API manifest."
            ),
        )

    matched_id = endpoint.id
    placeholder = bool(_PLACEHOLDER_FIELD_RE.search(mapping.field or ""))

    if placeholder:
        return MappingCoverage(
            ui_section_id=mapping.ui_section_id,
            entity=mapping.entity,
            field=mapping.field,
            source_endpoint=mapping.source_endpoint,
            verdict=VERDICT_ADAPTER,
            matched_endpoint_id=matched_id,
            reasoning=(
                f"Endpoint '{matched_id}' exists, but the mapping's field is a "
                "placeholder (no concrete field named), so field-level coverage "
                "can't be confirmed — treat as adapter and pin down the field."
            ),
            missing_fields=[mapping.field] if mapping.field else [],
        )

    if _field_is_covered(mapping.field, endpoint):
        return MappingCoverage(
            ui_section_id=mapping.ui_section_id,
            entity=mapping.entity,
            field=mapping.field,
            source_endpoint=mapping.source_endpoint,
            verdict=VERDICT_DIRECT,
            matched_endpoint_id=matched_id,
            reasoning=(
                f"'{mapping.field}' is present in endpoint '{matched_id}' "
                "(response shape or request/query/path fields), so it can be wired directly."
            ),
        )

    return MappingCoverage(
        ui_section_id=mapping.ui_section_id,
        entity=mapping.entity,
        field=mapping.field,
        source_endpoint=mapping.source_endpoint,
        verdict=VERDICT_ADAPTER,
        matched_endpoint_id=matched_id,
        reasoning=(
            f"Endpoint '{matched_id}' is reachable but '{mapping.field}' is not "
            "visibly present in its shape — likely needs reshaping or joining "
            "another endpoint."
        ),
        missing_fields=[mapping.field],
    )


# ---------------------------------------------------------------------------
# Optional LLM refinement
# ---------------------------------------------------------------------------

_REFINE_SYSTEM = """You are the Coverage Agent in a module-generation pipeline.
You are given a UI data mapping and the exact API endpoint it was matched to.
Decide whether the endpoint can back the field 'direct'ly, needs an 'adapter'
(reshape/join), or has 'no_source'. NEVER invent endpoints. Respond with ONLY a
JSON object: {"verdict": "direct|adapter|no_source", "reasoning": "one sentence"}."""


def _refine_with_llm(cov: MappingCoverage, endpoint: Optional[ApiEndpoint],
                     provider: str, openai_model: str) -> MappingCoverage:
    try:
        from stage2_planner.requirement_planner import _call_anthropic, _call_openai
    except Exception:
        return cov

    has_anthropic = bool(os.environ.get("ANTHROPIC_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))
    if provider == "anthropic" or (provider == "auto" and has_anthropic):
        if not has_anthropic:
            return cov
        call = lambda s, u: _call_anthropic(s, u)
    elif provider == "openai" or (provider == "auto" and has_openai):
        if not has_openai:
            return cov
        from llm import resolve_stage
        cfg = resolve_stage("coverage", openai_model)
        call = lambda s, u: _call_openai(
            s, u, model=cfg.model, effort=cfg.effort,
            verbosity=cfg.verbosity, max_output_tokens=cfg.max_output_tokens,
            timeout=cfg.timeout, stage="coverage")
    else:
        return cov

    ep_desc = "none"
    if endpoint is not None:
        ep_desc = (
            f"{endpoint.id}\n"
            f"summary: {endpoint.summary}\n"
            f"response_shape: {endpoint.response_shape}\n"
            f"request_fields: {[f.name for f in endpoint.request_fields]}\n"
            f"query_params: {[f.name for f in endpoint.query_params]}\n"
            f"path_params: {[f.name for f in endpoint.path_params]}\n"
            f"data_touched: {endpoint.data_touched}"
        )
    user = (
        f"UI need: entity='{cov.entity}', field='{cov.field}', "
        f"section='{cov.ui_section_id}'.\n"
        f"Heuristic verdict was '{cov.verdict}'.\n\nMATCHED ENDPOINT:\n{ep_desc}"
    )
    try:
        raw = call(_REFINE_SYSTEM, user)
        cleaned = re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M).strip()
        obj = json.loads(cleaned)
        verdict = obj.get("verdict", cov.verdict)
        if verdict in (VERDICT_DIRECT, VERDICT_ADAPTER, VERDICT_NO_SOURCE):
            cov.verdict = verdict
        cov.reasoning = obj.get("reasoning", cov.reasoning) or cov.reasoning
        cov.confidence = "llm"
    except Exception:
        pass
    return cov


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def assess_coverage(module_spec: ModuleSpec, bundle: ContextBundle,
                    use_llm: bool = False, provider: str = "auto",
                    openai_model: str = "gpt-4o") -> CoverageReport:
    index = _build_endpoint_index(bundle.api)

    mappings: List[MappingCoverage] = []
    gaps: List[CoverageGap] = []

    for m in module_spec.data_mappings:
        cov = _assess_one(m, index)
        if use_llm:
            cov = _refine_with_llm(cov, _find_endpoint(m.source_endpoint, index),
                                   provider, openai_model)
        mappings.append(cov)
        if cov.verdict == VERDICT_NO_SOURCE:
            gaps.append(CoverageGap(
                ui_section_id=cov.ui_section_id,
                entity=cov.entity,
                field=cov.field,
                description=cov.reasoning,
                suggestion=(
                    "No backing endpoint. Keep this on mock / out of scope, or add "
                    "the endpoint to the API before wiring it."
                ),
            ))

    report = CoverageReport(module_name=module_spec.module_name,
                            mappings=mappings, gaps=gaps)
    report.recompute_counts()

    if not module_spec.data_mappings:
        report.notes.append("Module spec had no data mappings to assess.")
    if report.requires_human_approval:
        report.notes.append(
            f"{report.counts.get(VERDICT_NO_SOURCE, 0)} mapping(s) have no backing "
            "endpoint. Code generation is blocked until a human approves proceeding "
            "with them mocked / out of scope."
        )
    return report


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(
        description="Stage 3: assess API coverage of a module spec and emit a CoverageReport")
    p.add_argument("--module-spec", required=True, help="Path to module_spec.json from Stage 2")
    p.add_argument("--context-bundle", required=True, help="Path to context_bundle.json from Stage 1")
    p.add_argument("--out", default="outputs/coverage_report.json")
    p.add_argument("--use-llm", action="store_true",
                   help="Refine verdicts with an LLM (needs ANTHROPIC_API_KEY or OPENAI_API_KEY)")
    p.add_argument("--llm-provider", choices=["auto", "anthropic", "openai"], default="auto")
    p.add_argument("--openai-model", default="gpt-4o")
    args = p.parse_args()

    with open(args.context_bundle) as f:
        bundle = context_bundle_from_dict(json.load(f))
    with open(args.module_spec) as f:
        spec = module_spec_from_dict(json.load(f))

    report = assess_coverage(spec, bundle, use_llm=args.use_llm,
                             provider=args.llm_provider, openai_model=args.openai_model)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    report.save(args.out)
    print(f"[stage3] coverage report written to {args.out}")
    print(f"[stage3] verdicts: {report.counts} | "
          f"requires_human_approval={report.requires_human_approval}")
