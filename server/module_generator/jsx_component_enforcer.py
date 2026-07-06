"""
Static JSX component enforcement — verify, repair prompt, neutralize, rebuild imports.

Guarantees the deliverable page only references components that exist in the
repo allow-list (plus local helpers and React built-ins).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from repo_component_inventory import ComponentEntry

# React / local helpers always permitted.
REACT_BUILTINS = frozenset({
    "React", "Fragment", "StrictMode", "Suspense", "Profiler",
    "Page", "Boundary", "Root", "ErrorBoundary",
})

HOOKS = frozenset({
    "useState", "useEffect", "useMemo", "useCallback", "useRef", "useContext",
    "useReducer", "useLayoutEffect", "useId", "useTransition", "useDeferredValue",
})

IMPORT_RE = re.compile(
    r"^\s*import\s+(?:type\s+)?(.+?)\s+from\s+['\"][^'\"]+['\"]\s*;?\s*$",
    re.M,
)
IMPORT_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
# JSX opening tags — not after identifier char (skip generics like useState<Foo>).
JSX_TAG_RE = re.compile(r"(?<![A-Za-z0-9_])<([A-Z][A-Za-z0-9_]*)")
LOCAL_DEF_RE = re.compile(
    r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:function|class|const)\s+([A-Z][A-Za-z0-9_]*)",
    re.M,
)
LOCAL_DEF_LOWER_RE = re.compile(
    r"(?:^|\n)\s*(?:export\s+)?(?:default\s+)?(?:function|const)\s+([a-z][A-Za-z0-9_]*)",
    re.M,
)


@dataclass
class ViolationReport:
    used: Set[str] = field(default_factory=set)
    imported: Set[str] = field(default_factory=set)
    local: Set[str] = field(default_factory=set)
    violations: Set[str] = field(default_factory=set)

    def summary(self) -> str:
        if not self.violations:
            return "no violations"
        return ", ".join(sorted(self.violations))


def extract_used_components(code: str) -> Set[str]:
    return set(JSX_TAG_RE.findall(code))


def extract_imported_components(code: str) -> Set[str]:
    names: Set[str] = set()
    for m in IMPORT_RE.finditer(code):
        clause = m.group(1).strip()
        if clause.startswith("{"):
            inner = re.search(r"\{([^}]*)\}", clause)
            if inner:
                for part in inner.group(1).split(","):
                    part = part.strip()
                    if not part:
                        continue
                    local = part.split(" as ")[-1].strip()
                    if IMPORT_NAME_RE.match(local):
                        names.add(local)
        elif clause.startswith("*"):
            m2 = re.search(r"\*\s+as\s+([A-Z][A-Za-z0-9_]*)", clause)
            if m2:
                names.add(m2.group(1))
        elif IMPORT_NAME_RE.match(clause.split(",")[0].strip()):
            names.add(clause.split(",")[0].strip())
    return names


def extract_local_components(code: str) -> Set[str]:
    local = set(LOCAL_DEF_RE.findall(code))
    local.update(n for n in LOCAL_DEF_LOWER_RE.findall(code) if n.startswith("use"))
    return local


def analyze_violations(
    code: str,
    allowlist: Dict[str, ComponentEntry],
    extra_allowed: Optional[Set[str]] = None,
) -> ViolationReport:
    report = ViolationReport()
    report.used = extract_used_components(code)
    report.imported = extract_imported_components(code)
    report.local = extract_local_components(code)
    allowed = set(allowlist.keys()) | REACT_BUILTINS | HOOKS | report.local
    if extra_allowed:
        allowed |= extra_allowed

    for name in report.used | report.imported:
        if name not in allowed:
            report.violations.add(name)
    return report


def neutralize_components(code: str, names: Set[str]) -> str:
    """Rewrite unknown <Name …> to <div data-was=\"Name\" …>."""
    for name in sorted(names, key=len, reverse=True):
        # Opening tags
        code = re.sub(
            rf"(?<![A-Za-z0-9_])<{name}(\s|>|/)",
            rf'<div data-was="{name}"\1',
            code,
        )
        # Closing tags
        code = re.sub(rf"</{name}>", "</div>", code)
    return code


def _relative_import(page_path: str, component_file: str) -> str:
    page_dir = Path(page_path).parent
    comp = Path(component_file)
    try:
        rel = Path(os_path_relpath(comp, page_dir))
    except Exception:
        rel = comp
    s = str(rel).replace("\\", "/")
    if not s.startswith("."):
        s = "./" + s
    return re.sub(r"\.(tsx|ts|jsx|js)$", "", s)


def os_path_relpath(target: Path, start: Path) -> str:
    import os
    return os.path.relpath(str(target), str(start))


def rebuild_imports(
    code: str,
    allowlist: Dict[str, ComponentEntry],
    page_path: str,
    repo_root: Optional[str] = None,
) -> str:
    """Strip model imports and regenerate from inventory."""
    used = extract_used_components(code)
    local = extract_local_components(code)
    needed = sorted(n for n in used if n in allowlist and n not in local and n not in REACT_BUILTINS)

    # Remove all import lines.
    body = re.sub(r"^\s*import\s+[^\n;]+;?\s*\n?", "", code, flags=re.M)
    body = body.strip()

    import_lines: List[str] = []
    react_hooks = sorted(n for n in used if n in HOOKS)
    if react_hooks:
        import_lines.append(f"import React, {{ {', '.join(react_hooks)} }} from 'react';")
    else:
        import_lines.append("import React from 'react';")

    # Group by target file.
    by_file: Dict[str, List[str]] = {}
    for name in needed:
        entry = allowlist[name]
        comp_file = entry.file
        if repo_root:
            try:
                from repo_preview_runtime import resolve_component_path
                resolved = resolve_component_path(entry, repo_root)
                if resolved:
                    comp_file = str(resolved.relative_to(Path(repo_root))).replace("\\", "/")
            except Exception:
                pass
        by_file.setdefault(comp_file, []).append(name)

    for rel_file, names in sorted(by_file.items()):
        path = _relative_import(page_path, rel_file)
        if len(names) == 1:
            import_lines.append(f"import {names[0]} from '{path}';")
        else:
            import_lines.append(f"import {{ {', '.join(names)} }} from '{path}';")

    return "\n".join(import_lines) + "\n\n" + body


def enforce_component_policy(
    code: str,
    allowlist: Dict[str, ComponentEntry],
    page_path: str,
    *,
    neutralize: bool = True,
    repo_root: Optional[str] = None,
) -> Tuple[str, ViolationReport]:
    """Analyze → optional neutralize → rebuild imports."""
    report = analyze_violations(code, allowlist)
    out = code
    if report.violations and neutralize:
        out = neutralize_components(out, report.violations)
        report = analyze_violations(out, allowlist)
    out = rebuild_imports(out, allowlist, page_path, repo_root=repo_root)
    report = analyze_violations(out, allowlist)
    return out, report


def format_repair_prompt(violations: Set[str], allowlist: Dict[str, ComponentEntry]) -> str:
    alts = sorted(allowlist.keys())[:40]
    bad = ", ".join(sorted(violations))
    return (
        "=== COMPONENT VIOLATION REPAIR ===\n"
        f"These components are NOT in the repo allow-list: {bad}\n"
        "Replace each with an allow-listed component OR plain HTML (<div>, <button>).\n"
        f"Allow-listed names include: {', '.join(alts)} …\n"
        "Return the COMPLETE corrected file. Do NOT invent new component names.\n"
    )
