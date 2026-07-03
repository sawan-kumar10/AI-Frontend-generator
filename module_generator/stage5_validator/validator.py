"""
Validator Agent (Stage 5).

Runs the host project's real checks in the same workspace Stage 4 wrote into:
install → build → typecheck → lint → test, plus a design-system-consistency
check and a basic accessibility check on the changed files. Produces a typed
ValidationReport.

Build + typecheck (+ test, when the project defines one) are *gating*: per the
"do not deliver a module that fails build/typecheck" rule, a gating failure
sets `passed=False` and the orchestrator loops back to Stage 4 with the
report's `feedback` (bounded retries).

Commands run through the workspace shell (subprocess), deterministically — no
LLM needed. Missing tooling / offline installs degrade to `skipped` rather than
hard-failing, so the stage is robust across environments.
"""

from __future__ import annotations
import os
import re
import json
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from stage4_generator.workspace import find_frontend_root
from schemas.models import (
    ValidationReport, CheckResult, RepoContext,
    CHECK_PASS, CHECK_FAIL, CHECK_SKIPPED, CHECK_WARN,
)

_TAIL = 4000  # chars of output to keep per check


def _run(cmd: List[str], cwd: str, timeout: int) -> subprocess.CompletedProcess:
    env = {**os.environ, "CI": "true", "FORCE_COLOR": "0"}
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          timeout=timeout, env=env)


def _pm_run(pm: str, script: str) -> List[str]:
    if pm == "yarn":
        return ["yarn", script]
    if pm == "pnpm":
        return ["pnpm", "run", script]
    return ["npm", "run", script]


def _load_scripts(workspace_path: str) -> Dict[str, str]:
    pkg = Path(workspace_path) / "package.json"
    if not pkg.exists():
        return {}
    try:
        return (json.loads(pkg.read_text()) or {}).get("scripts", {}) or {}
    except Exception:
        return {}


def _check(name: str, cmd: List[str], cwd: str, gating: bool, timeout: int) -> CheckResult:
    try:
        r = _run(cmd, cwd, timeout)
        out = (r.stdout + "\n" + r.stderr).strip()[-_TAIL:]
        status = CHECK_PASS if r.returncode == 0 else CHECK_FAIL
        summary = "ok" if status == CHECK_PASS else f"exited {r.returncode}"
        return CheckResult(name=name, status=status, gating=gating,
                           summary=summary, command=" ".join(cmd), output=out)
    except subprocess.TimeoutExpired:
        return CheckResult(name=name, status=CHECK_FAIL if gating else CHECK_WARN,
                           gating=gating, summary=f"timed out after {timeout}s",
                           command=" ".join(cmd), output="(timeout)")
    except FileNotFoundError as e:
        return CheckResult(name=name, status=CHECK_SKIPPED, gating=False,
                           summary=f"tool not found: {e}", command=" ".join(cmd))


# ---------------------------------------------------------------------------
# design-system + a11y heuristics (deterministic, on changed files)
# ---------------------------------------------------------------------------

_HEX_RE = re.compile(r":\s*['\"]?#[0-9a-fA-F]{3,8}\b")
_IMG_NO_ALT_RE = re.compile(r"<img\b(?![^>]*\balt=)[^>]*>")
_A_HREF_RE = re.compile(r"<a\b(?![^>]*\bhref=)[^>]*>")


def _design_system_check(workspace_path: str, changed: List[str]) -> CheckResult:
    offenders = []
    for rel in changed:
        if not rel.endswith((".tsx", ".jsx", ".css", ".ts")):
            continue
        p = Path(workspace_path) / rel
        try:
            text = p.read_text(errors="ignore")
        except Exception:
            continue
        hexes = _HEX_RE.findall(text)
        if hexes:
            offenders.append(f"{rel}: {len(hexes)} hardcoded color(s) — prefer design tokens")
    if not changed:
        return CheckResult("design_system", CHECK_SKIPPED, False, "no changed files to scan")
    if offenders:
        return CheckResult("design_system", CHECK_WARN, False,
                           f"{len(offenders)} file(s) with hardcoded colors",
                           output="\n".join(offenders)[-_TAIL:])
    return CheckResult("design_system", CHECK_PASS, False, "no hardcoded colors in changed files")


