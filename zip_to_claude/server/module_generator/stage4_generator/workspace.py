"""
Workspace helpers shared by Stage 4 (generate), delivery (PR/ZIP), and preview.

The workspace is a git working copy of the host repo. We capture a base commit
before generation so that afterwards we can diff to learn *exactly* what the
module added — that same diff is the source for both the PR and the ZIP.

Only ephemeral, per-workspace git config is set (via inline `-c` flags); the
user's global git config is never touched.
"""

from __future__ import annotations
import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

IGNORE_DIRS = {"node_modules", ".git", "dist", "build", ".next", "coverage",
               "__pycache__", ".turbo", ".cache"}

_GIT_IDENTITY = ["-c", "user.name=Module Generator", "-c", "user.email=module-generator@local"]


def _run(args: List[str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


def find_frontend_root(workspace_path: str) -> Path:
    """
    Locate the frontend app directory inside a workspace clone.

    Host repos are often uploaded as a zip with a nested folder (e.g.
    workspace/erc-react/package.json). Stage 4/5/preview should run against
    that app root, not the workspace parent.
    """
    ws = Path(workspace_path).resolve()
    if not ws.exists():
        return ws

    if (ws / "package.json").exists():
        return ws

    candidates: List[Tuple[int, Path]] = []
    for pkg in ws.rglob("package.json"):
        if any(part in IGNORE_DIRS for part in pkg.parts):
            continue
        depth = len(pkg.relative_to(ws).parts)
        score = depth
        try:
            data = json.loads(pkg.read_text())
            deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
            if any(k in deps for k in ("react", "next", "vue", "@angular/core")):
                score -= 100
        except Exception:
            pass
        candidates.append((score, pkg.parent))

    if not candidates:
        return ws
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def resolve_space_safe_cwd(target_path: str) -> Tuple[str, Optional[Path]]:
    """
    Return a cwd safe for shell tools. Paths containing spaces are exposed via
  a stable symlink under /tmp so mkdir/ls commands are not split by the shell.
    """
    resolved = Path(target_path).resolve()
    if " " not in str(resolved):
        return str(resolved), None

    digest = hashlib.sha256(str(resolved).encode()).hexdigest()[:12]
    link = Path(f"/tmp/mg_workspace_{digest}")
    if link.is_symlink():
        if link.resolve() != resolved:
            link.unlink()
            link.symlink_to(resolved, target_is_directory=True)
    elif link.exists():
        shutil.rmtree(link) if link.is_dir() else link.unlink()
        link.symlink_to(resolved, target_is_directory=True)
    else:
        link.symlink_to(resolved, target_is_directory=True)
    return str(link), link


def cleanup_space_safe_link(link: Optional[Path]) -> None:
    if link and link.is_symlink():
        try:
            link.unlink()
        except OSError:
            pass


def _copytree(src: str, dst: str) -> None:
    def ignore(_dir, names):
        return [n for n in names if n in IGNORE_DIRS]
    shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)


def prepare_workspace(source_repo_path: str, workspace_path: str) -> str:
    """
    Create a git working copy of the host repo at workspace_path and return the
    base commit sha. If the source is already a git repo, clone it; otherwise
    copy the files and make an initial commit.
    """
    ws = Path(workspace_path)
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True, exist_ok=True)

    source = Path(source_repo_path)
    is_git = (source / ".git").exists()

    if is_git:
        r = _run(["git", "clone", "--quiet", str(source), str(ws)], cwd=str(ws.parent))
        if r.returncode != 0:
            raise RuntimeError(f"git clone failed: {r.stderr.strip()}")
    else:
        _copytree(str(source), str(ws))
        _run(["git", "init", "--quiet"], cwd=str(ws))
        _run(["git", "add", "-A"], cwd=str(ws))
        r = _run(["git", *_GIT_IDENTITY, "commit", "--quiet", "-m", "base: host repo snapshot"],
                 cwd=str(ws))
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            raise RuntimeError(f"git commit failed: {r.stderr.strip()}")

    head = _run(["git", "rev-parse", "HEAD"], cwd=str(ws))
    return head.stdout.strip()


def changed_files(workspace_path: str, base_commit: str) -> List[str]:
    """Files added/modified in the workspace since base_commit (staged all first)."""
    _run(["git", "add", "-A"], cwd=workspace_path)
    r = _run(["git", "diff", "--name-only", "--cached", base_commit], cwd=workspace_path)
    return [line for line in r.stdout.splitlines() if line.strip()]


def git_diff(workspace_path: str, base_commit: str) -> str:
    _run(["git", "add", "-A"], cwd=workspace_path)
    r = _run(["git", "diff", "--cached", base_commit], cwd=workspace_path)
    return r.stdout


def zip_changes(workspace_path: str, base_commit: str, out_zip: str) -> Optional[str]:
    """ZIP only the new/changed files (the module), preserving relative paths."""
    files = changed_files(workspace_path, base_commit)
    if not files:
        return None
    Path(out_zip).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            abs_path = Path(workspace_path) / rel
            if abs_path.exists():
                z.write(abs_path, rel)
    return out_zip


def commit_all(workspace_path: str, message: str) -> Optional[str]:
    """Commit the generated changes; return the new commit sha (or None)."""
    _run(["git", "add", "-A"], cwd=workspace_path)
    r = _run(["git", *_GIT_IDENTITY, "commit", "--quiet", "-m", message], cwd=workspace_path)
    if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
        return None
    head = _run(["git", "rev-parse", "HEAD"], cwd=workspace_path)
    return head.stdout.strip()
