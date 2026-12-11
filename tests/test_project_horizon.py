"""Fixture scenarios must never become pretend observations."""
import importlib

import numpy as np
import pandas as pd
import pytest

from constants import SEASON
from features.build_features import ROLL_STATS


def bootstrap(start=7, **availability):
    return {
        "events": [{"id": gw, "finished": gw < start, "is_current": False,
                    "is_next": gw == start, "deadline_time": f"2026-12-{gw:02}T12:00:00Z"}
                   for gw in range(1, 39)],
        "teams": [{"id": n, "name": name, "strength_overall_home": 1000 + n * 100,
                   "strength_overall_away": 900 + n * 100}
                  for n, name in ((1, "A"), (2, "B"), (3, "C"))],
        "elements": [{"id": n, "code": 100 + n, "web_name": f"Player {n}",
                      "element_type": 3, "team": n, "now_cost": 70 + n,
                      "status": "a", "chance_of_playing_next_round": None,
                      "chance_of_playing_this_round": None, **availability}
                     for n in range(1, 4)],
    }


def history(start=7):
    rows = []
    for gw in range(start - 5, start):
        for n in range(1, 4):
            row = dict(player_id=100 + n, season=SEASON, gameweek=gw,
                       position="MID", team=chr(64 + n), web_name=f"Player {n}",
                       now_cost=70 + n, was_home=1, opponent_team="B", fixture_count=1)
            row.update({stat: 0.0 for stat in ROLL_STATS})
            row.update(total_points=6.0, minutes_played=90 if gw != start - 1 else 0)
            rows.append(row)
    return pd.DataFrame(rows)


def fixtures(start=7):
    # A double, B and C singles, then A-B with C blank.
    return [{"event": start, "team_h": 1, "team_a": 2, "kickoff_time": "2026-12-01"},
            {"event": start, "team_h": 3, "team_a": 1, "kickoff_time": "2026-12-02"}] + [
        {"event": gw, "team_h": 1, "team_a": 2, "kickoff_time": "2026-12-03"}
        for gw in range(start + 1, 39)]


class FormModel:
    """Deterministic stand-in at the external trained-model boundary."""
    def predict(self, frame):
        return frame["roll3_total_points"].fillna(2).to_numpy() * frame["fixture_count"].to_numpy()


def setup(monkeypatch, stats=None):
    module = importlib.import_module("models.project_horizon")
    monkeypatch.setattr(module, "load_stats_frame", lambda: history() if stats is None else stats)
    monkeypatch.setattr(module, "load_models", lambda: {p: FormModel() for p in ("GK", "DEF", "MID", "FWD")})
    return module


def test_real_history_is_frozen_and_future_results_cannot_leak(monkeypatch):
    stats = history()
    future = stats.iloc[:3].copy()
    future["gameweek"] = 7
    future["total_points"] = 999
    module = setup(monkeypatch, pd.concat([stats, future], ignore_index=True))
    result = module.build_horizon(bootstrap(), fixtures())
    player = result["players"][0]
    assert result["horizon_gameweeks"] == [7, 8, 9, 10, 11, 12]
    assert [p["expected_points"] for p in player["projections"]] == [12, 6, 6, 6, 6, 6]
    assert player["player_id"] == 101
    assert player["price"] == 71
    assert result["deadline_time"] == "2026-12-07T12:00:00Z"


def test_all_current_players_survive_blanks_and_cold_starts(monkeypatch):
    module = setup(monkeypatch, history().query("player_id != 103"))
    result = module.build_horizon(bootstrap(), fixtures())
    assert {p["player_id"] for p in result["players"]} == {101, 102, 103}
    blank = result["players"][2]["projections"][1]
    assert (blank["fixture_count"], blank["expected_points"], blank["play_probability"], blank["expected_minutes"]) == (0, 0, 0, 0)
    assert blank["opponent_team"] is None
    assert result["players"][2]["projections"][0]["expected_points"] > 0


def test_doubles_use_every_opponent_and_venue(monkeypatch):
    module = setup(monkeypatch)
    class ContextModel:
        def predict(self, frame):
            return (frame["was_home"] + frame["fdr"]) * frame["fixture_count"]
    monkeypatch.setattr(module, "load_models", lambda: {p: ContextModel() for p in ("GK", "DEF", "MID", "FWD")})
    result = module.build_horizon(bootstrap(), fixtures())
    projection = result["players"][0]["projections"][0]
    assert projection["opponent_team"] == ["B", "C"]
    assert projection["was_home"] == [1, 0]
    # scaled strengths: B away=2.333, C home=5; mean((1+2.333)*2,5*2).
    assert projection["expected_points"] == pytest.approx(8.333, abs=.001)
    assert "aggregate" in result["method"].lower()


