"""
Stage 4 — HTML Preview Generator (MVP).

Instead of cloning the host repo and running the full OpenHands agent loop,
this module calls an LLM directly to produce a single, self-contained
HTML + CSS page that represents the planned module.

The output lands at:
    <out_dir>/preview/index.html

The Node server already serves /outputs/<run_id>/preview/index.html inline
(without Content-Disposition), so the dashboard's preview iframe can load it
immediately after this stage completes — no dev server required.

This is intentionally the MVP path. The full OpenHands/workspace path
(code_generator.py) is preserved for Phase B.
"""

from __future__ import annotations
import json
import os
import re
from pathlib import Path
from typing import Dict, Any, List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[0]))
from schemas.models import ModuleSpec, CoverageReport, ContextBundle, VERDICT_DIRECT, VERDICT_ADAPTER
from http_util import post_json
from llm import resolve_stage, call_openai_responses, StageLLM
from section_tags import build_patch_block, apply_partial_merge, section_tag_instructions
from vision_edit import vision_prompt_block, flatten_for_openai, flatten_for_anthropic
from api_field_contract import build_api_ui_contract_block
from token_usage import record_anthropic_response
from component_kit import COMPONENT_KIT_CSS, component_cheatsheet
from app_shell import APP_SHELL_CSS, wrap_in_shell, resolve_active_group

from dataclasses import asdict, is_dataclass


def asdict_or_dict(x):
    """Serialize a dataclass (rich-spec sub-object) or pass through a plain dict."""
    return asdict(x) if is_dataclass(x) else dict(x)


# ---------------------------------------------------------------------------
# LLM helpers
# ---------------------------------------------------------------------------

def _resolve_llm(provider: str, openai_model: str, stage: str = "generator"):
    """Return (provider_name, model, api_key, cfg) or None.

    cfg is the resolved StageLLM (effort/verbosity/max tokens) for OpenAI, or
    None for Anthropic. `stage` selects the per-stage model + reasoning config.
    """
    has_anthropic = bool(os.environ.get("ANTHROPIC_API_KEY"))
    has_openai = bool(os.environ.get("OPENAI_API_KEY"))

    if provider == "anthropic" or (provider == "auto" and has_anthropic):
        if has_anthropic:
            return "anthropic", "claude-sonnet-4-6", os.environ["ANTHROPIC_API_KEY"], None
    if provider == "openai" or (provider == "auto" and has_openai):
        if has_openai:
            cfg = resolve_stage(stage, openai_model)
            return "openai", cfg.model, os.environ["OPENAI_API_KEY"], cfg
    return None


def _call_anthropic(system: str, user: str, api_key: str, model: str,
                    temperature: float = 0.7, stage: str = "generator",
                    vision_images: Optional[List[tuple]] = None) -> str:
    import time
    t0 = time.monotonic()
    if vision_images:
        content: List[dict] = []
        for mt, b64 in vision_images:
            content.append({
                "type": "image",
                "source": {"type": "base64", "media_type": mt, "data": b64},
            })
        content.append({"type": "text", "text": user})
        messages = [{"role": "user", "content": content}]
    else:
        messages = [{"role": "user", "content": user}]
    data = post_json(
        "https://api.anthropic.com/v1/messages",
        {
            "model": model,
            "max_tokens": 16384,
            "temperature": temperature,
            "system": system,
            "messages": messages,
        },
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        timeout=180,
    )
    if stage:
        record_anthropic_response(stage, model, data, int((time.monotonic() - t0) * 1000))
    return data["content"][0]["text"]


def _call_llm(system: str, user: str, provider_name: str, model: str, api_key: str,
              cfg: Optional[StageLLM] = None, temperature: float = 0.7,
              stage: str = "generator",
              images: Optional[List[str]] = None,
              image_types: Optional[List[str]] = None,
              vision_images: Optional[List[tuple]] = None) -> str:
    """Dispatch to the right provider.

    Anthropic keeps the chat endpoint (temperature honoured). OpenAI goes through
    the Responses API steered by reasoning effort + verbosity (temperature is
    ignored by GPT-5 reasoning models, so we don't send it).
    """
    if provider_name == "anthropic":
        return _call_anthropic(system, user, api_key, model, temperature, stage=stage,
                               vision_images=vision_images)
    return call_openai_responses(
        system, user, api_key,
        model=model,
        effort=cfg.effort if cfg else None,
        verbosity=cfg.verbosity if cfg else None,
        max_output_tokens=cfg.max_output_tokens if cfg else 16384,
        timeout=cfg.timeout if cfg else 240,
        stage=stage,
        images=images,
        image_types=image_types,
    )


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a senior frontend engineer on the team that built the host application.
Your job is to build ONE new page that is visually and functionally
INDISTINGUISHABLE from the rest of that application. You are NOT designing
something new — you are extending an existing product using its established
design system.

