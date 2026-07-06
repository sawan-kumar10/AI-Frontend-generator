"""
Requirement / Planner Agent (Stage 2).

Converts a natural-language module description, combined with the Stage 1
ContextBundle, into a structured ModuleSpec: UI sections, entity/data
mappings (which API endpoint backs which piece of data), interaction states,
and routing.

This stage genuinely needs an LLM — "what screens does this description
imply, and which of our 90 endpoints maps to which field" is a reasoning
task, not a parsing task. It calls the Anthropic API directly.

Note: this stage does NOT decide direct/adapter/no-source verdicts — that's
Stage 3 (Coverage Agent), which is intentionally out of scope for this
prototype. Here we only propose a candidate source_endpoint per data point;
Stage 3 is what validates/labels it.

Requires ANTHROPIC_API_KEY in the environment. Without it, falls back to a
deterministic heuristic planner (keyword-matches the description against
the API manifest and design-system components) so the rest of the pipeline
stays runnable for testing/demo purposes — flagged clearly as degraded output.
"""

from __future__ import annotations
import os
import re
import json
from pathlib import Path
from typing import Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import ContextBundle, ModuleSpec, UISection, DataMapping, RouteSpec

SYSTEM_PROMPT = """You are the Requirement/Planner Agent in a multi-agent module-generation pipeline.

You are given a natural-language description of ONE new page to add to an
EXISTING app, plus a context bundle (the repo's conventions, the design system's
components/tokens/example screens, and the backend API). You produce a single
structured Module Spec. You are the stage that decides WHAT the page is and WHAT
it must do; a later stage renders it. If you drop intent here, it is lost — so be
thorough and faithful to the description above all else.

Work through these steps INTERNALLY, then output ONLY the final JSON.

STEP 1 — Enumerate requirements. Break the description into a flat list of every
discrete thing the page must show or do: each displayed data group, each user
action, each filter/search, each summary metric, each business rule, each
permission/role constraint, each state. Keep this list in mind as your checklist.

STEP 2 — Decide the page's shape.
  - page_type ∈ {list, entity-detail-tab, dashboard, form, wizard, detail}.
    Choose "entity-detail-tab" when the page lives INSIDE another record's detail
    view (a tab on a Lead, Project, Customer, etc.); set parent_entity to that
    record. Use the repo's existing routes/pages and the design system's example
    screens to place it consistently with how the app is already organized.

STEP 3 — Decompose into REAL sections. Do NOT collapse everything into one
"Main View". A page usually has several distinct sections (e.g. a summary/KPI
strip, a filter/toolbar, one or more data groups or a grouped list, a
detail/side panel, an activity/history area). Create a section per genuinely
distinct region the description implies.

STEP 4 — For EACH section, capture its intent, not just component names:
  - design_components: design-system components to reuse (use the real names
    from the context bundle where plausible).
  - states: from {loading, empty, error, success} — only genuinely relevant ones.
  - layout ∈ {table, grouped-list, board, detail, form, cards, timeline}.
  - grouping: if rows are grouped, describe how in plain words
    (e.g. "by due bucket: overdue / due today / upcoming / done").
  - fields: the concrete columns/fields shown or collected — each with a kind
    from {text, number, date, datetime, status, priority, user, currency, link, badge}.
  - interactions: EVERY user action the section supports. For each: action (verb
    slug), label, inputs it collects, result (post-condition), guard
    (permission/precondition). Never omit an action the description asks for
    (create, edit, complete, cancel, reassign, reschedule, approve, export, ...).
  - filters: each narrowing control — field, control
    ({select, search, date-range, toggle, multiselect}), options_hint.
  - summary_metrics: KPI tiles the description implies — label + how derived.

STEP 5 — Map data. For each meaningful data point, propose the single
best-matching API endpoint from the manifest as "METHOD /path", or null if
nothing plausibly covers it. NEVER invent endpoints not in the manifest.

STEP 6 — Extract cross-cutting rules.
  - business_rules: plain-language rules the page must enforce (e.g. "cancelled
    items are never deleted", "every record carries its product line").
  - permissions: who-can-do-what statements the description implies.

STEP 7 — Self-check. Verify EVERY item from your Step-1 checklist appears
somewhere in the spec (as a section, field, interaction, filter, metric, rule,
or permission). If the description genuinely leaves something ambiguous, record
it in open_questions — do NOT invent an answer, and do NOT drop the requirement.

Rules of faithfulness:
  - Only include detail the description supports; leave a list empty rather than
    inventing. BUT if the description specifies an action, filter, grouping,
    state, or rule, it MUST appear.
  - Two pages that reuse the same components but differ in behavior (e.g. a
    read-only log vs. an action-driven task manager) MUST produce different specs.

Respond with ONLY a single JSON object — no prose, no markdown fences — matching
exactly this shape:

{
  "module_name": "string",
  "description": "string (1-2 sentence restatement)",
  "page_type": "list | entity-detail-tab | dashboard | form | wizard | detail",
  "parent_entity": "string (record name if page_type is entity-detail-tab, else \"\")",
  "sections": [
    {"id": "string-slug", "name": "string", "description": "string",
     "design_components": ["..."], "states": ["..."],
     "layout": "string", "grouping": "string",
     "fields": [{"name": "string", "label": "string", "kind": "string"}],
     "interactions": [{"action": "string", "label": "string",
                        "inputs": ["..."], "result": "string", "guard": "string"}],
     "filters": [{"field": "string", "control": "string", "options_hint": "string"}],
     "summary_metrics": [{"label": "string", "value_hint": "string"}]}
  ],
  "data_mappings": [
    {"ui_section_id": "string (matches a section id)", "entity": "string",
     "field": "string", "source_endpoint": "METHOD /path or null", "notes": "string"}
  ],
  "business_rules": ["string", ...],
  "permissions": ["string", ...],
  "routes": [
    {"path": "string", "label": "string", "parent_nav": "string"}
  ],
  "open_questions": ["string", ...]
}
"""


