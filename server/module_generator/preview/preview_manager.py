"""
Preview — inject-into-the-running-clone by default; mock harness as fallback.

Because the host repo is already a working copy in the workspace, we boot it
(its dev server) and point the preview iframe at the new module's route. The
rest of the app runs underneath to supply the real design system, routing,
providers, and auth. If the app can't boot in this environment, we fall back to
a static "mock harness" placeholder page describing the route.

A single PreviewManager instance (held by the job API process) tracks the
running dev servers so they can be started, queried, and stopped per job.
"""

from __future__ import annotations
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, Any, Optional, List

import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))
from schemas.models import RepoContext
from stage4_generator.workspace import find_frontend_root


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _dev_script(scripts: Dict[str, str]) -> Optional[str]:
    for name in ("dev", "start", "serve", "preview"):
        if name in scripts:
            return name
    return None


def _pm_run(pm: str, script: str, port: int) -> List[str]:
    # Most dev servers read PORT from env; Next.js also accepts `-p`.
    if pm == "yarn":
        return ["yarn", script]
    if pm == "pnpm":
        return ["pnpm", "run", script]
    return ["npm", "run", script]


def _mock_html(module_name: str, route: str, reason: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Mock preview — {module_name}</title>
<style>body{{font-family:system-ui,sans-serif;margin:0;padding:40px;background:#f4f2ec;color:#14161a}}
.card{{max-width:560px;margin:40px auto;background:#fff;border:1.5px solid #14161a;border-radius:6px;padding:28px}}
code{{background:#faf8f2;padding:2px 6px;border-radius:3px}}</style></head>
<body><div class="card">
<h2>Mock preview harness</h2>
<p>The host app could not be booted live in this environment, so this is a
mocked-provider placeholder for module <strong>{module_name}</strong>.</p>
<p>Intended route: <code>{route}</code></p>
<p style="color:#837f72">Reason: {reason}</p>
</div></body></html>"""


class PreviewManager:
    def __init__(self):
        self._previews: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def status(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            p = self._previews.get(job_id)
            if not p:
                return {"status": "none"}
            # liveness check for booted servers
            if p.get("status") == "running" and p.get("port") and not _port_open(p["port"]):
                p["status"] = "stopped"
            return {k: v for k, v in p.items() if k != "proc"}

    def stop(self, job_id: str) -> None:
        with self._lock:
            p = self._previews.get(job_id)
            if p and p.get("proc"):
                try:
                    p["proc"].terminate()
                except Exception:
                    pass
                p["status"] = "stopped"

    def start(self, job_id: str, workspace_path: str, repo: RepoContext,
              route: str, out_dir: str, boot_timeout: int = 90) -> Dict[str, Any]:
        self.stop(job_id)  # replace any prior preview for this job

        app_root = find_frontend_root(workspace_path)
        scripts: Dict[str, str] = {}
        pkg = app_root / "package.json"
        if pkg.exists():
            import json
            try:
                scripts = (json.loads(pkg.read_text()) or {}).get("scripts", {}) or {}
            except Exception:
                scripts = {}

        script = _dev_script(scripts)
        node_modules = app_root / "node_modules"

        def fallback(reason: str) -> Dict[str, Any]:
            preview_dir = Path(out_dir) / "preview"
            preview_dir.mkdir(parents=True, exist_ok=True)
            (preview_dir / "index.html").write_text(
                _mock_html(repo.root and Path(repo.root).name or "module", route, reason))
            info = {"status": "mock_fallback", "route": route,
                    "static_path": str(preview_dir / "index.html"),
                    "reason": reason, "url": None}
            with self._lock:
                self._previews[job_id] = info
            return info

        if not script:
            return fallback("no dev/start script in package.json")
        if not node_modules.exists():
            return fallback("dependencies not installed (run Stage 5 install first)")

        port = _free_port()
        pm = repo.package_manager if repo.package_manager in ("npm", "yarn", "pnpm") else "npm"
        env = {**os.environ, "PORT": str(port), "BROWSER": "none", "FORCE_COLOR": "0"}
        log_path = Path(out_dir) / "preview.log"
        try:
            logf = open(log_path, "w")
            proc = subprocess.Popen(_pm_run(pm, script, port), cwd=str(app_root),
                                    env=env, stdout=logf, stderr=subprocess.STDOUT)
        except Exception as e:  # noqa: BLE001
            return fallback(f"failed to spawn dev server: {e}")

        # wait for the port to come up
        deadline = time.time() + boot_timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                return fallback(f"dev server exited early (see {log_path})")
            if _port_open(port):
                url = f"http://localhost:{port}{route if route.startswith('/') else '/' + route}"
                info = {"status": "running", "route": route, "port": port,
                        "url": url, "pid": proc.pid, "proc": proc,
                        "log_path": str(log_path)}
                with self._lock:
                    self._previews[job_id] = info
                return {k: v for k, v in info.items() if k != "proc"}
            time.sleep(1)

        try:
            proc.terminate()
        except Exception:
            pass
        return fallback(f"dev server did not become ready within {boot_timeout}s")


PREVIEW = PreviewManager()
