"""
Stage 4 (JSX mode) — Design-System-faithful React component generator.

Scope (per product decision): produce ONE real React page component that is
built out of the uploaded design system's ACTUAL components (the primitives in
`_ds_manifest.json` + the Connect 360 shell kit), styled only with design tokens,
using MOCK data. No backend/API wiring and no integration into the host codebase.

Two artifacts are written to <out_dir>/preview/:
  • page.jsx      — the clean, deliverable React component (real ES imports).
  • index.html    — a BUILD-FREE preview harness that renders the component inside
                    the real app shell (Sidebar + TopBar) using the design
                    system's own precompiled browser bundle (`_ds_bundle.js`).

How the preview renders with no build step:
  The design system ships `_ds_bundle.js`, a precompiled UMD-style bundle that
  exposes every component on `window.<namespace>` plus the Connect 360 shell on
  `window.Connect360`. We copy that bundle + the token stylesheet next to the
  harness, load React + @babel/standalone from CDN, strip the component's ES
  imports (replacing them with destructures from those globals), and mount it.
  This keeps `page.jsx` clean for humans while still rendering instantly.
"""

from __future__ import annotations
import json
import os
import re
import shutil
import zipfile
import tempfile
from pathlib import Path
from typing import Dict, Any, List, Optional, Set

import sys
sys.path.append(str(Path(__file__).resolve().parents[0]))
from schemas.models import ModuleSpec, CoverageReport, ContextBundle, VERDICT_DIRECT, VERDICT_ADAPTER
# Reuse the LLM plumbing already used by the HTML generator.
from stage4_html_generator import _resolve_llm, _call_llm
from app_shell import resolve_active_group
from section_tags import build_patch_block, apply_partial_merge, section_tag_instructions
from agentic_repair import repair_with_lint, agentic_enabled
from vision_edit import vision_prompt_block, flatten_for_openai, flatten_for_anthropic
from api_field_contract import build_api_ui_contract_block
from repo_component_inventory import (
    repo_inventory_enabled, build_component_inventory, suggest_page_path,
    pick_reference_page_source, format_allowlist_prompt, inventory_to_dict,
)
from repo_preview_runtime import build_repo_preview_block, preview_component_names
from jsx_component_enforcer import (
    enforce_component_policy, analyze_violations, format_repair_prompt,
    extract_used_components,
)

from dataclasses import asdict, is_dataclass


def asdict_or_dict(x):
    """Serialize a dataclass (rich-spec sub-object) or pass through a plain dict."""
    return asdict(x) if is_dataclass(x) else dict(x)


# ---------------------------------------------------------------------------
# Design-system runtime resolution (extracted folder, or re-extract the zip)
# ---------------------------------------------------------------------------

def _resolve_ds_root(bundle: ContextBundle, design_system_path: Optional[str]) -> Optional[str]:
    """Find the extracted design-system folder.

    Prefers the path Stage 1 already extracted (`design_system.root`); if that
    temp dir is gone (e.g. server restarted between ingest and generate), falls
    back to re-extracting the original zip at `design_system_path`.
    """
    root = getattr(bundle.design_system, "root", "") or ""
    if root and os.path.isdir(root) and _has_manifest(root):
        return root
    if design_system_path:
        if os.path.isdir(design_system_path) and _has_manifest(design_system_path):
            return design_system_path
        if os.path.isfile(design_system_path) and zipfile.is_zipfile(design_system_path):
            out = tempfile.mkdtemp(prefix="ds_jsx_")
            with zipfile.ZipFile(design_system_path) as z:
                z.extractall(out)
            return _descend_to_manifest(out)
    if root and os.path.isdir(root):
        return root  # last resort even without manifest
    return None


def _has_manifest(root: str) -> bool:
    return any(f.endswith("_manifest.json") or f == "manifest.json"
               for f in os.listdir(root)) if os.path.isdir(root) else False


def _descend_to_manifest(root: str) -> str:
    """A zip may wrap everything in a single top folder — descend to it."""
    if _has_manifest(root):
        return root
    entries = [os.path.join(root, e) for e in os.listdir(root)]
    dirs = [e for e in entries if os.path.isdir(e)]
    if len(dirs) == 1 and _has_manifest(dirs[0]):
        return dirs[0]
    for d in dirs:
        if _has_manifest(d):
            return d
    return root


def _read_manifest(ds_root: str) -> Dict[str, Any]:
    for f in os.listdir(ds_root):
        if f.endswith("_manifest.json") or f == "manifest.json":
            try:
                return json.loads((Path(ds_root) / f).read_text())
            except Exception:
                return {}
    return {}


# ---------------------------------------------------------------------------
# Component documentation (for the prompt)
# ---------------------------------------------------------------------------

def _component_docs(ds_root: str, manifest: Dict[str, Any], cap: int = 14000) -> str:
    """Concatenate each component's `.prompt.md` (usage + JSX examples)."""
    parts: List[str] = []
    total = 0
    for c in manifest.get("components", []) or []:
        name = c.get("name")
        src = c.get("sourcePath", "")
        if not name or not src:
            continue
        doc_path = Path(ds_root) / re.sub(r"\.(jsx|tsx|js)$", ".prompt.md", src)
        doc = ""
        if doc_path.exists():
            try:
                doc = doc_path.read_text().strip()
            except Exception:
                doc = ""
        block = f"### {name}\n{doc or '(no usage doc provided)'}\n"
        if total + len(block) > cap:
            break
        parts.append(block)
        total += len(block)
    return "\n".join(parts)