def _condense_context_for_prompt(bundle: ContextBundle, max_endpoints: int = 120) -> str:
    repo = bundle.repo
    ds = bundle.design_system
    api = bundle.api

    lines = []
    # --- Repo: for placement + routing conventions ---
    lines.append(f"REPO: framework={repo.framework}, language={repo.language}, "
                  f"routing_style={repo.routing_style}, state_management={repo.state_management}")
    lines.append(f"REPO existing routes/pages (place the new page consistently): "
                  f"{[r.path for r in repo.routes[:30]]}")
    if repo.naming_conventions:
        lines.append(f"REPO naming_conventions: {repo.naming_conventions}")
    lines.append("")

    # --- Design system: components WITH descriptions/variants + layout vocab ---
    lines.append("DESIGN SYSTEM components (name — description [variants]):")
    for c in ds.components[:60]:
        desc = (c.description or "").strip().replace("\n", " ")
        if len(desc) > 120:
            desc = desc[:117] + "..."
        variants = f" [{', '.join(c.variants[:8])}]" if c.variants else ""
        lines.append(f"  - {c.name}{(' — ' + desc) if desc else ''}{variants}")
    if ds.layout_patterns:
        lines.append(f"DESIGN SYSTEM layout_patterns: {ds.layout_patterns}")
    lines.append(f"DESIGN SYSTEM token categories present: "
                  f"{sorted(set(t.category for t in ds.tokens))}")
    # Example screens tell the planner what page TYPES already exist in the app.
    if ds.examples:
        lines.append("DESIGN SYSTEM example screens (existing page types to stay consistent with):")
        for ex in ds.examples[:10]:
            bits = " · ".join(b for b in (ex.name, ex.section, ex.subtitle) if b)
            lines.append(f"  - {bits or ex.path}")
    lines.append("")

    # --- API: candidate data sources, grouped by module ---
    if not api.endpoints:
        lines.append("API: (no reference file — infer reasonable fields from the description.)")
        return "\n".join(lines)
    lines.append(f"API base_url: {api.base_url}, auth: {api.auth_scheme}")
    lines.append(f"API modules: {api.modules}")
    try:
        from api_field_contract import get_endpoint_input_fields, get_endpoint_output_fields
    except ImportError:
        get_endpoint_input_fields = get_endpoint_output_fields = None  # type: ignore
    lines.append("API endpoints (method, path, module, summary, inputs, outputs):")
    for e in api.endpoints[:max_endpoints]:
        if get_endpoint_output_fields:
            inputs = [f"{f.name}({f.type}{',required' if f.required else ''})"
                      for f in get_endpoint_input_fields(e)]
            outputs = [f"{f.name}({f.type})" for f in get_endpoint_output_fields(e)]
            lines.append(
                f"  - {e.method} {e.path} [{e.module}] :: {(e.summary or '')[:120]}\n"
                f"      inputs={inputs}\n"
                f"      outputs={outputs}"
            )
        else:
            field_names = [f.name for f in e.request_fields[:8]]
            lines.append(f"  - {e.method} {e.path} [{e.module}] :: {e.summary[:140]} "
                          f"| fields={field_names} | response={e.response_shape[:100]}")
    return "\n".join(lines)