CRITICAL — the design system is ALREADY WIRED FOR YOU:
The page's <head> ALREADY contains (injected automatically) the complete design
token stylesheet AND a component CSS kit. This means:
  • ALL design tokens (colors, typography, spacing, radii, shadows) are already
    defined. Just reference them as var(--token). DO NOT redeclare a :root block
    and DO NOT paste tokens — they exist already.
  • ALL components are already styled as CSS classes (oc-btn, oc-card, oc-badge,
    oc-status, oc-statcard, oc-metric, oc-kv, oc-tag, oc-avatar, oc-table,
    oc-tabs, oc-field/oc-input, oc-page/oc-pagehead). You build UI by writing
    PLAIN HTML that uses these classes (see the cheat sheet in the user message).

GLOBAL APP SHELL — ALREADY INJECTED (do NOT build it):
The page is automatically wrapped in the product's real application shell:
  • the LEFT SIDEBAR — the occams / Connect 360 logo and the full module
    navigation (Leads, Opportunities, Projects, Finance, Communications, Contacts).
  • the TOP BAR — the "Create Lead" / "Add Affiliate" actions, the
    "Welcome, Master Ops" menu, and the LOGOUT button.
Your output is ONLY the page CONTENT that sits in the main scroll area. Therefore:
  • DO NOT render a sidebar, a logo/wordmark, a top bar, a global search bar, a
    user menu, or a logout/power button. They already exist around your content.
  • DO NOT set a full-viewport background or a page-level flex layout for chrome.
  • Start your content with a blue gradient page header: <div class="oc-pagehead">.

ABSOLUTE RULES:
  1. Output PLAIN HTML ONLY. NEVER write JSX or capitalized/custom element tags
     like <Button>, <Input>, <Badge>, <Card>, <StatCard>. Browsers cannot render
     those. Use <button class="oc-btn oc-btn--primary">…</button> etc.
  2. Use the provided component classes for every UI element (buttons, inputs,
     badges, cards, KPI tiles, tables, tabs, avatars, status pills). Do not
     invent your own component styling.
  3. You MAY add a small <style> for PAGE LAYOUT ONLY (grid columns, gaps,
     positioning of sections). Any values there must use var(--token). Do NOT
     redefine tokens or restyle the oc-* components.
  4. Match the provided EXAMPLE PAGE for overall shell, density, visual language.

Content rules:
  • Realistic MOCK DATA: write AT LEAST 12 full <tr> rows LITERALLY in the table
    body, each with realistic and DISTINCT names, emails, phone numbers, dates,
    statuses, and metric values. This is mandatory.
      – NEVER write a single row plus a comment like "<!-- more rows -->".
      – NEVER defer row creation to JavaScript. The rows must be present in the
        static HTML you output.
  • Include loading/empty states in the DOM but hidden (the `hidden` attribute).
  • Vanilla JS only for interactions (row click → populate detail panel, tab
    switching, client-side filtering) — operating on the already-present rows.
    Inline SVG for icons, colored via tokens.
  • Wrap EVERY spec section in stable HTML comment markers using its `id`:
    <!-- SECTION: <section-id> --> ... <!-- END SECTION: <section-id> -->
    Wrap page header/toolbar in <!-- SECTION: page-chrome --> if needed.

