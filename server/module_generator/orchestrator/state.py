"""
Shared state for the LangGraph orchestrator.

One stateful graph threads these artifacts between the stage nodes. Everything
here is JSON-serializable (artifacts are stored as plain dicts, not dataclass
instances) so the state survives the SqliteSaver checkpointer and the
human-in-the-loop interrupt at the Stage 3 gate.
"""

from __future__ import annotations
from typing import TypedDict, Optional, Dict, Any, List


class PipelineState(TypedDict, total=False):
    # --- identity / io ---
    job_id: str
    out_dir: str

    # --- inputs (Stage 1/2) ---
    repo_path: str
    design_system_path: str
    api_path: str
    api_format: str
    api_enabled: bool              # True when an API reference file was provided
    description: str
    original_description: str
    llm_provider: str
    openai_model: str
    force_heuristic: bool
    use_llm_coverage: bool

    create_pr: bool
    run_install: bool

    # --- clarifying questions (asked after ingest, before planning) ---
    clarification_options: Dict[str, Any]   # detected choices (modules, reference pages) from Stage 1
    clarification: Dict[str, Any]           # the human's answers
    skip_clarify: bool                      # allow callers/tests to bypass the questions

    # --- artifacts (dicts, produced stage by stage) ---
    context_bundle: Dict[str, Any]
    module_spec: Dict[str, Any]
    coverage_report: Dict[str, Any]
    generation: Dict[str, Any]             # Stage 4 result summary
    critique_report: Dict[str, Any]        # Stage 4b render-and-critique verdict
    critique_feedback: str                 # actionable feedback fed back to Stage 4 on a failed critique
    critique_retry_count: int              # bounded generate<->critique loop
    # keep-best-of-N + patch-on-retry (Fix #1)
    best_score: int                        # highest critique score seen so far (default -1)
    best_source: str                       # deliverable source of the best attempt (prior_code for patching)
    best_feedback: str                     # critique feedback for the best attempt
    patch_mode: bool                       # when True, generate patches best_source instead of regenerating
    validation_report: Dict[str, Any]      # Stage 5
    delivery: Dict[str, Any]               # delivery result

    # --- control / gate ---
    current_stage: str      # ingest | plan | coverage | gate | generate | validate | deliver | done
    status: str             # running | awaiting_approval | rejected | approved | done | error
    approval: str           # approve | reject | revise
    revision_text: str
    revision_count: int
    retry_count: int        # Phase B: bounded generate<->validate loop
    error: str
    log: List[str]

    # --- Phase B execution handles (path strings, kept serializable) ---
    workspace_path: str
    base_commit: str

    # --- MVP HTML preview ---
    preview_html_path: str   # absolute path to preview/index.html (set by generate_node)
