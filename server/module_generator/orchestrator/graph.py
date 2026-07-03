"""
LangGraph orchestrator — the spine of the pipeline.

    ingest(1) -> plan(2) -> coverage(3) -> [HUMAN APPROVAL GATE]
        --approve--> generate(4) -> critique(4b) -> validate(5) -> deliver
        --revise---> plan(2)      (re-plan with the human's feedback)
        --reject---> END

    critique(4b) renders the generated preview and scores it against the ORIGINAL
    requirements + the imported design system's own color tokens. On a failed
    critique it loops back to generate(4) with actionable feedback (bounded by
    MAX_CRITIQUE_RETRIES); otherwise it proceeds to validate/deliver.

The gate is a real LangGraph `interrupt()`: the graph pauses after Stage 3,
the CoverageReport is surfaced to the dashboard, and the run only continues
once a human approves / rejects / requests a revision.

Each node is thin: it calls an existing stage function (or, in Phase B, a new
agent), reads/writes typed artifacts, and persists them as JSON to the job's
out_dir — exactly as cli.py does today.
"""

from __future__ import annotations
import os
import shutil
from pathlib import Path
import sys

sys.path.append(str(Path(__file__).resolve().parents[1]))

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from schemas.models import CoverageReport
from schemas.loaders import (
    context_bundle_from_dict, module_spec_from_dict, coverage_report_from_dict,
)
from stage1_ingest.context_builder import build_context
from stage2_planner.requirement_planner import plan_module
from stage3_coverage.coverage_agent import assess_coverage
from stage4_html_generator import generate_html_preview
from stage4_jsx_generator import generate_jsx_preview
from stage4_generator.code_generator import generate_module
from api_field_contract import api_is_enabled
from stage4b_critic.visual_critic import critique_preview

# Which Stage-4 preview mode to run: "jsx" (design-system React component, default)
# or "html" (self-contained static HTML). Set MODGEN_GENERATOR to override.
GENERATOR_MODE = os.environ.get("MODGEN_GENERATOR", "jsx").strip().lower()

# Preview statuses that mean "a previewable artifact exists → go straight to
# deliver" (no build/validate loop). Covers both Stage-4 preview modes.
PREVIEW_STATUSES = ("html_generated", "html_fallback", "jsx_generated", "jsx_fallback")
# Placeholder pages produced when the LLM call fails — skip the expensive
# critique retry loop (Phase 0 fail-fast).
FALLBACK_STATUSES = ("html_fallback", "jsx_fallback")
from stage5_validator.validator import run_validations
from delivery.deliver import deliver_module
from orchestrator.state import PipelineState
from orchestrator.clarify import (
    build_clarification_options, default_clarification, clarification_summary,
)
from orchestrator.generations import record_generation

MAX_GENERATE_RETRIES = 2  # bounded generate<->validate loop before escalating
MAX_CRITIQUE_RETRIES = 2  # bounded generate<->critique (render-and-critique) loop


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _persist(state: PipelineState, filename: str, payload: dict) -> None:
    out_dir = state.get("out_dir")
    if not out_dir:
        return
    p = Path(out_dir)
    p.mkdir(parents=True, exist_ok=True)
    import json
    with open(p / filename, "w") as f:
        json.dump(payload, f, indent=2)


def _log(state: PipelineState, msg: str) -> list:
    existing = list(state.get("log", []))
    existing.append(msg)
    return existing


# --- keep-best-of-N helpers (Fix #1) ------------------------------------------
# The critique loop can run generate several times. We keep the HIGHEST-scoring
# artifact and ship that (instead of whatever the last attempt happened to be),
# and on a retry we PATCH the best artifact rather than regenerate from scratch.

_BEST_FILES = ("index.html", "page.jsx", "critique_shot.png")


def _snapshot_best(out_dir: str) -> None:
    prev = Path(out_dir) / "preview"
    best = prev / "_best"
    best.mkdir(parents=True, exist_ok=True)
    for name in _BEST_FILES:
        src = prev / name
        if src.exists():
            try:
                shutil.copy2(src, best / name)
            except Exception:
                pass


def _restore_best(out_dir: str) -> bool:
    prev = Path(out_dir) / "preview"
    best = prev / "_best"
    restored = False
    for name in ("index.html", "page.jsx"):
        src = best / name
        if src.exists():
            try:
                shutil.copy2(src, prev / name)
                restored = True
            except Exception:
                pass
    return restored