def _call_anthropic(system_prompt: str, user_prompt: str) -> str:
    import time
    from http_util import post_json
    from token_usage import record_anthropic_response

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")

    model = "claude-sonnet-4-6"
    t0 = time.monotonic()
    payload = {
        "model": model,
        "max_tokens": 4096,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    data = post_json(
        "https://api.anthropic.com/v1/messages",
        payload,
        headers={
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
    )
    record_anthropic_response("planner", model, data, int((time.monotonic() - t0) * 1000))
    text_blocks = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
    return "\n".join(text_blocks)


def _call_openai(system_prompt: str, user_prompt: str, model: Optional[str] = None,
                 effort: Optional[str] = None, verbosity: Optional[str] = None,
                 max_output_tokens: int = 8000, timeout: int = 120,
                 stage: str = "planner") -> str:
    from llm import resolve_stage, call_openai_responses

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set")

    # Default to the planner stage config when the caller doesn't specify.
    if model is None:
        cfg = resolve_stage("planner")
        model, effort, verbosity, max_output_tokens, timeout = (
            cfg.model, cfg.effort, cfg.verbosity, cfg.max_output_tokens, cfg.timeout)

    return call_openai_responses(
        system_prompt, user_prompt, api_key,
        model=model, effort=effort, verbosity=verbosity,
        json_mode=True, max_output_tokens=max_output_tokens, timeout=timeout,
        stage=stage,
    )


def _extract_json_object(raw: str) -> str:
    """Pull the outermost {...} JSON object out of a model response, tolerating
    accidental prose or ```json fences around it."""
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(json)?\n?", "", s)
        s = re.sub(r"\n?```$", "", s).strip()
    # find first '{' and its matching '}' by brace depth (ignores braces in strings)
    start = s.find("{")
    if start == -1:
        return s
    depth, in_str, esc = 0, False, False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return s[start:i + 1]
    return s[start:]


def _parse_spec_json(raw: str) -> ModuleSpec:
    obj = json.loads(_extract_json_object(raw))

    from schemas.models import FieldSpec, InteractionSpec, FilterSpec, SummaryMetricSpec

    def _section(s: dict) -> UISection:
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

    sections = [_section(s) for s in obj.get("sections", [])]
    mappings = [DataMapping(**d) for d in obj.get("data_mappings", [])]
    routes = [RouteSpec(**r) for r in obj.get("routes", [])]

    return ModuleSpec(
        module_name=obj["module_name"],
        description=obj.get("description", ""),
        sections=sections,
        data_mappings=mappings,
        routes=routes,
        open_questions=obj.get("open_questions", []),
        page_type=obj.get("page_type", ""),
        parent_entity=obj.get("parent_entity", ""),
        business_rules=obj.get("business_rules", []),
        permissions=obj.get("permissions", []),
    )


def _heuristic_fallback_plan(description: str, bundle: ContextBundle) -> ModuleSpec:
    """No-LLM fallback: keyword-match endpoints and seed fields from the API contract."""
    from api_field_contract import enrich_module_spec_from_api, pick_relevant_endpoints

    api = bundle.api
    relevant_endpoints = pick_relevant_endpoints(api, description) if api.endpoints else []

    module_name = re.sub(r"[^a-zA-Z0-9]+", "-", description.strip().split(".")[0].lower())[:40].strip("-") \
        or "new-module"

    primary = relevant_endpoints[0] if relevant_endpoints else None
    section = UISection(
        id="main-list",
        name=primary.module if primary else "Main View",
        description=(primary.summary if primary else f"Page for: {description[:200]}"),
        design_components=[c.name for c in bundle.design_system.components[:5]],
        states=["loading", "empty", "error", "success"],
        layout="table",
    )

    spec = ModuleSpec(
        module_name=module_name,
        description=description,
        sections=[section],
        data_mappings=[],
        routes=[RouteSpec(path=f"/{module_name}", label=module_name.replace("-", " ").title(), parent_nav="")],
        raw_requirements=description,
        open_questions=[
            "This spec was produced by the heuristic fallback planner. Common causes: "
            "no ANTHROPIC_API_KEY / OPENAI_API_KEY in app/.env (restart the server after "
            "editing .env), or the LLM HTTP call failed (check the run log for the error). "
            "Set a key in app/.env and re-run for a properly reasoned module spec.",
        ],
    )

    if api.endpoints:
        spec = enrich_module_spec_from_api(spec, bundle, description)

    return spec


def plan_module(description: str, bundle: ContextBundle, force_heuristic: bool = False,
                 provider: str = "auto", openai_model: str = "gpt-4o",
                 api_faithful: bool = False) -> ModuleSpec:
    """
    provider: "anthropic" | "openai" | "auto"
      "auto" uses Anthropic if ANTHROPIC_API_KEY is set, else OpenAI if
      OPENAI_API_KEY is set, else falls back to the heuristic planner.
    """
    if force_heuristic:
        print("[stage2] --heuristic passed; using fallback planner.")
        return _heuristic_fallback_plan(description, bundle)

    has_anthropic = bool(os.environ.get("ANTHROPIC_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))

    if provider == "anthropic" or (provider == "auto" and has_anthropic):
        if not has_anthropic:
            print("[stage2] provider=anthropic requested but ANTHROPIC_API_KEY not set; falling back to heuristic planner.")
            return _heuristic_fallback_plan(description, bundle)
        call = lambda sys_p, user_p: _call_anthropic(sys_p, user_p)
        label = "Anthropic (claude-sonnet-4-6)"
    elif provider == "openai" or (provider == "auto" and has_openai):
        if not has_openai:
            print("[stage2] provider=openai requested but OPENAI_API_KEY not set; falling back to heuristic planner.")
            return _heuristic_fallback_plan(description, bundle)
        from llm import resolve_stage
        cfg = resolve_stage("planner", openai_model)
        call = lambda sys_p, user_p: _call_openai(
            sys_p, user_p, model=cfg.model, effort=cfg.effort,
            verbosity=cfg.verbosity, max_output_tokens=cfg.max_output_tokens,
            timeout=cfg.timeout)
        label = f"OpenAI ({cfg.model}, effort={cfg.effort})"
    else:
        print("[stage2] No ANTHROPIC_API_KEY or OPENAI_API_KEY set; using heuristic fallback planner.")
        return _heuristic_fallback_plan(description, bundle)

    context_str = _condense_context_for_prompt(bundle)
    user_prompt = f"MODULE DESCRIPTION:\n{description}\n\nCONTEXT BUNDLE:\n{context_str}"
    if api_faithful and bundle.api.endpoints:
        from api_field_contract import build_endpoint_catalog, planner_api_faithful_addon
        user_prompt += (
            f"\n\nAPI ENDPOINT FIELD CATALOG:\n"
            f"{json.dumps(build_endpoint_catalog(bundle.api), indent=2)}"
        )
        user_prompt += planner_api_faithful_addon()
    try:
        print(f"[stage2] calling {label}...")
        raw = call(SYSTEM_PROMPT, user_prompt)
        spec = _parse_spec_json(raw)
        spec.raw_requirements = description
        if api_faithful and bundle.api.endpoints:
            from api_field_contract import enrich_module_spec_from_api
            spec = enrich_module_spec_from_api(spec, bundle, description)
            print(f"[stage2] API-faithful enrichment: {len(spec.sections[0].fields) if spec.sections else 0} "
                  f"fields, {len(spec.data_mappings)} mappings")
        return spec
    except Exception as e:
        print(f"[stage2] LLM call failed ({e}); falling back to heuristic planner.")
        return _heuristic_fallback_plan(description, bundle)


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Stage 2: turn a NL module description + context bundle into a module spec")
    p.add_argument("--description", required=True, help="Natural-language module description")
    p.add_argument("--context-bundle", required=True, help="Path to context_bundle.json from Stage 1")
    p.add_argument("--out", default="outputs/module_spec.json")
    p.add_argument("--heuristic", action="store_true", help="Force the no-LLM fallback planner")
    p.add_argument("--llm-provider", choices=["auto", "anthropic", "openai"], default="auto")
    p.add_argument("--openai-model", default="gpt-4o")
    args = p.parse_args()

    with open(args.context_bundle) as f:
        bundle_dict = json.load(f)

    # Rebuild the typed bundle via the shared loader (handles tokens, components,
    # example screens, endpoints, etc. — stays in sync with the orchestrator).
    from schemas.loaders import context_bundle_from_dict
    bundle = context_bundle_from_dict(bundle_dict)

    spec = plan_module(args.description, bundle, force_heuristic=args.heuristic,
                        provider=args.llm_provider, openai_model=args.openai_model)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    spec.save(args.out)
    print(f"[stage2] module spec written to {args.out}")
