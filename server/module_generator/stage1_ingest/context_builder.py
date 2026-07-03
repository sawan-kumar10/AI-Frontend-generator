"""
Context & Planning Engine — Stage 1 orchestration.

Runs the three Stage 1 agents (Repo Analyzer, Design System Agent, API
Analyzer) and merges their output into a single ContextBundle, which is the
artifact handed to Stage 2.
"""

from __future__ import annotations
import json
from pathlib import Path
from typing import Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import ContextBundle
from stage1_ingest.repo_analyzer import analyze_repo
from stage1_ingest.design_system_analyzer import analyze_design_system
from stage1_ingest.api_analyzer import from_markdown as api_from_markdown
from stage1_ingest.api_analyzer import from_openapi as api_from_openapi
from stage1_ingest.api_analyzer import from_json_template as api_from_json_template
from stage1_ingest.api_analyzer import empty_api_manifest

_API_PARSERS = {
    "markdown": api_from_markdown,
    "openapi": api_from_openapi,
    "json_template": api_from_json_template,
}


def build_context(repo_path: str, design_system_path: str,
                   api_path: Optional[str] = None,
                   api_format: str = "markdown") -> ContextBundle:
    print(f"[stage1] analyzing repo: {repo_path}")
    repo_ctx = analyze_repo(repo_path)
    print(f"[stage1]   -> framework={repo_ctx.framework}, routes={len(repo_ctx.routes)}, "
          f"components={len(repo_ctx.components)}")

    print(f"[stage1] analyzing design system: {design_system_path}")
    ds_ctx = analyze_design_system(design_system_path)
    print(f"[stage1]   -> tokens={len(ds_ctx.tokens)}, components={len(ds_ctx.components)}, "
          f"layout_patterns={ds_ctx.layout_patterns}")

    if api_path and Path(api_path).is_file():
        print(f"[stage1] analyzing API reference: {api_path} (format={api_format})")
        api_manifest = _API_PARSERS[api_format](api_path)
        print(f"[stage1]   -> endpoints={len(api_manifest.endpoints)}, modules={len(api_manifest.modules)}")
    else:
        print("[stage1] no API reference file — skipping API analysis (UI fields will be inferred).")
        api_manifest = empty_api_manifest()

    bundle = ContextBundle(repo=repo_ctx, design_system=ds_ctx, api=api_manifest)

    all_notes = repo_ctx.notes + ds_ctx.notes + api_manifest.notes
    if all_notes:
        print("[stage1] notes/warnings:")
        for n in all_notes:
            print(f"  - {n}")

    return bundle


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Stage 1: build a context bundle from repo + design system + API docs")
    p.add_argument("--repo", required=True, help="Path to repo directory or .zip")
    p.add_argument("--design-system", required=True, help="Path to design system directory or .zip")
    p.add_argument("--api", required=True, help="Path to API reference (markdown or OpenAPI JSON)")
    p.add_argument("--api-format", choices=["markdown", "openapi", "json_template"], default="markdown")
    p.add_argument("--out", default="outputs/context_bundle.json")
    args = p.parse_args()

    bundle = build_context(args.repo, args.design_system, args.api, args.api_format)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    bundle.save(args.out)
    print(f"[stage1] context bundle written to {args.out}")
