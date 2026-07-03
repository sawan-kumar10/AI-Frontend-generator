"""
Central LLM configuration + OpenAI Responses API client.

WHY THIS EXISTS
---------------
The GPT-5 family (gpt-5.4 / gpt-5.5 / *-mini / *-nano) are reasoning models. To
get the behaviour you actually want out of them you have to call the **Responses
API** (`/v1/responses`) and steer them with `reasoning.effort` +
`text.verbosity` — NOT `temperature` on `/v1/chat/completions`. `temperature` is
ignored by these models, so a naive model swap on the old chat endpoint silently
misbehaves.

This module is the single place that:
  1. declares which model + reasoning effort + verbosity each pipeline STAGE uses
     (with per-stage env overrides), and
  2. speaks the Responses API (text + vision), parsing its `output` shape.

Per the current recommendation:
    generator (Stage 4)     -> gpt-5.5, high effort      (the quality bottleneck)
    planner   (Stage 2)     -> gpt-5.4, medium effort
    critic    (Stage 4b)    -> gpt-5.4-mini, low effort  (vision)
    coverage  (Stage 3)     -> gpt-5.4-mini, low effort

Overrides (highest precedence first):
    MODGEN_MODEL_<STAGE>     / MODGEN_EFFORT_<STAGE> / MODGEN_VERBOSITY_<STAGE>
    the `openai_model` value threaded from the API/CLI (applies to every stage)
    the stage default below

The legacy default model string "gpt-4o" that is still threaded through the
orchestrator is treated as "unset" so the per-stage defaults take effect without
having to touch every caller.
"""

from __future__ import annotations

import os
import time
import urllib.error
from dataclasses import dataclass
from typing import List, Optional

from http_util import post_json
from token_usage import record_call, record_openai_response

_RESPONSES_URL = "https://api.openai.com/v1/responses"

# Sentinel: the legacy global default that means "no explicit per-run override".
_LEGACY_SENTINEL = "gpt-4o"


@dataclass
class StageLLM:
    """Resolved OpenAI settings for one pipeline stage."""
    model: str
    effort: Optional[str]        # "minimal" | "low" | "medium" | "high" | None
    verbosity: Optional[str]     # "low" | "medium" | "high" | None
    max_output_tokens: int
    timeout: int = 180           # hard wall-clock cap per request (seconds)


# Per-stage defaults. Effort/verbosity are the GPT-5 reasoning knobs that replace
# temperature. max_output_tokens must budget for BOTH reasoning + visible output.
# timeout bounds each HTTP call so a stalled request can never wedge the run.
#
# NOTE on generator effort: gpt-5.5 at "high" effort is very slow for a full-page
# generation (a single call routinely exceeds ~4 min), which was timing out and
# falling back to the placeholder page. "medium" is the reliable default and still
# strong; bump it back with MODGEN_EFFORT_GENERATOR=high (and raise
# MODGEN_TIMEOUT_GENERATOR) if you want to trade latency for max quality.
# Valid gpt-5.5 effort values: none | low | medium | high | xhigh (NOT "minimal").
STAGE_DEFAULTS = {
    "generator": StageLLM("gpt-5.5",      "medium", "medium", 24000, timeout=300),
    "planner":   StageLLM("gpt-5.4",      "medium", "medium", 8000,  timeout=120),
    "critic":    StageLLM("gpt-5.4-mini", "low",    "low",    2000,  timeout=90),
    "coverage":  StageLLM("gpt-5.4-mini", "low",    "low",    1500,  timeout=60),
    # User-driven edits (Modify button): patch existing page, cheaper + faster than
    # first-pass generation. Skips plan/coverage/critique.
    "editor":    StageLLM("gpt-5.4",      "medium", "medium", 16000, timeout=180),
}


def _env(stage: str, knob: str) -> Optional[str]:
    val = os.environ.get(f"MODGEN_{knob}_{stage.upper()}")
    return val.strip() if val and val.strip() else None


def resolve_stage(stage: str, openai_model_override: str = "") -> StageLLM:
    """Resolve the model + reasoning knobs for `stage`.

    Precedence: MODGEN_*_<STAGE> env > explicit run override > stage default.
    The legacy "gpt-4o" sentinel is ignored so defaults win.
    """
    base = STAGE_DEFAULTS.get(stage) or STAGE_DEFAULTS["planner"]

    override = (openai_model_override or "").strip()
    if override.lower() == _LEGACY_SENTINEL:
        override = ""

    model = _env(stage, "MODEL") or override or base.model
    effort = _env(stage, "EFFORT") or base.effort
    verbosity = _env(stage, "VERBOSITY") or base.verbosity

    max_toks = base.max_output_tokens
    max_env = _env(stage, "MAX_TOKENS")
    if max_env and max_env.isdigit():
        max_toks = int(max_env)

    timeout = base.timeout
    to_env = _env(stage, "TIMEOUT")
    if to_env and to_env.isdigit():
        timeout = int(to_env)

    return StageLLM(model=model, effort=effort, verbosity=verbosity,
                    max_output_tokens=max_toks, timeout=timeout)


