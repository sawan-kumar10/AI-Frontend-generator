"""
Repo Map (Stage 1 upgrade) — a ranked, symbol-level map of the codebase.

Adapted from Aider's tree-sitter repo map (aider/aider/repomap.py): the organ
we lift is the *ranking* idea — build a def/ref graph across files and run
PageRank so the symbols that matter most (the widely-imported components,
hooks, and services) float to the top. Stage 4 consumes this so it reuses
existing code instead of reinventing it.

Two extraction backends, tried in order (Stage 1 stays deterministic either way):
  1. tree-sitter (via grep_ast + the harvested *-tags.scm queries) when a
     compatible binding is present.
  2. a robust regex extractor for the JS / JSX / TS / TSX family (the frontend
     scope), used as the always-available fallback.

The ranking (networkx PageRank) is applied identically regardless of backend.
"""

from __future__ import annotations
import re
import math
import os
from collections import defaultdict, Counter, namedtuple
from pathlib import Path
from typing import Dict, List, Optional, Any

Tag = namedtuple("Tag", "rel_fname name kind line category")

CODE_EXTS = {".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs"}
QUERIES_DIR = Path(__file__).resolve().parent / "queries"


# ---------------------------------------------------------------------------
# category heuristics (component / hook / service / type / util)
# ---------------------------------------------------------------------------

def _categorize(name: str, rel_fname: str, kind: str) -> str:
    lower_path = rel_fname.lower()
    if re.match(r"^use[A-Z]", name):
        return "hook"
    if kind in ("interface", "type", "enum"):
        return "type"
    if re.match(r"^[A-Z][A-Za-z0-9]*$", name) and (
        "component" in lower_path or "/ui/" in lower_path or rel_fname.endswith((".tsx", ".jsx"))
    ):
        return "component"
    if re.search(r"(service|api|client|http|fetch|repository|store)", lower_path):
        return "service"
    return "util"


# ---------------------------------------------------------------------------
# backend 1: tree-sitter (best-effort; guarded)
# ---------------------------------------------------------------------------

def _lang_for(ext: str) -> Optional[tuple]:
    # (query_lang, parser_lang)
    if ext == ".tsx":
        return ("typescript", "tsx")
    if ext == ".ts":
        return ("typescript", "typescript")
    if ext in (".jsx", ".js", ".mjs", ".cjs"):
        return ("javascript", "javascript")
    return None


def _extract_tags_treesitter(abs_fname: str, rel_fname: str) -> Optional[List[Tag]]:
    ext = Path(abs_fname).suffix
    langs = _lang_for(ext)
    if not langs:
        return None
    query_lang, parser_lang = langs
    scm_path = QUERIES_DIR / f"{query_lang}-tags.scm"
    if not scm_path.exists():
        return None
    try:
        from grep_ast.tsl import get_parser, get_language
        from tree_sitter import Query, QueryCursor
        language = get_language(parser_lang)
        parser = get_parser(parser_lang)
        code = Path(abs_fname).read_text(errors="ignore")
        tree = parser.parse(bytes(code, "utf-8"))
        captures = QueryCursor(Query(language, scm_path.read_text())).captures(tree.root_node)
    except Exception:
        # Any binding/ABI incompatibility -> signal caller to use the fallback.
        return None

    tags: List[Tag] = []
    for cap_name, nodes in captures.items():
        if cap_name.startswith("name.definition."):
            kind_raw = cap_name.split(".")[-1]
        elif cap_name.startswith("name.reference."):
            kind_raw = "ref"
        else:
            continue
        for node in nodes:
            name = node.text.decode("utf-8", errors="ignore")
            line = node.start_point[0] + 1
            if kind_raw == "ref":
                tags.append(Tag(rel_fname, name, "ref", line, ""))
            else:
                tags.append(Tag(rel_fname, name, kind_raw, line,
                                _categorize(name, rel_fname, kind_raw)))
    return tags


# ---------------------------------------------------------------------------
# backend 2: regex fallback (JS/TS/TSX family)
# ---------------------------------------------------------------------------

