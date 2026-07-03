"""
Design System Analyzer Agent (Stage 1).

Heuristic extraction of design tokens, components, and layout patterns from a
design-system export (zip or directory). Handles a few common token formats:
- CSS custom properties (--color-primary: #...)
- JSON token files (tokens.json / theme.json style: {"color": {"primary": "#..."}})
- Tailwind-style config (tailwind.config.js theme.extend)
"""

from __future__ import annotations
import os
import re
import json
import zipfile
import tempfile
from pathlib import Path
from typing import List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import DesignSystemContext, DesignToken, DesignComponent

CODE_EXTS = {".tsx", ".ts", ".jsx", ".js"}
IGNORE_DIRS = {"node_modules", ".git", "dist", "build", "__pycache__"}

TOKEN_CATEGORY_HINTS = [
    ("color", "color"), ("colour", "color"),
    ("space", "spacing"), ("spacing", "spacing"), ("gap", "spacing"),
    ("font", "typography"), ("text", "typography"), ("type", "typography"),
    ("radius", "radius"), ("round", "radius"),
    ("shadow", "shadow"), ("elevation", "shadow"),
]


def _categorize(name: str, file_hint: str = "") -> str:
    n = name.lower()
    for hint, cat in TOKEN_CATEGORY_HINTS:
        if hint in n:
            return cat
    # Fall back to the source filename — brand design systems often name
    # tokens after the brand (--oa-orange) rather than the category, but
    # file it under tokens/colors.css / spacing.css / typography.css etc.
    fn = file_hint.lower()
    for hint, cat in TOKEN_CATEGORY_HINTS:
        if hint in fn:
            return cat
    return "other"


def _maybe_extract(path: str) -> str:
    if os.path.isdir(path):
        return path
    if zipfile.is_zipfile(path):
        out_dir = tempfile.mkdtemp(prefix="ds_extract_")
        with zipfile.ZipFile(path) as z:
            z.extractall(out_dir)
        return out_dir
    raise ValueError(f"{path} is neither a directory nor a valid zip archive")


def _walk_files(root: str) -> List[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".")]
        for fn in filenames:
            files.append(os.path.join(dirpath, fn))
    return files


def _extract_css_tokens(content: str, rel: str) -> List[DesignToken]:
    tokens = []
    for m in re.finditer(r"--([a-zA-Z0-9-]+)\s*:\s*([^;]+);", content):
        name, value = m.group(1).strip(), m.group(2).strip()
        tokens.append(DesignToken(name=f"--{name}", value=value, category=_categorize(name, rel)))
    return tokens


def _flatten_json_tokens(obj, prefix="") -> List[DesignToken]:
    tokens = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            new_prefix = f"{prefix}.{k}" if prefix else k
            if isinstance(v, (dict,)):
                tokens.extend(_flatten_json_tokens(v, new_prefix))
            elif isinstance(v, (str, int, float)):
                tokens.append(DesignToken(name=new_prefix, value=str(v), category=_categorize(new_prefix)))
    return tokens


def _extract_json_tokens(path: str) -> List[DesignToken]:
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return []
    return _flatten_json_tokens(data)


def _extract_components(root: str, files: List[str]) -> List[DesignComponent]:
    components = []
    for f in files:
        if Path(f).suffix not in CODE_EXTS:
            continue
        if f.endswith(".d.ts"):
            continue  # type-declaration companions are handled via manifest enrichment
        rel = os.path.relpath(f, root).replace(os.sep, "/")
        try:
            with open(f, errors="ignore") as fh:
                content = fh.read()
        except Exception:
            continue

        name = Path(f).stem
        if not re.search(r"export\s+(default\s+)?(function|const|class)", content):
            continue

        variant_match = re.search(r"variant[s]?\s*[:=]\s*\{?\[?([^}\];\n]{0,200})", content, re.I)
        variants = []
        if variant_match:
            variants = [v.strip(" '\"") for v in re.split(r"[,:]", variant_match.group(1)) if v.strip(" '\"")][:8]

        props_match = re.search(r"(?:interface|type)\s+\w*Props\w*\s*=?\s*{([^}]*)}", content, re.S)
        props = []
        if props_match:
            props = [p.strip().split(":")[0].strip("?") for p in props_match.group(1).split("\n") if p.strip()]

        components.append(DesignComponent(name=name, file=rel, variants=variants, props=props))
    return components


