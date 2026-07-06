"""
Agentic lint-repair loop — the deterministic linter as an IN-LOOP tool.

WHY THIS EXISTS
---------------
Today a single generator call tries to render a whole page at once, drops the
hardest parts (modals, grouping logic, some actions), and only the downstream
critique gate patches around the edges. This module closes that gap by giving
the generator a tight, self-correcting loop BEFORE the expensive vision-critique
gate runs:

    draft (one coherent full-page pass)  ->  ds_lint  ->  fix the offending
    section(s)  ->  ds_lint  ->  ... until clean or bounded-out.

DESIGN CHOICES (why this shape, not "render section-by-section from scratch")
----------------------------------------------------------------------------
  • Coherence first. The initial full-page draft is the backbone — shared state,
    imports, and cross-section wiring already exist. We only REWRITE the sections
    the linter flags, using the existing section-marker patch/merge infra
    (`section_tags`). This avoids the incoherent-assembly failure mode of
    generating each section in isolation.
  • Deterministic signal. ds_lint is fast, reproducible, and needs no browser —
    so the agent sees a concrete, specific error ("missing group header:
    overdue") and fixes exactly that, immediately, instead of waiting a full
    render/critique cycle.
  • Small, cheap tasks. Each repair is one section (1–2K tokens) at the cheaper
    `editor` stage, which is gpt-5.x's sweet spot — much higher success rate than
    one 10K-token page attempt.
  • The vision critic remains the final gate. This loop raises completeness; it
    does NOT replace the semantic/visual review that catches what a rule-based
    linter cannot.

Opt out with MODGEN_AGENTIC_LINT=0. Iterations bounded by
MODGEN_AGENTIC_LINT_ITERS (default 3).
"""

from __future__ import annotations

import json
import os
import re
from collections import OrderedDict
from dataclasses import asdict, is_dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from section_tags import (
    list_section_ids,
    build_targeted_patch_prompt,
    build_full_patch_prompt,
    apply_partial_merge,
)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def agentic_enabled() -> bool:
    return os.environ.get("MODGEN_AGENTIC_LINT", "1").strip().lower() \
        not in ("0", "false", "no", "off")


def _max_iters() -> int:
    v = os.environ.get("MODGEN_AGENTIC_LINT_ITERS", "3").strip()
    return int(v) if v.isdigit() and int(v) > 0 else 3


# A focused system prompt for SECTION-scoped repairs. The model must return only
# the updated section block(s) so `apply_partial_merge` can splice them back in
# without disturbing the rest of the (already-coherent) page.
REPAIR_SYSTEM = """\
You are a senior React engineer fixing ONE section of an existing,
design-system-faithful page. You are given the current section (wrapped in
{/* SECTION: <id> */} ... {/* END SECTION: <id> */} markers) and a list of
concrete findings from a deterministic linter.

HARD RULES:
1. Return ONLY the updated section block(s), each still wrapped in its exact
   {/* SECTION: <id> */} ... {/* END SECTION: <id> */} markers. Do NOT return the
   whole file, imports, helper components, or `export default`. No markdown fences.
2. Keep the section's existing design-system components and overall structure;
   ADD or CORRECT only what the findings call out — do not rewrite what works.
3. Implement every required action as a REAL control (button/menu) wired via
   local React state, collecting its inputs (e.g. open a modal) and respecting
   its guard (disable/hide when the guard fails).
4. For grouped lists, render each required group as a VISIBLY separated group
   with its header, each populated with realistic rows.
5. Styling only via var(--token); realistic domain mock data — never "lorem",
   "example.com", "John Doe", or 2023 dates.
"""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _d(x: Any) -> Any:
    return asdict(x) if is_dataclass(x) else dict(x)


def _clean(raw: str) -> str:
    code = (raw or "").strip()
    if code.startswith("```"):
        code = re.sub(r"^```[a-zA-Z]*\n?", "", code)
        code = re.sub(r"\n?```$", "", code)
    return code.strip()


def _has_page(code: str) -> bool:
    return bool(re.search(r"\b(function|class|const)\s+Page\b", code))


def _section_spec_map(spec: Any) -> Dict[str, Dict[str, Any]]:
    """Compact per-section spec the repair model needs to fill a gap correctly
    (which actions/inputs, which groups, which columns)."""
    out: Dict[str, Dict[str, Any]] = {}
    for s in spec.sections:
        out[s.id] = {
            "id": s.id,
            "name": s.name,
            "layout": s.layout,
            "grouping": s.grouping,
            "fields": [f.name for f in s.fields],
            "interactions": [_d(i) for i in s.interactions],
            "filters": [_d(f) for f in s.filters],
            "summary_metrics": [m.label for m in s.summary_metrics],
        }
    return out


