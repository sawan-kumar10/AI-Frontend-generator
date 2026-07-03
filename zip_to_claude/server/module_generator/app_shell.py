"""
App shell — the GLOBAL, fixed application chrome that wraps every generated page.

Why this exists: a generated page is only the *content* of one screen. But the
real product also has an immutable shell around that content — the left sidebar
(occams / Connect 360 logo + module navigation) and the top bar (Create Lead /
Add Affiliate actions, the "Welcome, …" menu, and the logout button). Asking the
LLM to redraw that chrome per page is both wasteful and unreliable (it drifts
from the real app). Instead we inject the shell ourselves, deterministically —
exactly like we inject the token stylesheet and the component kit — and the model
only writes the page content that sits inside the main scroll area.

Everything here is a 1:1 HTML/CSS translation of the design system's real shell:
    Occams Design System_service_hub/ui_kits/connect-360/Connect360.jsx
(Sidebar, TopBar, PageHeader). It references the same design tokens
(--nav-bg, --nav-active, --header-gradient, --cta, --blue-500 …) so it stays
on-brand. Token fallbacks are included for safety.
"""

from __future__ import annotations
from typing import Dict, Any, List, Optional


# ---------------------------------------------------------------------------
# Navigation model — transcribed from Connect360.jsx `NAV`.
# ---------------------------------------------------------------------------

NAV: List[Dict[str, Any]] = [
    {"id": "leads", "label": "Leads", "icon": "bar-chart",
     "children": ["All Products", "ERC", "STC", "RDC", "Partnership",
                  "Tax Amendment", "Audit Advisory", "TRP"]},
    {"id": "opportunities", "label": "Opportunities", "icon": "users",
     "children": ["All Products", "ERC", "STC", "Tax Amendment",
                  "Audit Advisory", "RDC", "Partnership", "TRP"]},
    {"id": "projects", "label": "Projects", "icon": "briefcase",
     "children": ["All Products", "ERC", "STC", "RDC", "TRP"]},
    {"id": "finance", "label": "Finance", "icon": "network",
     "children": ["Manage Invoices", "Past Due Invoice"]},
    {"id": "communications", "label": "Communications", "icon": "message",
     "children": ["Analytics", "Calls", "Texts", "Emails", "Meeting Logs"]},
    {"id": "contacts", "label": "Contacts", "icon": "contact", "children": None},
]


# ---------------------------------------------------------------------------
# Inline SVG icons (Lucide subset — the shell can't load the JS OccIcon set).
# ---------------------------------------------------------------------------

_ICON_PATHS: Dict[str, str] = {
    "bar-chart": '<path d="M3 3v18h18"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "briefcase": '<rect width="20" height="14" x="2" y="7" rx="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/>',
    "network": '<rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/>',
    "message": '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22z"/>',
    "contact": '<path d="M16 18a4 4 0 0 0-8 0"/><rect width="18" height="18" x="3" y="4" rx="2"/><circle cx="12" cy="10" r="2"/><line x1="8" x2="8" y1="2" y2="4"/><line x1="16" x2="16" y1="2" y2="4"/>',
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "user-plus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/>',
    "power": '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>',
    "file-text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v5h5"/><path d="M16 13H8"/><path d="M16 17H8"/><path d="M10 9H8"/>',
}


def _svg(name: str, size: int = 20, cls: str = "") -> str:
    paths = _ICON_PATHS.get(name, "")
    cls_attr = f' class="{cls}"' if cls else ""
    return (
        f'<svg{cls_attr} xmlns="http://www.w3.org/2000/svg" width="{size}" '
        f'height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true">{paths}</svg>'
    )


# ---------------------------------------------------------------------------
# Shell CSS (injected alongside tokens + component kit).
# ---------------------------------------------------------------------------

