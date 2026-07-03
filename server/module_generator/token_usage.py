"""
Per-run LLM token metering and cost estimation (Phase 0).

Every OpenAI Responses / Anthropic call records:
  stage, provider, model, effort, latency_ms,
  input_tokens, output_tokens, reasoning_tokens, total_tokens, estimated_cost_usd

Records append to <out_dir>/token_usage.json so the dashboard can show live
cumulative usage while a run is in progress.

Thread-local `out_dir` is set by the orchestrator at the start of each job
worker thread (main run + regenerate).
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_tls = threading.local()

# USD per 1M tokens (input, output). Override any model via env, e.g.
# MODGEN_RATE_gpt-5_5 = "2.5,10"  (dots in model name become underscores)
_DEFAULT_RATES: Dict[str, tuple] = {
    "gpt-5.5": (2.50, 10.00),
    "gpt-5.4": (2.00, 8.00),
    "gpt-5.4-mini": (0.40, 1.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
}


def set_run(out_dir: Optional[str]) -> None:
    """Bind token recording to a run's output directory for this thread."""
    _tls.out_dir = out_dir


def _out_dir() -> Optional[str]:
    return getattr(_tls, "out_dir", None)


def _rates_for(model: str) -> tuple:
    env_key = f"MODGEN_RATE_{model.replace('.', '_').replace('-', '_')}"
    raw = os.environ.get(env_key, "")
    if raw and "," in raw:
        try:
            a, b = raw.split(",", 1)
            return float(a.strip()), float(b.strip())
        except ValueError:
            pass
    for key, rates in _DEFAULT_RATES.items():
        if model.startswith(key) or key in model:
            return rates
    return (2.00, 8.00)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    inp_rate, out_rate = _rates_for(model)
    return (input_tokens * inp_rate + output_tokens * out_rate) / 1_000_000


def _usage_path(out_dir: str) -> Path:
    return Path(out_dir) / "token_usage.json"


def load_usage(out_dir: str) -> Dict[str, Any]:
    p = _usage_path(out_dir)
    if not p.exists():
        return _empty_summary()
    try:
        return json.loads(p.read_text())
    except Exception:
        return _empty_summary()


def _empty_summary() -> Dict[str, Any]:
    return {
        "calls": [],
        "totals": {
            "input_tokens": 0,
            "output_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "latency_ms": 0,
            "call_count": 0,
        },
        "by_stage": {},
    }


def _summarize(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "latency_ms": 0,
        "call_count": len(calls),
    }
    by_stage: Dict[str, Dict[str, Any]] = {}
    for c in calls:
        totals["input_tokens"] += c.get("input_tokens", 0)
        totals["output_tokens"] += c.get("output_tokens", 0)
        totals["reasoning_tokens"] += c.get("reasoning_tokens", 0)
        totals["total_tokens"] += c.get("total_tokens", 0)
        totals["cost_usd"] += c.get("cost_usd", 0.0)
        totals["latency_ms"] += c.get("latency_ms", 0)
        st = c.get("stage", "unknown")
        bucket = by_stage.setdefault(st, {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
            "cost_usd": 0.0, "latency_ms": 0, "call_count": 0,
        })
        bucket["input_tokens"] += c.get("input_tokens", 0)
        bucket["output_tokens"] += c.get("output_tokens", 0)
        bucket["total_tokens"] += c.get("total_tokens", 0)
        bucket["cost_usd"] += c.get("cost_usd", 0.0)
        bucket["latency_ms"] += c.get("latency_ms", 0)
        bucket["call_count"] += 1
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    for b in by_stage.values():
        b["cost_usd"] = round(b["cost_usd"], 6)
    return {"calls": calls, "totals": totals, "by_stage": by_stage}


def record_call(
    stage: str,
    provider: str,
    model: str,
    *,
    latency_ms: int,
    input_tokens: int = 0,
    output_tokens: int = 0,
    reasoning_tokens: int = 0,
    effort: Optional[str] = None,
    error: Optional[str] = None,
    out_dir: Optional[str] = None,
) -> None:
    """Append one API call record and persist to token_usage.json."""
    out = out_dir or _out_dir()
    if not out:
        return

    total = input_tokens + output_tokens
    cost = estimate_cost_usd(model, input_tokens, output_tokens) if not error else 0.0
    entry = {
        "ts": time.time(),
        "stage": stage,
        "provider": provider,
        "model": model,
        "effort": effort,
        "latency_ms": latency_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total,
        "cost_usd": round(cost, 6),
    }
    if error:
        entry["error"] = error[:500]

    path = _usage_path(out)
    calls: List[Dict[str, Any]] = []
    if path.exists():
        try:
            calls = json.loads(path.read_text()).get("calls", [])
        except Exception:
            calls = []
    calls.append(entry)
    summary = _summarize(calls)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2))


def record_openai_response(
    stage: str,
    model: str,
    data: dict,
    latency_ms: int,
    *,
    effort: Optional[str] = None,
    out_dir: Optional[str] = None,
) -> None:
    """Extract usage from an OpenAI Responses API payload and record it."""
    usage = data.get("usage") or {}
    out_details = usage.get("output_tokens_details") or {}
    record_call(
        stage, "openai", model,
        latency_ms=latency_ms,
        input_tokens=int(usage.get("input_tokens", 0) or 0),
        output_tokens=int(usage.get("output_tokens", 0) or 0),
        reasoning_tokens=int(out_details.get("reasoning_tokens", 0) or 0),
        effort=effort,
        out_dir=out_dir,
    )


def record_anthropic_response(
    stage: str,
    model: str,
    data: dict,
    latency_ms: int,
    *,
    out_dir: Optional[str] = None,
) -> None:
    """Extract usage from an Anthropic Messages API payload and record it."""
    usage = data.get("usage") or {}
    inp = int(usage.get("input_tokens", 0) or 0)
    out = int(usage.get("output_tokens", 0) or 0)
    record_call(
        stage, "anthropic", model,
        latency_ms=latency_ms,
        input_tokens=inp,
        output_tokens=out,
        effort=None,
        out_dir=out_dir,
    )


def format_summary_brief(summary: Dict[str, Any]) -> str:
    """One-line human summary for logs / dashboard."""
    t = summary.get("totals") or {}
    tok = t.get("total_tokens", 0)
    cost = t.get("cost_usd", 0.0)
    ms = t.get("latency_ms", 0)
    secs = int(ms / 1000)
    if secs >= 60:
        dur = f"{secs // 60}m {secs % 60}s"
    else:
        dur = f"{secs}s"
    return f"{tok:,} tokens · ~${cost:.4f} · {dur} LLM time · {t.get('call_count', 0)} call(s)"