def _read_best_source(out_dir: str) -> str:
    """The deliverable source of the current preview, used as prior_code when
    patching (page.jsx for JSX mode, else the HTML document)."""
    prev = Path(out_dir) / "preview"
    for name in ("page.jsx", "index.html"):
        p = prev / name
        if p.exists():
            try:
                return p.read_text(errors="ignore")
            except Exception:
                continue
    return ""


# ---------------------------------------------------------------------------
# nodes
# ---------------------------------------------------------------------------

def ingest_node(state: PipelineState) -> dict:
    api_path = state.get("api_path") or ""
    bundle = build_context(
        state["repo_path"], state["design_system_path"],
        api_path if api_path else None,
        state.get("api_format", "markdown"),
    )
    enabled = api_is_enabled(bundle)
    payload = bundle.to_dict()
    _persist(state, "context_bundle.json", payload)
    options = build_clarification_options(bundle, api_enabled=enabled)
    _persist(state, "clarification_options.json", options)
    ep_note = f"{len(payload['api']['endpoints'])} endpoints" if enabled else "no API file"
    return {
        "context_bundle": payload,
        "clarification_options": options,
        "api_enabled": enabled,
        "current_stage": "clarify",
        "status": "running",
        "log": _log(state, f"[stage1] ingested: {ep_note}, "
                           f"{len(payload['repo']['components'])} components | "
                           f"detected {len(options['modules'])} modules, "
                           f"{len(options['reference_pages'])} candidate reference pages"
                           + (" | API-faithful mode ON" if enabled else "")),
    }


def clarify_node(state: PipelineState) -> dict:
    """Human-in-the-loop clarifying questions, grounded in Stage 1 detections.

    Pauses (interrupt) so the dashboard can ask which module the page belongs
    to, whether to wire APIs now or mock them, which existing page to mirror,
    how functional it should be, and any module-specific rules.
    """
    if state.get("skip_clarify"):
        ans = default_clarification()
        return {
            "clarification": ans,
            "current_stage": "plan",
            "status": "running",
            "log": _log(state, "[clarify] skipped — using defaults."),
        }

    options = state.get("clarification_options", {})
    answers = interrupt({
        "type": "clarifying_questions",
        "options": options,
    })
    ans = {**default_clarification(), **(answers or {})}
    return {
        "clarification": ans,
        "current_stage": "plan",
        "status": "running",
        "log": _log(state, "[clarify] answers: "
                           f"module={ans.get('target_module') or '—'}, "
                           f"api={ans.get('api_mode')}, "
                           f"ref={ans.get('reference_page') or '—'}, "
                           f"scope={ans.get('functional_depth')}"),
    }


def plan_node(state: PipelineState) -> dict:
    bundle = context_bundle_from_dict(state["context_bundle"])
    description = state["description"]
    # Fold the human's clarifications into the planner input so the module is
    # placed in the right module, mirrors the chosen reference page, etc.
    clar = state.get("clarification") or {}
    summary = clarification_summary(clar, state.get("clarification_options", {}))
    if summary:
        description = f"{description}\n\n{summary}"
    spec = plan_module(
        description, bundle,
        force_heuristic=state.get("force_heuristic", False),
        provider=state.get("llm_provider", "auto"),
        openai_model=state.get("openai_model", "gpt-4o"),
        api_faithful=bool(state.get("api_enabled")),
    )
    payload = spec.to_dict()
    _persist(state, "module_spec.json", payload)
    return {
        "module_spec": payload,
        "current_stage": "coverage",
        "status": "running",
        "log": _log(state, f"[stage2] planned module '{payload['module_name']}' with "
                           f"{len(payload['data_mappings'])} data mappings"),
    }


def coverage_node(state: PipelineState) -> dict:
    bundle = context_bundle_from_dict(state["context_bundle"])
    spec = module_spec_from_dict(state["module_spec"])
    report: CoverageReport = assess_coverage(
        spec, bundle,
        use_llm=state.get("use_llm_coverage", False),
        provider=state.get("llm_provider", "auto"),
        openai_model=state.get("openai_model", "gpt-4o"),
    )
    payload = report.to_dict()
    _persist(state, "coverage_report.json", payload)
    return {
        "coverage_report": payload,
        "current_stage": "gate",
        "status": "awaiting_approval",
        "log": _log(state, f"[stage3] coverage verdicts: {payload['counts']} | "
                           f"requires_human_approval={payload['requires_human_approval']}"),
    }


