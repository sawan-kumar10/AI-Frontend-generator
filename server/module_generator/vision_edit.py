"""
Vision-assisted modify flow (Phase 3).

When the user uploads a reference screenshot and/or we capture the current
rendered page, the editor model receives both images plus text instructions.
No annotation UI — the model compares visuals directly.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from preview_screenshot import (
    capture_preview_screenshot,
    image_tuple_from_path,
    normalize_media_type,
    save_reference_upload,
)

# Each entry: (label for prompt, media_type, base64)
VisionImage = Tuple[str, str, str]


def prepare_vision_edit(
    out_dir: str,
    *,
    reference_b64: Optional[str] = None,
    reference_media_type: str = "image/png",
    capture_current: bool = True,
) -> Tuple[List[VisionImage], List[str]]:
    """Build ordered vision inputs + log lines.

    Order: (1) current rendered page, (2) user reference mockup — if present.
    """
    log: List[str] = []
    images: List[VisionImage] = []

    if capture_current:
        shot = capture_preview_screenshot(out_dir)
        if shot:
            mt, b64 = image_tuple_from_path(shot)
            images.append(("CURRENT rendered page", mt, b64))
            log.append(f"[vision-edit] captured current preview screenshot ({shot})")
        else:
            log.append("[vision-edit] could not capture current preview — text/source only")

    if reference_b64:
        mt = normalize_media_type(reference_media_type)
        try:
            saved = save_reference_upload(out_dir, reference_b64, mt)
            images.append(("USER reference screenshot", mt, reference_b64))
            log.append(f"[vision-edit] saved user reference image ({saved})")
        except Exception as e:  # noqa: BLE001
            log.append(f"[vision-edit] reference image save failed: {e}")

    return images, log


def vision_prompt_block(images: List[VisionImage], instructions: str) -> str:
    if not images:
        return ""
    lines = [
        "=== VISUAL EDIT MODE (Phase 3) ===",
        "Attached images follow this text IN ORDER. Use them together with the",
        "text instructions and the source code below to decide what to change.",
    ]
    for i, (label, _, _) in enumerate(images, 1):
        lines.append(f"  Image {i}: {label}")
    if len(images) >= 2:
        lines.append(
            "Compare Image 1 (what we have) against Image 2 (what the user wants) "
            "and apply the text instructions. Match layout, spacing, colors, and "
            "hierarchy from the reference without breaking the design system."
        )
    elif images[0][0].startswith("USER"):
        lines.append(
            "Image 1 is the user's reference mockup or target design. Recreate the "
            "relevant visual changes in code while keeping the design-system components."
        )
    else:
        lines.append(
            "Image 1 is the current rendered page. Fix the visual issues described "
            "in the text instructions."
        )
    if (instructions or "").strip():
        lines.append(f"\nTEXT INSTRUCTIONS:\n{instructions.strip()}")
    return "\n".join(lines) + "\n"


def flatten_for_openai(images: List[VisionImage]) -> Tuple[List[str], List[str]]:
    """Return parallel lists of base64 and media types for call_openai_responses."""
    b64s = [b for _, _, b in images]
    mts = [mt for _, mt, _ in images]
    return b64s, mts


def flatten_for_anthropic(images: List[VisionImage]) -> List[Tuple[str, str]]:
    return [(mt, b64) for _, mt, b64 in images]
