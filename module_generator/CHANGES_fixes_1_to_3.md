# Changes — Fixes 1–3 (post-run realism)

Directly targets the failures visible in the last run (scores 85→85→75 shipping
the 75; blue Add-Task button scored offbrand=0; double toolbar + CSV/Excel/PDF
export bar on a detail tab; single "Call with John / 2023" row). All changes are
design-system / codebase agnostic.

## Fix 1 — Keep best-of-N + patch on retry (was: keep last, regenerate)
- orchestrator/state.py: new keys best_score, best_source, best_feedback, patch_mode.
- orchestrator/graph.py:
  - critique_node now tracks the HIGHEST-scoring attempt, snapshots its artifact
    to preview/_best/, and on finalize RESTORES that best artifact so delivery
    ships the best — not whatever the last attempt happened to be.
  - On a failed critique (within the bound) it returns to generate in PATCH mode
    with the best artifact as prior_code and the best attempt's feedback.
  - generate_node reads patch_mode/best_source/best_feedback and passes prior_code
    to the generators (variation=False); records the generation as source="patch".
- stage4_jsx_generator.py / stage4_html_generator.py: generate_*_preview accept
  prior_code; when present they PATCH the existing file (return the complete
  updated file, keep what works) at LOW temperature (0.2) instead of resampling
  at 0.9. => the loop climbs instead of drifting; on the last run it would have
  shipped the 85, then improved it, rather than delivering the 75.

## Fix 2 — Deterministic design-system lint in the critique gate
- stage4b_critic/ds_lint.py (new): lint_source(source, spec, bundle) → {hard, soft}.
  Objective, no-LLM checks derived from the spec + imported tokens:
    • every required grouped-list group header present (overdue/today/upcoming/done),
    • every required interaction/action present,
    • exactly one search input on a detail tab (catches the double toolbar),
    • no list-report/export toolbar (CSV/Excel/PDF/Manage Columns/date range) on a
      detail tab,
    • the list is populated (0–1 rows = hard fail; <8 = advisory),
    • no placeholder data (lorem/example.com hard; John Doe/2023 advisory),
    • primary action uses the brand --cta/accent token (catches the blue button).
- stage4b_critic/visual_critic.py: runs the lint alongside the vision verdict;
  ANY hard lint failure forces passed=False and is surfaced as concrete,
  imperative feedback (so the patch step fixes exactly those items). This catches
  what the subjective vision score missed (e.g. offbrand=0 on a blue CTA).

## Fix 3 — Entity-detail-tab shell/content de-duplication
- Both generators gained a PAGE-TYPE RULES block. For page_type ==
  "entity-detail-tab" the generator must: open with the parent record's context +
  its SIBLING TABS (this tab active); render NO report/export toolbar; and render
  EXACTLY ONE search input + one filter row. Mock data must reflect the real
  domain (no John Doe / 2023); the primary CTA must use the --cta token.
- Fix 2's linter enforces these deterministically, so a regression re-enters the
  patch loop instead of shipping.

## Honest scope note
These raise the floor and will visibly improve the next run (keep the 85, catch
the blue button, kill the double toolbar/export bar, force populated groups).
The realism CEILING still needs the two items we scoped separately: real
schema-seeded mock data, and section-wise (or agentic) generation with a stronger
model than a single gpt-4o call — no prompt/loop change alone reaches that.