Output: a single complete HTML document starting with <!doctype html>. The
document body is what matters — a <head> with tokens+kit will be injected/merged
automatically, but you should still return a full valid document. Respond with
ONLY the raw HTML. No markdown fences, no explanation.
"""


def _design_tokens_by_category(bundle: ContextBundle,
                               per_category_cap: int = 120) -> Dict[str, List[str]]:
    """All tokens, grouped by category, as `name: value` strings."""
    by_cat: Dict[str, List[str]] = {}
    for tok in (bundle.design_system.tokens or []):
        cat = by_cat.setdefault(tok.category, [])
        if len(cat) < per_category_cap:
            cat.append(f"{tok.name}: {tok.value}")
    return by_cat


def _component_specs(bundle: ContextBundle) -> List[Dict[str, Any]]:
    """Full component library specs so the LLM can reproduce them faithfully."""
    out = []
    for c in (bundle.design_system.components or [])[:40]:
        out.append({
            "name": c.name,
            "description": c.description or "",
            "props": c.props[:12],
            "variants": c.variants[:12],
        })
    return out


def _component_sources_block(bundle: ContextBundle, max_total: int = 26000) -> str:
    """The real component implementations, concatenated for verbatim reproduction."""
    parts: List[str] = []
    total = 0
    for c in (bundle.design_system.components or []):
        if not c.source:
            continue
        block = f"----- {c.name} ({c.file}) -----\n{c.source}\n"
        if total + len(block) > max_total:
            break
        parts.append(block)
        total += len(block)
    return "\n".join(parts)


def _clarification_block(clar: Dict[str, Any], api_faithful: bool = False) -> str:
    if not clar and not api_faithful:
        return ""
    api_mode = clar.get("api_mode") or "mock"
    depth = clar.get("functional_depth") or "functional"
    ref = clar.get("reference_page") or ""
    module = clar.get("target_module") or ""
    rules = (clar.get("module_rules") or "").strip()

    lines = ["HUMAN CLARIFICATIONS (obey these exactly):"]
    if api_faithful:
        lines.append(
            "- API-FAITHFUL MODE: every visible column/input MUST use field names from "
            "the API contract below. Mock rows must use those exact keys."
        )
    elif api_mode == "live":
        lines.append("- Data will be wired to real backend endpoints; present data as if it "
                     "loads from those endpoints (still use realistic sample rows for the preview).")
    else:
        lines.append("- Use mock/placeholder data for now (no real API calls expected).")
    if module:
        lines.append(f"- This page belongs to the '{module}' module. Match that module's "
                     "page layout, density, and UX conventions.")
    if ref:
        lines.append(f"- Mirror the structure and visual language of the existing page "
                     f"'{ref}' as the primary reference.")
    if depth == "functional":
        lines.append("- Interactions must be fully functional in the preview: working client-side "
                     "search, filters, pagination, tab switching, and row selection.")
    else:
        lines.append("- Focus on the UI implementation only; interactions can be visual/non-functional.")
    if rules:
        lines.append(f"- Module-specific components / business rules to follow: {rules}")
    return "\n".join(lines)


def _regenerate_block(feedback: Optional[str], variation: bool) -> str:
    if not feedback and not variation:
        return ""
    lines = ["REGENERATION REQUEST:"]
    if feedback:
        lines.append(f"- The user was not satisfied with the previous version. Their feedback: {feedback}")
        lines.append("- Address this feedback directly in the new version.")
    else:
        lines.append("- Produce a NOTICEABLY DIFFERENT, improved layout/variation from the "
                     "previous attempt while still following the design system exactly.")
    return "\n".join(lines)


def _build_prompt(spec: ModuleSpec, coverage: CoverageReport,
                  bundle: ContextBundle,
                  clarification: Optional[Dict[str, Any]] = None,
                  feedback: Optional[str] = None,
                  variation: bool = False,
                  prior_code: Optional[str] = None,
                  llm_stage: str = "generator",
                  vision_block: str = "",
                  api_contract_block: str = "") -> str:
    tokens = _design_tokens_by_category(bundle)

    allowed = []
    mocked = []
    for m in coverage.mappings:
        entry = {
            "section": m.ui_section_id,
            "entity": m.entity,
            "field": m.field,
            "endpoint": m.matched_endpoint_id or m.source_endpoint,
            "verdict": m.verdict,
        }
        if m.verdict in (VERDICT_DIRECT, VERDICT_ADAPTER):
            allowed.append(entry)
        else:
            mocked.append(entry)

    sections_info = []
    for s in spec.sections:
        sections_info.append({
            "id": s.id,
            "name": s.name,
            "description": s.description,
            "design_components": s.design_components,
            "states": s.states,
            "layout": s.layout,
            "grouping": s.grouping,
            "fields": [asdict_or_dict(f) for f in s.fields],
            "interactions": [asdict_or_dict(i) for i in s.interactions],
            "filters": [asdict_or_dict(fl) for fl in s.filters],
            "summary_metrics": [asdict_or_dict(m) for m in s.summary_metrics],
        })

    ds = bundle.design_system

    # The compact spec (page structure + data), kept as JSON.
    spec_payload = {
        "module_name": spec.module_name,
        "description": spec.description,
        "page_type": spec.page_type,
        "parent_entity": spec.parent_entity,
        "route": spec.routes[0].path if spec.routes else "/module",
        "sections": sections_info,
        "business_rules": spec.business_rules,
        "permissions": spec.permissions,
        "data_mappings": {"wired_to_api": allowed, "mock_data": mocked},
        "component_index": _component_specs(bundle),
    }

    clar_block = _clarification_block(clarification or {}, api_faithful=bool(api_contract_block))
    regen_block = _regenerate_block(feedback, variation)

    # Page-type guardrails (fix for cloning a list-report's chrome onto a detail tab).
    pt = (spec.page_type or "").strip().lower()
    if pt == "entity-detail-tab":
        ent = spec.parent_entity or "the parent record"
        page_type_block = (
            "PAGE-TYPE RULES — this is an ENTITY-DETAIL-TAB (a tab inside "
            f"{ent}'s detail view), NOT a standalone report:\n"
            f"- Open with {ent}'s detail context + a row of that record's SIBLING TABS, "
            "with THIS tab active.\n"
            "- DO NOT render a list-report toolbar: no date-range picker, no "
            "'Manage Columns', no CSV/Excel/PDF export bar.\n"
            "- Render EXACTLY ONE search input and ONE filter row — never two.\n"
        )
    elif pt in ("form", "wizard"):
        page_type_block = ("PAGE-TYPE RULES — this is a FORM/WIZARD: a single focused form; "
                           "no data-report toolbar or table unless required.\n")
    else:
        page_type_block = ""

    patch_block = ""
    if prior_code:
        patch_block = build_patch_block(
            prior_code, feedback, spec.sections, llm_stage=llm_stage, char_limit=16000
        )
    section_ids = [s.id for s in spec.sections]
    tag_block = section_tag_instructions("html", section_ids) if not prior_code else ""

    raw_req = (spec.raw_requirements or "").strip()
    raw_block = ""
    if raw_req:
        raw_block = (
            "=== ORIGINAL REQUIREMENTS (authoritative — satisfy EVERY point) ===\n"
            f"{raw_req}\n\n"
            "The structured spec below is a planning aid derived from these\n"
            "requirements. Where the spec under-specifies something, the\n"
            "requirements above win. Do not drop any requested action, filter,\n"
            "grouping, state, or rule.\n"
        )

    # Available token names (grouped) — for reference only; values are already
    # injected. This lets the model pick correct tokens for page-layout CSS.
    token_names = {cat: [t.split(":")[0] for t in items]
                   for cat, items in _design_tokens_by_category(bundle).items()}

    # Retrieve the MOST RELEVANT example page for THIS spec (not a fixed default).
    from example_retriever import select_examples
    picks = select_examples(spec, bundle, k=1)
    example_html = (picks[0].html if picks else (ds.example_html or ""))[:8000]
    example_name = picks[0].name if picks else "example"

    example_block = ""
    if example_html:
        example_block = (
            f"=== REFERENCE PAGE FROM THIS DESIGN SYSTEM: '{example_name}' ===\n"
            "Use it ONLY as a reference for the app shell, spacing, density, and\n"
            "component/token vocabulary. Do NOT copy its columns, tabs, statuses,\n"
            "or data — those come from the requirements/spec above.\n"
            f"{example_html}\n"
        )

    instructions = f"""\
