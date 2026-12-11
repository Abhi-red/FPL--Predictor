"""Run the weekly pipeline end to end: ingest -> features -> predict -> RAG ->
optimise -> explain -> export site JSON.

This is the incremental path. Cached historical data missing season identity
is backfilled once before rebuilding features.

Stage failures in the news/RAG stages are non-fatal (predictions just stay
un-adjusted); any other stage failing aborts with exit code 1 so CI notices.

Run:
    python src/pipeline.py
"""

import json
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from constants import HISTORICAL_SEASONS, MODEL_MAX_AGE_DAYS, SEASON  # noqa: E402
from db import get_connection, init_db  # noqa: E402

MODELS_DIR = Path(__file__).resolve().parent.parent / "data" / "models"
SITE_DATA = Path(__file__).resolve().parent.parent / "site" / "data"
NON_FATAL = {"embed", "adjust", "fetch_elite", "tune_elite_weight", "track_accuracy"}

# Set by stage_ensure_models when it actually retrains; gates the periodic
# elite-weight retune below.
_RETRAINED = False


def run_stage(name: str, fn) -> bool:
    print(f"\n{'=' * 4} START {name}", flush=True)
    started = time.time()
    try:
        fn()
    except SystemExit as exit_error:
        if exit_error.code:
            _report_fail(name, started)
            return False
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        _report_fail(name, started)
        return False
    print(f"{'=' * 4} END {name} (ok, {time.time() - started:.1f}s)", flush=True)
    return True


def _report_fail(name: str, started: float) -> None:
    print(
        f"{'=' * 4} FAIL {name} ({time.time() - started:.1f}s)",
        file=sys.stderr,
        flush=True,
    )


def stage_fetch_fpl() -> None:
    from ingest.fetch_fpl import main as fetch_fpl_main

    fetch_fpl_main()


def stage_fetch_gameweek_stats() -> None:
    from ingest.fetch_gameweek_stats import main as fetch_gw

    fetch_gw()


def seasons_needing_identity() -> list[str]:
    """Find cached historical seasons whose statistics lack season identity."""
    with get_connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT s.season FROM player_gameweek_stats s
               LEFT JOIN player_season_identity i
                 ON i.player_id=s.player_id AND i.season=s.season
               WHERE i.player_id IS NULL AND s.season != ? ORDER BY s.season""",
            (SEASON,),
        ).fetchall()
    return [row["season"] for row in rows]


def stage_ensure_historical_identity() -> None:
    from ingest.backfill_historical import backfill_season

    missing = seasons_needing_identity()
    for season in missing:
        if season not in HISTORICAL_SEASONS:
            raise RuntimeError(f"No historical backfill configured for {season}")
        print(f"Backfilling {season} identity missing from cached data")
        backfill_season(season)


def stage_track_accuracy() -> None:
    from models.track_accuracy import main as track_accuracy_main

    track_accuracy_main()


def stage_build_features() -> None:
    from features.build_features import build

    build()


def stage_ensure_models() -> None:
    global _RETRAINED
    from features.build_features import feature_columns
    from models.train import production_fit

    manifest = MODELS_DIR / "manifest.json"
    models_present = all((MODELS_DIR / f"{p}.joblib").exists() for p in ("GK", "DEF", "MID", "FWD"))
    fresh = False
    if manifest.exists():
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        if saved.get("feature_columns") == feature_columns():
            trained_at = datetime.fromisoformat(saved["trained_at"])
            fresh = (datetime.now(timezone.utc) - trained_at).days < MODEL_MAX_AGE_DAYS
    if models_present and fresh:
        print("models present and fresh; skipping retrain")
        return
    production_fit()
    _RETRAINED = True


def stage_predict() -> None:
    from models.predict import main as predict_main

    predict_main()


def stage_embed() -> None:
    from rag.embed import main as embed_main

    embed_main()


def stage_adjust() -> None:
    from rag.adjust import main as adjust_main

    adjust_main()


def stage_fetch_elite() -> None:
    from ingest.fetch_elite import main as fetch_elite_main

    fetch_elite_main()


def stage_optimize() -> None:
    from manager_pipeline import main as optimize_main

    optimize_main()


def stage_tune_elite_weight() -> None:
    from optimize.tune_elite_weight import main as tune_main

    tune_main()


def stage_explain() -> None:
    from explain.generate_explanation import main as explain_main

    explain_main()


def stage_export_site_json() -> None:
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    with get_connection() as conn:
        gw_row = conn.execute(
            "SELECT MAX(gameweek) AS gw FROM predictions WHERE season = ?", (SEASON,)
        ).fetchone()
        gameweek = gw_row["gw"]
        players = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.player_id, p.web_name, p.position, p.team,
                       ROUND(p.now_cost / 10.0, 1) AS price,
                       pr.raw_points, pr.adjusted_points,
                       pr.adjustment_factor, pr.adjustment_reason, pr.news_url,
                       f.roll5_total_points, f.roll5_minutes_played,
                       f.start_rate_5, f.form_ewm, f.fdr, f.was_home, f.opponent_team,
                       e.elite_template_score
                FROM players p
                LEFT JOIN predictions pr
                       ON pr.player_id = p.player_id AND pr.season = :season
                      AND pr.gameweek = :gw
                LEFT JOIN player_features f
                       ON f.rowid = (
                           SELECT MIN(f2.rowid) FROM player_features f2
                           WHERE f2.player_id = p.player_id AND f2.season = :season
                             AND f2.gameweek = :gw
                       )
                LEFT JOIN elite_squads e
                       ON e.player_id = p.player_id AND e.season = :season
                      AND e.gameweek = (
                          SELECT MAX(e2.gameweek) FROM elite_squads e2
                          WHERE e2.season = :season AND e2.gameweek <= :gw
                      )
                WHERE p.element_id IS NOT NULL
                ORDER BY pr.adjusted_points DESC NULLS LAST, pr.raw_points DESC NULLS LAST
                """,
                {"season": SEASON, "gw": gameweek},
            )
        ]

    # Availability-aware manager forecasts are the displayed scoring estimates;
    # retain raw/news model fields for inspection and provenance.
    from manager_pipeline import LATEST_FORECAST
    if LATEST_FORECAST:
        current = {p["player_id"]: p for p in LATEST_FORECAST["players"]}
        for player in players:
            projected = current.get(player["player_id"])
            if projected:
                row = projected["projections"][0]
                player.update(manager_points=row["expected_points"],
                              play_probability=row["play_probability"],
                              expected_minutes=row["expected_minutes"],
                              horizon_points=sum(v["expected_points"] for v in projected["projections"]))

    meta = {
        "season": SEASON,
        "gameweek": gameweek,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "player_count": len(players),
    }
    (SITE_DATA / "players.json").write_text(
        json.dumps({"meta": meta, "players": players}, indent=2), encoding="utf-8"
    )
    (SITE_DATA / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"exported {len(players)} players for GW{gameweek}")