_DEF_PATTERNS = [
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?function\s+([A-Za-z_$][\w$]*)", re.M), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", re.M), "class"),
    (re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)", re.M), "interface"),
    (re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*[=<]", re.M), "type"),
    (re.compile(r"^\s*(?:export\s+)?enum\s+([A-Za-z_$][\w$]*)", re.M), "enum"),
    # const/let Name = (...) => | function | value  (top-level-ish)
    (re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=", re.M), "const"),
]

_IMPORT_RE = re.compile(r"""import\s+(?:type\s+)?(.+?)\s+from\s+['"]([^'"]+)['"]""", re.S)
_JSX_RE = re.compile(r"<([A-Z][A-Za-z0-9_]*)")
_CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\(")
_NEW_RE = re.compile(r"\bnew\s+([A-Za-z_$][\w$]*)")


def _parse_import_names(clause: str) -> List[str]:
    names: List[str] = []
    clause = clause.strip()
    # default import:  Foo
    m = re.match(r"([A-Za-z_$][\w$]*)", clause)
    if m and not clause.startswith(("{", "*")):
        names.append(m.group(1))
    # namespace:  * as NS
    for m in re.finditer(r"\*\s+as\s+([A-Za-z_$][\w$]*)", clause):
        names.append(m.group(1))
    # named:  { a, b as c }
    brace = re.search(r"\{([^}]*)\}", clause)
    if brace:
        for part in brace.group(1).split(","):
            part = part.strip()
            if not part:
                continue
            local = part.split(" as ")[-1].strip()
            if re.match(r"^[A-Za-z_$][\w$]*$", local):
                names.append(local)
    return names


def _extract_tags_regex(abs_fname: str, rel_fname: str) -> List[Tag]:
    try:
        code = Path(abs_fname).read_text(errors="ignore")
    except Exception:
        return []
    lines_index = _line_starts(code)
    tags: List[Tag] = []

    for pat, kind in _DEF_PATTERNS:
        for m in pat.finditer(code):
            name = m.group(1)
            line = _offset_to_line(lines_index, m.start(1))
            tags.append(Tag(rel_fname, name, kind, line, _categorize(name, rel_fname, kind)))

    # references: imported names, JSX component tags, calls, new-expressions
    ref_names: set = set()
    for m in _IMPORT_RE.finditer(code):
        ref_names.update(_parse_import_names(m.group(1)))
    ref_names.update(_JSX_RE.findall(code))
    for m in _CALL_RE.finditer(code):
        ref_names.add(m.group(1))
    ref_names.update(_NEW_RE.findall(code))

    _JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "function",
                    "await", "typeof", "super", "import", "require", "console"}
    for name in ref_names:
        if name in _JS_KEYWORDS or len(name) < 2:
            continue
        tags.append(Tag(rel_fname, name, "ref", 0, ""))
    return tags


def _line_starts(code: str) -> List[int]:
    starts = [0]
    for i, ch in enumerate(code):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def _offset_to_line(starts: List[int], offset: int) -> int:
    import bisect
    return bisect.bisect_right(starts, offset)


# ---------------------------------------------------------------------------
# ranking (adapted from aider's PageRank over the def/ref graph)
# ---------------------------------------------------------------------------

def _rank(all_tags: List[Tag]) -> Dict[str, float]:
    """Return {rel_fname: pagerank}. Empty dict if networkx is unavailable."""
    try:
        import networkx as nx
    except Exception:
        return {}

    defines: Dict[str, set] = defaultdict(set)
    references: Dict[str, list] = defaultdict(list)
    definitions_by_file_ident: Dict[tuple, list] = defaultdict(list)

    for t in all_tags:
        if t.kind == "ref":
            references[t.name].append(t.rel_fname)
        else:
            defines[t.name].add(t.rel_fname)
            definitions_by_file_ident[(t.rel_fname, t.name)].append(t)

    # If nothing references anything, treat defs as their own references so
    # files still rank relative to how much they define (aider's fallback).
    if not references:
        for ident, files in defines.items():
            for f in files:
                references[ident].append(f)

    idents = set(defines.keys()) & set(references.keys())
    G = nx.MultiDiGraph()
    for f in {t.rel_fname for t in all_tags}:
        G.add_node(f)

    for ident in idents:
        definers = defines[ident]
        mul = 1.0
        if re.match(r"^use[A-Z]", ident) or re.match(r"^[A-Z]", ident):
            mul *= 5.0   # components / hooks are the high-value reuse targets
        if ident.startswith("_"):
            mul *= 0.1
        for referencer, num in Counter(references[ident]).items():
            for definer in definers:
                if referencer == definer:
                    continue
                G.add_edge(referencer, definer, weight=mul * math.sqrt(num), ident=ident)

    if G.number_of_edges() == 0:
        # graph with no cross-file edges -> rank by definition count
        counts = {f: 0 for f in G.nodes()}
        for (f, _ident) in definitions_by_file_ident:
            counts[f] = counts.get(f, 0) + 1
        total = sum(counts.values()) or 1
        return {f: c / total for f, c in counts.items()}

    try:
        ranked = nx.pagerank(G, weight="weight")
    except Exception:
        return {}
    return ranked


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def build_repo_map(root: str, files: List[str], max_files: int = 40,
                   max_symbols: int = 120) -> Dict[str, Any]:
    """
    Build a ranked symbol-level map. `files` are absolute paths (already
    filtered/walked by the repo analyzer). Returns a JSON-serializable dict.
    """
    code_files = [f for f in files if Path(f).suffix in CODE_EXTS]
    if not code_files:
        return {"available": False, "backend": "none",
                "notes": ["No JS/TS source files found to map."]}

    backend = "treesitter"
    all_tags: List[Tag] = []
    used_fallback = False
    for abs_fname in code_files:
        rel = os.path.relpath(abs_fname, root).replace(os.sep, "/")
        ts_tags = _extract_tags_treesitter(abs_fname, rel)
        if ts_tags is None:
            all_tags.extend(_extract_tags_regex(abs_fname, rel))
            used_fallback = True
        else:
            all_tags.extend(ts_tags)
    if used_fallback:
        backend = "regex"

    ranks = _rank(all_tags)

    # ranked files
    ranked_files = sorted(
        ({"file": f, "rank": round(r, 6)} for f, r in ranks.items()),
        key=lambda x: x["rank"], reverse=True,
    )[:max_files]
    rank_of = {rf["file"]: rf["rank"] for rf in ranked_files}

    # ranked symbols (defs only), scored by their file's rank
    def_tags = [t for t in all_tags if t.kind != "ref"]
    seen = set()
    scored = []
    for t in def_tags:
        key = (t.rel_fname, t.name, t.kind)
        if key in seen:
            continue
        seen.add(key)
        scored.append({
            "name": t.name, "kind": t.kind, "category": t.category,
            "file": t.rel_fname, "line": t.line,
            "rank": round(ranks.get(t.rel_fname, 0.0), 6),
        })
    scored.sort(key=lambda s: s["rank"], reverse=True)
    symbols = scored[:max_symbols]

    # by-file def listing (capped per file)
    by_file: Dict[str, list] = defaultdict(list)
    for t in def_tags:
        if len(by_file[t.rel_fname]) < 25:
            by_file[t.rel_fname].append(
                {"name": t.name, "kind": t.kind, "category": t.category, "line": t.line})

    # convenience buckets for Stage 4 reuse
    components = sorted({t.name for t in def_tags if t.category == "component"})
    hooks = sorted({t.name for t in def_tags if t.category == "hook"})
    services = sorted({t.name for t in def_tags if t.category == "service"})

    return {
        "available": True,
        "backend": backend,
        "counts": {
            "files_mapped": len(code_files),
            "definitions": len(def_tags),
            "references": sum(1 for t in all_tags if t.kind == "ref"),
        },
        "ranked_files": ranked_files,
        "symbols": symbols,
        "by_file": dict(by_file),
        "reuse": {"components": components, "hooks": hooks, "services": services},
        "notes": [] if not used_fallback else
                 ["tree-sitter binding unavailable/incompatible; used regex extractor."],
    }


if __name__ == "__main__":
    import argparse, json, sys
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    from stage1_ingest.repo_analyzer import _maybe_extract, _walk_files
    p = argparse.ArgumentParser(description="Build a ranked symbol-level repo map")
    p.add_argument("path", help="repo dir or .zip")
    args = p.parse_args()
    root = _maybe_extract(args.path)
    files = _walk_files(root)
    print(json.dumps(build_repo_map(root, files), indent=2))
