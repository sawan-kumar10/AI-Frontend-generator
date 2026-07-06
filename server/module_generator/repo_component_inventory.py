"""
Repo component allow-list — maps exported component names to real source paths.

Built from Stage 1's ranked repo_map + component scan. This is the single source
of truth for which JSX components the generator may use.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from schemas.models import ContextBundle, ModuleSpec

# Layout chrome the Page body must NOT re-render (shell is provided externally).
SHELL_COMPONENT_NAMES = frozenset({
    "Sidebar", "TopBar", "AppShell", "Layout", "MainLayout", "AppLayout",
    "Navigation", "NavBar", "Navbar", "Header", "Footer", "Shell",
})

PROPS_RE = re.compile(
    r"(?:interface|type)\s+\w*Props\w*\s*(?:=\s*)?\{([^}]{0,2000})\}",
    re.S,
)
EXPORT_RE = re.compile(
    r"export\s+(?:default\s+)?(?:function|const|class)\s+([A-Za-z_$][\w$]*)",
)


@dataclass
class ComponentEntry:
    name: str
    file: str           # path relative to repo root, posix
    rank: float = 0.0
    category: str = "component"
    props: List[str] = field(default_factory=list)
    snippet: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def repo_inventory_enabled(bundle: ContextBundle) -> bool:
    flag = os.environ.get("MODGEN_REPO_COMPONENTS", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    rm = bundle.repo.repo_map or {}
    return bool(rm.get("available")) and bool(rm.get("symbols"))


def _read_snippet(repo_root: str, rel_file: str, max_lines: int = 35) -> str:
    try:
        text = Path(repo_root, rel_file).read_text(errors="ignore")
        lines = text.splitlines()[:max_lines]
        return "\n".join(lines)
    except Exception:
        return ""


def _extract_props(source: str) -> List[str]:
    m = PROPS_RE.search(source)
    if not m:
        return []
    props = []
    for line in m.group(1).split("\n"):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        name = line.split(":")[0].split("?")[0].strip()
        if re.match(r"^[A-Za-z_$][\w$]*$", name):
            props.append(name)
    return props[:24]


def _is_componentish(name: str, category: str, rel_file: str) -> bool:
    if category == "component":
        return True
    if not re.match(r"^[A-Z][A-Za-z0-9]*$", name):
        return False
    lower = rel_file.lower()
    return any(x in lower for x in ("component", "/ui/", "/pages/", "/views/", "/screens/"))


def _entry_score(entry: ComponentEntry, repo_root: str) -> tuple:
    """Higher tuple = preferred allow-list entry for duplicate component names."""
    rel = entry.file.replace("\\", "/")
    exists = bool(repo_root and Path(repo_root, rel).is_file())
    in_common = "/common/" in rel
    return (exists, in_common, entry.rank)


def _prefer_entry(
    existing: ComponentEntry,
    candidate: ComponentEntry,
    repo_root: str,
) -> ComponentEntry:
    return candidate if _entry_score(candidate, repo_root) > _entry_score(existing, repo_root) else existing


def build_component_inventory(bundle: ContextBundle, cap: int = 120) -> Dict[str, ComponentEntry]:
    """Return allow-list: ComponentName -> ComponentEntry (best path wins dupes)."""
    repo_root = bundle.repo.root or ""
    allow: Dict[str, ComponentEntry] = {}

    # Seed from explicit component scan (has props).
    for c in bundle.repo.components or []:
        for export_name in (c.exports or [c.name]):
            if not re.match(r"^[A-Z]", export_name):
                continue
            src = ""
            if repo_root and c.file:
                src = Path(repo_root, c.file).read_text(errors="ignore") if Path(repo_root, c.file).exists() else ""
            entry = ComponentEntry(
                name=export_name,
                file=c.file,
                rank=0.5,
                category="component",
                props=c.props or _extract_props(src),
                snippet=_read_snippet(repo_root, c.file) if repo_root else "",
            )
            prev = allow.get(export_name)
            if prev is None:
                allow[export_name] = entry
            else:
                allow[export_name] = _prefer_entry(prev, entry, repo_root)

    # Merge ranked symbols from repo_map.
    rm = bundle.repo.repo_map or {}
    for sym in rm.get("symbols") or []:
        name = sym.get("name", "")
        rel = sym.get("file", "")
        cat = sym.get("category") or "util"
        rank = float(sym.get("rank") or 0)
        if not name or not rel:
            continue
        if not _is_componentish(name, cat, rel):
            continue
        src = ""
        if repo_root:
            p = Path(repo_root, rel)
            if p.exists():
                src = p.read_text(errors="ignore")
        props = _extract_props(src)
        entry = ComponentEntry(
            name=name,
            file=rel.replace("\\", "/"),
            rank=rank,
            category=cat,
            props=props,
            snippet=_read_snippet(repo_root, rel) if repo_root else "",
        )
        prev = allow.get(name)
        if prev is None:
            allow[name] = entry
        else:
            allow[name] = _prefer_entry(prev, entry, repo_root)

    # Sort by rank and cap for prompt size.
    ranked = sorted(allow.values(), key=lambda e: e.rank, reverse=True)[:cap]
    return {e.name: e for e in ranked}


def suggest_page_path(spec: ModuleSpec, bundle: ContextBundle) -> str:
    """Where the new page file would live — used for relative import paths."""
    module = (spec.module_name or "Page").replace(" ", "")
    slug = re.sub(r"[^a-zA-Z0-9]+", "", module) or "Page"

    anchor_files: List[str] = []
    for c in bundle.repo.components or []:
        if c.name in ("LeadDetail", "ClientDetail") or c.name.endswith("Detail"):
            anchor_files.append(c.file)
    for r in bundle.repo.routes or []:
        path_l = (r.path or "").lower()
        if "detail" in path_l or "lead" in path_l:
            if r.file and r.file.endswith((".jsx", ".tsx", ".js", ".ts")):
                anchor_files.append(r.file)

    rm = bundle.repo.repo_map or {}
    for rf in rm.get("ranked_files") or []:
        f = (rf.get("file") or "").replace("\\", "/")
        if not f:
            continue
        fl = f.lower()
        if any(k in fl for k in ("leaddetail", "clientdetail", "/detail")):
            anchor_files.append(f)

    seen: Set[str] = set()
    for rel in anchor_files:
        rel = rel.replace("\\", "/")
        if rel in seen or not rel:
            continue
        seen.add(rel)
        parent = str(Path(rel).parent).replace("\\", "/")
        if parent and parent != ".":
            return f"{parent}/{slug}.jsx"

    for r in bundle.repo.routes or []:
        rel = (r.file or "").replace("\\", "/")
        if not rel or rel.endswith("App.jsx"):
            continue
        parent = str(Path(rel).parent).replace("\\", "/")
        if parent and parent != ".":
            return f"{parent}/{slug}.jsx"

    return f"src/pages/{slug}.jsx"


def pick_reference_page_source(
    bundle: ContextBundle,
    clarification: Optional[Dict[str, Any]] = None,
    max_chars: int = 6000,
) -> Optional[Dict[str, str]]:
    """Return {name, file, source} for a real repo page to mirror."""
    repo_root = bundle.repo.root or ""
    if not repo_root:
        return None

    ref_name = (clarification or {}).get("reference_page") or ""
    candidates: List[str] = []

    if ref_name:
        for r in bundle.repo.routes or []:
            if ref_name.lower() in r.file.lower() or ref_name.lower() in r.path.lower():
                candidates.append(r.file)
        for c in bundle.repo.components or []:
            if ref_name.lower() in c.name.lower() or ref_name.lower() in c.file.lower():
                candidates.append(c.file)

    if not candidates:
        for r in bundle.repo.routes or []:
            if r.kind == "page":
                candidates.append(r.file)

    rm = bundle.repo.repo_map or {}
    for rf in rm.get("ranked_files") or []:
        f = rf.get("file", "")
        if f and ("page" in f.lower() or "view" in f.lower() or "screen" in f.lower()):
            candidates.append(f)

    seen: Set[str] = set()
    for rel in candidates:
        if rel in seen:
            continue
        seen.add(rel)
        p = Path(repo_root, rel)
        if not p.is_file():
            continue
        try:
            source = p.read_text(errors="ignore")
        except Exception:
            continue
        if len(source) < 80:
            continue
        return {
            "name": Path(rel).stem,
            "file": rel.replace("\\", "/"),
            "source": source[:max_chars],
        }
    return None


def format_allowlist_prompt(
    inventory: Dict[str, ComponentEntry],
    top_docs: int = 25,
) -> str:
    names = sorted(inventory.keys())
    ui_first = sorted(
        inventory.values(),
        key=lambda e: (0 if e.category == "component" else 1, -e.rank),
    )
    lines = [
        "=== REPO COMPONENT ALLOW-LIST (ONLY these may be imported) ===",
        f"Allowed components ({len(names)}): {', '.join(names[:80])}"
        + (" …" if len(names) > 80 else ""),
        "",
        "HARD RULES:",
        "- Use ONLY components from this allow-list.",
        "- Import paths will be rewritten — use the component NAME only in JSX.",
        "- If nothing fits, use plain HTML elements (<div>, <button>, <span>) — "
        "NEVER invent a component or import MUI/antd/reactstrap.",
        f"- Do NOT render shell chrome in Page: {', '.join(sorted(SHELL_COMPONENT_NAMES))} "
        "are provided by the app layout around your Page.",
        "",
        f"TOP {min(top_docs, len(ui_first))} COMPONENTS (name, file, props, snippet):",
    ]
    for entry in ui_first[:top_docs]:
        props = ", ".join(entry.props[:12]) if entry.props else "(see snippet)"
        lines.append(f"\n--- {entry.name} ({entry.file}) rank={entry.rank:.4f} ---")
        lines.append(f"Props: {props}")
        if entry.snippet:
            lines.append(entry.snippet[:1200])
    return "\n".join(lines)


def inventory_to_dict(inventory: Dict[str, ComponentEntry]) -> Dict[str, Any]:
    return {k: v.to_dict() for k, v in inventory.items()}