# The always-run weekly path: fetch -> score last week's predictions against the
# results that just came in -> features -> models -> predict -> news -> elite
# ownership -> optimise with the STORED elite weight -> explain -> publish.
STAGES = [
    ("fetch_fpl", stage_fetch_fpl),
    ("fetch_gameweek_stats", stage_fetch_gameweek_stats),
    ("ensure_historical_identity", stage_ensure_historical_identity),
    ("track_accuracy", stage_track_accuracy),
    ("build_features", stage_build_features),
    ("ensure_models", stage_ensure_models),
    ("predict", stage_predict),
    ("embed", stage_embed),
    ("adjust", stage_adjust),
    ("fetch_elite", stage_fetch_elite),
    ("optimize", stage_optimize),
    ("explain", stage_explain),
    ("export_site_json", stage_export_site_json),
]


def main() -> None:
    init_db()
    print(f"Pipeline start: {SEASON}  {datetime.now(timezone.utc).isoformat()}")
    failed: list[str] = []
    for name, fn in STAGES:
        if run_stage(name, fn):
            continue
        failed.append(name)
        if name not in NON_FATAL:
            print(f"\nAborting: fatal stage {name} failed", file=sys.stderr)
            sys.exit(1)
        print(f"(continuing; {name} is non-fatal)", file=sys.stderr)

    # Periodic (not weekly): only retune the elite weight when the models were
    # just retrained - retuning needs a fresh batch of realized results to be
    # worth the walk-forward cost. This never changes THIS run's squad (which
    # already used the stored weight); it updates the weight for next week.
    if _RETRAINED:
        if not run_stage("tune_elite_weight", stage_tune_elite_weight):
            failed.append("tune_elite_weight")
            print("(continuing; tune_elite_weight is non-fatal)", file=sys.stderr)
    else:
        print("\nskipping tune_elite_weight (models were not retrained this run)")

    print(f"\nPipeline done. Failed non-fatal stages: {failed or 'none'}")


if __name__ == "__main__":
    main()