APP_SHELL_CSS = """
/* ============================================================
   Occams Connect 360 — GLOBAL app shell (sidebar + top bar).
   Injected automatically; pages render only inside .c3-scroll.
   Derived 1:1 from ui_kits/connect-360/Connect360.jsx.
   ============================================================ */
html, body { height: 100%; }
body { margin: 0; background: #E9F1F8; font-family: var(--font-sans); }

.c3-app { display: flex; height: 100vh; overflow: hidden; background: #E9F1F8; }

/* Sidebar */
.c3-sidebar { width: 264px; flex: 0 0 264px; background: var(--nav-bg, #fff);
  border-right: 1px solid var(--border-default, #e5e7eb); padding: 22px 16px;
  display: flex; flex-direction: column; gap: 4px; overflow-y: auto; }
.c3-wordmark { padding: 0 6px 18px; }
.c3-wordmark__logo { font-family: var(--font-display); font-weight: 800; font-size: 30px;
  letter-spacing: .5px; line-height: 1; }
.c3-wordmark__sub { display: block; font-size: 11px; letter-spacing: 2px;
  color: var(--text-subtle, #6b7280); margin: 2px 0 0 2px; }

.c3-nav-item { display: flex; align-items: center; gap: 12px; width: 100%; cursor: pointer;
  border: none; background: transparent; color: var(--nav-text, #374151);
  font-family: var(--font-display); font-size: var(--text-base, 14px); font-weight: 700;
  padding: 12px 14px; border-radius: var(--radius-lg, 12px); text-align: left; }
.c3-nav-item__icon { color: var(--blue-500, #1080C0); display: inline-flex; flex: 0 0 auto; }
.c3-nav-item__chev { margin-left: auto; color: var(--text-subtle, #6b7280);
  transition: transform .15s ease; }
.c3-nav-item.is-active-solo { background: var(--nav-active); color: #fff; }
.c3-nav-item.is-active-solo .c3-nav-item__icon { color: #fff; }

.c3-nav-group { border-radius: var(--radius-lg, 12px); overflow: hidden; }
.c3-nav-group.is-open { background: var(--nav-active); margin-bottom: 4px; }
.c3-nav-group.is-open .c3-nav-item { color: #fff; }
.c3-nav-group.is-open .c3-nav-item__icon { color: #fff; }
.c3-nav-group.is-open .c3-nav-item__chev { color: #fff; transform: rotate(180deg); }
.c3-nav-children { padding: 2px 8px 10px; }
.c3-nav-child { display: block; width: 100%; text-align: left; border: none; cursor: pointer;
  background: transparent; color: #fff; font-family: var(--font-sans);
  font-size: var(--text-sm, 13px); font-weight: 500; padding: 9px 14px;
  border-radius: var(--radius-sm, 6px); }
.c3-nav-child.is-active { background: rgba(255,255,255,0.16); font-weight: 700; }

/* Main column + top bar */
.c3-main { flex: 1; display: flex; flex-direction: column; min-width: 0; }
.c3-topbar { display: flex; align-items: center; justify-content: space-between;
  padding: 14px 24px; background: var(--surface-card, #fff);
  border-bottom: 1px solid var(--border-default, #e5e7eb); }
.c3-topbar__left { display: flex; gap: 14px; }
.c3-topbar__right { display: flex; align-items: center; gap: 16px; }
.c3-cta { display: inline-flex; align-items: center; gap: 10px; background: var(--cta, #F4600F);
  color: #fff; border: none; border-radius: var(--radius-md, 8px); padding: 13px 22px;
  font-family: var(--font-display); font-weight: 700; font-size: var(--text-md, 15px);
  cursor: pointer; }
.c3-cta:hover { background: var(--cta-hover, #E0540B); }
.c3-welcome { color: var(--blue-600, #0E6FA8); font-weight: 700; font-size: var(--text-md, 15px);
  display: inline-flex; gap: 6px; align-items: center; }
.c3-logout { background: var(--cta, #F4600F); border: none; border-radius: var(--radius-md, 8px);
  width: 46px; height: 46px; display: flex; align-items: center; justify-content: center;
  color: #fff; cursor: pointer; }

/* Scroll area that hosts the generated page */
.c3-scroll { flex: 1; overflow: auto; padding: 22px;
  background: linear-gradient(180deg, #E9F1F8 0%, #EFF4F9 100%); }
/* A generated oc-page inside the shell must not re-pad or re-paint the scroll. */
.c3-scroll .oc-page { padding: 0; background: transparent; min-height: 0; }

/* Blue gradient page header (from PageHeader in Connect360.jsx) */
.oc-pagehead { background: var(--header-gradient); color: #fff; padding: 24px 28px;
  border-radius: var(--radius-2xl, 16px) var(--radius-2xl, 16px) 0 0;
  display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.oc-pagehead__title { display: flex; align-items: center; gap: 14px; }
.oc-pagehead__title h1 { color: #fff; margin: 0; font-family: var(--font-display);
  font-size: var(--text-2xl, 24px); }
.oc-pagehead__title p { color: rgba(255,255,255,0.85); margin: 2px 0 0;
  font-size: var(--text-sm, 13px); }
.oc-pagehead__icon { width: 34px; height: 34px; border-radius: var(--radius-sm, 6px);
  background: rgba(255,255,255,0.16); display: flex; align-items: center;
  justify-content: center; flex: 0 0 auto; }
/* The content card that hangs below the blue header (square top corners). */
.oc-pagebody { background: var(--surface-card, #fff);
  border-radius: 0 0 var(--radius-2xl, 16px) var(--radius-2xl, 16px);
  box-shadow: var(--shadow-md); overflow: hidden; }

@media (max-width: 900px) {
  .c3-sidebar { display: none; }
}
"""


