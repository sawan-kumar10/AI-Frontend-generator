"""
Deterministic design-system / requirement linter (Fix #2).

The vision critic is subjective — in one run it scored a page 85 with offbrand=0
while the primary button was clearly the wrong color. This linter is the
objective counterpart: fast, reproducible, no LLM, no network. It reads the
GENERATED source and checks concrete, requirement-derived facts:

  • every required group header is present (grouped-list sections),
  • every required interaction/action is present,
  • the required search/filters are present and NOT duplicated,
  • an entity-detail-tab did not clone a list-report's export toolbar,
  • the table is actually populated (not a single placeholder row),
  • no obvious placeholder data (lorem / example.com / John Doe / 2023 dates),
  • the primary action uses the brand ACTION token, not a stray blue.

It is design-system / codebase agnostic: every expectation is derived from the
SPEC and from the imported design system's own tokens — nothing is hard-coded to
any product. Findings are split into `hard` (gate-failing) and `soft` (advisory,
folded into feedback).
"""

from __future__ import annotations
import re
from typing import Any, Dict, List

from schemas.models import ModuleSpec, ContextBundle


# group label → tokens that count as "present" (kept generic + a few synonyms)
_GROUP_SYNONYMS = {
    "today": ["today"],
    "overdue": ["overdue", "past due", "past-due"],
    "upcoming": ["upcoming", "coming up", "soon", "future"],
    "done": ["done", "completed", "complete", "closed", "finished"],
    "cancelled": ["cancelled", "canceled"],
}
_STOP = {"by", "due", "bucket", "status", "and", "or", "the", "of", "into", "date", ":"}


def _low(s: str) -> str:
    return (s or "").lower()


def _grouping_labels(grouping: str) -> List[str]:
    """Split a plain-language grouping description into individual group phrases."""
    g = _low(grouping)
    g = re.sub(r"^\s*by\s+[a-z ]*bucket\s*:\s*", "", g)  # drop "by due bucket:" prefix
    parts = re.split(r"[/,]| and ", g)
    labels = []
    for p in parts:
        toks = [w for w in re.findall(r"[a-z][a-z-]+", p) if w not in _STOP]
        if toks:
            labels.append(" ".join(toks).strip())
    return labels


def _present(label: str, src: str) -> bool:
    """Is a group label (or a synonym / its main token) present in the source?"""
    label = label.strip()
    if not label:
        return True
    if label in src:
        return True
    # main token + synonyms
    main = label.split()[-1]
    candidates = set([label, main]) | set(_GROUP_SYNONYMS.get(main, []))
    for key, syns in _GROUP_SYNONYMS.items():
        if key in label:
            candidates.update(syns + [key])
    return any(c in src for c in candidates)


def lint_source(source: str, spec: ModuleSpec, bundle: ContextBundle) -> Dict[str, List[str]]:
    hard: List[str] = []
    soft: List[str] = []
    src = _low(source or "")
    if not src.strip():
        return {"hard": [], "soft": []}

    page_type = _low(spec.page_type)

    # --- 1. Required group headers (grouped-list sections) ---
    for s in spec.sections:
        if _low(s.layout) == "grouped-list" and s.grouping:
            for label in _grouping_labels(s.grouping):
                if not _present(label, src):
                    hard.append(f"Missing group header for '{label}' (section '{s.name}' is a grouped list).")

    # --- 2. Required interactions/actions ---
    for s in spec.sections:
        for it in s.interactions:
            action = _low(it.action)
            label = _low(it.label)
            hit = (label and label in src) or (action and action in src)
            # a couple of common verb aliases
            if not hit and action in ("add", "create"):
                hit = ("add " in src) or ("create" in src) or ("new " in src)
            if not hit:
                hard.append(f"Missing action control: '{it.label or it.action}'.")

    # --- 3. Filters present and not duplicated ---
    filters = [f for s in spec.sections for f in s.filters]
    for f in filters:
        if _low(f.control) == "search":
            continue  # handled by the search-box check below
        field = _low(f.field)
        if field and field not in src:
            soft.append(f"Filter for '{f.field}' not clearly present.")
    # duplicate search boxes → the double-toolbar tell. Count DISTINCT search
    # inputs (a single input matching both type=search and a search placeholder
    # must not be double-counted).
    input_tags = re.findall(r"<input[^>]*>", src)
    search_inputs = [t for t in input_tags
                     if re.search(r'type\s*=\s*["\']search["\']', t)
                     or re.search(r'placeholder\s*=\s*["\'][^"\']*search', t)]
    if len(search_inputs) >= 2:
        msg = f"Duplicate search inputs detected ({len(search_inputs)}); render exactly one."
        # "exactly one search" is a hard rule for a detail tab (the collision we
        # saw); elsewhere a second search is only advisory.
        (hard if page_type == "entity-detail-tab" else soft).append(msg)

    # --- 4. entity-detail-tab must NOT carry a list-report export toolbar ---
    if page_type == "entity-detail-tab":
        report_chrome = [t for t in ("csv", "excel", "manage columns", "select date range")
                         if t in src]
        # 'pdf' alone is common; require it alongside another export term
        if "pdf" in src and ("csv" in src or "excel" in src):
            report_chrome.append("pdf")
        if report_chrome:
            hard.append("Detail-tab shows a list-report/export toolbar "
                        f"({', '.join(sorted(set(report_chrome)))}); remove it on a detail tab.")

    # --- 5. Table actually populated (not a single placeholder row) ---
    field_keys = []
    for s in spec.sections:
        for fl in s.fields[:2]:
            field_keys.append(_low(fl.name))
    row_count = 0
    for key in field_keys:
        if key:
            row_count = max(row_count, len(re.findall(re.escape(key) + r"\s*:", src)))
    if field_keys:
        if row_count <= 1:
            hard.append("The list appears to contain 0–1 data rows; populate every group with realistic rows.")
        elif row_count < 8:
            soft.append(f"Only ~{row_count} rows detected; add more so each group is populated.")

    # --- 6. Obvious placeholder data ---
    for bad in ("lorem", "example.com"):
        if bad in src:
            hard.append(f"Placeholder data '{bad}' present; use realistic domain data.")
    for weak in ("john doe", "jane smith", "2023-", "foo bar"):
        if weak in src:
            soft.append(f"Generic placeholder '{weak}' present; prefer realistic domain values.")

    # --- 7. Primary CTA should use the brand ACTION token ---
    has_primary_action = any(_low(it.action) in ("add", "create")
                             for s in spec.sections for it in s.interactions)
    token_names = {(_low(t.name)) for t in bundle.design_system.tokens}
    has_cta_token = any("cta" in n or "accent" in n for n in token_names)
    if has_primary_action and has_cta_token and "--cta" not in src and "accent" not in src:
        soft.append("Primary action may not use the brand action color "
                    "(the --cta/accent token is never referenced).")

    # de-dup while preserving order
    def _dedup(xs):
        seen, out = set(), []
        for x in xs:
            if x not in seen:
                seen.add(x); out.append(x)
        return out

    return {"hard": _dedup(hard), "soft": _dedup(soft)}