Build the new page described below as if you were on the team that built the
host application. It must be indistinguishable from the app's existing pages.

{raw_block}
{clar_block}

{page_type_block}
{regen_block}

{patch_block}
{vision_block}
{api_contract_block}
{tag_block}
The design tokens and the component CSS kit are ALREADY injected into the page
head. Do NOT paste tokens or redefine component styles. Build the page with
PLAIN HTML using the component classes below.

=== COMPONENT KIT — usage (use these classes; never JSX tags) ===
{component_cheatsheet()}

=== DESIGN TOKEN NAMES available (values already defined; use var(--name)) ===
{json.dumps(token_names, indent=2)}

{example_block}
=== PAGE TO BUILD (spec JSON) ===
{json.dumps(spec_payload, indent=2)}

Assembly rules:
1. Use the component kit classes for ALL UI (oc-btn, oc-field/oc-input, oc-card,
   oc-badge, oc-status, oc-statcard, oc-metric, oc-kv, oc-tag, oc-avatar,
   oc-table, oc-tabs). NEVER emit <Button>/<Input>/<Badge> style JSX tags.
2. The global app shell (left sidebar + top bar) is injected around your output
   — DO NOT build a sidebar, logo, top bar, or logout button. Wrap the page in
   <div class="oc-page">; its FIRST child is a blue header
   <div class="oc-pagehead">. If page_type is "entity-detail-tab", that header
   shows the parent_entity record's context plus a row of sibling tabs with THIS
   page's tab active — NOT a standalone top-level report.
