# Persistent FPL Squad Implementation Plan

> For agentic workers: test-first implementation with pinned interfaces, separate file ownership and final independent review.

**Goal:** Build approved persistent, scoring-oriented public model team.
**Architecture:** Six-week forecasts feed pure planner; pipeline adapter commits durable ledger and publishes compatible site JSON.
**Tech Stack:** Python, existing XGBoost/PuLP/SQLite, JSON, vanilla JS and Playwright.
**Spec:** ../specs/2026-12-10-persistent-squad.md

## Global constraints
Fresh GBP100m; integer-tenths prices internally; legal 2/5/5/3 squad, XI and club limits; six weeks; four-point hits; free-transfer cap five; no double-spending on repeated runs; no fake future results; actual bench scoring rules; original checkout unchanged.

## Review focus
Cash/sale errors, FH ownership restoration, repeated-run spending, chip expiry, stale/future-leaking forecasts, and missing-report browser behavior all require tests.

## Tasks
- [x] Forecast worker: tests then project_horizon.py; chronological fixture-aware scenarios.
- [x] Planner worker: tests then manager_rules/manager_optimizer/manager.py; bench, budget, transfers, chips and idempotence.
- [x] UI worker: browser expectations then manager reporting; compatibility, escaping and mobile.
- [x] Root: tests then manager_pipeline.py, pipeline/schedule/workflow durable-state integration.
- [x] Refresh copied data; generate live next-week squad; run all tests, audit/review, fix and commit isolated branch.

## Rulings
User approved build; no further approval gate. Parallel-agents skill applies to forecast/planner/UI independent files with this shared contract; root integrates/reviews. Worktree filesystem writes require escalated exec because apply_patch cannot write outside original writable roots. Use PowerShell single-quoted here-strings or patch files; don't edit original checkout. No merging or deployment until reviewable result exists.

Review: three Important findings (club-transfer repair, initial scoring chips, redundant post-commit refresh) fixed with failing-then-passing regressions. Live data refreshed throughGW14; nextGW15. Final live refresh and combined verification in progress.

Completion:97 Python tests and17 browser tests passed; independent review and scoped re-review clear. Live GW15 generated from14completed weeks/679players, legal GBP100m15; fourbenchplayersrecentmeanminutes69.8-90 and14.613nominalbenchpoints. Fresh draft persists until3hpredeadline. No guaranteedrealizedscores claimed.
