"""
LangGraph orchestrator — the spine of the pipeline.

    ingest(1) -> plan(2) -> coverage(3) -> [HUMAN APPROVAL GATE]
        --approve--> generate(4) -> validate(5) -> deliver
        --revise---> plan(2)      (re-plan with the human's feedback)
        --reject---> END
                              (Phase B fills generate/validate/deliver;
                               in Phase A they are thin, clearly-labeled stubs)

The gate is a real LangGraph `interrupt()`: the graph pauses after Stage 3,
the CoverageReport is surfaced to the dashboard, and the run only continues
once a human approves / rejects / requests a revision.

Each node is thin: it calls an existing stage function (or, in Phase B, a new
agent), reads/writes typed artifacts, and persists them as JSON to the job's
out_dir — exactly as cli.py does today.
"""

from __future__ import annotations
import os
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
from stage4_generator.code_generator import generate_module
from stage5_validator.validator import run_validations
from delivery.deliver import deliver_module
from orchestrator.state import PipelineState
from orchestrator.clarify import (
    build_clarification_options, default_clarification, clarification_summary,
)
from orchestrator.generations import record_generation

MAX_GENERATE_RETRIES = 2  # bounded generate<->validate loop before escalating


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


# ---------------------------------------------------------------------------
# nodes
# ---------------------------------------------------------------------------

def ingest_node(state: PipelineState) -> dict:
    bundle = build_context(
        state["repo_path"], state["design_system_path"],
        state["api_path"], state.get("api_format", "markdown"),
    )
    payload = bundle.to_dict()
    _persist(state, "context_bundle.json", payload)
    options = build_clarification_options(bundle)
    _persist(state, "clarification_options.json", options)
    return {
        "context_bundle": payload,
        "clarification_options": options,
        "current_stage": "clarify",
        "status": "running",
        "log": _log(state, f"[stage1] ingested: {len(payload['api']['endpoints'])} endpoints, "
                           f"{len(payload['repo']['components'])} components | "
                           f"detected {len(options['modules'])} modules, "
                           f"{len(options['reference_pages'])} candidate reference pages"),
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
    """Stage 4 — Code Generator, with HTML-preview as an explicit fallback.

    Tries the *real* path first: generate_module() drives an OpenHands agent
    inside a live git workspace cloned from the host repo, wiring actual API
    calls into actual components (this is what makes buttons/rows/filters
    real instead of decorative). Only if that path genuinely cannot run —
    the openhands-sdk/openhands-tools packages aren't installed, or no
    ANTHROPIC_API_KEY/OPENAI_API_KEY is set — does this fall back to the
    static HTML mockup (generate_html_preview), and it says so explicitly in
    the log rather than silently downgrading.
    """
    bundle = context_bundle_from_dict(state["context_bundle"])
    spec = module_spec_from_dict(state["module_spec"])
    coverage = coverage_report_from_dict(state["coverage_report"])

    workspace_path = state.get("workspace_path") or os.path.join(state["out_dir"], "workspace")

    code_result = generate_module(
        spec, coverage, bundle.repo, bundle.design_system,
        workspace_path=workspace_path,
        source_repo_path=state["repo_path"],
        provider=state.get("llm_provider", "auto"),
        openai_model=state.get("openai_model", "gpt-4o"),
    )

    if code_result["status"] == "generated":
        log_lines = list(code_result["log"])
        log_lines.append("[stage4] real code generated in a live workspace — "
                          "wired to the host repo and its API helpers, no static mockup produced.")
        try:
            run_id = os.path.basename(state["out_dir"])
            entry = record_generation(state["out_dir"], run_id,
                                      meta={"source": "initial", "status": "generated"})
            log_lines.append(f"[stage4] saved generation v{entry['version']}.")
        except Exception as e:  # noqa: BLE001
            log_lines.append(f"[stage4] could not record generation history: {e}")

        return {
            "generation": code_result,
            "workspace_path": code_result["workspace_path"],
            "base_commit": code_result["base_commit"],
            "current_stage": "validate",
            "status": "generated",
            "log": _log(state, "\n".join(log_lines)),
        }

    # Real generation genuinely unavailable (SDK missing / no key) or it hit an
    # error mid-run — fall back to the static preview, but be loud about why.
    reason = code_result.get("error", "unknown reason")
    fallback_note = (f"[stage4] real code generation unavailable ({reason}) — "
                     "falling back to a static HTML preview. Install openhands-sdk / "
                     "openhands-tools and set ANTHROPIC_API_KEY or OPENAI_API_KEY to "
                     "enable real, wired generation.")

    result = generate_html_preview(
        spec, coverage, bundle,
        out_dir=state["out_dir"],
        provider=state.get("llm_provider", "auto"),
        openai_model=state.get("openai_model", "gpt-4o"),
        clarification=state.get("clarification") or {},
    )

    html_statuses = ("html_generated", "html_fallback")
    status_val = "done" if result["status"] in html_statuses else "error"

    log_lines = [fallback_note] + list(result["log"])
    if result["status"] in html_statuses:
        try:
            run_id = os.path.basename(state["out_dir"])
            entry = record_generation(state["out_dir"], run_id,
                                      meta={"source": "initial", "status": result["status"]})
            log_lines.append(f"[stage4] saved generation v{entry['version']}.")
        except Exception as e:  # noqa: BLE001
            log_lines.append(f"[stage4] could not record generation history: {e}")

    return {
        "generation": result,
        "preview_html_path": result.get("preview_path"),
        "current_stage": "validate",
        "status": status_val,
        "log": _log(state, "\n".join(log_lines)),
    }


def validate_node(state: PipelineState) -> dict:
    """Stage 5 — Validator.

    MVP: if Stage 4 produced an HTML preview, skip validation and go straight
    to delivery. The full build/typecheck/test path (Phase B) is preserved for
    when code_generator.py is used.
    """
    gen = state.get("generation", {})
    gen_status = gen.get("status", "")

    # MVP path: HTML was generated — no build/lint to run.
    if gen_status in ("html_generated", "html_fallback"):
        return {
            "current_stage": "deliver",
            "status": "validated",
            "log": _log(state, f"[stage5] HTML preview ready — skipping build validation."),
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

    if gen_status in ("html_generated", "html_fallback"):
        preview_path = gen.get("preview_path", "")
        result = {
            "file_count": 1,
            "zip_path": None,
            "patch_path": None,
            "pr": None,
            "preview_html_path": preview_path,
        }
        _persist(state, "delivery.json", result)
        return {
            "delivery": result,
            "current_stage": "done",
            "status": "done",
            "log": _log(state, f"[deliver] HTML preview ready at {preview_path}"),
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


def route_after_validate(state: PipelineState) -> str:
    gen = state.get("generation") or {}
    # MVP HTML path: go straight to deliver, no retry loop.
    if gen.get("status") in ("html_generated", "html_fallback"):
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
    g.add_edge("generate", "validate")
    g.add_conditional_edges("validate", route_after_validate, {
        "generate": "generate",
        "deliver": "deliver",
        END: END,
    })
    g.add_edge("deliver", END)

    return g.compile(checkpointer=checkpointer)
