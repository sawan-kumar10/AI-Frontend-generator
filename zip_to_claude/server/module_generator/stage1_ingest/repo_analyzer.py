"""
Repo Analyzer Agent (Stage 1).

Deterministic, heuristic analysis of an existing codebase — no LLM call needed
here, since "what framework / what routing style / what components already
exist" is something we can answer reliably by reading files, not by guessing.

Accepts either a directory path or a .zip and extracts it first.
"""

from __future__ import annotations
import os
import re
import json
import zipfile
import tempfile
from pathlib import Path
from typing import List

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import RepoContext, RouteInfo, ComponentInfo

CODE_EXTS = {".tsx", ".ts", ".jsx", ".js"}
IGNORE_DIRS = {"node_modules", ".git", "dist", "build", ".next", "coverage", "__pycache__"}


def _maybe_extract(path: str) -> str:
    """If `path` is a zip, extract to a temp dir and return that dir. Otherwise return path unchanged."""
    if os.path.isdir(path):
        return path
    if zipfile.is_zipfile(path):
        out_dir = tempfile.mkdtemp(prefix="repo_extract_")
        with zipfile.ZipFile(path) as z:
            z.extractall(out_dir)
        return out_dir
    raise ValueError(f"{path} is neither a directory nor a valid zip archive")


def _walk_files(root: str) -> List[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".")]
        for fn in filenames:
            files.append(os.path.join(dirpath, fn))
    return files


def _detect_framework(root: str, files: List[str]) -> tuple[str, str, str]:
    """Returns (framework, language, package_manager)."""
    pkg_path = next((f for f in files if os.path.basename(f) == "package.json"
                      and os.path.dirname(f) == root), None)
    framework, language, pkg_mgr = "unknown", "unknown", "unknown"

    if pkg_path:
        try:
            with open(pkg_path) as f:
                pkg = json.load(f)
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            if "next" in deps:
                framework = "next"
            elif "react-router-dom" in deps or "react-router" in deps:
                framework = "react (react-router)"
            elif "react" in deps and "vite" in deps:
                framework = "react (vite)"
            elif "react" in deps:
                framework = "react"
            elif "vue" in deps:
                framework = "vue"
            language = "typescript" if ("typescript" in deps) else "javascript"
        except Exception:
            pass

    if any(os.path.exists(os.path.join(root, lf)) for lf in ("pnpm-lock.yaml",)):
        pkg_mgr = "pnpm"
    elif any(os.path.exists(os.path.join(root, lf)) for lf in ("yarn.lock",)):
        pkg_mgr = "yarn"
    elif any(os.path.exists(os.path.join(root, lf)) for lf in ("package-lock.json",)):
        pkg_mgr = "npm"

    return framework, language, pkg_mgr


def _detect_routes(root: str, framework: str, files: List[str]) -> List[RouteInfo]:
    routes: List[RouteInfo] = []

    if framework == "next":
        # App router: app/**/page.tsx ; Pages router: pages/**/*.tsx
        for f in files:
            rel = os.path.relpath(f, root).replace(os.sep, "/")
            if re.search(r"(^|/)(app)/.*page\.(t|j)sx?$", rel):
                route_path = "/" + re.sub(r"^app/|/page\.(t|j)sx?$", "", rel)
                route_path = re.sub(r"//+", "/", route_path) or "/"
                routes.append(RouteInfo(path=route_path, file=rel, kind="page"))
            elif re.search(r"(^|/)pages/.*\.(t|j)sx?$", rel) and "_app" not in rel and "_document" not in rel:
                route_path = "/" + re.sub(r"^pages/|\.(t|j)sx?$", "", rel)
                route_path = re.sub(r"/index$", "/", route_path)
                routes.append(RouteInfo(path=route_path, file=rel, kind="page"))
    else:
        # Heuristic: look for react-router <Route path="..."> declarations
        for f in files:
            if Path(f).suffix not in CODE_EXTS:
                continue
            try:
                with open(f, errors="ignore") as fh:
                    content = fh.read()
            except Exception:
                continue
            for m in re.finditer(r'<Route[^>]*path=["\']([^"\']+)["\']', content):
                routes.append(RouteInfo(path=m.group(1), file=os.path.relpath(f, root).replace(os.sep, "/"), kind="page"))

    return routes


