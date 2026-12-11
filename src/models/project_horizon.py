"""Six-week fixture-adjusted scenarios using frozen, observed player form.

These are unconditional total-points forecasts from the existing GW regressors.
Doubles average the GW model over every fixture context with the full fixture
count; the historical model was trained on aggregated GWs, so this is explicitly
an aggregate approximation rather than a separately trained per-match model.
No scenario is ever appended as an observation or persisted to training data.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from constants import FPL_BASE, FPL_HEADERS, POSITION_MAP, REQUEST_TIMEOUT, SEASON
from features.build_features import ROLL_STATS, _scaled_strengths, add_features, feature_columns, load_stats_frame
from models.predict import _bootstrap, next_gameweek

MODELS_DIR = Path(__file__).resolve().parents[2] / "data" / "models"
POSITIONS = ("GK", "DEF", "MID", "FWD")
METHOD = (
    "Fixture-adjusted scenarios with frozen observed form and prices; "
    "aggregate GW models averaged across all fixture contexts for doubles; "
    "empirical last-five appearance/minutes baseline, official availability cap "
    "for upcoming GW only; later weeks revert to observed baseline, not a recovery prediction."
)


def load_models() -> dict:
    """Read existing models from this checkout; never retrain implicitly."""
    import joblib

    manifest = MODELS_DIR / "manifest.json"
    if not manifest.exists():
        raise RuntimeError(f"Model manifest missing at {manifest}; run the training pipeline first")
    if json.loads(manifest.read_text(encoding="utf-8")).get("feature_columns") != feature_columns():
        raise RuntimeError("Model feature schema is stale; run the training pipeline first")
    models = {}
    for position in POSITIONS:
        path = MODELS_DIR / f"{position}.joblib"
        if not path.exists():
            raise RuntimeError(f"Model missing at {path}; run the training pipeline first")
        models[position] = joblib.load(path)
    return models


def _fixtures() -> list[dict]:
    response = requests.get(f"{FPL_BASE}/fixtures/", headers=FPL_HEADERS, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def _observed_history(stats: pd.DataFrame, gameweek: int) -> pd.DataFrame:
    """Exclude target/future rows, including any accidentally pre-ingested results."""
    if stats.empty:
        return stats.copy()
    return stats.loc[(stats["season"] < SEASON) | ((stats["season"] == SEASON) & (stats["gameweek"] < gameweek))].copy()


def _strengths(bootstrap: dict) -> dict:
    # Only scenario fdr is consumed by the model. Historical fdr does not enter
    # rolling features, so no historical-team HTTP calls are needed here.
    return {SEASON: _scaled_strengths([
        (team["name"], float(team.get("strength_overall_home") or 0),
         float(team.get("strength_overall_away") or 0))
        for team in bootstrap["teams"]
    ])}


def _frozen_features(history: pd.DataFrame, players: list[dict], gameweek: int, strengths: dict) -> pd.DataFrame:
    """One placeholder per player computes all shifts from real history exactly once."""
    required = ["player_id", "season", "gameweek", "now_cost", "was_home",
                "opponent_team", "fixture_count", "position", "team", "web_name", *ROLL_STATS]
    history = history.reindex(columns=list(dict.fromkeys([*history.columns, *required])))
    rows = []
    for player in players:
        rows.append(dict(player_id=player["player_id"], season=SEASON, gameweek=gameweek,
                         now_cost=player["price"], was_home=0, opponent_team=None,
                         fixture_count=1, position=player["position"], team=player["team"],
                         web_name=player["web_name"]))
    scenarios = pd.DataFrame(rows).reindex(columns=history.columns)
    combined = pd.concat([history, scenarios], ignore_index=True).sort_values(
        ["player_id", "season", "gameweek"], kind="stable").reset_index(drop=True)
    enriched = add_features(combined, strengths)
    return enriched.loc[(enriched["season"] == SEASON) & (enriched["gameweek"] == gameweek)].set_index("player_id")


def _appearance(history: pd.DataFrame) -> tuple[float, float]:
    """Per-fixture observed appearance probability and unconditional mean minutes.

    History aggregates doubles, hiding individual appearances. Dividing minutes
    by fixture count is conservative for minutes; an observed nonzero GW counts
    as an appearance for the per-fixture baseline. Cold starts use .75 / 60.
    """
    if history.empty:
        return .75, 60.0
    recent = history.sort_values(["season", "gameweek"]).tail(5)
    minutes = pd.to_numeric(recent["minutes_played"], errors="coerce")
    valid = minutes.notna()
    if not valid.any():
        return .75, 60.0
    counts = pd.to_numeric(recent.get("fixture_count", pd.Series(1, index=recent.index)), errors="coerce").fillna(1).clip(lower=1)
    per_fixture = (minutes / counts).clip(lower=0, upper=90)[valid]
    return float((per_fixture > 0).mean()), float(per_fixture.mean())


def _availability(element: dict) -> float:
    """Official next-round chance takes precedence, current chance is fallback."""
    for field in ("chance_of_playing_next_round", "chance_of_playing_this_round"):
        chance = element.get(field)
        if chance is not None:
            try:
                value = float(chance)
                if np.isfinite(value):
                    return float(np.clip(value / 100, 0, 1))
            except (TypeError, ValueError):
                pass
    return {"i": 0.0, "s": 0.0, "u": 0.0, "n": 0.0, "d": .75}.get(element.get("status"), 1.0)


def build_horizon(bootstrap=None, fixtures=None, horizon=6) -> dict:
    """Return every current stable-code player, including zero-scoring blanks."""
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 1:
        raise ValueError("horizon must be a positive integer")
    bootstrap = _bootstrap() if bootstrap is None else bootstrap
    fixtures = _fixtures() if fixtures is None else fixtures
    upcoming = next((int(event["id"]) for event in bootstrap["events"] if event.get("is_next")), None)
    gameweek = next_gameweek(bootstrap) if upcoming is None else upcoming
    events = {int(event["id"]): event for event in bootstrap["events"]}
    weeks = [gw for gw in range(gameweek, min(39, gameweek + horizon)) if gw in events]
    teams = {int(team["id"]): team["name"] for team in bootstrap["teams"]}
    elements = {int(element["code"]): element for element in bootstrap["elements"]}
    players = [dict(player_id=code, web_name=e["web_name"], position=POSITION_MAP[int(e["element_type"])],
                    team=teams[int(e["team"])], price=int(e["now_cost"]), projections=[])
               for code, e in elements.items()]
    models = load_models()
    missing = set(POSITIONS) - set(models)
    if missing:
        raise RuntimeError(f"Models missing for positions: {sorted(missing)}")
    if not players:
        raise RuntimeError("Bootstrap contains no current players")
    observed = _observed_history(load_stats_frame(), gameweek)
    strengths = _strengths(bootstrap)
    frozen = _frozen_features(observed, players, gameweek, strengths)
    by_player = {int(code): block for code, block in observed.groupby("player_id")} if not observed.empty else {}
    empty = observed.iloc[:0]
    fixture_map = {}
    for fixture in sorted(fixtures, key=lambda f: (f.get("kickoff_time") or "", f.get("id") or 0)):
        gw = fixture.get("event")
        if gw not in weeks:
            continue
        home, away = teams[int(fixture["team_h"])], teams[int(fixture["team_a"])]
        fixture_map.setdefault((gw, home), []).append((away, 1))
        fixture_map.setdefault((gw, away), []).append((home, 0))

    # Batch each position across the entire horizon, then average the fixture
    # contexts of each aggregated GW. Full fixture_count is supplied to each
    # context; summing them would incorrectly count double GWs twice.
    model_rows, slots = [], []
    for player in players:
        code = player["player_id"]
        probability, minutes = _appearance(by_player.get(code, empty))
        base = frozen.loc[code]
        for gw in weeks:
            contexts = fixture_map.get((gw, player["team"]), [])
            count = len(contexts)
            cap = _availability(elements[code]) if gw == gameweek else 1.0
            adjusted_probability = min(probability, cap)
            factor = adjusted_probability / probability if probability > 0 else 0.0
            projection = dict(gameweek=gw, expected_points=0.0,
                              play_probability=round(1 - (1 - adjusted_probability) ** count, 6) if count else 0.0,
                              expected_minutes=round(minutes * count * factor, 3), fixture_count=count,
                              opponent_team=([c[0] for c in contexts] if count > 1 else contexts[0][0] if count else None),
                              was_home=([c[1] for c in contexts] if count > 1 else contexts[0][1] if count else None))
            player["projections"].append(projection)
            for opponent, home in contexts:
                row = base[feature_columns()].to_dict()
                row.update(fixture_count=count, was_home=home,
                           fdr=strengths[SEASON].get(opponent, {}).get("a" if home else "h", 3.0),
                           gw_gap=float(base["gw_gap"]) + gw - gameweek)
                model_rows.append(row)
                slots.append((player["position"], projection, factor / count))
    if model_rows:
        matrix = pd.DataFrame(model_rows, columns=feature_columns()).astype(float)
        for position in POSITIONS:
            indices = [i for i, slot in enumerate(slots) if slot[0] == position]
            if not indices:
                continue
            predictions = np.asarray(models[position].predict(matrix.iloc[indices]), dtype=float)
            if len(predictions) != len(indices) or not np.isfinite(predictions).all():
                raise RuntimeError(f"Model returned invalid predictions for {position}")
            for index, points in zip(indices, predictions):
                _, projection, factor = slots[index]
                projection["expected_points"] += max(0.0, float(points)) * factor
        for player in players:
            for projection in player["projections"]:
                projection["expected_points"] = round(projection["expected_points"], 3)
    return dict(season=SEASON, gameweek=gameweek, generated_at=datetime.now(timezone.utc).isoformat(),
                deadline_time=events[gameweek].get("deadline_time"), horizon_gameweeks=weeks,
                method=METHOD, players=players)
