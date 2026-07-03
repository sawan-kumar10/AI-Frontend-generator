"""
Stage 4b — Render & Critique (the "eyes" of the pipeline).

WHY THIS EXISTS
---------------
Stage 5 checks that generated code COMPILES. It never checks that the page
actually LOOKS right or DOES what was asked. A human designer renders their
work, looks at it, notices what's missing, and fixes it. This stage gives the
pipeline that same loop: render the generated preview, look at it, and score it
against (a) the ORIGINAL requirements and (b) the design system's OWN tokens —
then hand actionable feedback back to Stage 4 for a bounded number of retries.

DESIGN-SYSTEM / CODEBASE AGNOSTIC
---------------------------------
Nothing here is hard-coded to any product:
  • the requirement checklist is derived from the ModuleSpec + its verbatim
    raw_requirements, whatever they are;
  • "on-brand" is judged only against the color tokens that were actually
    imported for THIS run (bundle.design_system.tokens), so a different design
    system simply yields a different palette to check against.

ROBUSTNESS
----------
  • Rendering is best-effort: Playwright → a local Puppeteer script → and if no
    browser is available, a STATIC-SOURCE critique (read the HTML/JSX text). The
    static path needs only an LLM key, so this stage runs in any environment.
  • If no LLM key is set, the stage SKIPS (passed=True) and never blocks a run.
"""

from __future__ import annotations
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))

from schemas.models import ModuleSpec, ContextBundle
from http_util import post_json
from llm import call_openai_responses, StageLLM
from stage4_html_generator import _resolve_llm  # reuse provider/key resolution


# Hard wall-clock cap for the (optional) screenshot render. The browser render is
# the one step with no natural timeout, so we run it in a subprocess we can KILL —
# otherwise a stalled Playwright launch/goto wedges the whole run and the UI spins
# forever even though a preview already exists. Set MODGEN_CRITIC_SCREENSHOT=0 to
# skip rendering entirely (headless servers fall back to source critique).
RENDER_TIMEOUT_S = int(os.environ.get("MODGEN_CRITIC_RENDER_TIMEOUT", "75"))
RENDER_ENABLED = os.environ.get("MODGEN_CRITIC_SCREENSHOT", "1").strip().lower() \
    not in ("0", "false", "no", "off")


# ---------------------------------------------------------------------------
# 1. Build the requirement checklist (from the spec — domain-agnostic)
# ---------------------------------------------------------------------------

def _checklist_from_spec(spec: ModuleSpec) -> Dict[str, Any]:
    """A structured list of things the page MUST show/do, derived from the spec.
    This is what the critic scores the rendered page against."""
    sections = []
    for s in spec.sections:
        sections.append({
            "section": s.name or s.id,
            "layout": s.layout,
            "grouping": s.grouping,
            "fields": [f.name for f in s.fields] if s.fields else [],
            "actions": [(i.label or i.action) for i in s.interactions],
            "filters": [f.field for f in s.filters],
            "summary_metrics": [m.label for m in s.summary_metrics],
            "states": s.states,
        })
    return {
        "page_type": spec.page_type,
        "parent_entity": spec.parent_entity,
        "sections": sections,
        "business_rules": spec.business_rules,
        "permissions": spec.permissions,
    }


def _brand_palette(bundle: ContextBundle, cap: int = 60) -> List[str]:
    """The color tokens imported for THIS design system — the only definition of
    'on-brand' the critic uses (so it generalizes to any imported DS)."""
    out = []
    for t in (bundle.design_system.tokens or []):
        if t.category == "color":
            out.append(f"{t.name}: {t.value}")
        if len(out) >= cap:
            break
    return out


# ---------------------------------------------------------------------------
# 2. Render the preview to a screenshot (best-effort)
# ---------------------------------------------------------------------------

