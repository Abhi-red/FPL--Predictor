# FPL Model Team

[Live dashboard](https://abhi-red.github.io/FPL--Predictor/) · [Published snapshot](site/data/meta.json) · [Engineering decisions](DECISIONS.md)

A public simulated FPL team that starts with GBP100m and carries its 15 players forward. The manager selects a legal XI, captain, vice and ordered playing bench, compares transfers with holding, and plans chips over six upcoming gameweeks. It does not access or change a personal FPL account.

## Decisions and forecasts

Four position-specific XGBoost regressors provide unconditional points forecasts. Future scenarios keep observed form and current prices fixed while changing fixture context; no future results are fabricated. Blanks score zero and doubles consider each fixture context using the historical aggregated-gameweek model. Recent appearances/minutes and official upcoming availability inform cover.

The planner combines six-week lineup/captain projections with a separate 15% reserve/rotation utility. Reported FPL points never include this artificial utility. Normal scoring includes a conservative same-position autosub approximation and independent captain/vice fallback; Bench Boost counts all 15. This is a bounded fixed-squad rolling-horizon search, not a globally optimal sequence of future transfers or guaranteed realized points.

Every update shows the team before and after, transfer hits, net next-week/horizon gain, bank, free transfers, affordable targets and chip advice. It can recommend holding. Archived prices are explicitly flagged if an owned player disappears from the feed.

## Persistence and deadlines

- state/model-team.json is the canonical purchased roster, bank, transfer allowance and chip ledger.
- state/drafts/ contains proposals; state/history/ contains recorded decisions.
- Plans remain drafts until within three hours of the deadline, allowing late news to change recommendations. The first successful imminent run records the decision once. Repeated runs cannot spend chips or transfers twice.
- Recoverable commit journals protect the ledger from interrupted writes.
- The GitHub workflow checks hourly, runs heavy work near deadlines or when results/forecasts need refreshing, and commits state/ with site/data/. Midweek gameweeks are covered.
- A database-cache miss does not reset ownership. Corrupt/missing canonical state with prior history fails safely rather than creating another GBP100m team.

Current-season bookkeeping supports free transfers up to five, four-point hits, half-profit selling prices, both chip windows (GW1-19 and GW20-38), permanent Wildcards, temporary Free Hits, Bench Boost and Triple Captain. See the [official rules](https://fantasy.premierleague.com/en/help/rules).

## Architecture

FPL API + historical results → SQLite/features → XGBoost six-week scenarios → persistent PuLP planner → explanation + static JSON → GitHub Pages.

Football RSS retrieval and legacy raw/news predictions remain available for research. The persistent manager uses its own availability-aware scenario points; elite ownership does not influence its selection. External clean-sheet odds and proprietary projected-points exports are not integrated.

Generated databases, feature matrices, models and news indexes under data/ are cached and gitignored. Only public model-team state and site exports are versioned. The frontend is plain HTML/CSS/JavaScript with no backend.

## Run locally

Python 3.12 is used in CI. Install requirements.txt, initialize with python src/db.py, fetch player identities and historical seasons on a fresh cache, then run python src/pipeline.py. For a cheap deadline check use python src/schedule.py --check; python src/schedule.py runs the pipeline only when due. Serve the result with python -m http.server 8000 -d site.

ANTHROPIC_API_KEY is optional; failed or unavailable Claude calls use a deterministic explanation. No key is needed to view the site.

Tests: python -m pytest and npm ci followed by npm run test:dashboard. On Windows, activate the Python environment so native-library paths are available; Playwright uses installed Edge.

## Evaluation limits

The current model comparison uses the existing historical feature matrix. Historical price/strength snapshots are not fully audited as exact pre-deadline observations. Six-week projections assume frozen form/prices, later-week injury recovery is unknown, and bench/appearance correlations are approximations. Performance must be tracked on recorded decisions before claiming improved realized scores.

## License

MIT; see LICENSE.
