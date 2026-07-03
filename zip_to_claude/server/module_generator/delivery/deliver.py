"""
Delivery (workspace -> envelope).

After Stage 5 passes, answer "what did we add?" by diffing the workspace against
the captured base commit and delivering *only* the module's new/changed files:

  - a ZIP of those files (for the dashboard's download button), and
  - a Pull Request against the host repo when the workspace has a remote and the
    GitHub CLI is available.

Both come from the same diff — the ZIP is an export of the diff, not a
separately generated artifact. A `.patch` of the diff is always written as a
portable fallback deliverable.
"""

from __future__ import annotations
import subprocess
import shutil
from pathlib import Path
from typing import Dict, Any, List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from stage4_generator.workspace import (
    changed_files, git_diff, zip_changes, commit_all, _GIT_IDENTITY, _run,
)


def _has_remote(workspace_path: str) -> Optional[str]:
    r = _run(["git", "remote", "get-url", "origin"], cwd=workspace_path)
    url = r.stdout.strip()
    return url or None


def _gh_available() -> bool:
    return shutil.which("gh") is not None


def _open_pr(workspace_path: str, module_name: str, base_commit: str) -> Dict[str, Any]:
    """Best-effort PR creation. Returns {created, url|reason}."""
    remote = _has_remote(workspace_path)
    if not remote:
        return {"created": False, "reason": "workspace has no 'origin' remote (host repo was not a git clone)"}
    if not _gh_available():
        return {"created": False, "reason": "GitHub CLI 'gh' not found on PATH"}

    branch = f"module/{module_name}"[:60]
    _run(["git", "checkout", "-B", branch], cwd=workspace_path)
    commit_all(workspace_path, f"feat: generate module '{module_name}'")
    push = _run(["git", "push", "-u", "origin", branch, "--force-with-lease"], cwd=workspace_path)
    if push.returncode != 0:
        return {"created": False, "reason": f"git push failed: {push.stderr.strip()[-300:]}"}
    pr = _run(["gh", "pr", "create", "--title", f"Add module: {module_name}",
               "--body", f"Auto-generated module '{module_name}' (base {base_commit[:8]}).",
               "--head", branch], cwd=workspace_path)
    if pr.returncode != 0:
        return {"created": False, "reason": f"gh pr create failed: {pr.stderr.strip()[-300:]}"}
    return {"created": True, "url": pr.stdout.strip()}


def deliver_module(module_name: str, workspace_path: str, base_commit: str,
                   out_dir: str, create_pr: bool = False) -> Dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    files: List[str] = changed_files(workspace_path, base_commit)

    # always write the portable patch
    patch_path = out / "module.patch"
    patch_path.write_text(git_diff(workspace_path, base_commit))

    # ZIP of the changed files
    zip_path = out / "module.zip"
    made = zip_changes(workspace_path, base_commit, str(zip_path))

    result: Dict[str, Any] = {
        "changed_files": files,
        "file_count": len(files),
        "zip_path": str(zip_path) if made else None,
        "patch_path": str(patch_path),
        "pr": None,
    }
    if not files:
        result["note"] = "No changed files to deliver (generation was skipped or produced nothing)."

    if create_pr and files:
        result["pr"] = _open_pr(workspace_path, module_name, base_commit)

    return result


if __name__ == "__main__":
    import argparse, json
    p = argparse.ArgumentParser(description="Deliver a generated module as ZIP (+ optional PR)")
    p.add_argument("--workspace", required=True)
    p.add_argument("--base-commit", required=True)
    p.add_argument("--module-name", default="module")
    p.add_argument("--out-dir", default="outputs")
    p.add_argument("--pr", action="store_true", help="also try to open a GitHub PR")
    args = p.parse_args()
    res = deliver_module(args.module_name, args.workspace, args.base_commit,
                         args.out_dir, create_pr=args.pr)
    print(json.dumps(res, indent=2))
