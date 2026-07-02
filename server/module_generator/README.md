# AI Module Generator — Stage 1 & 2 Prototype

This is a working prototype of **Stage 1 (Ingest & Build Context)** and
**Stage 2 (Translate Requirements → Module Spec)** from
`AI_MODULE_GENERATOR_APPROACH.md`. Stages 3–5 (Coverage gate, Code
generation, Validation) are out of scope for this prototype.

## What it does

```
repo (zip/dir) ───┐
design system ──┤── Stage 1: Repo Analyzer / Design System Agent / API Analyzer
API docs ──────────┘                     │
                                          ▼
                                  context_bundle.json
                                          │
NL module description ───────────────────┤── Stage 2: Requirement/Planner Agent (LLM)
                                          ▼
                                   module_spec.json
```

- **Stage 1** is deterministic/heuristic (no LLM): it reads your repo's
  `package.json` and route/component files, parses design tokens + components
  from a design-system export, and normalizes a backend API reference into
  an endpoint manifest. Three API input formats are supported:
  - `markdown` (default) — the `## Module` / `### \`METHOD /path\`` style doc
    (matches the Service Hub `API_REFERENCE.md` format)
  - `json_template` — the structured `API_REFERENCE_TEMPLATE.json` schema
    (path params, query params, headers, and body fields already separated
    out — no regex table-scraping needed). Empty/unfilled template fields are
    detected and skipped rather than silently treated as real endpoints.
  - `openapi` — standard OpenAPI/Swagger JSON

- **Stage 2** genuinely needs reasoning — "what screens does this
  description imply, which of our 90 endpoints backs which field" — so it
  calls an LLM (Anthropic or OpenAI — your choice) with the condensed
  context bundle and the NL description, and gets back a structured
  `ModuleSpec` (sections, design-system component reuse, per-field data
  mappings with a proposed source endpoint, routes, open questions).

  If neither key is set (or the call fails), Stage 2 **does not silently
  produce a fake-good result** — it falls back to a clearly-labeled,
  intentionally weak keyword-matching planner so you can still exercise the
  full pipeline end-to-end without a key, but the output says explicitly
  that it's a placeholder.

Stage 2 deliberately does **not** assign direct/adapter/no-source verdicts —
that's the Stage 3 Coverage Agent's job, which isn't built here. Stage 2 only
proposes a candidate endpoint per data point.

## Project layout

```
module_generator/
  schemas/
    models.py                    # ContextBundle, ModuleSpec, CoverageReport, etc.
    loaders.py                   # rebuild the dataclasses from JSON artifacts
  stage1_ingest/
    repo_analyzer.py             # framework/routes/components/conventions
    design_system_analyzer.py    # tokens/components/layout patterns
    api_analyzer.py              # markdown + OpenAPI parsers -> ApiManifest
    context_builder.py           # runs all three, merges -> ContextBundle
  stage2_planner/
    requirement_planner.py       # NL description + bundle -> ModuleSpec (LLM)
  stage3_coverage/
    coverage_agent.py            # ModuleSpec + bundle -> CoverageReport (the gate)
  orchestrator/
    state.py                     # shared LangGraph state
    graph.py                     # ingest->plan->coverage->[gate] LangGraph
    server.py                    # FastAPI job API the dashboard calls
  sample_data/
    mock_repo/                   # minimal Next.js repo for testing
    mock_design_system/          # minimal token/component set for testing
    mock_api/API_REFERENCE.md    # minimal API reference for testing
  requirements.txt               # orchestrator deps (langgraph, fastapi, uvicorn)
  cli.py                         # runs Stage 1 then Stage 2 (single-shot)
```

## Running it

### With the included mock repo + design system (no real codebase needed)

```bash
cd module_generator
python3 cli.py \
  --repo sample_data/mock_repo \
  --design-system sample_data/mock_design_system \
  --api /path/to/API_REFERENCE.md \
  --description "Build a Lead Engagement Analytics module that shows a table \
of leads with their call and email activity, lets the user filter by date \
range, and shows a summary of communication logs per lead." \
  --out-dir outputs
```

### With your real repo / design system

Both `--repo` and `--design-system` accept either a directory path or a
`.zip` — it auto-extracts. Point `--api` at a Markdown API reference (use
`--api-format markdown`, the default) or an OpenAPI JSON file
(`--api-format openapi`).

```bash
python3 cli.py \
  --repo /path/to/repo_or_repo.zip \
  --design-system /path/to/design_system.zip \
  --api /path/to/API_REFERENCE.md \
  --description "..." \
  --out-dir outputs
```

### Enabling the real Stage 2 planner

With Anthropic:
```bash
export ANTHROPIC_API_KEY=sk-ant-...
python3 cli.py --repo ... --design-system ... --api ... --description "..." --out-dir outputs
```

With OpenAI:
```bash
export OPENAI_API_KEY=sk-proj-...
python3 cli.py --repo ... --design-system ... --api ... --description "..." \
  --out-dir outputs --llm-provider openai --openai-model gpt-4o
```