def gate_node(state: PipelineState) -> dict:
    """Hard human-in-the-loop gate. Pauses until a decision is injected."""
    decision = interrupt({
        "type": "coverage_approval",
        "module_name": state.get("module_spec", {}).get("module_name"),
        "counts": state.get("coverage_report", {}).get("counts", {}),
        "requires_human_approval": state.get("coverage_report", {}).get(
            "requires_human_approval", False),
        "gaps": state.get("coverage_report", {}).get("gaps", []),
    })

    # `decision` is whatever the server passed via Command(resume=...).
    action = (decision or {}).get("action", "approve")
    text = (decision or {}).get("text", "")

    if action == "revise":
        base = state.get("original_description") or state.get("description", "")
        merged = f"{base}\n\n[Revision request]: {text}" if text else base
        return {
            "approval": "revise",
            "revision_text": text,
            "revision_count": state.get("revision_count", 0) + 1,
            "description": merged,
            "status": "running",
            "current_stage": "plan",
            "log": _log(state, f"[gate] revise requested: {text[:120]}"),
        }
    if action == "reject":
        return {
            "approval": "reject",
            "status": "rejected",
            "current_stage": "done",
            "log": _log(state, "[gate] run rejected by human."),
        }
    return {
        "approval": "approve",
        "status": "approved",
        "current_stage": "generate",
        "log": _log(state, "[gate] approved by human — proceeding to generation."),
    }


def generate_node(state: PipelineState) -> dict:
    """Stage 4 — preview generator (MVP).

    Produces a previewable artifact for the planned module without a workspace
    or OpenHands. Two modes (chosen by MODGEN_GENERATOR):
      • "jsx"  — a design-system-faithful React component + build-free harness.
      • "html" — a self-contained static HTML page.
    The full code-gen path (code_generator.py) is preserved for Phase B.
    """
    bundle = context_bundle_from_dict(state["context_bundle"])
    spec = module_spec_from_dict(state["module_spec"])
    coverage = coverage_report_from_dict(state["coverage_report"])

    # Retry strategy (Fix #1): PATCH the best artifact so far rather than
    # regenerate from scratch. patch_mode + best_source/best_feedback are set by
    # critique_node when it sends us back here.
    patch_mode = bool(state.get("patch_mode"))
    prior_code = state.get("best_source") if patch_mode else None
    critique_feedback = (state.get("best_feedback") if patch_mode
                         else state.get("critique_feedback")) or None
    if not patch_mode:
        prior_code = None

    if GENERATOR_MODE == "html":
        result = generate_html_preview(
            spec, coverage, bundle,
            out_dir=state["out_dir"],
            provider=state.get("llm_provider", "auto"),
            openai_model=state.get("openai_model", "gpt-4o"),
            clarification=state.get("clarification") or {},
            feedback=critique_feedback,
            variation=False,
            prior_code=prior_code,
            api_faithful=bool(state.get("api_enabled")),
        )
    else:
        result = generate_jsx_preview(
            spec, coverage, bundle,
            out_dir=state["out_dir"],
            design_system_path=state.get("design_system_path"),
            provider=state.get("llm_provider", "auto"),
            openai_model=state.get("openai_model", "gpt-4o"),
            clarification=state.get("clarification") or {},
            feedback=critique_feedback,
            variation=False,
            prior_code=prior_code,
            api_faithful=bool(state.get("api_enabled")),
        )

    status_val = "done" if result["status"] in PREVIEW_STATUSES else "error"

    # Snapshot this generation in the per-job history.
    log_lines = list(result["log"])
    if result["status"] in PREVIEW_STATUSES:
        try:
            run_id = os.path.basename(state["out_dir"])
            entry = record_generation(state["out_dir"], run_id,
                                      meta={"source": "patch" if patch_mode else "initial",
                                            "status": result["status"]})
            log_lines.append(f"[stage4] saved generation v{entry['version']}"
                             f"{' (patched from best)' if patch_mode else ''}.")
        except Exception as e:  # noqa: BLE001
            log_lines.append(f"[stage4] could not record generation history: {e}")

    # After generating, go through render-and-critique before validate/deliver —
    # unless we only have a placeholder fallback (fail-fast: no critique retries).
    gen_status = result.get("status", "")
    if gen_status in FALLBACK_STATUSES:
        next_stage = "validate"
        log_lines.append("[stage4] placeholder fallback — skipping critique loop (fail-fast).")
    elif gen_status in PREVIEW_STATUSES:
        next_stage = "critique"
    else:
        next_stage = "validate"
    return {
        "generation": result,
        "preview_html_path": result.get("preview_path"),
        "patch_mode": False,   # consumed
        "current_stage": next_stage,
        "status": status_val,
        "log": _log(state, "\n".join(log_lines)),
    }