def _read_text(path: str) -> str:
    try:
        with open(path, errors="ignore") as fh:
            return fh.read()
    except Exception:
        return ""


def _enrich_from_dts(dts_content: str) -> tuple[List[str], List[str]]:
    """Pull variants (union types) and props (interface fields) out of a .d.ts companion file."""
    variants: List[str] = []
    for m in re.finditer(r"export\s+type\s+\w*(?:Variant|Size|Kind)\w*\s*=\s*([^;]+);", dts_content):
        opts = re.findall(r"'([^']+)'", m.group(1))
        for o in opts:
            if o not in variants:
                variants.append(o)

    props: List[str] = []
    iface_m = re.search(r"interface\s+\w*Props\w*[^{]*\{([^}]*)\}", dts_content, re.S)
    if iface_m:
        for line in iface_m.group(1).split("\n"):
            line = line.strip()
            if not line or line.startswith("/*") or line.startswith("*") or line.startswith("//"):
                continue
            prop_m = re.match(r"([A-Za-z0-9_]+)\??\s*:\s*(.*)", line)
            if not prop_m:
                continue
            props.append(prop_m.group(1))
            # Inline union types on variant-like fields, e.g. `variant?: 'a' | 'b' | 'c';`
            if not variants and re.match(r"(variant|size|kind|tone|status)s?$", prop_m.group(1), re.I):
                opts = re.findall(r"'([^']+)'", prop_m.group(2))
                for o in opts:
                    if o not in variants:
                        variants.append(o)
    return variants[:12], props


def _description_from_prompt_md(md_content: str) -> str:
    if not md_content:
        return ""
    # First non-empty line, stripped of markdown bold/emphasis markers.
    for line in md_content.splitlines():
        line = line.strip()
        if line:
            return re.sub(r"\*+", "", line).strip()
    return ""


def _load_manifest_components(root: str) -> Optional[List[DesignComponent]]:
    """
    If the export includes a manifest file (e.g. `_ds_manifest.json`, produced
    by design-system tooling like the Occams Advisory DS bundle), prefer it as
    the authoritative component list and enrich each entry with its sibling
    `.d.ts` (variants/props) and `.prompt.md` (description) files instead of
    relying on regex-scanning the .jsx/.tsx source alone.
    """
    manifest_path = None
    for f in os.listdir(root):
        if f.endswith("_manifest.json") or f == "manifest.json":
            manifest_path = os.path.join(root, f)
            break
    if not manifest_path:
        return None

    try:
        with open(manifest_path) as fh:
            manifest = json.load(fh)
    except Exception:
        return None

    raw_components = manifest.get("components")
    if not isinstance(raw_components, list) or not raw_components:
        return None

    components = []
    for entry in raw_components:
        name = entry.get("name", "")
        source_path = entry.get("sourcePath", "")
        if not name or not source_path:
            continue

        abs_source = os.path.join(root, source_path)
        jsx_content = _read_text(abs_source)

        base, _ = os.path.splitext(source_path)
        # .jsx/.tsx components are commonly paired with a `Name.d.ts` type
        # declaration and a `Name.prompt.md` usage doc in the same folder.
        dts_content = _read_text(os.path.join(root, base + ".d.ts"))
        prompt_md_content = _read_text(os.path.join(root, base + ".prompt.md"))

        dts_variants, dts_props = _enrich_from_dts(dts_content) if dts_content else ([], [])
        variants = dts_variants

        description = _description_from_prompt_md(prompt_md_content)
        if not description and jsx_content:
            doc_m = re.search(r"/\*\*(.*?)\*/", jsx_content, re.S)
            if doc_m:
                description = _normalize_doc_comment(doc_m.group(1))

        components.append(DesignComponent(
            name=name,
            file=source_path,
            variants=variants,
            props=dts_props,
            description=description,
        ))
    return components or None


