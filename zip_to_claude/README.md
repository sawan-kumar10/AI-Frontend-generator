# AI Module Generator — Web UI

A Node.js dashboard for the Python module-generation pipeline. Upload your repo
zip, design-system zip, and API reference, type a module description, and it
runs Stages 1-3 (Ingest → Plan → Coverage) through a LangGraph orchestrator,
then **pauses at a human-in-the-loop coverage gate** so you can approve, reject,
or request changes before code generation (Stage 4/5, Phase B).

## Architecture

```
Browser (public/)                 Node http server (server/index.js)
  POST /api/jobs (multipart)  ─────►  saves uploads, proxies to ▼
  GET  /api/jobs/:id (poll)   ─────►  Python job API (FastAPI)
  POST /api/jobs/:id/approve  ─────►  orchestrator/server.py  :8000
       (reject | revise)                      │
                                              ▼ LangGraph
                                   ingest(1) → plan(2) → coverage(3) → [GATE]
```

The browser only ever talks to the Node origin (`:3000`); Node spawns the
Python job API as a child process and proxies the `/api/jobs*` calls to it, so
there is no CORS / second-port setup.

## Run it

```bash
# 1. Install the orchestrator's Python deps (one time)
pip install -r server/module_generator/requirements.txt

# 2. Start the dashboard (also spawns the Python job API automatically)
node server/index.js
```

Then open `http://localhost:3000`.

### API keys (`.env`)

Put your key in [`app/.env`](.env) (gitignored), then restart the server:

```bash
# app/.env
OPENAI_API_KEY=sk-proj-...
```

Copy from [`.env.example`](.env.example) if needed. Keys are loaded automatically
into Node and the spawned Python orchestrator — no `export` required.

Requires `python3` (3.12+ recommended) on PATH. **Auto** provider uses Anthropic
if `ANTHROPIC_API_KEY` is set, else OpenAI if `OPENAI_API_KEY` is set, else the
heuristic fallback. Without a key, tick "Force heuristic fallback" (or leave
auto) and the pipeline still runs end-to-end.

Ports are configurable: `PORT` (dashboard, default 3000) and `ORCH_PORT`
(job API, default 8000).

## Layout

```
server/
  index.js               # dashboard http server + /api/jobs* proxy; spawns the job API
  multipart.js           # dependency-free multipart/form-data parser
  module_generator/      # the Python pipeline
    stage1_ingest/ stage2_planner/ stage3_coverage/
    orchestrator/        # LangGraph graph + FastAPI job API
    schemas/             # shared dataclasses + JSON loaders
    requirements.txt
public/
  index.html, style.css, app.js   # upload form + coverage gate UI
uploads/                 # per-run uploaded files
outputs/                 # per-run context_bundle / module_spec / coverage_report JSON
```

## What the UI does

1. Upload three files: repo `.zip`, design-system `.zip`, API reference
   (`.md`, OpenAPI JSON, or JSON template) and pick the API format.
2. Write a natural-language module description (type it, or upload a `.txt`/`.md`
   brief that is read in the browser into the textarea).
3. On submit, the server saves the uploads and starts an orchestrator job. The
   page polls job status and lights up the three stage dots as Ingest → Plan →
   Coverage complete.
4. At the **coverage gate**, the page shows the verdict counts
   (direct / adapter / no_source), any unresolved gaps, and Approve / Request
   changes / Reject buttons. "Request changes" re-runs planning + coverage with
   your feedback. Approving proceeds toward code generation (Phase B).
5. Tabs show the raw `coverage_report.json` / `module_spec.json` /
   `context_bundle.json` / run log, with download buttons for each artifact.

## API (job service, proxied under `/api`)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/jobs` | start a run (multipart upload) → `{job_id}` |
| GET | `/api/jobs/:id` | status + current stage + artifacts so far |
| POST | `/api/jobs/:id/approve` | resolve the gate: proceed |
| POST | `/api/jobs/:id/reject` | resolve the gate: stop |
| POST | `/api/jobs/:id/revise` | resolve the gate: re-plan with `{text}` |
| POST | `/api/jobs/:id/preview` | boot the host app (or mock harness) for the module route |
| GET | `/api/jobs/:id/preview` | current preview status + iframe URL |
| GET | `/api/jobs/:id/artifact?type=zip\|patch\|pr` | delivered module |

After approval the pipeline continues into Stage 4 (code generation via the
OpenHands SDK), Stage 5 (build/typecheck/lint/test + design-system + a11y
checks, with bounded retries), and delivery (ZIP + optional PR). These require
`openhands-sdk`/`openhands-tools` installed and an `ANTHROPIC_API_KEY` /
`OPENAI_API_KEY`; without them the run stops cleanly after the gate with a
prepared workspace and a clear "generation unavailable" message.