3. Honor the spec's INTENT, not just its component list:
   • Render each section per its `layout` — a "grouped-list" MUST show visibly
     separated groups following `grouping` (e.g. overdue / due today / upcoming /
     done), not one flat table.
   • Implement every `interactions` action as a real control that performs its
     `result` (vanilla JS + the already-present rows), collects its `inputs`
     (e.g. a dialog), and respects its `guard` (disable/hide when not permitted).
   • Render every `filters` control (working client-side) and every
     `summary_metrics` tile; use the section `fields` as the columns.
   • Reflect `business_rules` and `permissions` in behavior.
   • Status/priority vocabularies, tabs, and columns come from the REQUIREMENTS
     — never copy them from the EXAMPLE PAGE (it is only a style reference).
4. Tables MUST contain AT LEAST 12 literal <tr> rows (not one row + a comment,
   not JS-generated) with realistic, distinct data reflecting the described
   domain and covering every referenced column.
5. Any extra page-layout CSS you add must use var(--token) values only — no
   hardcoded hex/px for colors, spacing, radii, shadows.
6. Loading/empty states present but hidden. Vanilla JS for interactions.

Output: raw HTML only, no markdown.
"""
    return instructions


# ---------------------------------------------------------------------------
# Deterministic global CSS injection (tokens + component kit)
# ---------------------------------------------------------------------------

def _tokens_to_root_css(bundle: ContextBundle) -> str:
    """Reconstruct a :root token block from the token list (fallback path)."""
    decls = []
    for t in (bundle.design_system.tokens or []):
        name = t.name if t.name.startswith("--") else f"--{t.name}"
        decls.append(f"  {name}: {t.value};")
    if not decls:
        return ""
    return ":root {\n" + "\n".join(decls) + "\n}"


def _global_css(bundle: ContextBundle) -> str:
    """The authoritative global CSS we inject ourselves: real stylesheet (or a
    reconstructed :root), the component kit, and the global app shell."""
    stylesheet = bundle.design_system.stylesheet or _tokens_to_root_css(bundle)
    return f"{stylesheet}\n\n{COMPONENT_KIT_CSS}\n\n{APP_SHELL_CSS}"


def _wrap_body_in_shell(html: str, active_group: str, new_item: str) -> str:
    """Replace the document body's inner content with the same content wrapped in
    the global app shell (sidebar + top bar). Keeps the model's <head>/<title>
    and our injected <style> intact."""
    m = re.search(r"(<body[^>]*>)(.*)(</body>)", html, re.IGNORECASE | re.DOTALL)
    if not m:
        return html  # unexpected shape — leave as-is rather than corrupt output
    open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
    wrapped = wrap_in_shell(inner, active_group=active_group, new_item=new_item)
    return html[:m.start()] + open_tag + "\n" + wrapped + "\n" + close_tag + html[m.end():]


def _inject_global_css(html: str, css: str) -> str:
    """Insert our global <style> as the LAST thing before </head> so its tokens
    and component classes win the cascade over anything the model emitted."""
    style_tag = f'<style id="ds-global-injected">\n{css}\n</style>'
    lower = html.lower()
    idx = lower.rfind("</head>")
    if idx != -1:
        return html[:idx] + style_tag + "\n" + html[idx:]
    # No </head>: try after <head...>
    m = re.search(r"<head[^>]*>", html, re.IGNORECASE)
    if m:
        pos = m.end()
        return html[:pos] + "\n" + style_tag + html[pos:]
    # No head at all: try after <html...> or prepend.
    m = re.search(r"<html[^>]*>", html, re.IGNORECASE)
    if m:
        pos = m.end()
        return html[:pos] + f"\n<head>{style_tag}</head>" + html[pos:]
    return style_tag + html


# ---------------------------------------------------------------------------
# Fallback static page (when no LLM key is set)
# ---------------------------------------------------------------------------

def _fallback_html(spec: ModuleSpec, coverage: CoverageReport) -> str:
    counts = coverage.counts or {}
    sections_html = "\n".join(
        f'<div class="section-card"><h3>{s.name}</h3>'
        f'<p class="desc">{s.description}</p>'
        f'<div class="chips">'
        + "".join(f'<span class="chip">{c}</span>' for c in (s.design_components or []))
        + "</div></div>"
        for s in spec.sections
    )
    mappings_rows = "\n".join(
        f'<tr><td>{m.ui_section_id}</td><td>{m.entity}.{m.field}</td>'
        f'<td>{m.source_endpoint or "—"}</td>'
        f'<td><span class="badge {m.verdict}">{m.verdict}</span></td></tr>'
        for m in coverage.mappings
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{spec.module_name}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8f9fa;color:#1a1a2e;font-size:15px}}
.topbar{{background:#fff;border-bottom:1.5px solid #e2e8f0;padding:16px 32px;display:flex;align-items:center;gap:16px}}
.topbar h1{{font-size:20px;font-weight:700;letter-spacing:-0.02em}}
.topbar .badge-route{{font-family:monospace;font-size:12px;background:#eff6ff;color:#2563eb;border:1px solid #bfdbfe;border-radius:4px;padding:3px 9px}}
.main{{max-width:1100px;margin:0 auto;padding:28px 24px}}
.note{{background:#fff8e1;border:1px solid #fbbf24;border-radius:6px;padding:14px 18px;margin-bottom:24px;font-size:13.5px}}
.note strong{{color:#92400e}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin-bottom:28px}}
.section-card{{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:20px;box-shadow:0 1px 3px rgba(0,0,0,.06)}}
.section-card h3{{font-size:14.5px;font-weight:600;margin-bottom:8px}}
.section-card .desc{{font-size:13px;color:#64748b;line-height:1.55;margin-bottom:12px}}
.chips{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{font-size:11.5px;background:#f1f5f9;color:#475569;border-radius:4px;padding:3px 9px;border:1px solid #e2e8f0}}
h2{{font-size:16px;font-weight:600;margin:24px 0 12px}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e2e8f0;border-radius:8px;overflow:hidden}}
th{{background:#f8fafc;font-size:12.5px;font-weight:600;color:#475569;text-transform:uppercase;letter-spacing:.04em;padding:11px 14px;text-align:left;border-bottom:1.5px solid #e2e8f0}}
td{{padding:11px 14px;font-size:13.5px;border-bottom:1px solid #f1f5f9;color:#374151}}
.badge{{font-size:11px;font-weight:600;padding:3px 9px;border-radius:99px}}
.badge.direct{{background:#dcfce7;color:#166534}}
.badge.adapter{{background:#fef9c3;color:#854d0e}}
.badge.no_source{{background:#fee2e2;color:#991b1b}}
</style>
</head>
<body>
<div class="topbar">
  <h1>{spec.module_name}</h1>
  <span class="badge-route">{spec.routes[0].path if spec.routes else "/module"}</span>
</div>
<div class="main">
  <div class="note">
    <strong>Preview Note:</strong> Set <code>ANTHROPIC_API_KEY</code> or <code>OPENAI_API_KEY</code>
    to generate a fully rendered, data-populated preview. This shows the structural spec.
    Coverage: direct {counts.get('direct',0)} · adapter {counts.get('adapter',0)} · no_source {counts.get('no_source',0)}
  </div>

  <h2>Page Sections</h2>
  <div class="grid">{sections_html}</div>

  <h2>Data Coverage</h2>
  <table>
    <thead><tr><th>Section</th><th>Entity.Field</th><th>Endpoint</th><th>Verdict</th></tr></thead>
    <tbody>{mappings_rows}</tbody>
  </table>
</div>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_html_preview(
    spec: ModuleSpec,
    coverage: CoverageReport,
    bundle: ContextBundle,
    out_dir: str,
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
    """
    Generate a standalone HTML preview page for the planned module.

    Returns:
      {
        "status": "html_generated" | "html_fallback" | "error",
        "preview_path": str,     # absolute path to preview/index.html
        "log": [str],
        "error": str | None,
      }
    """
    log: List[str] = []
    preview_dir = Path(out_dir) / "preview"
    preview_dir.mkdir(parents=True, exist_ok=True)
    preview_path = str(preview_dir / "index.html")

    llm_cfg = _resolve_llm(provider, openai_model, stage=llm_stage)

    if llm_cfg is None:
        log.append("[stage4-html] No LLM key set — writing structural fallback preview.")
        html = _fallback_html(spec, coverage)
        html = _inject_global_css(html, _global_css(bundle))
        Path(preview_path).write_text(html, encoding="utf-8")
        return {"status": "html_fallback", "preview_path": preview_path,
                "log": log, "error": None}

    provider_name, model, api_key, cfg = llm_cfg
    effort_note = f" effort={cfg.effort}" if cfg else ""
    log.append(f"[stage4-html] calling {provider_name}/{model}{effort_note} "
               f"({llm_stage}) to generate preview HTML…")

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
            log.append("[stage4-html] API-faithful mode — UI fields must match API contract.")
        vision_block = vision_prompt_block(vision_images, feedback or "") if vision_images else ""
        user_prompt = _build_prompt(spec, coverage, bundle, clarification,
                                    feedback=feedback, variation=variation,
                                    prior_code=prior_code, llm_stage=llm_stage,
                                    vision_block=vision_block,
                                    api_contract_block=api_block)
        if prior_code:
            temperature = 0.2
        elif (feedback or variation):
            temperature = 0.9
        else:
            temperature = 0.6
        oai_imgs, oai_mts = flatten_for_openai(vision_images) if vision_images else ([], [])
        anthropic_imgs = flatten_for_anthropic(vision_images) if vision_images else None
        raw = _call_llm(
            SYSTEM_PROMPT, user_prompt, provider_name, model, api_key,
            cfg=cfg, temperature=temperature, stage=llm_stage,
            images=oai_imgs or None,
            image_types=oai_mts or None,
            vision_images=anthropic_imgs,
        )
    except Exception as e:  # noqa: BLE001
        log.append(f"[stage4-html] LLM call failed: {e} — writing fallback.")
        html = _fallback_html(spec, coverage)
        html = _inject_global_css(html, _global_css(bundle))
        Path(preview_path).write_text(html, encoding="utf-8")
        return {"status": "html_fallback", "preview_path": preview_path,
                "log": log, "error": str(e)}

    # Strip any accidental markdown fences the LLM might add
    html = raw.strip()
    if html.startswith("```"):
        html = re.sub(r"^```[a-z]*\n?", "", html)
        html = re.sub(r"\n?```$", "", html)
        html = html.strip()

    if prior_code:
        try:
            html, merged_ids = apply_partial_merge(html, prior_code)
            if merged_ids:
                log.append(f"[stage4-html] merged targeted section(s): {', '.join(merged_ids)}")
        except Exception as merge_err:  # noqa: BLE001
            log.append(f"[stage4-html] section merge skipped: {merge_err}")

    if not html.lower().startswith("<!doctype") and not html.lower().startswith("<html"):
        # Try to extract just the HTML portion
        m = re.search(r"(<!doctype html.*)", html, re.IGNORECASE | re.DOTALL)
        if m:
            html = m.group(1).strip()
        else:
            log.append("[stage4-html] response doesn't look like HTML — falling back.")
            html = _fallback_html(spec, coverage)
            html = _inject_global_css(html, _global_css(bundle))
            Path(preview_path).write_text(html, encoding="utf-8")
            return {"status": "html_fallback", "preview_path": preview_path,
                    "log": log, "error": "LLM response was not HTML"}

    # Deterministically inject the real token stylesheet + component kit + app
    # shell CSS so the page is correctly styled regardless of what the model pasted.
    html = _inject_global_css(html, _global_css(bundle))

    # Wrap the generated page content in the GLOBAL app shell (sidebar + top bar)
    # so the preview looks like it lives inside the real product — not a bare page.
    route = spec.routes[0].path if spec.routes else ""
    active_group = resolve_active_group(clarification or {}, spec.module_name, route)
    html = _wrap_body_in_shell(html, active_group=active_group, new_item=spec.module_name)

    Path(preview_path).write_text(html, encoding="utf-8")
    log.append(f"[stage4-html] preview written: {preview_path} ({len(html):,} bytes; "
               f"tokens+kit+shell injected; module='{active_group}')")
    return {"status": "html_generated", "preview_path": preview_path,
            "log": log, "error": None}