def _normalize_doc_comment(comment: str) -> str:
    lines = [re.sub(r"^\s*\*\s?", "", l).strip() for l in comment.splitlines()]
    lines = [l for l in lines if l]
    return " ".join(lines)[:240]


def _extract_typography(all_tokens: List[DesignToken]) -> dict:
    typ = {}
    for t in all_tokens:
        if t.category == "typography":
            typ[t.name] = t.value
    return typ


def _resolve_stylesheet(root: str, max_chars: int = 60000) -> str:
    """Build the global stylesheet the app actually ships.

    Prefers a top-level `styles.css` entry point and inlines its `@import`
    targets (the token files); otherwise concatenates any `tokens/*.css` in a
    sensible cascade order. This is the do-not-change global layer.
    """
    root_p = Path(root)
    order = ["fonts", "colors", "typography", "spacing", "radii", "shadows", "base"]

    def _read(p: Path) -> str:
        try:
            return p.read_text(errors="ignore")
        except Exception:
            return ""

    chunks: List[str] = []

    entry = root_p / "styles.css"
    if entry.exists():
        entry_css = _read(entry)
        # Inline each @import url('./tokens/x.css') in declaration order.
        imported = False
        for m in re.finditer(r"@import\s+url\(\s*['\"]?([^'\")]+)['\"]?\s*\)\s*;", entry_css):
            imported = True
            target = (root_p / m.group(1).lstrip("./")).resolve()
            if not target.exists():
                # try relative to entry's dir
                target = (entry.parent / m.group(1)).resolve()
            css = _read(target)
            if css:
                chunks.append(f"/* --- {m.group(1)} --- */\n{css}")
        # Any non-import CSS in the entry file itself.
        residual = re.sub(r"@import[^;]+;", "", entry_css).strip()
        if residual and not residual.startswith("/*"):
            chunks.append(residual)
        if not imported and entry_css.strip():
            chunks.append(entry_css)

    if not chunks:
        # Fallback: concatenate tokens/*.css in cascade order, then any others.
        tokens_dir = root_p / "tokens"
        if tokens_dir.is_dir():
            picked = set()
            for name in order:
                f = tokens_dir / f"{name}.css"
                if f.exists():
                    chunks.append(f"/* --- tokens/{name}.css --- */\n{_read(f)}")
                    picked.add(f.name)
            for f in sorted(tokens_dir.glob("*.css")):
                if f.name not in picked:
                    chunks.append(f"/* --- tokens/{f.name} --- */\n{_read(f)}")

    out = "\n\n".join(c for c in chunks if c.strip())
    return out[:max_chars]


def _capture_examples(root: str, max_examples: int = 8, max_chars: int = 12000) -> List["ExamplePage"]:
    """Capture ALL real example pages/screens from the design system, each with
    its manifest metadata, so Stage 4 can retrieve the most RELEVANT one for the
    page being built (instead of always using the first). Fully DS-agnostic: it
    reads whatever the imported manifest/kits expose."""
    from schemas.models import ExamplePage
    root_p = Path(root)

    manifest = None
    for f in os.listdir(root):
        if f.endswith("_manifest.json") or f == "manifest.json":
            try:
                manifest = json.loads((root_p / f).read_text())
            except Exception:
                manifest = None
            break

    examples: List[ExamplePage] = []
    seen_paths = set()

    def _add(path_str: str, name: str, section: str, subtitle: str, kind: str):
        if not path_str:
            return
        p = (root_p / path_str)
        rp = str(p)
        if rp in seen_paths:
            return
        try:
            if p.exists() and p.suffix.lower() in (".html", ".htm"):
                html = p.read_text(errors="ignore")[:max_chars]
                if html.strip():
                    examples.append(ExamplePage(
                        name=name or Path(path_str).stem, section=section or "",
                        subtitle=subtitle or "", kind=kind or "screen",
                        path=path_str, html=html))
                    seen_paths.add(rp)
        except Exception:
            pass

    if manifest:
        # Full app screens first (most useful as composition references).
        for sp in manifest.get("startingPoints", []) or []:
            if sp.get("kind") == "screen":
                _add(sp.get("previewPath") or sp.get("path"), sp.get("name", ""),
                     sp.get("section", ""), sp.get("subtitle", ""), "screen")
        # Then any manifest cards that point at HTML kits/screens.
        for card in manifest.get("cards", []) or []:
            _add(card.get("path"), card.get("name", ""), card.get("group", ""),
                 card.get("subtitle", ""), "card")

    # Finally, any ui_kits/**/index.html not already captured.
    for p in sorted(root_p.glob("ui_kits/**/index.html")):
        rel = str(p.relative_to(root_p))
        _add(rel, p.parent.name, "ui_kit", "", "kit")

    return examples[:max_examples]