def _screenshot_with_playwright(html_path: str, out_png: str) -> bool:
    """Render with Playwright in a SUBPROCESS so we can hard-kill it on timeout.

    Running Playwright in-process is unsafe here: `sync_playwright()`/`launch()`
    can block with no timeout, and a Python thread can't be force-killed. A
    subprocess can (`subprocess.run(timeout=...)` sends SIGKILL on expiry)."""
    uri = Path(html_path).as_uri()
    script = (
        "import sys\n"
        "try:\n"
        "    from playwright.sync_api import sync_playwright\n"
        "except Exception:\n"
        "    sys.exit(2)\n"
        "try:\n"
        "    with sync_playwright() as p:\n"
        "        b = p.chromium.launch(args=['--no-sandbox','--disable-setuid-sandbox'])\n"
        "        pg = b.new_page(viewport={'width':1400,'height':1000})\n"
        f"        pg.goto({uri!r}, wait_until='networkidle', timeout=45000)\n"
        "        pg.wait_for_timeout(2000)\n"
        f"        pg.screenshot(path={out_png!r}, full_page=True)\n"
        "        b.close()\n"
        "except Exception:\n"
        "    sys.exit(3)\n"
    )
    py = sys.executable or "python3"
    try:
        r = subprocess.run([py, "-c", script], capture_output=True,
                           timeout=RENDER_TIMEOUT_S)
        return r.returncode == 0 and os.path.exists(out_png)
    except Exception:
        return False


def _screenshot_with_puppeteer(html_path: str, out_png: str) -> bool:
    """Fallback: use a local `puppeteer`/`puppeteer-core` if node has one."""
    node = shutil.which("node")
    if not node:
        return False
    script = f"""
    (async () => {{
      let puppeteer;
      try {{ puppeteer = require('puppeteer'); }}
      catch (e) {{ try {{ puppeteer = require('puppeteer-core'); }} catch (e2) {{ process.exit(2); }} }}
      const opts = {{ headless: 'new', args: ['--no-sandbox','--disable-setuid-sandbox'] }};
      if (process.env.PUPPETEER_EXECUTABLE_PATH) opts.executablePath = process.env.PUPPETEER_EXECUTABLE_PATH;
      const b = await puppeteer.launch(opts);
      const pg = await b.newPage();
      await pg.setViewport({{ width: 1400, height: 1000 }});
      await pg.goto('file://{html_path}', {{ waitUntil: 'networkidle0', timeout: 60000 }});
      await new Promise(r => setTimeout(r, 2500));
      await pg.screenshot({{ path: '{out_png}', fullPage: true }});
      await b.close();
    }})().catch(() => process.exit(3));
    """
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(script)
            script_path = f.name
        r = subprocess.run([node, script_path], capture_output=True,
                           timeout=RENDER_TIMEOUT_S)
        return r.returncode == 0 and os.path.exists(out_png)
    except Exception:
        return False
    finally:
        try:
            os.unlink(script_path)
        except Exception:
            pass


def _render_screenshot(html_path: str, out_png: str) -> bool:
    if not html_path or not os.path.exists(html_path):
        return False
    if not RENDER_ENABLED:
        return False
    return _screenshot_with_playwright(html_path, out_png) or \
        _screenshot_with_puppeteer(html_path, out_png)


# ---------------------------------------------------------------------------
# 3. LLM critique (vision if we have a screenshot, else static source)
# ---------------------------------------------------------------------------

CRITIC_SYSTEM = """\
You are a meticulous design reviewer for a product team. You are given: (1) the
ORIGINAL requirements for a page, (2) a structured checklist derived from them,
(3) the product's brand color tokens, and (4) either a SCREENSHOT of the
generated page or its SOURCE. Judge ONLY against the requirements and the brand
palette provided — do not impose outside opinions.

Return STRICT JSON, no prose, no markdown fences:
{
  "passed": true|false,
  "score": 0-100,
  "missing": ["specific requirement or checklist item not satisfied", ...],
  "offbrand": ["specific color/spacing use that ignores the provided tokens", ...],
  "feedback": "concise, actionable instructions the generator can follow to fix the gaps"
}
Fail (passed=false) if any required section, grouping, action, filter, summary
metric, business rule, or the correct page_type is missing or wrong, or if
colors clearly ignore the brand tokens. Keep "feedback" specific and imperative."""


