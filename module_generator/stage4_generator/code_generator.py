"""
Code Generator Agent (Stage 4).

Generates the new module *into a git workspace* (a working copy of the host
repo), using the OpenHands software-agent-sdk purely as the execution layer:
it provides the sandboxed workspace plus a file-editing tool and a terminal
tool. LangGraph remains the orchestrator; this node just drives one OpenHands
conversation to completion.

Discipline:
  - Reuse first: the prompt hands the agent the ranked repo map so it imports
    existing components/hooks/services instead of reinventing them.
  - Only wire endpoints with a `direct` or `adapter` verdict from Stage 3.
    `no_source` data stays mocked / out of scope.
  - Match the host repo's conventions (framework, routing, naming, folders).

Graceful degradation (the "local_pluggable" choice): if the OpenHands SDK is
not installed or no LLM key is set, we still prepare the workspace + base
commit and return a clearly-labeled `skipped` result — we never fake a module.
"""

from __future__ import annotations
import os
import re
import json
from pathlib import Path
from typing import Dict, Any, List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import (
    ModuleSpec, CoverageReport, RepoContext, DesignSystemContext,
    VERDICT_DIRECT, VERDICT_ADAPTER,
)
from stage4_generator.workspace import (
    prepare_workspace, changed_files, commit_all,
    find_frontend_root, resolve_space_safe_cwd, cleanup_space_safe_link,
)


# ---------------------------------------------------------------------------
# LLM selection (reuses the same env-var convention as Stage 2)
# ---------------------------------------------------------------------------