def _capture_component_sources(root: str, components: List[DesignComponent],
                               max_chars_each: int = 5000) -> None:
    """Read each component's real implementation into its `source` field."""
    root_p = Path(root)
    for comp in components:
        if not comp.file:
            continue
        p = root_p / comp.file
        try:
            if p.exists():
                comp.source = p.read_text(errors="ignore")[:max_chars_each]
        except Exception:
            continue


def _extract_layout_patterns(files: List[str], root: str) -> List[str]:
    patterns = set()
    for f in files:
        rel = os.path.relpath(f, root).replace(os.sep, "/").lower()
        for kw in ("grid", "stack", "container", "sidebar", "navbar", "header", "footer",
                   "modal", "drawer", "card", "table", "form", "tabs"):
            if kw in rel:
                patterns.add(kw)
    return sorted(patterns)


def analyze_design_system(path: str) -> DesignSystemContext:
    root = _maybe_extract(path)
    files = _walk_files(root)

    tokens: List[DesignToken] = []
    for f in files:
        ext = Path(f).suffix.lower()
        if ext == ".css":
            try:
                with open(f, errors="ignore") as fh:
                    tokens.extend(_extract_css_tokens(fh.read(), os.path.relpath(f, root).replace(os.sep, "/")))
            except Exception:
                pass
        elif ext == ".json" and re.search(r"token|theme", os.path.basename(f), re.I):
            tokens.extend(_extract_json_tokens(f))

    components = _load_manifest_components(root) or _extract_components(root, files)
    typography = _extract_typography(tokens)
    layout_patterns = _extract_layout_patterns(files, root)

    # Capture the GLOBAL do-not-change layer verbatim so downstream stages can
    # reproduce the real look instead of guessing from token names alone.
    stylesheet = _resolve_stylesheet(root)
    examples = _capture_examples(root)
    example_html = examples[0].html if examples else ""
    _capture_component_sources(root, components)

    notes = []
    if not files:
        notes.append("Design system directory was empty or unreadable.")
    if not tokens:
        notes.append("No design tokens found — looked for *.css custom properties and *token*/*theme*.json files.")
    if not components:
        notes.append("No component source files detected under typical naming patterns.")
    elif any(c.description for c in components):
        notes.append("Component list loaded from design-system manifest, enriched with .d.ts/.prompt.md metadata.")

    if stylesheet:
        notes.append(f"Captured global stylesheet ({len(stylesheet)} chars) for verbatim reuse.")
    if any(c.source for c in components):
        notes.append("Captured real component source for faithful reproduction.")
    if examples:
        notes.append(f"Captured {len(examples)} example page(s) for relevance-based retrieval.")

    return DesignSystemContext(
        root=root,
        tokens=tokens,
        components=components,
        typography=typography,
        layout_patterns=layout_patterns,
        accessibility_rules=[],  # left for a future pass (e.g. scanning for aria- attrs / a11y lint config)
        notes=notes,
        stylesheet=stylesheet,
        example_html=example_html,
        examples=examples,
    )


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("path")
    args = p.parse_args()
    ctx = analyze_design_system(args.path)
    print(json.dumps(ctx.to_dict(), indent=2))