def _section_feedback(sid: str, msgs: List[str], spec_detail: Optional[Dict[str, Any]]) -> str:
    lines = [f"Fix these deterministic-linter findings in section '{sid}':"]
    lines += [f"  - {m}" for m in msgs]
    if spec_detail:
        lines.append("")
        lines.append("This section's spec (implement it fully):")
        lines.append(json.dumps(spec_detail, indent=2))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------

def repair_with_lint(
    code: str,
    spec: Any,
    bundle: Any,
    *,
    call_llm: Callable[..., str],
    llm_cfg: Tuple[str, str, str, Any],
    global_system_prompt: str,
    log: List[str],
    stage: str = "editor",
    max_iterations: Optional[int] = None,
) -> str:
    """Run the linter → fix → re-lint loop over `code` and return the repaired code.

    Args:
      code:                the initial full-page draft (with section markers).
      spec, bundle:        the ModuleSpec / ContextBundle for this run.
      call_llm:            the shared `_call_llm(system, user, provider, model,
                           api_key, cfg=..., temperature=..., stage=...)` callable.
      llm_cfg:             (provider_name, model, api_key, cfg) for the repair
                           stage (typically the cheaper `editor` stage).
      global_system_prompt: system prompt used for whole-file (non-section) patches.
      log:                 mutated in place with progress lines.

    Never raises for LLM/merge errors — on trouble it logs and returns the best
    code it has, leaving any residue to the downstream critique gate.
    """
    from stage4b_critic.ds_lint import lint_findings

    provider_name, model, api_key, cfg = llm_cfg
    iters = max_iterations if max_iterations is not None else _max_iters()
    spec_map = _section_spec_map(spec)

    for i in range(iters):
        hard = [f for f in lint_findings(code, spec, bundle) if f["level"] == "hard"]
        if not hard:
            log.append("[agentic-lint] linter clean"
                       + (f" after {i} repair pass(es)." if i else " — draft passed, no repair needed."))
            return code

        tagged = set(list_section_ids(code))
        by_section: "OrderedDict[str, List[str]]" = OrderedDict()
        global_msgs: List[str] = []
        for f in hard:
            sid = f.get("section_id")
            if sid and sid in tagged:
                by_section.setdefault(sid, []).append(f["message"])
            else:
                global_msgs.append(f["message"])

        log.append(f"[agentic-lint] pass {i + 1}/{iters}: {len(hard)} hard finding(s) → "
                   f"{len(by_section)} section patch(es)"
                   + (f" + 1 global patch ({len(global_msgs)} item(s))" if global_msgs else "")
                   + ".")

        progressed = False

        # --- section-scoped repairs (small, focused, cheap) ---
        for sid, msgs in by_section.items():
            feedback = _section_feedback(sid, msgs, spec_map.get(sid))
            prompt = build_targeted_patch_prompt([sid], code, feedback)
            try:
                raw = call_llm(REPAIR_SYSTEM, prompt, provider_name, model, api_key,
                               cfg=cfg, temperature=0.2, stage=stage)
            except Exception as e:  # noqa: BLE001
                log.append(f"[agentic-lint] section '{sid}' repair call failed: {e}")
                continue
            try:
                merged, ids = apply_partial_merge(_clean(raw), code)
            except Exception as e:  # noqa: BLE001
                log.append(f"[agentic-lint] section '{sid}' merge failed: {e}")
                continue
            if ids:
                code = merged
                progressed = True
                log.append(f"[agentic-lint] patched section '{sid}' ({'; '.join(msgs)}).")
            else:
                log.append(f"[agentic-lint] section '{sid}' patch produced no matching block — skipped.")

        # --- global repairs (whole-file, coherence-guarded) ---
        if global_msgs:
            prompt = build_full_patch_prompt(code, "; ".join(global_msgs))
            try:
                raw = call_llm(global_system_prompt, prompt, provider_name, model, api_key,
                               cfg=cfg, temperature=0.2, stage=stage)
                new_code = _clean(raw)
                # Accept only if it still defines Page and did not DROP sections.
                if new_code and _has_page(new_code) \
                        and len(list_section_ids(new_code)) >= len(tagged):
                    code = new_code
                    progressed = True
                    log.append(f"[agentic-lint] applied global patch ({'; '.join(global_msgs)}).")
                else:
                    log.append("[agentic-lint] global patch rejected (would drop sections/Page) — skipped.")
            except Exception as e:  # noqa: BLE001
                log.append(f"[agentic-lint] global repair call failed: {e}")

        if not progressed:
            log.append("[agentic-lint] no progress this pass — stopping early.")
            break

    remaining = [f["message"] for f in lint_findings(code, spec, bundle) if f["level"] == "hard"]
    if remaining:
        preview = "; ".join(remaining[:3]) + ("…" if len(remaining) > 3 else "")
        log.append(f"[agentic-lint] {len(remaining)} hard finding(s) remain after repair "
                   f"(handing off to the critique gate): {preview}")
    return code