def _build_input(
    user: str,
    images: Optional[List[str]] = None,
    image_types: Optional[List[str]] = None,
):
    """Responses API `input`: a single user turn with typed content parts."""
    parts: List[dict] = [{"type": "input_text", "text": user}]
    for i, b64 in enumerate(images or []):
        mt = "image/png"
        if image_types and i < len(image_types):
            mt = image_types[i]
        parts.append({
            "type": "input_image",
            "image_url": f"data:{mt};base64,{b64}",
        })
    return [{"role": "user", "content": parts}]


def _extract_output_text(data: dict) -> str:
    """Pull the assistant text out of a Responses API result.

    Tolerates the SDK-style aggregated `output_text` as well as the raw REST
    `output` array (message items -> content parts of type output_text)."""
    agg = data.get("output_text")
    if isinstance(agg, str) and agg.strip():
        return agg

    chunks: List[str] = []
    for item in data.get("output", []) or []:
        if item.get("type") != "message":
            continue
        for part in item.get("content", []) or []:
            if part.get("type") in ("output_text", "text"):
                t = part.get("text")
                if t:
                    chunks.append(t)
    if chunks:
        return "".join(chunks)

    # Last-resort: some errors/refusals surface here.
    for item in data.get("output", []) or []:
        for part in item.get("content", []) or []:
            if part.get("type") == "refusal" and part.get("refusal"):
                raise RuntimeError(f"model refused: {part['refusal']}")
    raise RuntimeError(f"no text in Responses output: {str(data)[:400]}")


def call_openai_responses(
    system: str,
    user: str,
    api_key: str,
    *,
    model: str,
    effort: Optional[str] = None,
    verbosity: Optional[str] = None,
    json_mode: bool = False,
    images: Optional[List[str]] = None,
    image_types: Optional[List[str]] = None,
    max_output_tokens: int = 16384,
    timeout: int = 300,
    stage: str = "",
) -> str:
    """Call the OpenAI Responses API and return the assistant text.

    Uses reasoning.effort + text.verbosity instead of temperature. Degrades
    gracefully if a given model rejects a knob (older models 400 on
    reasoning/verbosity/json format): retries with the unsupported field removed.

  When `stage` is set, records token usage + latency to the active run's
    token_usage.json (see token_usage.set_run).
    """
    t0 = time.monotonic()

    def _do(with_reasoning: bool, with_verbosity: bool, with_format: bool) -> dict:
        payload: dict = {
            "model": model,
            "input": _build_input(user, images, image_types),
            "max_output_tokens": max_output_tokens,
        }
        if system:
            payload["instructions"] = system
        if with_reasoning and effort:
            payload["reasoning"] = {"effort": effort}
        text_cfg: dict = {}
        if with_verbosity and verbosity:
            text_cfg["verbosity"] = verbosity
        if with_format and json_mode:
            text_cfg["format"] = {"type": "json_object"}
        if text_cfg:
            payload["text"] = text_cfg

        return post_json(
            _RESPONSES_URL,
            payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )

    latency_ms = 0
    try:
        data = _do(with_reasoning=True, with_verbosity=True, with_format=True)
    except urllib.error.HTTPError as e:
        if e.code != 400:
            if stage:
                record_call(stage, "openai", model, latency_ms=int((time.monotonic() - t0) * 1000),
                            effort=effort, error=str(e))
            raise
        try:
            data = _do(with_reasoning=False, with_verbosity=False, with_format=True)
        except urllib.error.HTTPError as e2:
            if e2.code != 400:
                if stage:
                    record_call(stage, "openai", model, latency_ms=int((time.monotonic() - t0) * 1000),
                                effort=effort, error=str(e2))
                raise
            data = _do(with_reasoning=False, with_verbosity=False, with_format=False)

    latency_ms = int((time.monotonic() - t0) * 1000)
    if stage:
        record_openai_response(stage, model, data, latency_ms, effort=effort)
    return _extract_output_text(data)