def critique_node(state: PipelineState) -> dict:
    """Stage 4b — render the preview and critique it against the ORIGINAL
    requirements and the imported design system's own color tokens. On a failed
    critique (within the retry bound) we loop back to `generate` with actionable
    feedback; otherwise we proceed to validate/deliver. Fully DS/codebase-agnostic
    and never hard-blocks (a skip/error passes through)."""
    gen = state.get("generation", {})
    if gen.get("status") not in PREVIEW_STATUSES:
        # Nothing previewable to look at — let validate handle it.
        return {"current_stage": "validate", "status": state.get("status", "running"),
                "log": _log(state, "[stage4b] no preview to critique — skipping.")}

    bundle = context_bundle_from_dict(state["context_bundle"])
    spec = module_spec_from_dict(state["module_spec"])
    preview_path = gen.get("preview_path") or state.get("preview_html_path") or ""

    result = critique_preview(
        preview_path, spec, bundle,
        out_dir=state["out_dir"],
        provider=state.get("llm_provider", "auto"),
        openai_model=state.get("openai_model", "gpt-4o"),
    )
    _persist(state, "critique_report.json", result.get("report", {}))

    retries = state.get("critique_retry_count", 0)
    passed = result.get("passed", True)
    report = result.get("report", {}) or {}
    score = int(report.get("score", 0) or 0)

    # --- keep-best-of-N (Fix #1) ---
    prev_best = int(state.get("best_score", -1))
    log_extra = []
    if score > prev_best:
        # New champion — snapshot its files and remember its source + feedback.
        _snapshot_best(state["out_dir"])
        best_score = score
        best_source = _read_best_source(state["out_dir"])
        best_feedback = result.get("feedback", "")
        log_extra.append(f"[stage4b] new best score={score} (snapshotted).")
    else:
        best_score = prev_best
        best_source = state.get("best_source", "")
        best_feedback = state.get("best_feedback", "")
        log_extra.append(f"[stage4b] score={score} did not beat best={prev_best}.")

    should_retry = (not passed) and retries < MAX_CRITIQUE_RETRIES

    out = {
        "critique_report": report,
        "best_score": best_score,
        "best_source": best_source,
        "best_feedback": best_feedback,
        "log": _log(state, "\n".join(result.get("log", []) + log_extra
                    + [f"[stage4b] passed={passed} retry={retries} will_retry={should_retry}"])),
    }
    if should_retry:
        # Go back to generate in PATCH mode, improving the best artifact so far.
        out.update({
            "patch_mode": True,
            "critique_feedback": best_feedback,
            "critique_retry_count": retries + 1,
            "current_stage": "generate",
            "status": "running",
        })
    else:
        # Finalize: make sure we ship the BEST artifact, not the last one.
        restored = False
        if best_score > score:
            restored = _restore_best(state["out_dir"])
        fin_log = ["[stage4b] restored best artifact for delivery."] if restored else []
        out.update({
            "patch_mode": False,
            "critique_feedback": "",
            "current_stage": "validate",
            "status": "critiqued" if passed else "critique_exhausted",
            "log": _log(state, "\n".join(result.get("log", []) + log_extra + fin_log
                        + [f"[stage4b] passed={passed} retry={retries} "
                           f"delivering best_score={best_score}."])),
        })
    return out


def validate_node(state: PipelineState) -> dict:
    """Stage 5 — Validator.

    MVP: if Stage 4 produced an HTML preview, skip validation and go straight
    to delivery. The full build/typecheck/test path (Phase B) is preserved for
    when code_generator.py is used.
    """
    gen = state.get("generation", {})
    gen_status = gen.get("status", "")

    # MVP path: a preview (HTML or JSX) was generated — no build/lint to run.
    if gen_status in PREVIEW_STATUSES:
        return {
            "current_stage": "deliver",
            "status": "validated",
            "log": _log(state, f"[stage5] preview ready — skipping build validation."),
        }

    # Phase B path: full workspace code was generated.
    if gen_status == "generated":
        bundle = context_bundle_from_dict(state["context_bundle"])
        spec = module_spec_from_dict(state["module_spec"])
        workspace_path = state.get("workspace_path")
        report = run_validations(spec.module_name, workspace_path, bundle.repo,
                                 changed_files=gen.get("changed_files", []),
                                 run_install=state.get("run_install", True))
        _persist(state, "validation_report.json", report.to_dict())
        return {
            "validation_report": report.to_dict(),
            "retry_count": state.get("retry_count", 0) + 1,
            "current_stage": "deliver" if report.passed else "validate",
            "status": "validated" if report.passed else "validation_failed",
            "log": _log(state, f"[stage5] passed={report.passed} "
                               f"({', '.join(c.name+':'+c.status for c in report.checks)})"),
        }

    # Nothing to validate (error or skip).
    return {
        "current_stage": "done",
        "status": "generation_unavailable",
        "log": _log(state, f"[stage5] skipped — generation status was '{gen_status}'."),
    }


