"""
Relevance-based example retrieval (Lever #3).

The old pipeline always fed Stage 4 the FIRST design-system screen as the page
to imitate, regardless of what was being built — so a task planner got styled
like a call-log report. This module instead scores every captured example page
against the SPEC being built and returns the most relevant one(s).

It is deterministic (no LLM, no network), cheap, and fully design-system /
codebase agnostic: relevance is pure text overlap between the request's intent
and each example's metadata (+ a light structural signal from its markup). A
different imported design system simply yields a different set of examples to
rank — nothing here is hard-coded to any product.
"""

from __future__ import annotations
import re
from typing import List, Dict

from schemas.models import ModuleSpec, ContextBundle, ExamplePage


_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "for", "with", "in", "on", "by",
    "this", "that", "page", "view", "module", "build", "create", "show", "shows",
    "let", "lets", "user", "users", "each", "its", "their", "which", "what",
    "should", "into", "from", "all", "any", "new", "existing", "app", "product",
    "data", "list", "table", "screen", "kit", "index", "html", "occams", "connect",
}


def _tokens(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-zA-Z][a-zA-Z0-9]{2,}", (text or "").lower())
            if w not in _STOP]


def _spec_query(spec: ModuleSpec) -> Dict[str, List[str]]:
    """Two token buckets: strong signals (page type / layout / structure) and
    general domain words (module + requirements). Kept separate so structural
    matches can be weighted higher than incidental domain-word overlap."""
    strong: List[str] = []
    general: List[str] = []

    strong += _tokens(spec.page_type)
    strong += _tokens(spec.parent_entity)
    for s in spec.sections:
        strong += _tokens(s.layout)
        strong += _tokens(s.grouping)
        strong += _tokens(s.name)
        for comp in s.design_components:
            strong += _tokens(comp)
        # actions/filters/metrics describe what KIND of page this is
        for it in s.interactions:
            strong += _tokens(it.action)
        for fl in s.filters:
            strong += _tokens(fl.field)

    general += _tokens(spec.module_name)
    general += _tokens(spec.description)
    general += _tokens(spec.raw_requirements)[:120]
    return {"strong": strong, "general": general}


def _example_doc(ex: ExamplePage) -> Dict[str, List[str]]:
    """Tokens describing an example: metadata (high value) + a shallow read of
    its markup structure (tag/class hints — layout signal, not content)."""
    meta = _tokens(f"{ex.name} {ex.section} {ex.subtitle} {ex.kind}")
    # structural hints from markup: class names + a few structural tags
    struct = _tokens(" ".join(re.findall(r'class="([^"]+)"', ex.html or "")[:200]))
    struct += _tokens(" ".join(re.findall(r"<(table|form|nav|aside|header|section|ul|tabs)", ex.html or "")))
    return {"meta": meta, "struct": struct}


def _score(query: Dict[str, List[str]], doc: Dict[str, List[str]]) -> float:
    q_strong, q_general = set(query["strong"]), set(query["general"])
    d_meta, d_struct = set(doc["meta"]), set(doc["struct"])
    d_all = d_meta | d_struct
    if not (q_strong or q_general) or not d_all:
        return 0.0
    # Weight: strong/structural agreement matters most; metadata overlap next;
    # general domain-word overlap is a mild tiebreaker.
    s = 0.0
    s += 3.0 * len(q_strong & d_meta)
    s += 2.0 * len(q_strong & d_struct)
    s += 1.5 * len(q_general & d_meta)
    s += 0.5 * len(q_general & d_struct)
    # small normalization so a huge example doesn't win on sheer size
    s /= (1.0 + 0.02 * len(d_all))
    return s


def select_examples(spec: ModuleSpec, bundle: ContextBundle, k: int = 1) -> List[ExamplePage]:
    """Return up to k examples ranked by relevance to the spec. Falls back to
    the captured examples (or legacy example_html) in order if scoring is flat."""
    examples = list(bundle.design_system.examples or [])
    if not examples:
        legacy = (bundle.design_system.example_html or "").strip()
        return [ExamplePage(name="example", kind="screen", html=legacy)] if legacy else []

    q = _spec_query(spec)
    ranked = sorted(examples, key=lambda ex: _score(q, _example_doc(ex)), reverse=True)
    # If every score is 0 (e.g. heuristic spec with almost no signal), keep the
    # original manifest order (screens first) rather than a random tie order.
    if all(_score(q, _example_doc(ex)) == 0.0 for ex in ranked):
        ranked = examples
    return ranked[:max(1, k)]


def select_example_html(spec: ModuleSpec, bundle: ContextBundle) -> str:
    """Convenience: the single most relevant example's markup (or '')."""
    picks = select_examples(spec, bundle, k=1)
    return picks[0].html if picks else ""