# ---------------------------------------------------------------------------
# HTML builders
# ---------------------------------------------------------------------------

def _wordmark_html() -> str:
    return (
        '<div class="c3-wordmark">'
        '<div class="c3-wordmark__logo">'
        '<span style="color:var(--blue-500,#1080C0)">occ</span>'
        '<span style="color:var(--cta,#F4600F)">a</span>'
        '<span style="color:var(--blue-500,#1080C0)">ms</span>'
        '</div>'
        '<span class="c3-wordmark__sub">Connect 360</span>'
        '</div>'
    )


def build_sidebar_html(active_group: str = "leads",
                       new_item: Optional[str] = None) -> str:
    parts: List[str] = ['<aside class="c3-sidebar">', _wordmark_html()]
    for g in NAV:
        is_open = g["id"] == active_group
        icon = _svg(g["icon"], 20, cls="c3-nav-item__icon")
        if not g["children"]:
            solo = " is-active-solo" if is_open else ""
            parts.append(
                f'<button class="c3-nav-item{solo}">{icon}<span>{g["label"]}</span></button>'
            )
            continue

        chev = _svg("chevron-down", 16, cls="c3-nav-item__chev")
        group_cls = "c3-nav-group is-open" if is_open else "c3-nav-group"
        parts.append(f'<div class="{group_cls}">')
        parts.append(
            f'<button class="c3-nav-item">{icon}'
            f'<span style="flex:1;text-align:left">{g["label"]}</span>{chev}</button>'
        )
        if is_open:
            children = list(g["children"])
            active_child = children[0]
            # If this page introduces a new screen, surface it as the active item
            # within its module so the shell reflects where the page lives.
            if new_item and new_item not in children:
                children.append(new_item)
                active_child = new_item
            parts.append('<div class="c3-nav-children">')
            for c in children:
                active = " is-active" if c == active_child else ""
                parts.append(f'<button class="c3-nav-child{active}">{c}</button>')
            parts.append('</div>')
        parts.append('</div>')
    parts.append('</aside>')
    return "\n".join(parts)


def build_topbar_html() -> str:
    up = _svg("user-plus", 20)
    chev = _svg("chevron-down", 16)
    power = _svg("power", 22)
    return (
        '<div class="c3-topbar">'
        '<div class="c3-topbar__left">'
        f'<button class="c3-cta">{up} Create Lead</button>'
        f'<button class="c3-cta">{up} Add Affiliate</button>'
        '</div>'
        '<div class="c3-topbar__right">'
        f'<span class="c3-welcome">Welcome, Master Ops {chev}</span>'
        f'<button class="c3-logout" title="Logout">{power}</button>'
        '</div>'
        '</div>'
    )


def wrap_in_shell(inner_html: str, active_group: str = "leads",
                  new_item: Optional[str] = None) -> str:
    """Wrap generated page content in the global sidebar + top bar shell."""
    sidebar = build_sidebar_html(active_group, new_item=new_item)
    topbar = build_topbar_html()
    return (
        '<div class="c3-app">\n'
        f'{sidebar}\n'
        '<div class="c3-main">\n'
        f'{topbar}\n'
        f'<div class="c3-scroll">\n{inner_html}\n</div>\n'
        '</div>\n'
        '</div>'
    )


# ---------------------------------------------------------------------------
# Active-module resolution
# ---------------------------------------------------------------------------

_GROUP_KEYWORDS: List[tuple] = [
    ("leads", ("lead",)),
    ("opportunities", ("opportunit", "deal", "pipeline")),
    ("projects", ("project",)),
    ("finance", ("finance", "invoice", "billing", "payment", "payroll", "revenue")),
    ("communications", ("communication", "call", "email", "text", "meeting",
                        "analytic", "engagement", "message")),
    ("contacts", ("contact",)),
]


def resolve_active_group(clarification: Optional[Dict[str, Any]],
                         module_name: str = "",
                         route: str = "") -> str:
    """Pick which sidebar module to highlight for this page.

    Priority: the human's explicit target_module, then keywords found in the
    module name / route. Falls back to 'leads' (the app's default landing group).
    """
    valid = {g["id"] for g in NAV}

    clar = clarification or {}
    target = (clar.get("target_module") or "").strip().lower()
    if target:
        if target in valid:
            return target
        for gid, kws in _GROUP_KEYWORDS:
            if any(k in target for k in kws):
                return gid

    hay = f"{module_name} {route}".lower()
    for gid, kws in _GROUP_KEYWORDS:
        if any(k in hay for k in kws):
            return gid
    return "leads"
