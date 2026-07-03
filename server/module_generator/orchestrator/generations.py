"""
Generation history — versioned snapshots of the generated preview page.

Every time Stage 4 produces a preview (initial run or a user-requested
regenerate), we snapshot `preview/index.html` into a numbered version folder
and append an entry to `generations/index.json`. `preview/index.html` always
points at the latest version; older versions live under
`generations/gen_<n>/index.html` so the dashboard can navigate back to them.
"""

from __future__ import annotations
import json
import shutil
import time
from pathlib import Path
from typing import Dict, Any, List, Optional


def _index_path(out_dir: str) -> Path:
    return Path(out_dir) / "generations" / "index.json"


def read_preview_source(out_dir: str) -> str:
    """Deliverable source of the current preview (page.jsx preferred, else index.html)."""
    prev = Path(out_dir) / "preview"
    for name in ("page.jsx", "index.html"):
        p = prev / name
        if p.exists():
            try:
                return p.read_text(errors="ignore")
            except Exception:
                continue
    return ""


def list_generations(out_dir: str) -> List[Dict[str, Any]]:
    p = _index_path(out_dir)
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text())
    except Exception:
        return []


def record_generation(out_dir: str, run_id: str,
                      meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Snapshot the current preview into a new numbered version.

    Returns the created version entry (with a servable url path).
    """
    out = Path(out_dir)
    preview = out / "preview" / "index.html"
    gens_dir = out / "generations"
    gens_dir.mkdir(parents=True, exist_ok=True)

    versions = list_generations(out_dir)
    n = len(versions) + 1
    vdir = gens_dir / f"gen_{n}"
    vdir.mkdir(parents=True, exist_ok=True)

    size = 0
    jsx_src = out / "preview" / "page.jsx"
    if preview.exists():
        shutil.copy(preview, vdir / "index.html")
        size = preview.stat().st_size
    if jsx_src.exists():
        shutil.copy(jsx_src, vdir / "page.jsx")

    entry = {
        "version": n,
        "created_at": time.time(),
        "size": size,
        "meta": meta or {},
        "path": f"generations/gen_{n}/index.html",
        "url": f"/outputs/{run_id}/generations/gen_{n}/index.html",
    }
    versions.append(entry)
    _index_path(out_dir).write_text(json.dumps(versions, indent=2))
    return entry


def scan_history(outputs_root: str, limit: int = 50) -> List[Dict[str, Any]]:
    """List past runs that produced a preview, newest first.

    Reads each run's module_spec.json for a friendly name and uses the
    generations index (or the preview file) to expose a servable URL.
    """
    root = Path(outputs_root)
    if not root.is_dir():
        return []

    runs: List[Dict[str, Any]] = []
    for run_dir in root.iterdir():
        if not run_dir.is_dir():
            continue
        preview = run_dir / "preview" / "index.html"
        gens = list_generations(str(run_dir))
        if not preview.exists() and not gens:
            continue

        run_id = run_dir.name
        module_name = run_id
        description = ""
        spec_path = run_dir / "module_spec.json"
        if spec_path.exists():
            try:
                spec = json.loads(spec_path.read_text())
                module_name = spec.get("module_name") or module_name
                description = spec.get("description", "")
            except Exception:
                pass

        try:
            mtime = preview.stat().st_mtime if preview.exists() else run_dir.stat().st_mtime
        except Exception:
            mtime = 0

        runs.append({
            "run_id": run_id,
            "module_name": module_name,
            "description": description,
            "updated_at": mtime,
            "version_count": len(gens) or (1 if preview.exists() else 0),
            "preview_url": f"/outputs/{run_id}/preview/index.html" if preview.exists() else (
                gens[-1]["url"] if gens else None),
            "generations": gens,
        })

    runs.sort(key=lambda r: r["updated_at"], reverse=True)
    return runs[:limit]
