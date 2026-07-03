"""
Job API — the small HTTP surface the Node dashboard calls.

This fronts the LangGraph orchestrator (orchestrator/graph.py). One long-running
process holds the compiled graph + a SqliteSaver checkpointer, so a job can be
started, paused at the Stage 3 approval gate, and later resumed (approve /
reject / revise) across separate HTTP calls.

Endpoints (matching the dashboard's contract):
  POST   /jobs                 start a run (JSON body: input file paths + options)
  GET    /jobs/{id}            status + current stage + artifacts produced so far
  POST   /jobs/{id}/approve    resolve the gate: proceed
  POST   /jobs/{id}/reject     resolve the gate: stop
  POST   /jobs/{id}/revise     resolve the gate: re-plan with feedback (JSON {text})
  GET    /jobs/{id}/preview    ephemeral preview URL            (Phase B — 202 for now)
  GET    /jobs/{id}/artifact   delivered module (?type=zip|pr)  (Phase B — 202 for now)

Graph work runs on background threads; sqlite access is serialized with a lock.
"""

from __future__ import annotations
import os
import sys
import uuid
import sqlite3
import threading
from pathlib import Path
from typing import Optional, Dict, Any

sys.path.append(str(Path(__file__).resolve().parents[1]))
from load_env import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from orchestrator.graph import build_graph
from orchestrator.generations import record_generation, list_generations, scan_history, read_preview_source
from token_usage import set_run, load_usage
from preview.preview_manager import PREVIEW
from schemas.loaders import (
    context_bundle_from_dict, module_spec_from_dict, coverage_report_from_dict,
)
from stage4_html_generator import generate_html_preview
from stage4_jsx_generator import generate_jsx_preview

# Keep in sync with orchestrator/graph.py.
GENERATOR_MODE = os.environ.get("MODGEN_GENERATOR", "jsx").strip().lower()
PREVIEW_STATUSES = ("html_generated", "html_fallback", "jsx_generated", "jsx_fallback")

BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUTS = BASE_DIR / "outputs"
# The Node dashboard serves /outputs/<run_id> from app/outputs and passes each
# job's out_dir accordingly. It also sets MODGEN_OUTPUTS_DIR so history scans
# the same directory the previews actually live in.
OUTPUTS_ROOT = os.environ.get("MODGEN_OUTPUTS_DIR", str(DEFAULT_OUTPUTS))
DB_PATH = os.environ.get("ORCH_DB", str(BASE_DIR / "orchestrator" / "jobs.db"))


# ---------------------------------------------------------------------------
# Job manager
# ---------------------------------------------------------------------------

