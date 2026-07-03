"""
Section-tagged partial edits (Phase 2).

Generators wrap each ModuleSpec section in stable markers:
  JSX:  {/* SECTION: <id> */} ... {/* END SECTION: <id> */}
  HTML: <!-- SECTION: <id> --> ... <!-- END SECTION: <id> -->

Modify/patch mode can send only the matched section(s) to the editor model and
merge the response back into the full file.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

MARKER_START_JSX = re.compile(r"\{\s*/\*\s*SECTION:\s*([^\s*]+)\s*\*/\s*\}")
MARKER_END_JSX = re.compile(r"\{\s*/\*\s*END\s+SECTION:\s*([^\s*]+)\s*\*/\s*\}")
MARKER_START_HTML = re.compile(r"<!--\s*SECTION:\s*([^\s-]+)\s*-->", re.IGNORECASE)
MARKER_END_HTML = re.compile(r"<!--\s*END\s+SECTION:\s*([^\s-]+)\s*-->", re.IGNORECASE)


def detect_format(code: str) -> str:
    if MARKER_START_JSX.search(code):
        return "jsx"
    if MARKER_START_HTML.search(code):
        return "html"
    return "unknown"


def list_section_ids(code: str) -> List[str]:
    fmt = detect_format(code)
    if fmt == "jsx":
        return MARKER_START_JSX.findall(code)
    if fmt == "html":
        return MARKER_START_HTML.findall(code)
    return []


def _section_spans(code: str, fmt: str) -> List[Tuple[str, int, int, int, int]]:
    """Return (id, start_marker_start, start_marker_end, end_marker_start, end_marker_end)."""
    if fmt == "jsx":
        starts = list(MARKER_START_JSX.finditer(code))
        ends = {m.group(1): m for m in MARKER_END_JSX.finditer(code)}
    elif fmt == "html":
        starts = list(MARKER_START_HTML.finditer(code))
        ends = {m.group(1): m for m in MARKER_END_HTML.finditer(code)}
    else:
        return []

    spans: List[Tuple[str, int, int, int, int]] = []
    for sm in starts:
        sid = sm.group(1)
        em = ends.get(sid)
        if not em or em.start() <= sm.end():
            continue
        spans.append((sid, sm.start(), sm.end(), em.start(), em.end()))
    return spans


def extract_sections(code: str) -> Dict[str, str]:
    """Map section id -> inner body (between start/end markers, exclusive)."""
    fmt = detect_format(code)
    out: Dict[str, str] = {}
    for sid, _, s_end, e_start, _ in _section_spans(code, fmt):
        out[sid] = code[s_end:e_start]
    return out


def extract_prefix(code: str) -> str:
    fmt = detect_format(code)
    if fmt == "jsx":
        m = MARKER_START_JSX.search(code)
    elif fmt == "html":
        m = MARKER_START_HTML.search(code)
    else:
        return code
    return code[: m.start()] if m else code


def match_sections_for_feedback(feedback: str, spec_sections: List[Any]) -> List[str]:
    fb = feedback.lower()
    fb_tokens = set(re.findall(r"[a-z0-9]+", fb))
    matched: List[str] = []

    for s in spec_sections:
        sid = (getattr(s, "id", None) or s.get("id", "")).strip()
        name = (getattr(s, "name", None) or s.get("name", "")).strip()
        if not sid:
            continue
        sid_l = sid.lower()
        name_l = name.lower()

        if sid_l in fb or sid_l.replace("-", " ") in fb:
            matched.append(sid)
            continue
        if name_l and name_l in fb:
            matched.append(sid)
            continue

        id_tokens = {t for t in re.split(r"[-_]", sid_l) if len(t) > 2}
        name_tokens = {t for t in re.findall(r"[a-z0-9]+", name_l) if len(t) > 3}
        if name_tokens and name_tokens <= fb_tokens:
            matched.append(sid)
            continue
        # Require all id tokens in feedback (e.g. "task-toolbar" needs both words).
        if id_tokens and id_tokens <= fb_tokens:
            matched.append(sid)
            continue
        overlap = id_tokens & fb_tokens
        if overlap and any(len(t) > 4 for t in overlap):
            matched.append(sid)

    return list(dict.fromkeys(matched))


def select_sections_to_edit(code: str, feedback: str, spec_sections: List[Any]) -> List[str]:
    tagged = set(list_section_ids(code))
    if not tagged:
        return []
    matched = match_sections_for_feedback(feedback, spec_sections)
    return [m for m in matched if m in tagged]


def section_tag_instructions(fmt: str, section_ids: List[str]) -> str:
    ids = ", ".join(section_ids) if section_ids else "(each spec section id)"
    if fmt == "html":
        return (
            "SECTION MARKERS (mandatory): wrap every spec section in HTML comments:\n"
            f"  <!-- SECTION: <id> --> ... <!-- END SECTION: <id> -->\n"
            f"Use these exact ids from the spec: {ids}.\n"
            "Wrap page chrome (page header / toolbar) in <!-- SECTION: page-chrome --> if needed.\n"
        )
    return (
        "SECTION MARKERS (mandatory): wrap every spec section in JSX comments:\n"
        f"  {{/* SECTION: <id> */}} ... {{/* END SECTION: <id> */}}\n"
        f"Use these exact ids from the spec: {ids}.\n"
        "Wrap page chrome (PageHeader / Toolbar) in {/* SECTION: page-chrome */} if needed.\n"
    )


def build_targeted_patch_prompt(
    section_ids: List[str],
    code: str,
    feedback: str,
) -> str:
    fmt = detect_format(code)
    sections = extract_sections(code)
    blocks: List[str] = []
    for sid in section_ids:
        body = sections.get(sid, "")
        if fmt == "html":
            blocks.append(f"<!-- SECTION: {sid} -->\n{body}\n<!-- END SECTION: {sid} -->")
        else:
            blocks.append(f"{{/* SECTION: {sid} */}}\n{body}\n{{/* END SECTION: {sid} */}}")

    ids_csv = ", ".join(section_ids)
    if fmt == "html":
        wrap = "each block as <!-- SECTION: <id> --> ... <!-- END SECTION: <id> -->"
    else:
        wrap = "each block as {/* SECTION: <id> */} ... {/* END SECTION: <id> */}"

    return (
        "=== TARGETED SECTION PATCH (Phase 2) ===\n"
        f"Edit ONLY these section(s): {ids_csv}.\n"
        f"Return ONLY the updated section block(s), {wrap}.\n"
        "Do NOT return the full file, imports, <!DOCTYPE>, or markdown fences.\n"
        "All other sections stay unchanged — we merge your blocks into the file.\n\n"
        f"FIXES TO APPLY:\n{(feedback or '').strip()}\n\n"
        "--- CURRENT SECTION(S) ---\n"
        + "\n\n".join(blocks)
        + "\n--- END SECTION(S) ---\n"
    )


def build_full_patch_prompt(prior_code: str, feedback: str, *, limit: int = 14000) -> str:
    fb = (feedback or "").strip() or "Improve fidelity to the requirements and design system."
    return (
        "=== REVISION MODE — PATCH THE EXISTING FILE ===\n"
        "You are REVISING the file below. Apply ONLY the fixes listed, keep\n"
        "everything that already works, and return the COMPLETE updated file.\n"
        "Do NOT start over or drop existing sections.\n"
        f"FIXES TO APPLY:\n{fb}\n\n"
        "--- CURRENT FILE ---\n"
        f"{prior_code[:limit]}\n"
        "--- END CURRENT FILE ---\n"
    )


def build_patch_block(
    prior_code: Optional[str],
    feedback: Optional[str],
    spec_sections: Optional[List[Any]] = None,
    *,
    llm_stage: str = "generator",
    char_limit: int = 14000,
) -> str:
    if not prior_code:
        return ""
    if llm_stage == "editor" and spec_sections:
        targets = select_sections_to_edit(prior_code, feedback or "", spec_sections)
        if targets:
            return build_targeted_patch_prompt(targets, prior_code, feedback or "")
    return build_full_patch_prompt(prior_code, feedback or "", limit=char_limit)


def parse_partial_updates(raw: str, fmt: str) -> Dict[str, str]:
    code = raw.strip()
    if code.startswith("```"):
        code = re.sub(r"^```[a-zA-Z]*\n?", "", code)
        code = re.sub(r"\n?```$", "", code).strip()

    if fmt == "jsx":
        starts = list(MARKER_START_JSX.finditer(code))
        ends = {m.group(1): m for m in MARKER_END_JSX.finditer(code)}
    elif fmt == "html":
        starts = list(MARKER_START_HTML.finditer(code))
        ends = {m.group(1): m for m in MARKER_END_HTML.finditer(code)}
    else:
        return {}

    updates: Dict[str, str] = {}
    for sm in starts:
        sid = sm.group(1)
        em = ends.get(sid)
        if not em or em.start() <= sm.end():
            continue
        updates[sid] = code[sm.end() : em.start()]
    return updates


def merge_updates(original: str, updates: Dict[str, str], fmt: str) -> str:
    if not updates:
        raise ValueError("no section updates to merge")
    merged = original
    spans = sorted(_section_spans(merged, fmt), key=lambda x: x[1], reverse=True)
    applied = 0
    for sid, _, s_end, e_start, e_end in spans:
        if sid not in updates:
            continue
        inner = updates[sid]
        merged = merged[:s_end] + inner + merged[e_start:e_end] + merged[e_end:]
        applied += 1
    if applied == 0:
        raise ValueError("no matching section markers in original file")
    return merged


def looks_like_partial_response(raw: str, prior_code: str) -> bool:
    fmt = detect_format(prior_code)
    if fmt == "unknown":
        return False
    updates = parse_partial_updates(raw, fmt)
    if not updates:
        return False
    if fmt == "jsx" and "export default Page" in raw:
        return False
    if fmt == "html" and raw.lstrip().lower().startswith("<!doctype"):
        return False
    return True


def apply_partial_merge(
    raw: str,
    prior_code: str,
) -> Tuple[str, List[str]]:
    """If raw is a partial section response, merge into prior_code. Returns (code, merged_ids)."""
    fmt = detect_format(prior_code)
    if not looks_like_partial_response(raw, prior_code):
        return raw, []
    updates = parse_partial_updates(raw, fmt)
    merged = merge_updates(prior_code, updates, fmt)
    return merged, list(updates.keys())
