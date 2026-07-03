# Changes — Lever #1 (rich, page-type-aware spec + verbatim requirements) and
#           Lever #4 (render-and-critique loop)

Everything below is design-system / codebase agnostic. No product, DS, or repo
names are hard-coded; behavior is driven by the imported design system's own
tokens and by whatever the requirements say.

## #1 — Preserve the requirement's intent through the pipeline

**schemas/models.py**
- New generic building blocks: `FieldSpec`, `InteractionSpec`, `FilterSpec`,
  `SummaryMetricSpec` (all optional, safe defaults).
- `UISection` extended: `layout`, `grouping`, `fields`, `interactions`,
  `filters`, `summary_metrics`.
- `ModuleSpec` extended: `page_type`, `parent_entity`, `business_rules`,
  `permissions`, and `raw_requirements` (the ORIGINAL brief, carried verbatim).
  `to_dict()` now serializes all of these.

**schemas/loaders.py**
- `module_spec_from_dict` rebuilds the rich sub-objects and reads the new
  ModuleSpec fields. Fully backward compatible with old spec JSON (missing
  fields default to empty).

**stage2_planner/requirement_planner.py**
- System prompt now instructs the planner to extract page_type/parent_entity,
  per-section layout/grouping/fields/interactions/filters/summary_metrics, plus
  business_rules and permissions — i.e. WHAT the page does, not just which
  components it names.
- `_parse_spec_json` parses all new fields.
- `raw_requirements` is set on BOTH the LLM path and the heuristic fallback, so
  the verbatim brief always survives to Stage 4.

**stage4_html_generator.py / stage4_jsx_generator.py**
- Both prompts now lead with an authoritative "ORIGINAL REQUIREMENTS" block and
  pass the rich section fields + page_type + business_rules + permissions.
- Both instruct: honor layout/grouping/interactions/filters/summary metrics;
  render an entity-detail-tab (context header + sibling tabs) when page_type
  says so; and take status/priority vocab, tabs, and columns from the
  REQUIREMENTS — never copy them from the example page of a different feature.

## #4 — Give the pipeline eyes (render & critique)

**stage4b_critic/visual_critic.py (new)**
- `critique_preview(...)`:
  1. Builds a checklist from the spec + raw_requirements (domain-agnostic).
  2. Derives "on-brand" from the imported DS color tokens only.
  3. Renders the preview to a screenshot (Playwright → Puppeteer). If no browser
     is available, falls back to a STATIC-SOURCE critique (reads the HTML/JSX).
  4. Asks the LLM (vision when a screenshot exists) for a strict-JSON verdict:
     {passed, score, missing[], offbrand[], feedback}.
  - No LLM key → SKIP (passed=True); any error → pass-through. Never hard-blocks.

**orchestrator/state.py**
- New keys: `critique_report`, `critique_feedback`, `critique_retry_count`.

**orchestrator/graph.py**
- New `critique_node`; flow is now
  `generate -> critique -> {generate (with feedback) | validate}`.
- `generate_node` forwards `critique_feedback` into the generators' existing
  `feedback`/`variation` params, so a re-run fixes the exact gaps found.
- Bounded by `MAX_CRITIQUE_RETRIES` (default 2).

## Running with the new capabilities
- Set `ANTHROPIC_API_KEY` (or `OPENAI_API_KEY`) so Stage 2 and Stage 4b run for
  real (this alone fixes the "silent heuristic fallback" that produced the
  generic page).
- Optional, for VISION critique: `pip install playwright && playwright install
  chromium` (or provide Puppeteer + `PUPPETEER_EXECUTABLE_PATH`). Without a
  browser, the static-source critique still runs on just the LLM key.