By default (`--llm-provider auto`), it uses Anthropic if `ANTHROPIC_API_KEY`
is set, otherwise OpenAI if `OPENAI_API_KEY` is set, otherwise the heuristic
fallback. Pass `--llm-provider anthropic` or `--llm-provider openai` to force
one explicitly; `--openai-model` lets you pick any OpenAI chat model
(default `gpt-4o`).

Without any key set, pass `--heuristic` explicitly (or just omit both keys —
it falls back automatically and tells you it did).

### Running a single stage directly

```bash
# Stage 1 only
python3 stage1_ingest/context_builder.py \
  --repo sample_data/mock_repo --design-system sample_data/mock_design_system \
  --api /path/to/API_REFERENCE.md --out outputs/context_bundle.json

# Stage 2 only (needs an existing context_bundle.json)
python3 stage2_planner/requirement_planner.py \
  --description "..." --context-bundle outputs/context_bundle.json --out outputs/module_spec.json
```

## Outputs

- `outputs/context_bundle.json` — Stage 1 result: repo conventions, design
  system tokens/components, normalized API endpoint manifest.
- `outputs/module_spec.json` — Stage 2 result: UI sections, data mappings
  (entity/field → proposed endpoint), routes, open questions. This is the
  artifact a human (or the not-yet-built Stage 3 Coverage Agent) would
  review next.

## Verified against your real API reference

This was tested against your actual `API_REFERENCE.md` (Service Hub /
Occams) and correctly parsed all **90 endpoints across 21 modules** —
methods, paths, auth, rate limits, request fields with types/required flags,
response shapes, errors, and data touched.

## Known gap: the design-system zip

`Occams_Design_System_service_hub.zip` is corrupted in upload — the binary
content was replaced with repeated UTF-8 replacement-character bytes
(`EF BF BD`) somewhere in transport, which is not recoverable on this end.
The Design System Analyzer works correctly (verified against the included
`sample_data/mock_design_system`), so once you re-upload the zip in a form
that survives transport (try `.tar.gz`, or upload a few representative files
individually), just point `--design-system` at it — no code changes needed.

## Stage 3 — Coverage Agent (implemented)

`stage3_coverage/coverage_agent.py` consumes `module_spec.json` +
`context_bundle.json` and, for each `DataMapping`, assigns a verdict by
checking the proposed `source_endpoint` against the real `ApiEndpoint`:

- `direct` — the field is present in the endpoint's response/request shape.
- `adapter` — the endpoint is reachable but the field needs reshaping/joining.
- `no_source` — nothing in the manifest backs it → reported as a `CoverageGap`
  (never invented). Any `no_source` sets `requires_human_approval=True`.

It is deterministic by default (no key needed); pass `--use-llm` to refine
verdicts with an LLM.

```bash
python3 stage3_coverage/coverage_agent.py \
  --module-spec outputs/module_spec.json \
  --context-bundle outputs/context_bundle.json \
  --out outputs/coverage_report.json
```

## Orchestrator + job API (implemented)

`orchestrator/graph.py` wires all stages into a single LangGraph:

```
ingest(1) -> plan(2) -> coverage(3) -> [GATE] --approve--> generate(4)
                                        |  |                    |
                                 revise-+  +-reject-> END   validate(5)
                                 (re-plan)                      |
                                                pass-> deliver -+-> END
                                                fail (bounded retries)-> generate(4)
```

The gate is a real human-in-the-loop `interrupt()` (approve / reject / revise),
checkpointed with SqliteSaver so runs resume across HTTP calls.
`orchestrator/server.py` exposes it as a small FastAPI job API
(`POST /jobs`, `GET /jobs/{id}`, `/approve` `/reject` `/revise`,
`/preview`, `/artifact`), which the Node dashboard proxies. Install deps first:
`pip install -r requirements.txt`.

## Stages 4 & 5 + delivery + preview (implemented)

- **Stage 4** (`stage4_generator/`) opens a git working copy of the host repo
  (base commit captured), then drives one OpenHands `LocalWorkspace`
  conversation with a file-editing + terminal tool to generate the module —
  reuse-first (fed the ranked repo map), wiring only `direct`/`adapter`
  mappings. No LLM key / no `openhands-sdk` -> it prepares the workspace and
  returns a clearly-labeled `skipped` (never a faked module).
- **Stage 5** (`stage5_validator/`) runs the project's real checks
  (install/build/typecheck/lint/test; build+typecheck+test are gating) plus a
  design-system-consistency and a basic a11y check, into a `ValidationReport`.
  On a gating failure the graph loops back to Stage 4 with the feedback
  (bounded retries).
- **Delivery** (`delivery/`) diffs the workspace against the base commit and
  emits a ZIP (+ a `.patch`) of only the module's files, and opens a PR via
  `gh` when the workspace has a remote.
- **Preview** (`preview/`) boots the host app's dev server and points the
  iframe at the new route; falls back to a static mock harness page when the
  app can't boot.