def _component_names(manifest: Dict[str, Any]) -> List[str]:
    return [c.get("name") for c in manifest.get("components", []) or [] if c.get("name")]


# The Connect 360 shell-kit API (transcribed from ui_kits/connect-360/Connect360.jsx).
# These are exposed on window.Connect360 by the bundle.
SHELL_KIT_CHEATSHEET = """\
The design system also ships a "shell kit" of page-level components (already in
scope for you — import them from '@design-system/shell'). Use these to build the
page body so it matches the product's report pages exactly:

- PageHeader — the blue gradient page banner.
    <PageHeader icon="file-text" title="Lead Engagement Analytics"
                tabs={['Call Logs','Email Logs']} activeTab={tab} onTab={setTab}
                action="Export" />
- Toolbar — the search + date-range + export row.
    <Toolbar placeholder="Search leads…" dateLabel="Select date range"
             exports={['CSV','Excel','PDF']} manageColumns />
- DataTable — the dense, blue-headed report table.
    columns: [{ key, label, right?, sort?, wrap? }]
    rows:    array of row objects
    renderCell(col, row) => ReactNode   // return cell content per column
    <DataTable columns={COLS} rows={ROWS} renderCell={renderCell} />
- Pagination — <Pagination count={128} label="records" />
- pill(text, kind) — a status pill; kind ∈ blue | sky | green | amber | na | unpaid | paidsoft
- StageCell — <StageCell badge="Won" kind="green" sub="Closed" />

Prefer these shell-kit components + the primitives below over hand-rolled divs.
"""


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a senior React engineer on the team that built the host product. You are
adding ONE new page as a React component that is visually and structurally
INDISTINGUISHABLE from the app's existing pages. You are NOT designing something
new — you compose the product's EXISTING design-system components.

HARD RULES:
1. Output ONE self-contained React component file. It MUST define a component
   named `Page` and `export default Page`. Helper components/data may be defined
   above it in the same file.
2. Build the UI ONLY from the provided design-system components (the primitives
   listed in the user message) and the shell-kit components (PageHeader, Toolbar,
   DataTable, Pagination, pill, StageCell). DO NOT invent components, and DO NOT
   hand-roll a <button>/<span> when a component (Button/Badge/StatusPill/…)
   exists. DO NOT import third-party UI libraries (no reactstrap, MUI, antd).
