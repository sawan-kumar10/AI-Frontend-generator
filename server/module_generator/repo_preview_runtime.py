"""
Inline allow-listed repo components into the build-free JSX preview harness.

The preview strips ES imports from the generated page and relies on globals from
the design-system bundle. Repo-mode pages import real repo components (e.g.
PageContainer) that are not in that bundle — this module reads their sources from
the extracted repo, strips imports/exports, stubs common externals, and inlines
them ahead of the generated Page component.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Set

from jsx_component_enforcer import REACT_BUILTINS, HOOKS, extract_used_components
from repo_component_inventory import ComponentEntry, SHELL_COMPONENT_NAMES

MAX_REPO_PREVIEW_FILES = int(__import__("os").environ.get("MODGEN_REPO_PREVIEW_FILES", "24"))

# Stubs for imports commonly found in repo layout components.
PREVIEW_STUBS = """
const useNavigate = () => () => {};
const useParams = () => ({});
const useLocation = () => ({ pathname: '/', search: '', hash: '', state: null });
const Link = ({ children, to, href, ...p }) =>
  React.createElement('a', { href: to || href || '#', ...p }, children);
const axios = {
  get: async () => ({ data: {} }),
  post: async () => ({ data: {} }),
  put: async () => ({ data: {} }),
  delete: async () => ({ data: {} }),
  create: () => axios,
};
const Swal = { fire: async () => ({ isConfirmed: true, value: true }) };
const Select = ({ options = [], value, onChange, placeholder, ...p }) =>
  React.createElement(
    'select',
    {
      value: (value && value.value) || value || '',
      onChange: (e) =>
        onChange && onChange({ value: e.target.value, label: e.target.value }),
      ...p,
    },
    options.map((o, i) =>
      React.createElement(
        'option',
        { key: i, value: (o && o.value) || o },
        (o && o.label) || o,
      ),
    ),
  );
const getAssetPath = (p) => p || '';
const getUserId = () => 'preview-user';
const getFormattedUserData = () => ({});
const decodeHtmlEntities = (s) => String(s ?? '');
const formatProductDisplayName = (s) => String(s ?? '');
"""

IMPORT_LINE_RE = re.compile(
    r"^\s*import\s+(?:type\s+)?(?:[\w*{}\s,]+|\*)\s*from\s+['\"][^'\"]+['\"]\s*;?\s*$",
    re.M,
)
SIDE_EFFECT_IMPORT_RE = re.compile(r"^\s*import\s+['\"][^'\"]+['\"]\s*;?\s*$", re.M)
CSS_IMPORT_RE = re.compile(r"^\s*import\s+['\"][^'\"]+\.(?:css|scss|sass|less)['\"]\s*;?\s*$", re.M)


def resolve_component_path(entry: ComponentEntry, repo_root: str) -> Optional[Path]:
    """Resolve inventory file path, preferring common/ when duplicates exist."""
    root = Path(repo_root)
    candidates: List[Path] = []

    primary = root / entry.file.replace("\\", "/")
    candidates.append(primary)

    rel = Path(entry.file.replace("\\", "/"))
    name = entry.name
    parent = rel.parent
    for suffix in (".jsx", ".js", ".tsx", ".ts"):
        candidates.append(root / parent / "common" / f"{name}{suffix}")
        candidates.append(root / parent / f"{name}{suffix}")

    seen: Set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            return path
    return None


def transform_repo_source_for_preview(source: str) -> str:
    """Strip imports/exports so a repo component can run in the Babel harness."""
    code = source
    code = CSS_IMPORT_RE.sub("", code)
    code = IMPORT_LINE_RE.sub("", code)
    code = SIDE_EFFECT_IMPORT_RE.sub("", code)
    code = re.sub(r"^\s*export\s+default\s+function\s+", "function ", code, flags=re.M)
    code = re.sub(r"^\s*export\s+default\s+class\s+", "class ", code, flags=re.M)
    code = re.sub(r"^\s*export\s+default\s+(\w+)\s*;?\s*$", "", code, flags=re.M)
    code = re.sub(r"^\s*export\s+default\s+", "const __default_export__ = ", code, flags=re.M)
    code = re.sub(r"^\s*export\s+(?=(const|function|class|let|var)\b)", "", code, flags=re.M)
    return code.strip()


def _collect_repo_components(
    code: str,
    inventory: Dict[str, ComponentEntry],
    repo_root: str,
    *,
    max_files: int = MAX_REPO_PREVIEW_FILES,
) -> Dict[str, str]:
    """Return {ComponentName: transformedSource} for all repo components used."""
    collected: Dict[str, str] = {}
    visiting: Set[str] = set()
    queue: List[str] = sorted(extract_used_components(code))

    while queue and len(collected) < max_files:
        name = queue.pop(0)
        if (
            name in collected
            or name in visiting
            or name in REACT_BUILTINS
            or name in HOOKS
            or name in SHELL_COMPONENT_NAMES
        ):
            continue
        entry = inventory.get(name)
        if not entry:
            continue

        path = resolve_component_path(entry, repo_root)
        if not path:
            continue

        visiting.add(name)
        try:
            raw = path.read_text(errors="ignore")
        except OSError:
            visiting.discard(name)
            continue

        transformed = transform_repo_source_for_preview(raw)
        collected[name] = transformed

        for dep in sorted(extract_used_components(transformed)):
            if dep not in collected and dep not in visiting:
                queue.append(dep)

        visiting.discard(name)

    return collected


def build_repo_preview_block(
    code: str,
    inventory: Dict[str, ComponentEntry],
    repo_root: str,
) -> str:
    """Build JS preamble to inject before the generated Page in the preview harness."""
    if not repo_root or not inventory:
        return ""

    components = _collect_repo_components(code, inventory, repo_root)
    if not components:
        return ""

    parts = [PREVIEW_STUBS.strip()]
    for name, src in components.items():
        parts.append(f"// --- repo component: {name} ---\n{src}")

    return "\n\n".join(parts) + "\n"


def preview_component_names(code: str, inventory: Dict[str, ComponentEntry]) -> List[str]:
    """Names of repo components that will be inlined for preview (for logging)."""
    used = extract_used_components(code)
    return sorted(n for n in used if n in inventory and n not in REACT_BUILTINS and n not in HOOKS)