def _critique_payload_text(checklist: Dict[str, Any], palette: List[str],
                           raw_requirements: str, source: str) -> str:
    return (
        "=== ORIGINAL REQUIREMENTS ===\n" + (raw_requirements or "(not provided)") + "\n\n"
        "=== CHECKLIST DERIVED FROM REQUIREMENTS ===\n" + json.dumps(checklist, indent=2) + "\n\n"
        "=== BRAND COLOR TOKENS (the only definition of on-brand) ===\n" + "\n".join(palette) + "\n\n"
        "=== GENERATED PAGE SOURCE (no screenshot available) ===\n" + source[:24000]
    )


def _call_anthropic_vision(system: str, text: str, png_b64: Optional[str],
                           api_key: str, model: str) -> str:
    import time
    from token_usage import record_anthropic_response

    content: List[Dict[str, Any]] = [{"type": "text", "text": text}]
    if png_b64:
        content.insert(0, {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": png_b64},
        })
    t0 = time.monotonic()
    data = post_json(
        "https://api.anthropic.com/v1/messages",
        {"model": model, "max_tokens": 1500, "temperature": 0.2,
         "system": system, "messages": [{"role": "user", "content": content}]},
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                 "content-type": "application/json"},
        timeout=120,
    )
    record_anthropic_response("critic", model, data, int((time.monotonic() - t0) * 1000))
    return data["content"][0]["text"]


def _call_openai_vision(system: str, text: str, png_b64: Optional[str],
                        api_key: str, model: str,
                        cfg: Optional[StageLLM] = None) -> str:
    return call_openai_responses(
        system, text, api_key,
        model=model,
        effort=cfg.effort if cfg else None,
        verbosity=cfg.verbosity if cfg else None,
        json_mode=True,
        images=[png_b64] if png_b64 else None,
        max_output_tokens=cfg.max_output_tokens if cfg else 2000,
        timeout=cfg.timeout if cfg else 90,
        stage="critic",
    )


def _parse_verdict(raw: str) -> Dict[str, Any]:
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-z]*\n?", "", s)
        s = re.sub(r"\n?```$", "", s).strip()
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if m:
        s = m.group(0)
    obj = json.loads(s)
    return {
        "passed": bool(obj.get("passed", True)),
        "score": int(obj.get("score", 0)),
        "missing": obj.get("missing", []) or [],
        "offbrand": obj.get("offbrand", []) or [],
        "feedback": obj.get("feedback", "") or "",
    }


# ---------------------------------------------------------------------------
# 4. Public entry point
# ---------------------------------------------------------------------------