3. Imports: put clean single-line ES imports at the TOP:
     import React, { useState, useMemo } from 'react';
     import { Button, Badge, StatCard, StatusPill, Input, Avatar, Tag, MetricTile, KeyValueRow, Card } from '@design-system';
     import { PageHeader, Toolbar, DataTable, Pagination, pill, StageCell } from '@design-system/shell';
   Import ONLY the names you actually use. (A preview layer rewrites these to the
   design system's real module — keep them clean and conventional.)
4. Styling: components style themselves. For layout wrappers only, use inline
   style with CSS variables (e.g. style={{ display:'grid', gap:'var(--space-6)' }}).
   NEVER hardcode brand colors, radii, shadows, or fonts — use var(--token) or a
   component.
5. DATA: use realistic MOCK data defined as literals in the file — AT LEAST 12
   distinct table rows. NO fetch/axios/API calls (backend is out of scope). It is
   fine to include loading/empty/error UI driven by local useState, but default
   the state to "loaded with data" so the preview shows the populated page.
6. Interactions are client-side via React state: row click → populate a detail
   panel, tab switching, and a working search/status filter over the mock rows.
7. Wrap EVERY spec section in stable markers using its `id`:
   {/* SECTION: <section-id> */}
   ...section JSX...
   {/* END SECTION: <section-id> */}
   Wrap PageHeader/Toolbar in {/* SECTION: page-chrome */} if they are outside
   named spec sections.

Respond with ONLY the raw JSX/JavaScript for the file. No markdown fences, no
prose, no explanation.
"""

REPO_SYSTEM_PROMPT = """\
You are a senior React engineer adding ONE new page to an EXISTING codebase.

HARD RULES:
1. Output ONE file with `export default function Page` (or `export default Page`).
2. Use ONLY React components from the REPO ALLOW-LIST in the user message.
   - If no allow-listed component fits, use plain HTML (<div>, <button>, <span>).
   - NEVER invent component names. NEVER import MUI, antd, reactstrap, or @design-system.
3. Do NOT render app shell chrome (Sidebar, TopBar, Layout, Navbar) — the layout
   wraps your Page automatically. Page returns BODY content only.
4. Put imports at the top (they will be rewritten to real paths — use correct names).
5. MOCK data only — at least 12 realistic rows. No fetch/axios.
6. Section markers: {/* SECTION: <id> */} ... {/* END SECTION: <id> */}

Respond with ONLY raw JSX/JS — no markdown fences.
"""

MAX_REPO_REPAIR = int(os.environ.get("MODGEN_REPO_REPAIR", "2"))


def _clarification_block(clar: Dict[str, Any], api_faithful: bool = False) -> str:
    if not clar and not api_faithful:
        return ""
    module = clar.get("target_module") or ""
    ref = clar.get("reference_page") or ""
    depth = clar.get("functional_depth") or "functional"
    rules = (clar.get("module_rules") or "").strip()
    lines = ["HUMAN CLARIFICATIONS (obey exactly):"]
    if api_faithful:
        lines.append(
            "- API-FAITHFUL MODE: every visible column/input MUST use field names from "
            "the API contract below. Mock rows must use those exact keys."
        )
    else:
        lines.append("- Backend/API wiring is OUT OF SCOPE — use mock data only.")
    if module:
        lines.append(f"- This page belongs to the '{module}' module; match that module's page layout and UX.")
    if ref:
        lines.append(f"- Mirror the structure and visual language of the existing page '{ref}'.")
    if depth == "functional":
        lines.append("- Interactions must work client-side (search, filters, tab switch, row select).")
    else:
        lines.append("- Focus on the UI; interactions may be visual only.")
    if rules:
        lines.append(f"- Module-specific rules: {rules}")
    return "\n".join(lines)


def _regenerate_block(feedback: Optional[str], variation: bool) -> str:
    if not feedback and not variation:
        return ""
    lines = ["REGENERATION REQUEST:"]
    if feedback:
        lines.append(f"- The user was not satisfied. Feedback: {feedback}")
        lines.append("- Address this feedback directly.")
    else:
        lines.append("- Produce a noticeably different, improved layout while keeping design-system fidelity.")
    return "\n".join(lines)


def _page_type_block(spec: ModuleSpec) -> str:
    """Structural guardrails that depend on WHAT KIND of page this is — the fix
    for cloning a list-report's chrome onto a detail tab. Design-system agnostic."""
    pt = (spec.page_type or "").strip().lower()
    if pt == "entity-detail-tab":
        ent = spec.parent_entity or "the parent record"
        return (
            "PAGE-TYPE RULES — this is an ENTITY-DETAIL-TAB (a tab inside "
            f"{ent}'s detail view), NOT a standalone report:\n"
            f"- Open with {ent}'s detail context + a row of that record's SIBLING TABS "
            "(the parent entity's existing tabs), with THIS tab active.\n"
            "- DO NOT render a list-report toolbar: no date-range picker, no "
            "'Manage Columns', no CSV/Excel/PDF export bar. Those belong to list "
            "reports, not a detail tab.\n"
            "- Render EXACTLY ONE search input for this tab's content, and ONE "
            "filter row. Never render two search boxes or two toolbars.\n"
        )
    if pt == "dashboard":
        return ("PAGE-TYPE RULES — this is a DASHBOARD: lead with summary tiles and "
                "visualizations; a filter row is fine; avoid a heavy data-export toolbar "
                "unless the requirements ask for it.\n")
    if pt == "form" or pt == "wizard":
        return ("PAGE-TYPE RULES — this is a FORM/WIZARD: center a single focused form; "
                "no data-report toolbar, no table unless the requirements ask for one.\n")
    return ""


def _patch_block(
    prior_code: Optional[str],
    feedback: Optional[str],
    spec_sections: Optional[List[Any]] = None,
    llm_stage: str = "generator",
) -> str:
    return build_patch_block(
        prior_code, feedback, spec_sections, llm_stage=llm_stage, char_limit=14000
    )


def _build_user_prompt(spec: ModuleSpec, coverage: CoverageReport, bundle: ContextBundle,
                       ds_root: str, manifest: Dict[str, Any],
                       clarification: Optional[Dict[str, Any]],
                       feedback: Optional[str], variation: bool,
                       prior_code: Optional[str] = None,
                       llm_stage: str = "generator",
                       vision_block: str = "",
                       api_contract_block: str = "",
                       repo_allowlist_block: str = "",
                       repo_reference_block: str = "") -> str:
    # Wired vs mock (informational only — no live calls are made).
    allowed, mocked = [], []
    for m in coverage.mappings:
        entry = {"section": m.ui_section_id, "entity": m.entity, "field": m.field,
                 "endpoint": m.matched_endpoint_id or m.source_endpoint, "verdict": m.verdict}
        (allowed if m.verdict in (VERDICT_DIRECT, VERDICT_ADAPTER) else mocked).append(entry)

    sections_info = [{
        "id": s.id, "name": s.name, "description": s.description,
        "design_components": s.design_components, "states": s.states,
        "layout": s.layout, "grouping": s.grouping,
        "fields": [asdict_or_dict(f) for f in s.fields],
        "interactions": [asdict_or_dict(i) for i in s.interactions],
        "filters": [asdict_or_dict(fl) for fl in s.filters],
        "summary_metrics": [asdict_or_dict(m) for m in s.summary_metrics],
    } for s in spec.sections]

    spec_payload = {
        "module_name": spec.module_name,
        "description": spec.description,
        "page_type": spec.page_type,
        "parent_entity": spec.parent_entity,
        "route": spec.routes[0].path if spec.routes else "/module",
        "sections": sections_info,
        "business_rules": spec.business_rules,
        "permissions": spec.permissions,
        "data_points": {"prefer_these_fields": allowed, "also_mock": mocked},
    }

    docs = _component_docs(ds_root, manifest)
    names = _component_names(manifest)
    clar_block = _clarification_block(clarification or {}, api_faithful=bool(api_contract_block))
    regen_block = _regenerate_block(feedback, variation)
    page_type_block = _page_type_block(spec)
    patch_block = _patch_block(
        prior_code, feedback, spec.sections, llm_stage=llm_stage
    )
    section_ids = [s.id for s in spec.sections]
    tag_block = section_tag_instructions("jsx", section_ids) if not prior_code else ""

    # Most-relevant example page for THIS spec — a STRUCTURE reference only.
    from example_retriever import select_examples
    _picks = select_examples(spec, bundle, k=1)
    example_ref = ""
    if _picks and _picks[0].html:
        example_ref = (
            f"=== STRUCTURE REFERENCE — nearest existing screen: '{_picks[0].name}' ===\n"
            "Study its overall composition (header, toolbar, groups/sections, density)\n"
            "as guidance for a page of this TYPE. Do NOT translate its markup verbatim\n"
            "and do NOT copy its columns/tabs/statuses/data — build from the spec.\n"
            f"{_picks[0].html[:5000]}\n"
        )

    raw_req = (spec.raw_requirements or "").strip()
    raw_block = ""
    if raw_req:
        raw_block = (
            "=== ORIGINAL REQUIREMENTS (authoritative — satisfy EVERY point) ===\n"
            f"{raw_req}\n\n"
            "The structured spec below is a planning aid derived from these\n"
            "requirements. If anything is missing from the spec, the requirements\n"
            "above win. Do not drop any requested action, filter, grouping, state,\n"
            "or rule just because the spec under-specifies it.\n"
        )

    repo_mode = bool(repo_allowlist_block)
    if repo_mode:
        ds_block = ""
        if not repo_reference_block and example_ref:
            ds_block = example_ref
    else:
        ds_block = f"""=== DESIGN-SYSTEM PRIMITIVES available (import from '@design-system') ===
Component names: {", ".join(names)}

Usage docs (authoritative — follow these props/variants):
{docs}

=== SHELL KIT (import from '@design-system/shell') ===
{SHELL_KIT_CHEATSHEET}

{example_ref}"""

    assembly_repo = """Assembly (REPO mode):
1. `Page` returns BODY only — no Sidebar/TopBar/Layout (provided by app shell).
2. Use ONLY allow-listed repo components; plain HTML if nothing fits.
3. Mirror the reference page's structure and reuse patterns from its imports.
4. Mock data with realistic domain values; section `fields` are columns/inputs.
5. Implement interactions client-side via useState."""

    assembly_ds = """Assembly:
1. `Page` returns the page BODY only (do NOT render a Sidebar/TopBar/logo/logout —
   the app shell is provided around your component automatically). Start the body
   with <PageHeader …/>. Obey the PAGE-TYPE RULES above: an entity-detail-tab
   opens with the parent record's context + sibling tabs and has NO report/export
   toolbar and EXACTLY ONE search box.
2. Honor the spec's INTENT, not just its components:
   • Render every section using its `layout` (grouped-list ⇒ visibly separated
     groups per `grouping`; table ⇒ <DataTable>; board/cards/detail/timeline likewise).
   • Implement every `interactions` action as a real control (button/menu) that
     performs its `result` via useState, collecting its `inputs` (e.g. a modal),
     and respecting its `guard` (disable/hide when the guard fails).
   • Render every `filters` control (wired client-side) and every `summary_metrics`
     tile (via <StatCard>/<MetricTile>), and use the section `fields` as the columns.
   • Reflect `business_rules` and `permissions` in behavior (e.g. never destroy
     records a rule says to keep; gate actions a permission restricts).
3. Mock data MUST reflect the described domain (real-sounding names/dates/values
   for THIS product), never generic placeholders like "John Doe", "Jane Smith",
   "example.com", "lorem", or 2023 dates. Provide enough rows to populate every
   group/section meaningfully.
4. Use the brand ACTION color token (e.g. --cta) for the primary action button
   (e.g. "Add Task") — do NOT make the primary CTA blue.
5. Status/priority vocabularies, tabs, and columns come from the REQUIREMENTS —
   never copy them from the structure-reference screen of a different feature."""

    return f"""\
Build the new page as a React component, indistinguishable from the app's pages.

{raw_block}
{clar_block}

{page_type_block}
{regen_block}

{patch_block}
{vision_block}
{api_contract_block}
{repo_allowlist_block}
{repo_reference_block}
{tag_block}
{ds_block}
=== PAGE TO BUILD (spec) ===
{json.dumps(spec_payload, indent=2)}

{assembly_repo if repo_mode else assembly_ds}

Output: raw JSX only, no markdown.
"""


# ---------------------------------------------------------------------------
# Preview transform: clean ES-import component -> runnable-in-browser code
# ---------------------------------------------------------------------------

def _to_preview_code(code: str) -> str:
    """Strip ES imports and default/named exports so the component can run under
    Babel-standalone against the design system's window globals (which the
    harness destructures in a preamble)."""
    # Remove multi-line `import { … } from '…';`
    code = re.sub(r"^\s*import\s*\{[^}]*\}\s*from\s*['\"][^'\"]+['\"];?\s*$",
                  "", code, flags=re.M | re.S)
    # Remove single-line imports (default/namespace/side-effect)
    code = re.sub(r"^\s*import\s+[^\n;]*?from\s*['\"][^'\"]+['\"];?\s*$", "", code, flags=re.M)
    code = re.sub(r"^\s*import\s+['\"][^'\"]+['\"];?\s*$", "", code, flags=re.M)
    # Normalize exports
    code = re.sub(r"export\s+default\s+function\s+Page", "function Page", code)
    code = re.sub(r"export\s+default\s+class\s+Page", "class Page", code)
    code = re.sub(r"export\s+default\s+Page\s*;?", "", code)
    code = re.sub(r"export\s+default\s+", "const Page = ", code)
    # Strip any remaining named `export ` keywords, keep the declaration.
    code = re.sub(r"^\s*export\s+(?=(const|function|class|let|var)\b)", "", code, flags=re.M)
    return code.strip()


def _has_page_component(preview_code: str) -> bool:
    return bool(re.search(r"\b(function|class|const)\s+Page\b", preview_code))


# ---------------------------------------------------------------------------
# Runtime copy + harness
# ---------------------------------------------------------------------------

def _resolve_shell_dir(ds_root: str, manifest: Dict[str, Any]) -> Optional[str]:
    """Locate the shell-kit folder (the one holding the Sidebar/TopBar source).

    Prefers a manifest `startingPoint` of kind 'screen' that looks like the app
    shell (name/section/subtitle mentions shell/portal/app/connect/CRM). The
    shell's JSX source (icons + shell components) is loaded in the harness the
    same way the design system's own preview does — because the precompiled
    bundle captures `window.OccIcon` too early, its shell components render a
    broken (undefined) icon element.
    """
    screens = [sp for sp in (manifest.get("startingPoints", []) or [])
               if sp.get("kind") == "screen" and sp.get("path")]

    def looks_like_shell(sp: Dict[str, Any]) -> bool:
        s = f"{sp.get('name','')} {sp.get('section','')} {sp.get('subtitle','')}".lower()
        return any(k in s for k in ("shell", "portal", "app", "connect", "360", "crm", "dashboard"))

    screens.sort(key=lambda sp: (not looks_like_shell(sp),))
    for sp in screens:
        d = (Path(ds_root) / sp["path"]).parent
        if d.is_dir() and any(f.endswith(".jsx") for f in os.listdir(d)):
            return str(d)
    return None


def _copy_ds_runtime(ds_root: str, preview_dir: Path, manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Copy the token stylesheet + precompiled bundle + shell-kit source next to
    the harness. Returns the relative hrefs to use."""
    ds_dir = preview_dir / "ds"
    ds_dir.mkdir(parents=True, exist_ok=True)

    styles_entry = manifest.get("stylesEntry", "styles.css")
    bundle_name = manifest.get("bundle", "_ds_bundle.js")

    styles_href = bundle_href = None

    src_styles = Path(ds_root) / styles_entry
    if src_styles.exists():
        shutil.copy(src_styles, ds_dir / "styles.css")
        styles_href = "ds/styles.css"
        # styles.css @imports ./tokens/*.css — copy the tokens folder too.
        src_tokens = Path(ds_root) / "tokens"
        if src_tokens.is_dir():
            shutil.copytree(src_tokens, ds_dir / "tokens", dirs_exist_ok=True)

    src_bundle = Path(ds_root) / bundle_name
    if src_bundle.exists():
        shutil.copy(src_bundle, ds_dir / "_ds_bundle.js")
        bundle_href = "ds/_ds_bundle.js"

    # Shell-kit source (icons first, then the shell components; skip demo "views").
    # We INLINE this into the harness's single Babel script (wrapped in an IIFE)
    # so execution order is guaranteed and its icon component resolves — the
    # precompiled bundle's shell copy captures window.OccIcon too early and breaks.
    shell_src = ""
    shell_dir = _resolve_shell_dir(ds_root, manifest)
    if shell_dir:
        jsx = [f for f in os.listdir(shell_dir)
               if f.endswith(".jsx") and "view" not in f.lower()]
        jsx.sort(key=lambda f: (0 if "icon" in f.lower() else 1, f.lower()))
        chunks = []
        for f in jsx:
            try:
                chunks.append(f"/* ---- {f} ---- */\n" + (Path(shell_dir) / f).read_text())
            except Exception:
                pass
        shell_src = "\n\n".join(chunks)

    return {"styles": styles_href, "bundle": bundle_href, "shell_src": shell_src}


_REACT_CDN = "https://unpkg.com/react@18.3.1/umd/react.production.min.js"
_REACTDOM_CDN = "https://unpkg.com/react-dom@18.3.1/umd/react-dom.production.min.js"
_BABEL_CDN = "https://unpkg.com/@babel/standalone@7.25.6/babel.min.js"


def _build_harness(preview_code: str, namespace: str, names: List[str],
                   active_group: str, title: str,
                   hrefs: Dict[str, Any], repo_src: str = "") -> str:
    styles_link = f'<link rel="stylesheet" href="{hrefs["styles"]}">' if hrefs.get("styles") else ""
    bundle_script = f'<script src="{hrefs["bundle"]}"></script>' if hrefs.get("bundle") else ""

    # Shell-kit source (icons + Sidebar/TopBar/PageHeader/…), inlined inside an
    # IIFE so it runs in order and (re)defines window.OccIcon + window.Connect360
    # correctly — the precompiled bundle's shell copy renders a broken icon.
    shell_src = hrefs.get("shell_src") or ""
    shell_block = f"(function() {{\n{shell_src}\n}})();\n" if shell_src else ""
    repo_block = f"{repo_src}\n" if repo_src else ""

    # Destructure every known primitive from the DS global + the shell kit.
    prim_destructure = ", ".join(names) if names else ""
    prim_line = (f"const {{ {prim_destructure} }} = DS;" if prim_destructure else "")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
{styles_link}
<style>
  html, body {{ height: 100%; }}
  body {{ margin: 0; background: #E9F1F8; font-family: var(--font-sans, system-ui); }}
  #root {{ height: 100vh; }}
  .c3-app {{ display: flex; height: 100vh; overflow: hidden; }}
  .c3-main {{ flex: 1; display: flex; flex-direction: column; min-width: 0; }}
  .c3-scroll {{ flex: 1; overflow: auto; padding: 22px;
    background: linear-gradient(180deg, #E9F1F8 0%, #EFF4F9 100%); }}
  .c3-card {{ background: var(--surface-card, #fff); border-radius: var(--radius-2xl, 16px);
    box-shadow: var(--shadow-md); overflow: hidden; }}
  .c3-err {{ padding: 40px; font-family: var(--font-sans, system-ui); color: var(--text-muted, #6b7280); }}
  ::-webkit-scrollbar {{ width: 10px; height: 10px; }}
  ::-webkit-scrollbar-thumb {{ background: var(--gray-300, #cbd5e1); border-radius: 999px; }}
</style>
</head>
<body>
<div id="root"></div>
<script src="{_REACT_CDN}"></script>
<script src="{_REACTDOM_CDN}"></script>
{bundle_script}
<script src="{_BABEL_CDN}"></script>
<script type="text/babel" data-presets="react">
{shell_block}{repo_block}
const DS = window.{namespace} || {{}};
const C3 = window.Connect360 || {{}};
const {{ useState, useEffect, useMemo, useRef, useCallback }} = React;
{prim_line}
const {{ PageHeader, Toolbar, DataTable, Pagination, pill, StageCell, Sidebar, TopBar }} = C3;

// ---------------- generated page component ----------------
{preview_code}
// ----------------------------------------------------------

class Boundary extends React.Component {{
  constructor(p) {{ super(p); this.state = {{ err: null }}; }}
  static getDerivedStateFromError(err) {{ return {{ err }}; }}
  render() {{
    if (this.state.err) return (
      <div className="c3-err"><h2>This page failed to render</h2>
        <pre>{{String(this.state.err && this.state.err.stack || this.state.err)}}</pre></div>
    );
    return this.props.children;
  }}
}}

function Root() {{
  const NAV = (window.Connect360 && window.Connect360.NAV) || [];
  const g = NAV.find((x) => x.id === "{active_group}") || NAV[0] || {{ id: "{active_group}", children: null }};
  const [sel, setSel] = useState({{ group: g.id, item: g.children ? g.children[0] : null }});
  return (
    <div className="c3-app">
      {{Sidebar && <Sidebar sel={{sel}} setSel={{setSel}} />}}
      <div className="c3-main">
        {{TopBar && <TopBar />}}
        <div className="c3-scroll">
          <div className="c3-card">
            <Boundary><Page /></Boundary>
          </div>
        </div>
      </div>
    </div>
  );
}}
ReactDOM.createRoot(document.getElementById("root")).render(<Root />);
</script>
</body>
</html>"""


def _deliverable_header(spec: ModuleSpec, namespace: str, repo_mode: bool = False) -> str:
    route = spec.routes[0].path if spec.routes else "/module"
    if repo_mode:
        return (
            "/*\n"
            f" * {spec.module_name} — generated React page (repo-native components).\n"
            f" * Route (suggested): {route}\n"
            " *\n"
            " * Imports rebuilt from the repo component inventory. Only allow-listed\n"
            " * components are referenced; unknown tags were neutralized at generation.\n"
            " * Data is MOCK only (no live API calls in preview).\n"
            " */\n"
        )
    return (
        "/*\n"
        f" * {spec.module_name} — generated React page (design-system-faithful).\n"
        f" * Route (suggested): {route}\n"
        " *\n"
        " * Built from the uploaded design system's components. Data is MOCK only\n"
        " * (backend wiring intentionally out of scope). Imports point at the\n"
        " * design system module names ('@design-system' / '@design-system/shell') —\n"
        " * adjust these to your real package paths when integrating.\n"
        " */\n"
    )


def _repair_repo_components(
    code: str,
    violations: Set[str],
    allowlist: Dict[str, Any],
    page_path: str,
    system_prompt: str,
    provider_name: str,
    model: str,
    api_key: str,
    cfg: Any,
) -> str:
    """One LLM repair attempt for component violations."""
    repair_prompt = (
        format_repair_prompt(violations, allowlist)
        + "\n--- CURRENT FILE ---\n"
        + code[:14000]
        + "\n--- END FILE ---\n"
    )
    raw = _call_llm(
        system_prompt, repair_prompt, provider_name, model, api_key,
        cfg=cfg, temperature=0.2, stage="editor",
    )
    return _clean_code_fences(raw)


def _apply_repo_enforcement(
    code: str,
    inventory: Dict[str, Any],
    page_path: str,
    log: List[str],
    *,
    repo_root: Optional[str] = None,
    llm_cfg: Optional[tuple] = None,
    system_prompt: str = REPO_SYSTEM_PROMPT,
) -> str:
    """Verify → bounded repair → neutralize → rebuild imports."""
    out = code
    for attempt in range(MAX_REPO_REPAIR + 1):
        report = analyze_violations(out, inventory)
        if not report.violations:
            if attempt:
                log.append(f"[repo-enforce] clean after repair attempt {attempt}")
            break
        log.append(f"[repo-enforce] violations ({report.summary()})")
        if attempt < MAX_REPO_REPAIR and llm_cfg:
            provider_name, model, api_key, cfg = llm_cfg
            try:
                out = _repair_repo_components(
                    out, report.violations, inventory, page_path,
                    system_prompt, provider_name, model, api_key, cfg,
                )
                continue
            except Exception as e:  # noqa: BLE001
                log.append(f"[repo-enforce] repair LLM failed: {e}")
        out, final = enforce_component_policy(
            out, inventory, page_path, neutralize=True, repo_root=repo_root,
        )
        if final.violations:
            log.append(f"[repo-enforce] neutralized remaining: {final.summary()}")
        else:
            log.append("[repo-enforce] all components resolved after neutralize + import rebuild")
        break
    else:
        out, _ = enforce_component_policy(
            out, inventory, page_path, neutralize=True, repo_root=repo_root,
        )
    # Final pass: rebuild imports (no neutralize if already clean).
    final_report = analyze_violations(out, inventory)
    if not final_report.violations:
        out, _ = enforce_component_policy(
            out, inventory, page_path, neutralize=False, repo_root=repo_root,
        )
    used = sorted(extract_used_components(out))
    log.append(
        f"[repo-enforce] {len(used)} repo component(s), imports → {page_path}"
        + (f" ({', '.join(used[:8])}{'…' if len(used) > 8 else ''})" if used else "")
    )
    return out


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_jsx_preview(
    spec: ModuleSpec,
    coverage: CoverageReport,
    bundle: ContextBundle,
    out_dir: str,
    design_system_path: Optional[str] = None,
    provider: str = "auto",
    openai_model: str = "gpt-4o",
    clarification: Optional[Dict[str, Any]] = None,
    feedback: Optional[str] = None,
    variation: bool = False,
    prior_code: Optional[str] = None,
    llm_stage: str = "generator",
    reference_image_b64: Optional[str] = None,
    reference_image_type: str = "image/png",
    api_faithful: bool = False,
) -> Dict[str, Any]:
    """Generate a DS-faithful React page component + a build-free preview harness.

    Returns { status: 'jsx_generated'|'jsx_fallback'|'error', preview_path, jsx_path, log, error }.
    """
    log: List[str] = []
    preview_dir = Path(out_dir) / "preview"
    preview_dir.mkdir(parents=True, exist_ok=True)
    preview_path = str(preview_dir / "index.html")
    jsx_path = str(preview_dir / "page.jsx")

    ds_root = _resolve_ds_root(bundle, design_system_path)
    if not ds_root:
        log.append("[stage4-jsx] could not locate design-system root — cannot render.")
        return {"status": "error", "preview_path": preview_path, "jsx_path": None,
                "log": log, "error": "design system root not found"}
    manifest = _read_manifest(ds_root)
    namespace = manifest.get("namespace") or "OccamsDesignSystem"
    names = _component_names(manifest)

    use_repo = repo_inventory_enabled(bundle)
    inventory: Dict[str, Any] = {}
    page_path = suggest_page_path(spec, bundle)
    repo_allowlist_block = ""
    repo_reference_block = ""
    if use_repo:
        inventory = build_component_inventory(bundle)
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        inv_path = Path(out_dir) / "repo_component_inventory.json"
        inv_path.write_text(json.dumps({
            "page_path": page_path,
            "count": len(inventory),
            "components": inventory_to_dict(inventory),
        }, indent=2))
        repo_allowlist_block = format_allowlist_prompt(inventory)
        ref = pick_reference_page_source(bundle, clarification)
        if ref:
            repo_reference_block = (
                f"=== REPO REFERENCE PAGE — mirror structure/imports: '{ref['name']}' ===\n"
                f"Source file: {ref['file']}\n"
                f"{ref['source']}\n"
            )
        log.append(f"[stage4-jsx] repo component mode ON — {len(inventory)} allow-listed components")
    else:
        log.append(f"[stage4-jsx] DS root: {ds_root} | namespace={namespace} | "
                   f"{len(names)} components")

    llm_cfg = _resolve_llm(provider, openai_model, stage=llm_stage)
    if llm_cfg is None:
        log.append("[stage4-jsx] No LLM key set — writing minimal fallback component.")
        code = _fallback_component(spec)
    else:
        provider_name, model, api_key, cfg = llm_cfg
        effort_note = f" effort={cfg.effort}" if cfg else ""
        log.append(f"[stage4-jsx] calling {provider_name}/{model}{effort_note} "
                   f"({llm_stage}) for the React component…")
        try:
            vision_images = []
            if llm_stage == "editor" and prior_code:
                from vision_edit import prepare_vision_edit
                vision_images, vlog = prepare_vision_edit(
                    out_dir,
                    reference_b64=reference_image_b64,
                    reference_media_type=reference_image_type,
                    capture_current=True,
                )
                log.extend(vlog)

            api_block = build_api_ui_contract_block(spec, coverage, bundle) if api_faithful else ""
            if api_faithful:
                log.append("[stage4-jsx] API-faithful mode — UI fields must match API contract.")
            vision_block = vision_prompt_block(vision_images, feedback or "") if vision_images else ""
            user_prompt = _build_user_prompt(spec, coverage, bundle, ds_root, manifest,
                                              clarification, feedback, variation,
                                              prior_code=prior_code, llm_stage=llm_stage,
                                              vision_block=vision_block,
                                              api_contract_block=api_block,
                                              repo_allowlist_block=repo_allowlist_block,
                                              repo_reference_block=repo_reference_block)
            system = REPO_SYSTEM_PROMPT if use_repo else SYSTEM_PROMPT
            if prior_code:
                temperature = 0.2
            elif (feedback or variation):
                temperature = 0.9
            else:
                temperature = 0.5
            oai_imgs, oai_mts = flatten_for_openai(vision_images) if vision_images else ([], [])
            anthropic_imgs = flatten_for_anthropic(vision_images) if vision_images else None
            raw = _call_llm(
                system, user_prompt, provider_name, model, api_key,
                cfg=cfg, temperature=temperature, stage=llm_stage,
                images=oai_imgs or None,
                image_types=oai_mts or None,
                vision_images=anthropic_imgs,
            )
            code = _clean_code_fences(raw)
            if prior_code:
                try:
                    code, merged_ids = apply_partial_merge(code, prior_code)
                    if merged_ids:
                        log.append(f"[stage4-jsx] merged targeted section(s): {', '.join(merged_ids)}")
                except Exception as merge_err:  # noqa: BLE001
                    log.append(f"[stage4-jsx] section merge skipped: {merge_err}")
            # Agentic in-loop repair: on the FIRST (from-scratch) draft, run the
            # deterministic linter as a tool and fix the offending section(s)
            # immediately — before the expensive vision-critique gate. Skipped on
            # patch/critique re-entry (that loop already carries feedback) and
            # opt-out via MODGEN_AGENTIC_LINT=0.
            elif agentic_enabled():
                repair_cfg = _resolve_llm(provider, openai_model, stage="editor") or llm_cfg
                try:
                    code = repair_with_lint(
                        code, spec, bundle,
                        call_llm=_call_llm,
                        llm_cfg=repair_cfg,
                        global_system_prompt=system,
                        log=log,
                    )
                except Exception as agent_err:  # noqa: BLE001
                    log.append(f"[stage4-jsx] agentic lint-repair skipped: {agent_err}")
            if use_repo and inventory:
                code = _apply_repo_enforcement(
                    code, inventory, page_path, log,
                    repo_root=bundle.repo.root,
                    llm_cfg=llm_cfg,
                )
        except Exception as e:  # noqa: BLE001
            log.append(f"[stage4-jsx] LLM call failed: {e} — writing fallback.")
            code = _fallback_component(spec)
            llm_cfg = None

    # Deliverable file (clean, with imports).
    Path(jsx_path).write_text(
        _deliverable_header(spec, namespace, repo_mode=use_repo) + code, encoding="utf-8"
    )

    # Preview harness (imports stripped → globals).
    preview_code = _to_preview_code(code)
    if not _has_page_component(preview_code):
        log.append("[stage4-jsx] WARNING: no `Page` component found after transform; "
                   "using fallback so the preview still renders.")
        preview_code = _to_preview_code(_fallback_component(spec))

    active_group = resolve_active_group(clarification or {}, spec.module_name,
                                        spec.routes[0].path if spec.routes else "")
    hrefs = _copy_ds_runtime(ds_root, preview_dir, manifest)
    if not hrefs.get("bundle"):
        log.append("[stage4-jsx] WARNING: _ds_bundle.js not found — components will not render.")
    repo_src = ""
    if use_repo and inventory and bundle.repo.root:
        repo_src = build_repo_preview_block(code, inventory, bundle.repo.root)
        inlined = preview_component_names(code, inventory)
        if inlined:
            log.append(f"[stage4-jsx] preview inlines {len(inlined)} repo component(s): "
                       f"{', '.join(inlined)}")
        elif extract_used_components(code):
            log.append("[stage4-jsx] WARNING: page uses repo components but none could be inlined "
                         "for preview — check repo extract path.")
    harness = _build_harness(preview_code, namespace, names, active_group,
                             spec.module_name, hrefs, repo_src=repo_src)
    Path(preview_path).write_text(harness, encoding="utf-8")

    status = "jsx_generated" if llm_cfg is not None else "jsx_fallback"
    log.append(f"[stage4-jsx] wrote page.jsx ({len(code):,} chars) + preview harness "
               f"(module='{active_group}', bundle={'yes' if hrefs.get('bundle') else 'no'}).")
    return {"status": status, "preview_path": preview_path, "jsx_path": jsx_path,
            "log": log, "error": None}


def _clean_code_fences(raw: str) -> str:
    code = raw.strip()
    if code.startswith("```"):
        code = re.sub(r"^```[a-zA-Z]*\n?", "", code)
        code = re.sub(r"\n?```$", "", code)
    return code.strip()


def _fallback_component(spec: ModuleSpec) -> str:
    """Minimal DS-based component used when no LLM key is set or output is unusable."""
    title = spec.module_name
    return (
        "import React, { useState } from 'react';\n"
        "import { Card, Badge } from '@design-system';\n"
        "import { PageHeader } from '@design-system/shell';\n\n"
        "export default function Page() {\n"
        "  return (\n"
        "    <div>\n"
        f"      <PageHeader icon=\"file-text\" title=\"{title}\" />\n"
        "      <div style={{ padding: 'var(--space-6, 24px)' }}>\n"
        "        <Card>\n"
        "          <p style={{ margin: 0, color: 'var(--text-body, #374151)' }}>\n"
        "            Set an LLM API key to generate the full design-system page. "
        "This is a structural placeholder.\n"
        "          </p>\n"
        "        </Card>\n"
        "      </div>\n"
        "    </div>\n"
        "  );\n"
        "}\n"
    )