def _a11y_check(workspace_path: str, changed: List[str]) -> CheckResult:
    issues = []
    for rel in changed:
        if not rel.endswith((".tsx", ".jsx")):
            continue
        p = Path(workspace_path) / rel
        try:
            text = p.read_text(errors="ignore")
        except Exception:
            continue
        if _IMG_NO_ALT_RE.search(text):
            issues.append(f"{rel}: <img> without alt")
        if _A_HREF_RE.search(text):
            issues.append(f"{rel}: <a> without href")
    if not changed:
        return CheckResult("a11y", CHECK_SKIPPED, False, "no changed files to scan")
    if issues:
        return CheckResult("a11y", CHECK_WARN, False, f"{len(issues)} basic a11y issue(s)",
                           output="\n".join(issues)[-_TAIL:])
    return CheckResult("a11y", CHECK_PASS, False, "no basic a11y issues found")


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------

def run_validations(module_name: str, workspace_path: str, repo: RepoContext,
                    changed_files: Optional[List[str]] = None,
                    run_install: bool = True,
                    install_timeout: int = 600, build_timeout: int = 600) -> ValidationReport:
    changed_files = changed_files or []
    app_root = find_frontend_root(workspace_path)
    scripts = _load_scripts(str(app_root))
    pm = repo.package_manager if repo.package_manager in ("npm", "yarn", "pnpm") else "npm"
    report = ValidationReport(module_name=module_name)

    has_pkg = (app_root / "package.json").exists()
    if not has_pkg:
        report.notes.append("No package.json in workspace — skipping build/lint/typecheck/test.")
    elif app_root != Path(workspace_path).resolve():
        report.notes.append(f"Running checks in app root: {app_root.relative_to(Path(workspace_path).resolve())}")

    # install (needed before build/typecheck can run)
    installed_ok = False
    if has_pkg and run_install:
        install_cmd = {"yarn": ["yarn", "install"], "pnpm": ["pnpm", "install"]}.get(
            pm, ["npm", "install"])
        c = _check("install", install_cmd, str(app_root), gating=False, timeout=install_timeout)
        report.checks.append(c)
        installed_ok = c.status == CHECK_PASS
    elif has_pkg:
        report.checks.append(CheckResult("install", CHECK_SKIPPED, False, "install skipped by config"))

    can_build = has_pkg and installed_ok

    # build (gating)
    if can_build and "build" in scripts:
        report.checks.append(_check("build", _pm_run(pm, "build"), str(app_root),
                                    gating=True, timeout=build_timeout))
    elif has_pkg:
        report.checks.append(CheckResult("build", CHECK_SKIPPED, False,
                                         "no build script or deps not installed"))

    # typecheck (gating) — prefer a script, else tsc --noEmit for TS repos
    if can_build and "typecheck" in scripts:
        report.checks.append(_check("typecheck", _pm_run(pm, "typecheck"), str(app_root),
                                    gating=True, timeout=build_timeout))
    elif can_build and repo.language == "typescript" and (app_root / "tsconfig.json").exists():
        report.checks.append(_check("typecheck", ["npx", "tsc", "--noEmit"], str(app_root),
                                    gating=True, timeout=build_timeout))
    elif has_pkg:
        report.checks.append(CheckResult("typecheck", CHECK_SKIPPED, False,
                                         "no typecheck script / not a TS project / deps missing"))

    # lint (advisory)
    if can_build and "lint" in scripts:
        report.checks.append(_check("lint", _pm_run(pm, "lint"), str(app_root),
                                    gating=False, timeout=build_timeout))
    elif has_pkg:
        report.checks.append(CheckResult("lint", CHECK_SKIPPED, False, "no lint script / deps missing"))

    # test (gating when present)
    if can_build and "test" in scripts:
        report.checks.append(_check("test", _pm_run(pm, "test"), str(app_root),
                                    gating=True, timeout=build_timeout))
    elif has_pkg:
        report.checks.append(CheckResult("test", CHECK_SKIPPED, False, "no test script / deps missing"))

    # design-system + a11y (advisory, always run on changed files)
    report.checks.append(_design_system_check(workspace_path, changed_files))
    report.checks.append(_a11y_check(workspace_path, changed_files))

    report.recompute()
    return report


if __name__ == "__main__":
    import argparse
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    from schemas.loaders import context_bundle_from_dict
    p = argparse.ArgumentParser(description="Stage 5: validate a generated module in a workspace")
    p.add_argument("--workspace", required=True)
    p.add_argument("--context-bundle", required=True)
    p.add_argument("--module-name", default="module")
    p.add_argument("--no-install", action="store_true")
    p.add_argument("--out", default="outputs/validation_report.json")
    args = p.parse_args()
    bundle = context_bundle_from_dict(json.load(open(args.context_bundle)))
    rep = run_validations(args.module_name, args.workspace, bundle.repo,
                          run_install=not args.no_install)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    rep.save(args.out)
    print(f"[stage5] validation report -> {args.out} | passed={rep.passed}")
    for c in rep.checks:
        print(f"  - {c.name}: {c.status} ({c.summary})")