def critique_preview(
    preview_path: str,
    spec: ModuleSpec,
    bundle: ContextBundle,
    out_dir: str,
    provider: str = "auto",
    openai_model: str = "gpt-4o",
    min_score: int = 80,
) -> Dict[str, Any]:
    """
    Render the generated preview, critique it against the requirements + brand
    tokens, and return a verdict the orchestrator can loop on.

    Returns:
      {
        "status": "critiqued" | "skipped" | "error",
        "passed": bool,          # True also when skipped (never blocks a run)
        "feedback": str,         # actionable text fed back to Stage 4 on failure
        "report": {...},         # full verdict (score/missing/offbrand/...)
        "screenshot_path": str | None,
        "log": [str],
      }
    """
    log: List[str] = []
    llm = _resolve_llm(provider, openai_model, stage="critic")
    if llm is None:
        log.append("[stage4b] no LLM key — skipping critique (not blocking).")
        return {"status": "skipped", "passed": True, "feedback": "",
                "report": {"skipped": "no LLM key"}, "screenshot_path": None, "log": log}

    provider_name, model, api_key, cfg = llm
    checklist = _checklist_from_spec(spec)
    palette = _brand_palette(bundle)
    raw_req = spec.raw_requirements or spec.description or ""

    # Try to render a screenshot (vision critique). Fall back to source critique.
    shot_dir = Path(out_dir) / "preview"
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot_path = str(shot_dir / "critique_shot.png")
    png_b64: Optional[str] = None
    mode = "source"
    if _render_screenshot(preview_path, shot_path):
        try:
            png_b64 = base64.b64encode(Path(shot_path).read_bytes()).decode("ascii")
            mode = "vision"
        except Exception:
            png_b64 = None
    if mode == "vision":
        log.append("[stage4b] rendered screenshot — running VISION critique.")
        payload_text = (
            "=== ORIGINAL REQUIREMENTS ===\n" + (raw_req or "(not provided)") + "\n\n"
            "=== CHECKLIST DERIVED FROM REQUIREMENTS ===\n" + json.dumps(checklist, indent=2) + "\n\n"
            "=== BRAND COLOR TOKENS (the only definition of on-brand) ===\n" + "\n".join(palette) + "\n\n"
            "The attached image is the rendered page. Judge it against the above."
        )
    else:
        log.append("[stage4b] no browser available — running STATIC-SOURCE critique.")
        try:
            source = Path(preview_path).read_text(errors="ignore") if preview_path and os.path.exists(preview_path) else ""
        except Exception:
            source = ""
        payload_text = _critique_payload_text(checklist, palette, raw_req, source)

    try:
        if provider_name == "anthropic":
            raw = _call_anthropic_vision(CRITIC_SYSTEM, payload_text, png_b64, api_key, model)
        else:
            raw = _call_openai_vision(CRITIC_SYSTEM, payload_text, png_b64, api_key, model, cfg)
        verdict = _parse_verdict(raw)
    except Exception as e:  # noqa: BLE001
        # Critic failure must never hard-block delivery.
        log.append(f"[stage4b] critique call failed: {e} — passing through.")
        return {"status": "error", "passed": True, "feedback": "",
                "report": {"error": str(e)}, "screenshot_path": (shot_path if png_b64 else None), "log": log}

    # --- Deterministic DS/requirement lint (objective, no-LLM) ---
    # Runs regardless of vision/source mode. Prefer the clean component source
    # (page.jsx) if present; else the preview document.
    from stage4b_critic.ds_lint import lint_source
    lint_src = ""
    try:
        pj = Path(out_dir) / "preview" / "page.jsx"
        if pj.exists():
            lint_src = pj.read_text(errors="ignore")
        elif preview_path and os.path.exists(preview_path):
            doc = Path(preview_path).read_text(errors="ignore")
            # drop the injected DS stylesheet so its token hex/defs don't skew checks
            lint_src = re.sub(r'<style id="ds-global-injected">.*?</style>', "", doc, flags=re.DOTALL)
    except Exception:
        lint_src = ""
    lint = lint_source(lint_src, spec, bundle) if lint_src else {"hard": [], "soft": []}

    # A low score, a model-fail, OR any hard lint failure => fail.
    passed = bool(verdict["passed"]) and verdict.get("score", 0) >= min_score
    if lint["hard"]:
        passed = False
        # surface lint hard-fails as concrete missing items (dedup)
        for h in lint["hard"]:
            if h not in verdict["missing"]:
                verdict["missing"].append(h)
    verdict["passed"] = passed
    verdict["mode"] = mode
    verdict["lint"] = lint
    fb_parts = []
    if lint["hard"]:
        fb_parts.append("Must fix (design-system lint): " + "; ".join(lint["hard"]))
    if verdict["missing"]:
        fb_parts.append("Missing/incorrect: " + "; ".join(verdict["missing"]))
    if verdict["offbrand"]:
        fb_parts.append("Off-brand: " + "; ".join(verdict["offbrand"]))
    if lint["soft"]:
        fb_parts.append("Also improve: " + "; ".join(lint["soft"]))
    if verdict["feedback"]:
        fb_parts.append(verdict["feedback"])
    feedback = "  ".join(fb_parts)

    log.append(f"[stage4b] verdict: passed={passed} score={verdict.get('score')} "
               f"missing={len(verdict['missing'])} offbrand={len(verdict['offbrand'])} "
               f"lint_hard={len(lint['hard'])} lint_soft={len(lint['soft'])} (mode={mode})")

    # Persist the report next to the other artifacts.
    try:
        (Path(out_dir) / "critique_report.json").write_text(json.dumps(verdict, indent=2))
    except Exception:
        pass

    return {"status": "critiqued", "passed": passed, "feedback": feedback,
            "report": verdict, "screenshot_path": (shot_path if png_b64 else None), "log": log}