def _resolve_llm_config(provider: str, openai_model: str):
    """Return (model, api_key) for an OpenHands LLM, or None if no key is set."""
    has_anthropic = bool(os.environ.get("ANTHROPIC_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))
    model_override = os.environ.get("OPENHANDS_LLM_MODEL")

    if provider == "anthropic" or (provider == "auto" and has_anthropic):
        if not has_anthropic:
            return None
        model = model_override or "anthropic/claude-sonnet-4-5"
        return model, os.environ["ANTHROPIC_API_KEY"]
    if provider == "openai" or (provider == "auto" and has_openai):
        if not has_openai:
            return None
        model = model_override or openai_model or "gpt-4o"
        return model, os.environ["OPENAI_API_KEY"]
    return None


# ---------------------------------------------------------------------------
# prompt construction
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are the Code Generator Agent in a feature-page generation pipeline.
You work inside a git working copy of an EXISTING frontend application. Your job
is to add ONE new page/screen to that app — not a new app, not a greenfield
`src/modules/` tree unless the host repo already uses that pattern.

Deliverables for a new page:
1. A page component file following the same folder/naming pattern as existing
   report pages in the host repo (see example_pages in the task).
2. Register the new route in the host router file (e.g. App.jsx / routes.tsx).
3. Wire API calls using existing axios/fetch helpers already in the repo.
4. Thin adapters only when an endpoint verdict is 'adapter'.
5. Optional nav/menu entry if the host repo has a central nav config file.

Hard rules:
- REUSE existing code first. Import existing components, hooks, and API helpers;
  do not reinvent PageHeader, DataTable, axiosWithAuth, etc.
- Match the host repo's framework, routing style, folder layout and naming
  conventions exactly. Copy patterns from example_pages.
- Only wire API endpoints listed as allowed (direct/adapter).
- Do NOT invent endpoints. Mock only fields marked must_stay_mocked.
- Implement loading, empty, and error states for data-backed sections.
- Do not run installs or dev servers.
- Use the file_editor tool to create files. Parent directories must exist first;
  if needed, run mkdir with QUOTED paths (see shell_rules).
When done, stop. A separate validator will build and check your work."""


def _allowed_mappings(coverage: CoverageReport) -> List[Dict[str, Any]]:
    out = []
    for m in coverage.mappings:
        if m.verdict in (VERDICT_DIRECT, VERDICT_ADAPTER):
            out.append({
                "entity": m.entity, "field": m.field, "verdict": m.verdict,
                "endpoint": m.matched_endpoint_id or m.source_endpoint,
                "note": m.reasoning,
            })
    return out


def _example_pages(repo: RepoContext, limit: int = 5) -> List[Dict[str, str]]:
    """Existing page components the agent should mirror (path + source file)."""
    pages = []
    for route in repo.routes:
        if not route.file:
            continue
        pages.append({"route": route.path, "file": route.file, "kind": route.kind})
        if len(pages) >= limit:
            break
    if not pages and repo.components:
        for comp in repo.components[:limit]:
            if re.search(r"(report|page|dashboard)", comp.name, re.I):
                pages.append({"route": "", "file": comp.file, "component": comp.name})
    return pages


def _nav_config_files(repo: RepoContext) -> List[str]:
    out = []
    for comp in repo.components:
        if re.search(r"(menu|nav|sidebar).*data", comp.file, re.I):
            out.append(comp.file)
    return out[:5]


def _ensure_scaffold(app_root: Path, repo: RepoContext) -> List[str]:
    """Pre-create common parent dirs so file_editor create does not fail."""
    created = []
    for rel in repo.reusable_dirs or []:
        target = app_root / rel
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            created.append(str(target.relative_to(app_root)))
    for sub in ("src/components", "src/api", "src/routes", "src/hooks", "src/utils"):
        target = app_root / sub
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            created.append(sub)
    return created


def _build_task_prompt(spec: ModuleSpec, coverage: CoverageReport,
                       repo: RepoContext, ds: DesignSystemContext,
                       app_root: Path) -> str:
    repo_map = repo.repo_map or {}
    reuse = repo_map.get("reuse", {})
    ranked = repo_map.get("symbols", [])[:40]

    allowed = _allowed_mappings(coverage)
    mocked = [{"entity": m.entity, "field": m.field} for m in coverage.mappings
              if m.verdict not in (VERDICT_DIRECT, VERDICT_ADAPTER)]

    payload = {
        "feature_page": {
            "name": spec.module_name,
            "description": spec.description,
            "routes": [r.__dict__ for r in spec.routes],
            "sections": [s.__dict__ for s in spec.sections],
        },
        "working_directory": str(app_root),
        "host_repo": {
            "framework": repo.framework,
            "language": repo.language,
            "routing_style": repo.routing_style,
            "package_manager": repo.package_manager,
            "naming_conventions": repo.naming_conventions,
            "reusable_dirs": repo.reusable_dirs,
        },
        "example_pages": _example_pages(repo),
        "nav_config_files": _nav_config_files(repo),
        "integration_checklist": [
            "Create the page component using the same patterns as example_pages.",
            "Add a <Route> (or equivalent) for each route in feature_page.routes.",
            "Reuse existing API helpers (e.g. axiosWithAuth) before adding new clients.",
            "Add a nav/menu link only if nav_config_files is non-empty.",
        ],
        "reuse_first": {
            "components": reuse.get("components", []),
            "hooks": reuse.get("hooks", []),
            "services": reuse.get("services", []),
            "ranked_symbols": [
                {"name": s["name"], "kind": s["kind"], "file": s["file"]}
                for s in ranked
            ],
        },
        "design_system": {
            "components": [c.name for c in ds.components],
            "tokens_categories": sorted({t.category for t in ds.tokens}),
        },
        "allowed_endpoints": allowed,
        "must_stay_mocked": mocked,
        "shell_rules": [
            "Always quote paths that contain spaces when using the terminal.",
            "Prefer file_editor over shell for creating files.",
            "Example: mkdir -p 'src/components/MyPage' — never unquoted paths.",
        ],
    }
    return (
        "Add this feature page to the existing app in the working directory. "
        "Context (JSON):\n\n"
        + json.dumps(payload, indent=2)
        + "\n\nBuild ONE new page: component file(s), route registration, API wiring, "
          "and adapters for 'adapter' verdicts only. Follow example_pages and "
          "integration_checklist. Do not create a separate modules/ tree unless "
          "the host repo already uses one."
    )


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------

def generate_module(spec: ModuleSpec, coverage: CoverageReport,
                    repo: RepoContext, ds: DesignSystemContext,
                    workspace_path: str, source_repo_path: str,
                    provider: str = "auto", openai_model: str = "gpt-4o",
                    feedback: Optional[str] = None,
                    max_iterations: int = 60) -> Dict[str, Any]:
    """
    Returns a dict:
      {status, workspace_path, base_commit, changed_files, log, error}
    status ∈ {generated, skipped, error}
    """
    log: List[str] = []

    # 1) Prepare the git workspace + capture base commit (always, even if we skip).
    try:
        base_commit = prepare_workspace(source_repo_path, workspace_path)
        log.append(f"[stage4] workspace ready at {workspace_path} (base {base_commit[:8]})")
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "workspace_path": workspace_path,
                "base_commit": None, "changed_files": [],
                "log": log, "error": f"workspace prep failed: {e}"}

    # 2) Resolve execution layer availability.
    try:
        from openhands.sdk import LLM, Agent, Conversation, Tool, register_tool
        from openhands.sdk.workspace import LocalWorkspace
        from openhands.tools.file_editor import FileEditorTool
        from openhands.tools.terminal import TerminalTool
    except Exception as e:  # noqa: BLE001
        log.append(f"[stage4] OpenHands SDK not available ({e}); skipping generation.")
        return {"status": "skipped", "workspace_path": workspace_path,
                "base_commit": base_commit, "changed_files": [], "log": log,
                "error": "openhands-sdk not installed"}

    llm_cfg = _resolve_llm_config(provider, openai_model)
    if llm_cfg is None:
        log.append("[stage4] No ANTHROPIC_API_KEY / OPENAI_API_KEY set; skipping generation. "
                   "Workspace + base commit are ready for when a key is provided.")
        return {"status": "skipped", "workspace_path": workspace_path,
                "base_commit": base_commit, "changed_files": [], "log": log,
                "error": "no LLM API key"}

    model, api_key = llm_cfg

    app_root = find_frontend_root(workspace_path)
    scaffolded = _ensure_scaffold(app_root, repo)
    if scaffolded:
        log.append(f"[stage4] pre-created dirs under {app_root.name}: {', '.join(scaffolded[:6])}")

    agent_cwd, space_link = resolve_space_safe_cwd(str(app_root))
    if space_link:
        log.append(f"[stage4] using space-safe cwd symlink: {agent_cwd}")

    # 3) Build the agent on a LocalWorkspace and drive one conversation.
    try:
        register_tool("file_editor", FileEditorTool)
        register_tool("terminal", TerminalTool)
        llm = LLM(model=model, api_key=api_key, usage_id="stage4-generator")
        agent = Agent(
            llm=llm,
            tools=[Tool(name="file_editor"), Tool(name="terminal")],
            system_prompt=SYSTEM_PROMPT,
        )
        conversation = Conversation(
            agent,
            workspace=LocalWorkspace(working_dir=agent_cwd),
            max_iteration_per_run=max_iterations,
        )
        prompt = _build_task_prompt(spec, coverage, repo, ds, app_root)
        if feedback:
            prompt += ("\n\n[Validator feedback from the previous attempt — fix these]:\n"
                       + feedback)
        conversation.send_message(prompt)
        log.append(f"[stage4] running OpenHands agent with {model} in {app_root} ...")
        conversation.run()
        conversation.close()
        log.append("[stage4] agent run complete.")
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "workspace_path": workspace_path,
                "base_commit": base_commit, "changed_files": [],
                "log": log, "error": f"generation failed: {e}"}
    finally:
        cleanup_space_safe_link(space_link)

    # 4) Record what changed.
    files = changed_files(workspace_path, base_commit)
    commit_all(workspace_path, f"feat: generate module '{spec.module_name}'")
    log.append(f"[stage4] generated/changed {len(files)} file(s).")
    return {"status": "generated", "workspace_path": workspace_path,
            "base_commit": base_commit, "changed_files": files, "log": log,
            "error": None}
