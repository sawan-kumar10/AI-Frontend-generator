"""
CLI entry point: runs Stage 1 (ingest -> context bundle) then Stage 2
(plan -> module spec) in one go.

Usage:
  python3 cli.py \
    --repo path/to/repo_or.zip \
    --design-system path/to/ds_or.zip \
    --api path/to/API_REFERENCE.md \
    --description "Build a module that shows lead engagement analytics with date filters" \
    --out-dir outputs/

Stage 2 can use either Anthropic or OpenAI:
  --llm-provider auto      (default) use Anthropic if ANTHROPIC_API_KEY is set,
                            else OpenAI if OPENAI_API_KEY is set, else heuristic fallback
  --llm-provider anthropic force Anthropic (requires ANTHROPIC_API_KEY)
  --llm-provider openai    force OpenAI (requires OPENAI_API_KEY)
  --openai-model gpt-4o    which OpenAI model to use (default: gpt-4o)

If no key is set for the chosen provider, Stage 2 automatically degrades to a
heuristic fallback planner so the full pipeline is still runnable.
"""

from __future__ import annotations
import json
from pathlib import Path

from load_env import load_dotenv
load_dotenv()

from stage1_ingest.context_builder import build_context
from stage2_planner.requirement_planner import plan_module


def run_pipeline(repo: str, design_system: str, api: str, description: str,
                  api_format: str = "markdown", out_dir: str = "outputs", heuristic: bool = False,
                  llm_provider: str = "auto", openai_model: str = "gpt-4o"):
    out_dir_p = Path(out_dir)
    out_dir_p.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("STAGE 1 — Ingest & Build Context")
    print("=" * 70)
    bundle = build_context(repo, design_system, api, api_format)
    bundle_path = out_dir_p / "context_bundle.json"
    bundle.save(str(bundle_path))
    print(f"[stage1] wrote {bundle_path}\n")

    print("=" * 70)
    print("STAGE 2 — Translate Requirements -> Module Spec")
    print("=" * 70)
    spec = plan_module(description, bundle, force_heuristic=heuristic,
                        provider=llm_provider, openai_model=openai_model)
    spec_path = out_dir_p / "module_spec.json"
    spec.save(str(spec_path))
    print(f"[stage2] wrote {spec_path}\n")

    print("=" * 70)
    print("SUMMARY")
    print("=" * 70)
    print(f"Module: {spec.module_name}")
    print(f"Sections: {len(spec.sections)}")
    print(f"Data mappings: {len(spec.data_mappings)} "
          f"({sum(1 for d in spec.data_mappings if d.source_endpoint)} with a proposed endpoint, "
          f"{sum(1 for d in spec.data_mappings if not d.source_endpoint)} unmapped)")
    print(f"Routes: {[r.path for r in spec.routes]}")
    if spec.open_questions:
        print("Open questions:")
        for q in spec.open_questions:
            print(f"  - {q}")

    return bundle, spec


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="AI Module Generator — Stage 1+2 prototype")
    p.add_argument("--repo", required=True)
    p.add_argument("--design-system", required=True)
    p.add_argument("--api", required=True)
    p.add_argument("--api-format", choices=["markdown", "openapi", "json_template"], default="markdown")
    p.add_argument("--description", required=True)
    p.add_argument("--out-dir", default="outputs")
    p.add_argument("--heuristic", action="store_true", help="Force no-LLM fallback planner for Stage 2")
    p.add_argument("--llm-provider", choices=["auto", "anthropic", "openai"], default="auto",
                    help="Which LLM to use for Stage 2 (default: auto-detect from env vars)")
    p.add_argument("--openai-model", default="gpt-4o", help="OpenAI model to use when llm-provider=openai")
    args = p.parse_args()

    run_pipeline(args.repo, args.design_system, args.api, args.description,
                 args.api_format, args.out_dir, args.heuristic,
                 args.llm_provider, args.openai_model)