class JobManager:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._graph = build_graph(SqliteSaver(self._conn))
        self._lock = threading.Lock()          # serialize graph/sqlite access
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def _config(self, job_id: str) -> dict:
        return {"configurable": {"thread_id": job_id}}

    def _sync_from_state(self, job_id: str) -> None:
        """Refresh the registry entry from the checkpointed graph state."""
        cfg = self._config(job_id)
        snap = self._graph.get_state(cfg)
        values = snap.values or {}
        nxt = snap.next or ()
        awaiting = bool(nxt) and ("gate" in nxt)
        awaiting_clarify = bool(nxt) and ("clarify" in nxt)
        job = self._jobs.setdefault(job_id, {})
        job["current_stage"] = values.get("current_stage", job.get("current_stage"))
        job["log"] = values.get("log", [])
        job["awaiting_approval"] = awaiting
        job["awaiting_clarification"] = awaiting_clarify
        job["clarification_options"] = values.get("clarification_options", job.get("clarification_options"))
        # Reflect whichever gate the graph is paused at; otherwise trust the
        # terminal/last status the nodes set.
        if awaiting_clarify:
            job["status"] = "awaiting_clarification"
        elif awaiting:
            job["status"] = "awaiting_approval"
        elif not job.get("running"):
            job["status"] = values.get("status", job.get("status", "unknown"))

    def _run(self, job_id: str, payload) -> None:
        """Background worker: run/resume the graph until it pauses or finishes."""
        job = self._jobs[job_id]
        out_dir = job.get("out_dir")
        if out_dir:
            set_run(out_dir)
        job["running"] = True
        job["status"] = "running"
        # Clear the stale gate flags immediately: once the worker is running
        # (e.g. resumed after approve / clarify), the job is no longer waiting.
        # Otherwise the dashboard keeps seeing the flag True during work,
        # re-renders the gate, and stops polling.
        job["awaiting_approval"] = False
        job["awaiting_clarification"] = False
        try:
            with self._lock:
                self._graph.invoke(payload, self._config(job_id))
                job["running"] = False
                self._sync_from_state(job_id)
        except Exception as e:  # noqa: BLE001 - surface any stage failure to the UI
            job["running"] = False
            job["status"] = "error"
            job["error"] = f"{type(e).__name__}: {e}"

    # -- public API ---------------------------------------------------------

    def start(self, init_state: dict) -> str:
        job_id = uuid.uuid4().hex[:12]
        out_dir = init_state.get("out_dir") or str(DEFAULT_OUTPUTS / job_id)
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        init_state = {
            **init_state,
            "job_id": job_id,
            "out_dir": out_dir,
            "original_description": init_state.get("description", ""),
            "log": [],
            "revision_count": 0,
        }
        self._jobs[job_id] = {"status": "running", "current_stage": "ingest",
                              "out_dir": out_dir, "running": True, "error": None,
                              "awaiting_approval": False, "log": []}
        threading.Thread(target=self._run, args=(job_id, init_state), daemon=True).start()
        return job_id

    def resume(self, job_id: str, action: str, text: str = "") -> None:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.get("running"):
            raise RuntimeError("job is still processing")
        if not job.get("awaiting_approval"):
            raise RuntimeError("job is not awaiting approval")
        cmd = Command(resume={"action": action, "text": text})
        threading.Thread(target=self._run, args=(job_id, cmd), daemon=True).start()

    def submit_clarification(self, job_id: str, answers: Dict[str, Any]) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.get("running"):
            raise RuntimeError("job is still processing")
        if not job.get("awaiting_clarification"):
            raise RuntimeError("job is not awaiting clarification")
        cmd = Command(resume=answers or {})
        threading.Thread(target=self._run, args=(job_id, cmd), daemon=True).start()

    def values(self, job_id: str) -> dict:
        with self._lock:
            snap = self._graph.get_state(self._config(job_id))
        return snap.values or {}

    def _edit_preview_worker(self, job_id: str, feedback: str, *, mode: str,
                             reference_image_b64: Optional[str] = None,
                             reference_image_type: str = "image/png") -> None:
        """Re-run Stage 4 only — no ingest/plan/coverage/critique.

        mode='modify'  — patch the current page from user instructions (required).
        mode='regenerate' — fresh variation from scratch (feedback ignored).
        """
        job = self._jobs[job_id]
        job["running"] = True
        job["status"] = "modifying" if mode == "modify" else "regenerating"
        try:
            values = self.values(job_id)
            bundle = context_bundle_from_dict(values["context_bundle"])
            spec = module_spec_from_dict(values["module_spec"])
            coverage = coverage_report_from_dict(values["coverage_report"])
            out_dir = values["out_dir"]
            set_run(out_dir)
            run_id = os.path.basename(out_dir)
            prior_code = read_preview_source(out_dir)

            if mode == "modify":
                instructions = (feedback or "").strip()
                if not instructions and not (reference_image_b64 or "").strip():
                    raise ValueError("modify requires text instructions and/or a reference screenshot")
                if not prior_code.strip():
                    raise ValueError("no preview source found to patch")
                llm_stage = "editor"
                gen_feedback = instructions or "Match the attached reference screenshot."
                gen_prior = prior_code
                variation = False
                meta_source = "modify"
            else:
                llm_stage = "generator"
                gen_feedback = None
                gen_prior = None
                variation = True
                meta_source = "regenerate"

            common = dict(
                spec=spec, coverage=coverage, bundle=bundle, out_dir=out_dir,
                provider=values.get("llm_provider", "auto"),
                openai_model=values.get("openai_model", "gpt-4o"),
                clarification=values.get("clarification") or {},
                feedback=gen_feedback,
                variation=variation,
                prior_code=gen_prior,
                llm_stage=llm_stage,
                reference_image_b64=reference_image_b64 if mode == "modify" else None,
                reference_image_type=reference_image_type if mode == "modify" else "image/png",
                api_faithful=bool(values.get("api_enabled")),
            )
            if GENERATOR_MODE == "html":
                result = generate_html_preview(**common)
            else:
                result = generate_jsx_preview(
                    **common,
                    design_system_path=values.get("design_system_path"),
                )

            if result["status"] in PREVIEW_STATUSES:
                entry = record_generation(out_dir, run_id, meta={
                    "source": meta_source,
                    "feedback": (feedback or "").strip(),
                    "status": result["status"],
                    "llm_stage": llm_stage,
                    "has_reference_image": bool((reference_image_b64 or "").strip()),
                })
                tag = "modify" if mode == "modify" else "regenerate"
                job["log"] = list(job.get("log", [])) + [
                    "\n".join(result["log"]),
                    f"[{tag}] saved generation v{entry['version']}"
                    + (f" — {feedback[:120]}" if feedback and mode == "modify" else ""),
                ]
                job["status"] = "done"
            else:
                job["status"] = "error"
                job["error"] = result.get("error") or f"{mode} failed"
        except Exception as e:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = f"{type(e).__name__}: {e}"
        finally:
            job["running"] = False

    def modify(self, job_id: str, instructions: str,
               reference_image_b64: Optional[str] = None,
               reference_image_type: str = "image/png") -> None:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.get("running"):
            raise RuntimeError("job is still processing")
        values = self.values(job_id)
        gen = values.get("generation") or {}
        if gen.get("status") not in PREVIEW_STATUSES:
            raise RuntimeError("nothing generated yet to modify")
        threading.Thread(
            target=self._edit_preview_worker,
            args=(job_id, instructions),
            kwargs={
                "mode": "modify",
                "reference_image_b64": reference_image_b64,
                "reference_image_type": reference_image_type,
            },
            daemon=True,
        ).start()

    def regenerate(self, job_id: str, feedback: str = "") -> None:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.get("running"):
            raise RuntimeError("job is still processing")
        values = self.values(job_id)
        gen = values.get("generation") or {}
        if gen.get("status") not in PREVIEW_STATUSES:
            raise RuntimeError("nothing generated yet to regenerate")
        # Regenerate = fresh variation. Use POST /modify for targeted edits.
        if (feedback or "").strip():
            raise RuntimeError("use POST /modify for instruction-based edits; "
                               "regenerate produces a fresh variation only")
        threading.Thread(target=self._edit_preview_worker,
                         args=(job_id, ""), kwargs={"mode": "regenerate"},
                         daemon=True).start()

    def history(self, limit: int = 50) -> list:
        return scan_history(OUTPUTS_ROOT, limit=limit)

    def status(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        artifacts: Dict[str, Any] = {}
        delivery = None
        values: Dict[str, Any] = {}
        try:
            values = self.values(job_id)
        except Exception:
            values = {}
        if not job.get("running"):
            for key in ("context_bundle", "module_spec", "coverage_report",
                        "generation", "validation_report", "delivery"):
                if values.get(key) is not None:
                    artifacts[key] = values[key]
            delivery = values.get("delivery")

        run_id = os.path.basename(job.get("out_dir", "")) or job_id
        artifact_urls: Dict[str, Any] = {}
        if delivery:
            if delivery.get("zip_path"):
                artifact_urls["zip"] = f"/outputs/{run_id}/module.zip"
            if delivery.get("patch_path"):
                artifact_urls["patch"] = f"/outputs/{run_id}/module.patch"
            if delivery.get("pr"):
                artifact_urls["pr"] = delivery["pr"]

        # Expose a ready preview_url directly in the status response so the
        # dashboard can auto-load the iframe without waiting for a POST /preview.
        gen = artifacts.get("generation") or {}
        preview_url = None
        generations = []
        if gen.get("status") in PREVIEW_STATUSES:
            preview_url = f"/outputs/{run_id}/preview/index.html"
        if not job.get("running"):
            generations = list_generations(job.get("out_dir", ""))

        token_usage = load_usage(job.get("out_dir", ""))

        return {
            "job_id": job_id,
            "run_id": run_id,
            "status": job.get("status"),
            "api_enabled": bool(values.get("api_enabled")),
            "current_stage": job.get("current_stage"),
            "awaiting_approval": job.get("awaiting_approval", False),
            "awaiting_clarification": job.get("awaiting_clarification", False),
            "clarification_options": job.get("clarification_options"),
            "running": job.get("running", False),
            "error": job.get("error"),
            "log": job.get("log", []),
            "artifacts": artifacts,
            "delivery": delivery,
            "artifact_urls": artifact_urls,
            "preview_url": preview_url,
            "generations": generations,
            "token_usage": token_usage,
            "preview": PREVIEW.status(job_id),
        }

    def start_preview(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        existing = PREVIEW.status(job_id)
        if existing.get("status") in ("running", "mock_fallback", "html_preview", "starting"):
            return self._preview_view(job_id, existing)

        values = self.values(job_id)
        gen = values.get("generation") or {}
        run_id = os.path.basename(job.get("out_dir", "")) or job_id

        # MVP path: a preview (HTML or JSX harness) was generated — serve it
        # immediately as a static file, no dev server needed.
        if gen.get("status") in PREVIEW_STATUSES:
            preview_url = f"/outputs/{run_id}/preview/index.html"
            info = {"status": "html_preview", "url": preview_url,
                    "route": preview_url,
                    "reason": gen.get("status")}
            with PREVIEW._lock:
                PREVIEW._previews[job_id] = info
            return info

        # Phase B path: boot the workspace dev server.
        ws = values.get("workspace_path")
        if not ws:
            return {"status": "unavailable",
                    "reason": "no workspace yet — approve and generate first."}
        repo = context_bundle_from_dict(values["context_bundle"]).repo
        routes = (values.get("module_spec", {}) or {}).get("routes", [])
        route = routes[0].get("path", "/") if routes else "/"
        out_dir = job["out_dir"]

        # boot can take a while; run it in the background and report "starting".
        def _boot():
            PREVIEW.start(job_id, ws, repo, route, out_dir)
        threading.Thread(target=_boot, daemon=True).start()
        return {"status": "starting", "route": route}

    def _preview_view(self, job_id: str, info: dict) -> dict:
        """Turn a static-file preview or mock_fallback into a dashboard-servable URL."""
        run_id = os.path.basename(self._jobs[job_id].get("out_dir", "")) or job_id
        out = dict(info)
        if info.get("status") in ("mock_fallback", "html_preview") and not info.get("url"):
            out["url"] = f"/outputs/{run_id}/preview/index.html"
        return out

    def preview_status(self, job_id: str) -> dict:
        if job_id not in self._jobs:
            raise KeyError(job_id)
        return self._preview_view(job_id, PREVIEW.status(job_id))

    def artifact(self, job_id: str, type_: str) -> dict:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        delivery = self.values(job_id).get("delivery")
        if not delivery:
            return {"status": "not_ready", "detail": "no delivered artifact yet."}
        run_id = os.path.basename(job.get("out_dir", "")) or job_id
        if type_ == "zip" and delivery.get("zip_path"):
            return {"type": "zip", "url": f"/outputs/{run_id}/module.zip"}
        if type_ == "patch" and delivery.get("patch_path"):
            return {"type": "patch", "url": f"/outputs/{run_id}/module.patch"}
        if type_ == "pr":
            return {"type": "pr", "pr": delivery.get("pr")}
        return {"status": "not_ready", "detail": f"artifact '{type_}' not available."}


MANAGER = JobManager(DB_PATH)


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(title="AI Module Generator — Job API", version="0.1.0")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


class StartJobRequest(BaseModel):
    repo_path: str
    design_system_path: str
    api_path: Optional[str] = None
    description: str
    api_format: str = "markdown"
    llm_provider: str = "auto"
    openai_model: str = "gpt-4o"
    force_heuristic: bool = False
    use_llm_coverage: bool = False
    create_pr: bool = False
    run_install: bool = True
    out_dir: Optional[str] = None


class ReviseRequest(BaseModel):
    text: str = ""


class ClarifyRequest(BaseModel):
    target_module: str = ""
    api_mode: str = "mock"
    reference_page: str = ""
    functional_depth: str = "functional"
    module_rules: str = ""


class RegenerateRequest(BaseModel):
    feedback: str = ""


class ModifyRequest(BaseModel):
    instructions: str = ""
    reference_image_b64: Optional[str] = None
    reference_image_type: Optional[str] = "image/png"


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/jobs")
def create_job(req: StartJobRequest):
    for label, p in (("repo", req.repo_path), ("design_system", req.design_system_path)):
        if not Path(p).exists():
            raise HTTPException(400, f"{label} path does not exist: {p}")
    if req.api_path and not Path(req.api_path).exists():
        raise HTTPException(400, f"api path does not exist: {req.api_path}")
    payload = req.model_dump()
    payload["api_enabled"] = bool(req.api_path and Path(req.api_path).is_file())
    if not payload.get("api_path"):
        payload["api_path"] = ""
    job_id = MANAGER.start(payload)
    return {"job_id": job_id, "status": "running"}


@app.get("/jobs/{job_id}")
def get_job(job_id: str):
    try:
        return MANAGER.status(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")


@app.post("/jobs/{job_id}/approve")
def approve(job_id: str):
    return _resolve(job_id, "approve")


@app.post("/jobs/{job_id}/reject")
def reject(job_id: str):
    return _resolve(job_id, "reject")


@app.post("/jobs/{job_id}/revise")
def revise(job_id: str, req: ReviseRequest):
    return _resolve(job_id, "revise", req.text)


@app.post("/jobs/{job_id}/clarify")
def clarify(job_id: str, req: ClarifyRequest):
    try:
        MANAGER.submit_clarification(job_id, req.model_dump())
    except KeyError:
        raise HTTPException(404, "job not found")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id, "status": "running"}


@app.post("/jobs/{job_id}/regenerate")
def regenerate(job_id: str, req: RegenerateRequest):
    try:
        MANAGER.regenerate(job_id, req.feedback)
    except KeyError:
        raise HTTPException(404, "job not found")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id, "status": "regenerating"}


@app.post("/jobs/{job_id}/modify")
def modify(job_id: str, req: ModifyRequest):
    try:
        MANAGER.modify(
            job_id,
            req.instructions,
            reference_image_b64=req.reference_image_b64,
            reference_image_type=req.reference_image_type or "image/png",
        )
    except KeyError:
        raise HTTPException(404, "job not found")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id, "status": "modifying"}


@app.get("/history")
def history(limit: int = 50):
    return {"runs": MANAGER.history(limit=limit)}


def _resolve(job_id: str, action: str, text: str = ""):
    try:
        MANAGER.resume(job_id, action, text)
    except KeyError:
        raise HTTPException(404, "job not found")
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"job_id": job_id, "action": action, "status": "running"}


@app.post("/jobs/{job_id}/preview")
def start_preview(job_id: str):
    """Boot the host app (or mock fallback) for this job's module route."""
    try:
        return MANAGER.start_preview(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")


@app.get("/jobs/{job_id}/preview")
def preview(job_id: str):
    try:
        return MANAGER.preview_status(job_id)
    except KeyError:
        raise HTTPException(404, "job not found")


@app.get("/jobs/{job_id}/artifact")
def artifact(job_id: str, type: str = "zip"):
    try:
        info = MANAGER.artifact(job_id, type)
    except KeyError:
        raise HTTPException(404, "job not found")
    if info.get("status") == "not_ready":
        return JSONResponse(status_code=202, content=info)
    return info


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ORCH_PORT", "8000"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