@pytest.mark.parametrize("fields, first_probability, first_points", [
    ({}, .8, 6),
    ({"status": "i", "chance_of_playing_next_round": 0}, 0, 0),
    ({"status": "d", "chance_of_playing_next_round": 50}, .5, 3.75),
    ({"status": "s", "chance_of_playing_next_round": None}, 0, 0),
    ({"status": "d", "chance_of_playing_next_round": None, "chance_of_playing_this_round": 25}, .25, 1.875),
])
def test_availability_caps_next_week_without_double_discount_or_permanent_injury(monkeypatch, fields, first_probability, first_points):
    module = setup(monkeypatch)
    result = module.build_horizon(bootstrap(**fields), fixtures())
    projections = result["players"][1]["projections"]  # B plays one match every week.
    assert projections[0]["play_probability"] == pytest.approx(first_probability)
    assert projections[0]["expected_points"] == pytest.approx(first_points)
    assert projections[0]["expected_minutes"] == pytest.approx(90 * first_probability)
    assert projections[1]["play_probability"] == pytest.approx(.8)
    assert projections[1]["expected_points"] == 6
    assert projections[1]["expected_minutes"] == 72


def test_season_end_truncates_and_missing_models_fail_clearly(monkeypatch, tmp_path):
    module = setup(monkeypatch, history(37))
    assert module.build_horizon(bootstrap(37), fixtures(37))["horizon_gameweeks"] == [37, 38]
    monkeypatch.undo()
    monkeypatch.setattr(module, "MODELS_DIR", tmp_path)
    with pytest.raises(RuntimeError, match="[Mm]odel"):
        module.load_models()


def test_fixture_gap_advances_without_manufacturing_form(monkeypatch):
    module = setup(monkeypatch)
    class GapModel:
        def predict(self, frame):
            return frame["gw_gap"].to_numpy()
    monkeypatch.setattr(module, "load_models", lambda: {p: GapModel() for p in ("GK", "DEF", "MID", "FWD")})
    result = module.build_horizon(bootstrap(), fixtures())
    assert [p["expected_points"] for p in result["players"][1]["projections"]] == [1, 2, 3, 4, 5, 6]


def test_completely_empty_history_and_unknown_availability_keep_finite_candidates(monkeypatch):
    module = setup(monkeypatch, pd.DataFrame())
    result = module.build_horizon(bootstrap(status="a"), fixtures())
    assert len(result["players"]) == 3
    single = result["players"][1]["projections"][0]
    assert single["expected_points"] == 2
    assert single["play_probability"] == .75
    assert single["expected_minutes"] == 60


def test_history_and_feature_build_happen_once_and_inputs_are_not_mutated(monkeypatch):
    module = setup(monkeypatch)
    stats = history()
    original = stats.copy(deep=True)
    reads, builds = [], []
    actual_add = module.add_features
    def read():
        reads.append(True)
        return stats
    def build(frame, strengths):
        builds.append(True)
        return actual_add(frame, strengths)
    monkeypatch.setattr(module, "load_stats_frame", read)
    monkeypatch.setattr(module, "add_features", build)
    module.build_horizon(bootstrap(), fixtures())
    pd.testing.assert_frame_equal(stats, original)
    assert len(reads) == len(builds) == 1


def test_observed_nonplayers_do_not_gain_points_or_minutes_from_model(monkeypatch):
    stats = history()
    stats["minutes_played"] = 0
    module = setup(monkeypatch, stats)
    result = module.build_horizon(bootstrap(), fixtures())
    first = result["players"][0]["projections"][0]
    assert (first["expected_points"], first["expected_minutes"], first["play_probability"]) == (0, 0, 0)


def test_missing_position_model_never_silently_removes_players(monkeypatch):
    module = setup(monkeypatch)
    monkeypatch.setattr(module, "load_models", lambda: {"MID": FormModel()})
    with pytest.raises(RuntimeError, match="[Mm]odels missing"):
        module.build_horizon(bootstrap(), fixtures())