def _detect_components(root: str, files: List[str]) -> List[ComponentInfo]:
    components: List[ComponentInfo] = []
    for f in files:
        if Path(f).suffix not in CODE_EXTS:
            continue
        rel = os.path.relpath(f, root).replace(os.sep, "/")
        if not re.search(r"(components|ui)/", rel):
            continue
        try:
            with open(f, errors="ignore") as fh:
                content = fh.read()
        except Exception:
            continue

        name = Path(f).stem
        exports = re.findall(r"export\s+(?:default\s+)?(?:function|const|class)\s+([A-Za-z0-9_]+)", content)
        props_match = re.search(r"(?:interface|type)\s+\w*Props\w*\s*=?\s*{([^}]*)}", content, re.S)
        props = []
        if props_match:
            props = [p.strip().split(":")[0].strip("?") for p in props_match.group(1).split("\n") if p.strip()]

        components.append(ComponentInfo(name=name, file=rel, exports=exports or [name], props=props))
    return components


def _detect_state_management(files: List[str]) -> List[str]:
    libs = set()
    pkg_files = [f for f in files if os.path.basename(f) == "package.json"]
    for pf in pkg_files:
        try:
            with open(pf) as f:
                pkg = json.load(f)
            deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
            for candidate in ("redux", "@reduxjs/toolkit", "zustand", "jotai", "recoil",
                               "@tanstack/react-query", "swr", "mobx"):
                if candidate in deps:
                    libs.add(candidate)
        except Exception:
            continue
    return sorted(libs)


def _naming_conventions(components: List[ComponentInfo], routes: List[RouteInfo]) -> dict:
    conv = {}
    if components:
        pascal = sum(1 for c in components if re.match(r"^[A-Z][A-Za-z0-9]*$", c.name))
        conv["component_naming"] = "PascalCase" if pascal >= len(components) / 2 else "mixed/unknown"
    if routes:
        kebab = sum(1 for r in routes if re.search(r"[a-z]+-[a-z]+", r.path))
        conv["route_naming"] = "kebab-case" if kebab else "unspecified"
    return conv


def analyze_repo(path: str) -> RepoContext:
    root = _maybe_extract(path)
    files = _walk_files(root)

    framework, language, pkg_mgr = _detect_framework(root, files)
    routes = _detect_routes(root, framework, files)
    components = _detect_components(root, files)
    state_mgmt = _detect_state_management(files)
    naming = _naming_conventions(components, routes)

    reusable_dirs = sorted({
        os.path.relpath(os.path.dirname(f), root).replace(os.sep, "/")
        for f in files
        if re.search(r"(components|ui|hooks|lib|services|api)/", f.replace(os.sep, "/"))
    })

    routing_style = "file-based" if framework == "next" else (
        "react-router" if any("Route" in c.name for c in []) or routes else "unknown"
    )
    if framework != "next" and routes:
        routing_style = "react-router"

    notes = []
    if not files:
        notes.append("Repo directory was empty or unreadable.")
    if framework == "unknown":
        notes.append("Could not detect framework from package.json — verify manually.")

    # Ranked, symbol-level repo map (deterministic; degrades gracefully if the
    # optional deps are missing so Stage 1 never hard-fails on it).
    repo_map: dict = {}
    try:
        from stage1_ingest.repo_map import build_repo_map
        repo_map = build_repo_map(root, files)
    except Exception as e:  # noqa: BLE001 - repo map is an enhancement, not a hard requirement
        notes.append(f"Repo map skipped: {type(e).__name__}: {e}")

    return RepoContext(
        root=root,
        framework=framework,
        language=language,
        package_manager=pkg_mgr,
        routing_style=routing_style,
        state_management=state_mgmt,
        routes=routes,
        components=components,
        reusable_dirs=reusable_dirs,
        naming_conventions=naming,
        repo_map=repo_map,
        notes=notes,
    )


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("path")
    args = p.parse_args()
    ctx = analyze_repo(args.path)
    print(json.dumps(ctx.to_dict(), indent=2))