def deliver_node(state: PipelineState) -> dict:
    """Delivery.

    MVP path: if an HTML preview was generated, record its path as the
    delivery artifact so the dashboard can link the preview iframe immediately.

    Phase B path: ZIP + optional PR from the workspace diff.
    """
    gen = state.get("generation", {})
    gen_status = gen.get("status", "")

    if gen_status in PREVIEW_STATUSES:
        preview_path = gen.get("preview_path", "")
        result = {
            "file_count": 1,
            "zip_path": None,
            "patch_path": None,
            "pr": None,
            "preview_html_path": preview_path,
            "jsx_path": gen.get("jsx_path"),
        }
        _persist(state, "delivery.json", result)
        return {
            "delivery": result,
            "current_stage": "done",
            "status": "done",
            "log": _log(state, f"[deliver] preview ready at {preview_path}"),
        }

    # Phase B: workspace diff → ZIP / PR.
    spec = module_spec_from_dict(state["module_spec"])
    result = deliver_module(
        spec.module_name, state.get("workspace_path", ""), state.get("base_commit"),
        out_dir=state["out_dir"], create_pr=state.get("create_pr", False),
    )
    _persist(state, "delivery.json", result)
    return {
        "delivery": result,
        "current_stage": "done",
        "status": "done",
        "log": _log(state, f"[deliver] {result['file_count']} file(s) -> "
                           f"zip={bool(result.get('zip_path'))} pr={result.get('pr')}"),
    }


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------

def route_after_gate(state: PipelineState) -> str:
    action = state.get("approval", "approve")
    if action == "revise":
        return "plan"
    if action == "reject":
        return END
    return "generate"


def route_after_critique(state: PipelineState) -> str:
    """Loop back to generate on a failed critique (bounded), else move on."""
    if state.get("current_stage") == "generate":
        return "generate"
    return "validate"


def route_after_validate(state: PipelineState) -> str:
    gen = state.get("generation") or {}
    # MVP preview path (HTML or JSX): go straight to deliver, no retry loop.
    if gen.get("status") in PREVIEW_STATUSES:
        return "deliver"
    report = state.get("validation_report") or {}
    # nothing was generated (skipped/error) -> stop cleanly
    if state.get("status") == "generation_unavailable":
        return END
    if report.get("passed"):
        return "deliver"
    if state.get("retry_count", 0) < MAX_GENERATE_RETRIES:
        return "generate"       # loop back with feedback
    return END                  # exhausted retries -> escalate to human


# ---------------------------------------------------------------------------
# graph construction
# ---------------------------------------------------------------------------

def build_graph(checkpointer):
    g = StateGraph(PipelineState)
    g.add_node("ingest", ingest_node)
    g.add_node("clarify", clarify_node)
    g.add_node("plan", plan_node)
    g.add_node("coverage", coverage_node)
    g.add_node("gate", gate_node)
    g.add_node("generate", generate_node)
    g.add_node("critique", critique_node)
    g.add_node("validate", validate_node)
    g.add_node("deliver", deliver_node)

    g.add_edge(START, "ingest")
    g.add_edge("ingest", "clarify")
    g.add_edge("clarify", "plan")
    g.add_edge("plan", "coverage")
    g.add_edge("coverage", "gate")
    g.add_conditional_edges("gate", route_after_gate, {
        "plan": "plan",
        "generate": "generate",
        END: END,
    })
    g.add_edge("generate", "critique")
    g.add_conditional_edges("critique", route_after_critique, {
        "generate": "generate",
        "validate": "validate",
    })
    g.add_conditional_edges("validate", route_after_validate, {
        "generate": "generate",
        "deliver": "deliver",
        END: END,
    })
    g.add_edge("deliver", END)

    return g.compile(checkpointer=checkpointer)
