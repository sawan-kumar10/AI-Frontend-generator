"""Shared HTTPS helper for LLM calls (urllib + certifi on macOS Python)."""

from __future__ import annotations
import json
import ssl
import urllib.request
import urllib.error
from typing import Optional


def ssl_context() -> ssl.SSLContext:
    """CA bundle for macOS python.org installs that lack system certs."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def urlopen_request(req: urllib.request.Request, timeout: int = 120):
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def post_json(url: str, payload: dict, headers: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urlopen_request(req, timeout=timeout) as resp:
        return json.loads(resp.read())
