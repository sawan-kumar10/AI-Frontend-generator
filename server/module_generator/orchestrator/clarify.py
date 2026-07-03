"""
Clarifying-questions options — derived from the Stage 1 context bundle.

Before planning, the pipeline pauses and asks the human a few grounded
questions so the generated page matches the product's real module structure,
API expectations, and reference pages — instead of guessing.

All option lists here are extracted from the ingested repo (routes, component
folders, page-like components), so the dashboard offers real choices rather
than a blank text box.
"""

from __future__ import annotations
import re
from typing import Dict, Any, List

from schemas.models import ContextBundle


# Human-friendly labels for common top-level route segments / component folders.
_MODULE_LABELS = {
    "reports": "Reports",
    "leads": "Leads",
    "opportunities": "Opportunities",
    "communications": "Communications",
    "communication": "Communications",
    "finance": "Finance",
    "invoice": "Invoices",
    "invoices": "Invoices",
    "past-due-invoice": "Past Due Invoices",
    "projects": "Projects",
    "contacts": "Contacts",
    "user-management": "User Management",
    "usermanagement": "User Management",
    "documents": "Documents",
    "document": "Documents",
    "payroll": "Payroll",
    "affiliates": "Affiliates",
    "affiliate": "Affiliates",
    "dashboard": "Dashboard",
    "settings": "Settings",
}

_PAGE_RE = re.compile(r"(report|dashboard|analytics|page|list|detail|overview)", re.I)


def _titleize(seg: str) -> str:
    seg = seg.replace("-", " ").replace("_", " ").strip()
    return _MODULE_LABELS.get(seg.lower(), seg.title() if seg else seg)


# Folders under src/components that are shared infra, not product modules.
_NON_MODULE_FOLDERS = {
    "common", "access", "tabs", "phone-country", "validationschemas",
    "validationlibrary", "helpers", "modals", "ui", "shared", "utils",
    "hooks", "layout", "layouts",
}


def detect_modules(bundle: ContextBundle) -> List[Dict[str, str]]:
    """Derive the app's real modules from route prefixes and component folders.

    A module is a route prefix that groups multiple pages, or a dedicated
    component sub-folder. Singleton utility routes (my-profile, create-lead,
    access-denied, …) are intentionally excluded. Options are deduped by label.
    """
    # Count how many routes sit under each first-segment prefix.
    prefix_counts: Dict[str, int] = {}
    for route in bundle.repo.routes:
        path = (route.path or "").strip("/")
        if not path:
            continue
        seg = path.split("/")[0]
        if not seg or seg.startswith(":"):
            continue
        prefix_counts[seg.lower()] = prefix_counts.get(seg.lower(), 0) + 1

    by_label: Dict[str, str] = {}  # label -> value(key)

    def add(key: str, label: str):
        by_label.setdefault(label, key)

    # 1) Component sub-folders are strong module signals.
    for rel in bundle.repo.reusable_dirs or []:
        m = re.search(r"components/([A-Za-z0-9_-]+)/?$", rel)
        if not m:
            continue
        key = m.group(1).lower()
        if key in _NON_MODULE_FOLDERS:
            continue
        add(key, _MODULE_LABELS.get(key, _titleize(m.group(1))))

    # 2) Route prefixes that group 2+ pages (skip singleton utility routes).
    for key, count in prefix_counts.items():
        if count < 2 and key not in _MODULE_LABELS:
            continue
        add(key, _MODULE_LABELS.get(key, _titleize(key)))

    modules = [{"value": v, "label": k} for k, v in by_label.items()]
    modules.sort(key=lambda m: m["label"])
    return modules


def detect_reference_pages(bundle: ContextBundle, limit: int = 25) -> List[Dict[str, str]]:
    """Candidate existing pages the new page could mirror."""
    pages: List[Dict[str, str]] = []
    seen = set()
    for comp in bundle.repo.components or []:
        if not _PAGE_RE.search(comp.name):
            continue
        # skip obvious non-page helpers and backup/scratch files
        if re.search(r"(filter|pagination|container|loader|infinity|example)", comp.name, re.I):
            continue
        if re.search(r"(backup|copy|old|test|-\d{1,2}-)", comp.name, re.I):
            continue
        if comp.name in seen:
            continue
        seen.add(comp.name)
        pages.append({"value": comp.name, "label": comp.name, "file": comp.file})
        if len(pages) >= limit:
            break
    return pages


def build_clarification_options(bundle: ContextBundle,
                                api_enabled: bool = True) -> Dict[str, Any]:
    """The full option set surfaced to the dashboard for the clarify step."""
    opts: Dict[str, Any] = {
        "modules": detect_modules(bundle),
        "reference_pages": detect_reference_pages(bundle),
        "functional_depths": [
            {"value": "ui_only", "label": "UI implementation only"},
            {"value": "functional", "label": "Fully functional (search, filters, pagination, actions)"},
        ],
        "api_enabled": api_enabled,
    }
    if api_enabled:
        opts["api_modes"] = [
            {"value": "mock", "label": "Mock data shaped like the API fields (recommended)"},
            {"value": "live", "label": "Wire to the backend APIs now"},
        ]
    else:
        opts["api_modes"] = [
            {"value": "mock", "label": "Mock / inferred fields (no API file uploaded)"},
        ]
    return opts


def default_clarification() -> Dict[str, Any]:
    """Sensible defaults if the clarify step is skipped."""
    return {
        "target_module": "",
        "api_mode": "mock",
        "reference_page": "",
        "functional_depth": "functional",
        "module_rules": "",
    }


def clarification_summary(ans: Dict[str, Any], options: Dict[str, Any]) -> str:
    """One-line-per-answer summary appended to the planner description."""
    if not ans:
        return ""
    mod_label = ans.get("target_module") or "(unspecified)"
    ref = ans.get("reference_page") or "(none)"
    api_mode = ans.get("api_mode") or "mock"
    depth = ans.get("functional_depth") or "functional"
    rules = (ans.get("module_rules") or "").strip()

    lines = [
        "[Clarifications provided by the human before planning]",
        f"- Target module: {mod_label}",
        f"- Reference page to mirror: {ref}",
        f"- API mode: {'wire to real backend endpoints' if api_mode == 'live' else 'use mock/placeholder data for now'}",
        f"- Scope: {'fully functional interactions (search, filters, pagination, actions)' if depth == 'functional' else 'UI implementation only'}",
    ]
    if rules:
        lines.append(f"- Module-specific components / business rules: {rules}")
    return "\n".join(lines)
