"""
Capture a PNG screenshot of the current preview page (Phase 3).

Reuses the Playwright/Puppeteer render path from the visual critic. Best-effort:
if no browser is available, returns None and the edit falls back to text-only.
"""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path
from typing import Optional, Tuple

RENDER_ENABLED = os.environ.get("MODGEN_MODIFY_SCREENSHOT", "1").strip().lower() \
    not in ("0", "false", "no", "off")


def preview_html_path(out_dir: str) -> str:
    return str(Path(out_dir) / "preview" / "index.html")


def capture_preview_screenshot(out_dir: str, *, subdir: str = "edits") -> Optional[str]:
    """Render preview/index.html to a PNG. Returns the PNG path or None."""
    if not RENDER_ENABLED:
        return None
    html = preview_html_path(out_dir)
    if not os.path.isfile(html):
        return None
    shots = Path(out_dir) / subdir
    shots.mkdir(parents=True, exist_ok=True)
    out_png = str(shots / f"current_{int(time.time())}.png")
    from stage4b_critic.visual_critic import _render_screenshot  # lazy — avoids import cycle
    if _render_screenshot(html, out_png):
        return out_png
    return None


def read_image_b64(path: str) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def save_reference_upload(
    out_dir: str,
    b64: str,
    media_type: str = "image/png",
) -> str:
    """Persist a user-uploaded reference image; returns saved path."""
    ext = ".png"
    if "jpeg" in media_type or "jpg" in media_type:
        ext = ".jpg"
    elif "webp" in media_type:
        ext = ".webp"
    refs = Path(out_dir) / "modify_refs"
    refs.mkdir(parents=True, exist_ok=True)
    dest = refs / f"ref_{int(time.time())}{ext}"
    dest.write_bytes(base64.b64decode(b64))
    return str(dest)


def normalize_media_type(media_type: str) -> str:
    mt = (media_type or "image/png").strip().lower()
    if mt in ("image/jpg", "jpg", "jpeg"):
        return "image/jpeg"
    if mt in ("image/png", "png"):
        return "image/png"
    if mt in ("image/webp", "webp"):
        return "image/webp"
    if mt.startswith("image/"):
        return mt
    return "image/png"


def image_tuple_from_path(path: str) -> Tuple[str, str]:
    ext = Path(path).suffix.lower()
    mt = "image/png"
    if ext in (".jpg", ".jpeg"):
        mt = "image/jpeg"
    elif ext == ".webp":
        mt = "image/webp"
    return mt, read_image_b64(path)
