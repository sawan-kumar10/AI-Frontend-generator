# Changes — Lever #3 (relevance-based example retrieval) and
#           Lever #2 (full planner rewrite)

Design-system / codebase agnostic throughout. No product, DS, or repo names are
hard-coded; behavior is driven by whatever design system and repo are imported.

## #3 — Stop cloning one fixed example; retrieve the RELEVANT one

**schemas/models.py**
- New `ExamplePage` {name, section, subtitle, kind, path, html}.
- `DesignSystemContext.examples: List[ExamplePage]` added (the old single
  `example_html` is kept, set to examples[0], for back-compat).

**stage1_ingest/design_system_analyzer.py**
- `_capture_example_html` → `_capture_examples`: captures ALL example screens/
  kits/cards from the manifest (with metadata), not just the first one.

**example_retriever.py (new, top-level helper)**
- `select_examples(spec, bundle, k)` scores every captured example against the
  spec (page_type, layout, grouping, section names, actions, filters, domain
  words) plus a light structural signal from each example's markup, and returns
  the best match(es). Deterministic, no LLM, no network. Falls back to manifest
  order when signal is flat, and to legacy `example_html` when no examples exist.

**stage4_html_generator.py / stage4_jsx_generator.py**
- Both now embed the RETRIEVED, most-relevant example (HTML: full reference;
  JSX: structure reference), framed explicitly as "shell/vocabulary reference —
  do NOT copy its columns/tabs/statuses/data." (Fixes the call-log-clone bug.)

**schemas/loaders.py** — rebuilds `examples` on load (backward compatible).

## #2 — Full planner rewrite (Stage 2)

**stage2_planner/requirement_planner.py**
- Rewritten SYSTEM_PROMPT: a 7-step reasoning method — (1) enumerate every
  discrete requirement, (2) decide page_type/parent_entity + placement, (3)
  decompose into REAL sections (no more single "Main View"), (4) fill each
  section's layout/grouping/fields/interactions/filters/summary_metrics, (5) map
  data to real endpoints (never invented), (6) extract business_rules +
  permissions, (7) SELF-CHECK that every requirement is represented (ambiguities
  → open_questions, never dropped).
- Enriched context conditioning `_condense_context_for_prompt`: now feeds
  component descriptions + variants, layout patterns, the design system's
  example-screen names/sections (so the planner knows what page types exist),
  and the repo's existing routes/conventions (for correct placement).
- Hardened JSON handling `_extract_json_object`: robustly pulls the outermost
  JSON object even if the model emits reasoning or ``` fences around it.
- Standalone CLI now rebuilds the bundle via the shared loader (picks up
  `examples`, stays in sync with the orchestrator).

## Combined effect
Requirements survive Stage 2 as a rich, page-type-aware spec (#1) planned by a
rigorous decomposer (#2); Stage 4 imitates the RELEVANT example rather than a
fixed report screen (#3); and Stage 4b renders-and-critiques the result against
the requirements and the imported brand tokens, looping back on failure (#4).
