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

You are given:
1. A natural-language description of a new module to build.
2. A context bundle: a summary of the existing repo's conventions, the design
   system's available components/tokens, and the backend API's endpoints.

Your job is ONLY to produce a structured Module Spec for ONE new feature page
(screen) to add to the existing app — not a greenfield app. Output:

- sections: the UI sections/components the module needs, each mapped to
  design-system components to reuse where plausible, and the interaction
  states it needs (choose from: loading, empty, error, success — only include
  states that are genuinely relevant to that section).
- data_mappings: for each meaningful piece of data a section displays or
  submits, name the entity/field and propose the single best-matching API
  endpoint from the manifest (format: "METHOD /path"), or null if nothing
  in the manifest plausibly covers it. Do not invent endpoints that aren't
  in the manifest.
- routes: where this page's route(s) sit in the existing app, following the
  repo's existing routing style/conventions (e.g. register in App.jsx).
- open_questions: anything ambiguous in the description that a human should
  clarify before this spec is approved.

Respond with ONLY a single JSON object, no markdown fences, no preamble, matching exactly this shape:

{
  "module_name": "string",
  "description": "string (1-2 sentence restatement)",
  "sections": [
    {"id": "string-slug", "name": "string", "description": "string",
     "design_components": ["..."], "states": ["..."]}
  ],
  "data_mappings": [
    {"ui_section_id": "string (matches a section id)", "entity": "string",
     "field": "string", "source_endpoint": "METHOD /path or null", "notes": "string"}
  ],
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
    lines.append(f"REPO: framework={repo.framework}, language={repo.language}, "
                  f"routing_style={repo.routing_style}, state_management={repo.state_management}")
    lines.append(f"REPO existing routes (sample): {[r.path for r in repo.routes[:20]]}")
    lines.append(f"REPO naming_conventions: {repo.naming_conventions}")
    lines.append("")
    lines.append(f"DESIGN SYSTEM components: {[c.name for c in ds.components[:60]]}")
    lines.append(f"DESIGN SYSTEM layout_patterns: {ds.layout_patterns}")
    lines.append(f"DESIGN SYSTEM token categories present: "
                  f"{sorted(set(t.category for t in ds.tokens))}")
    lines.append("")
    lines.append(f"API base_url: {api.base_url}, auth: {api.auth_scheme}")
    lines.append(f"API modules: {api.modules}")
    lines.append("API endpoints (method, path, module, summary, key fields):")
    for e in api.endpoints[:max_endpoints]:
        field_names = [f.name for f in e.request_fields[:8]]
        lines.append(f"  - {e.method} {e.path} [{e.module}] :: {e.summary[:140]} "
                      f"| fields={field_names} | response={e.response_shape[:100]}")
    return "\n".join(lines)


def _call_anthropic(system_prompt: str, user_prompt: str) -> str:
    from http_util import post_json

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not set")

    payload = {
        "model": "claude-sonnet-4-6",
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
    text_blocks = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
    return "\n".join(text_blocks)


def _call_openai(system_prompt: str, user_prompt: str, model: str = "gpt-4o") -> str:
    import urllib.error
    from http_util import post_json

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set")

    def _do_call(with_json_mode: bool) -> str:
        payload = {
            "model": model,
            "max_tokens": 4096,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if with_json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = post_json(
            "https://api.openai.com/v1/chat/completions",
            payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        choices = data.get("choices", [])
        if not choices:
            raise RuntimeError(f"OpenAI returned no choices: {data}")
        return choices[0]["message"]["content"]

    try:
        return _do_call(with_json_mode=True)
    except urllib.error.HTTPError as e:
        # Older / non-chat models may not support response_format=json_object; retry without it.
        if e.code == 400:
            return _do_call(with_json_mode=False)
        raise


def _parse_spec_json(raw: str) -> ModuleSpec:
    cleaned = re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.M).strip()
    obj = json.loads(cleaned)

    sections = [UISection(**s) for s in obj.get("sections", [])]
    mappings = [DataMapping(**d) for d in obj.get("data_mappings", [])]
    routes = [RouteSpec(**r) for r in obj.get("routes", [])]

    return ModuleSpec(
        module_name=obj["module_name"],
        description=obj.get("description", ""),
        sections=sections,
        data_mappings=mappings,
        routes=routes,
        open_questions=obj.get("open_questions", []),
    )


def _heuristic_fallback_plan(description: str, bundle: ContextBundle) -> ModuleSpec:
    """No-LLM fallback: crude keyword matching so the pipeline is testable without an API key."""
    api = bundle.api
    words = set(re.findall(r"[a-zA-Z]{4,}", description.lower()))

    relevant_endpoints = [
        e for e in api.endpoints
        if any(w in e.path.lower() or w in e.summary.lower() or w in e.module.lower() for w in words)
    ][:15]

    module_name = re.sub(r"[^a-zA-Z0-9]+", "-", description.strip().split(".")[0].lower())[:40].strip("-") \
        or "new-module"

    section = UISection(
        id="main-view",
        name="Main View",
        description=f"Heuristic placeholder section generated without an LLM call. "
                     f"Raw description: {description[:200]}",
        design_components=[c.name for c in bundle.design_system.components[:5]],
        states=["loading", "empty", "error", "success"],
    )

    mappings = [
        DataMapping(
            ui_section_id="main-view",
            entity=e.module,
            field="(unspecified — heuristic match only)",
            source_endpoint=e.id,
            notes="Matched by keyword overlap with the description, not reasoned about. "
                  "Re-run with ANTHROPIC_API_KEY set for a real plan.",
        )
        for e in relevant_endpoints
    ]

    return ModuleSpec(
        module_name=module_name,
        description=description,
        sections=[section],
        data_mappings=mappings,
        routes=[RouteSpec(path=f"/{module_name}", label=module_name.replace("-", " ").title(), parent_nav="")],
        open_questions=[
            "This spec was produced by the heuristic fallback planner. Common causes: "
            "no ANTHROPIC_API_KEY / OPENAI_API_KEY in app/.env (restart the server after "
            "editing .env), or the LLM HTTP call failed (check the run log for the error). "
            "Set a key in app/.env and re-run for a properly reasoned module spec.",
        ],
    )


def plan_module(description: str, bundle: ContextBundle, force_heuristic: bool = False,
                 provider: str = "auto", openai_model: str = "gpt-4o") -> ModuleSpec:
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
        call = lambda sys_p, user_p: _call_openai(sys_p, user_p, model=openai_model)
        label = f"OpenAI ({openai_model})"
    else:
        print("[stage2] No ANTHROPIC_API_KEY or OPENAI_API_KEY set; using heuristic fallback planner.")
        return _heuristic_fallback_plan(description, bundle)

    context_str = _condense_context_for_prompt(bundle)
    user_prompt = f"MODULE DESCRIPTION:\n{description}\n\nCONTEXT BUNDLE:\n{context_str}"
    try:
        print(f"[stage2] calling {label}...")
        raw = call(SYSTEM_PROMPT, user_prompt)
        return _parse_spec_json(raw)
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

    from schemas.models import RepoContext, DesignSystemContext, ApiManifest, RouteInfo, ComponentInfo, \
        DesignToken, DesignComponent, ApiEndpoint, ApiField

    repo = RepoContext(
        **{**bundle_dict["repo"],
           "routes": [RouteInfo(**r) for r in bundle_dict["repo"]["routes"]],
           "components": [ComponentInfo(**c) for c in bundle_dict["repo"]["components"]]}
    )
    ds = DesignSystemContext(
        **{**bundle_dict["design_system"],
           "tokens": [DesignToken(**t) for t in bundle_dict["design_system"]["tokens"]],
           "components": [DesignComponent(**c) for c in bundle_dict["design_system"]["components"]]}
    )
    api = ApiManifest(
        **{**bundle_dict["api"],
           "endpoints": [
               ApiEndpoint(**{
                   **e,
                   "request_fields": [ApiField(**f) for f in e.get("request_fields", [])],
                   "path_params": [ApiField(**f) for f in e.get("path_params", [])],
                   "query_params": [ApiField(**f) for f in e.get("query_params", [])],
                   "headers": [ApiField(**f) for f in e.get("headers", [])],
               })
               for e in bundle_dict["api"]["endpoints"]
           ]}
    )
    bundle = ContextBundle(repo=repo, design_system=ds, api=api)

    spec = plan_module(args.description, bundle, force_heuristic=args.heuristic,
                        provider=args.llm_provider, openai_model=args.openai_model)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    spec.save(args.out)
    print(f"[stage2] module spec written to {args.out}")
