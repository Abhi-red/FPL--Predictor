from datetime import datetime, timezone, timedelta
import copy
import json
import pytest

NOW = datetime(2026, 12, 11, 10, tzinfo=timezone.utc)

def forecast(hours=24):
    return {"season":"2026-27","gameweek":15,"generated_at":NOW.isoformat(),
            "deadline_time":(NOW+timedelta(hours=hours)).isoformat(),
            "horizon_gameweeks":[15,16],"method":"test","players":[]}

def planner(bundle, state):
    return {"squad":{"season":bundle["season"],"gameweek":15,"generated_at":bundle["generated_at"],
                     "xi":[],"bench":[],"captain":{},"vice":{},"squad":[],"predicted_points":50},
            "manager":{"status":"initialized","bank":1,"projected_points":50},
            "next_state":{"schema_version":1,"season":"2026-27","last_gameweek":15,
                          "bank":10,"last_decision":{}}}

def test_draft_does_not_spend_or_create_canonical_state(tmp_path):
    from manager_pipeline import run_manager
    root=tmp_path/"state";site=tmp_path/"site"
    result=run_manager(forecast(),state_dir=root,site_data=site,now=NOW,planner=planner)
    assert result["manager"]["decision_status"]=="draft"
    assert not (root/"model-team.json").exists()
    assert (root/"drafts/2026-27/gw15.json").exists()
    assert json.loads((site/"manager.json").read_text())["is_committed"] is False

def test_imminent_decision_is_committed_once_and_history_is_immutable(tmp_path):
    from manager_pipeline import run_manager
    root=tmp_path/"state";site=tmp_path/"site";calls=[]
    def choose(bundle, state):
        calls.append(copy.deepcopy(state))
        return planner(bundle,state)
    run_manager(forecast(2),state_dir=root,site_data=site,now=NOW,planner=choose)
    path=root/"history/2026-27/gw15.json";saved=path.read_bytes()
    result=run_manager(forecast(2),state_dir=root,site_data=site,now=NOW,planner=choose)
    assert len(calls)==1
    assert path.read_bytes()==saved
    assert result["manager"]["is_committed"] is True
    assert json.loads((root/"model-team.json").read_text())["bank"]==10

def test_missing_canonical_state_with_history_fails_instead_of_resetting(tmp_path):
    from manager_pipeline import run_manager
    root=tmp_path/"state";path=root/"history/2026-27";path.mkdir(parents=True)
    (path/"gw14.json").write_text("{}")
    with pytest.raises(ValueError,match="state"):
        run_manager(forecast(),state_dir=root,site_data=tmp_path/"site",now=NOW,planner=planner)

def test_stale_or_past_deadline_forecast_cannot_publish(tmp_path):
    from manager_pipeline import run_manager
    f=forecast(-1)
    with pytest.raises(ValueError,match="deadline"):
        run_manager(f,state_dir=tmp_path/"state",site_data=tmp_path/"site",now=NOW,planner=planner)
    assert not (tmp_path/"site").exists()

def test_corrupt_state_does_not_initialize_fresh_team(tmp_path):
    from manager_pipeline import run_manager
    root=tmp_path/"state";root.mkdir();(root/"model-team.json").write_text("{")
    with pytest.raises(ValueError,match="state"):
        run_manager(forecast(),state_dir=root,site_data=tmp_path/"site",now=NOW,planner=planner)

def test_scheduler_initializes_and_recognizes_midweek_deadlines():
    from schedule import pipeline_due
    b={"events":[{"id":15,"finished":False,"deadline_time":(NOW+timedelta(hours=2)).isoformat()}]}
    assert pipeline_due(b,None,NOW)[0]
    refresh={"generated_at":(NOW-timedelta(hours=2)).isoformat(),"gameweek":15,"latest_finished_gameweek":14,"committed_gameweek":14}
    assert pipeline_due(b,refresh,NOW)[0]
    refresh.update(generated_at=NOW.isoformat(),committed_gameweek=15)
    assert not pipeline_due(b,refresh,NOW)[0]

def test_scheduler_refreshes_results_even_far_from_next_deadline():
    from schedule import pipeline_due
    b={"events":[{"id":14,"finished":True,"deadline_time":(NOW-timedelta(days=4)).isoformat()},
                 {"id":15,"finished":False,"deadline_time":(NOW+timedelta(days=5)).isoformat()}]}
    refresh={"generated_at":NOW.isoformat(),"gameweek":15,"latest_finished_gameweek":13}
    assert pipeline_due(b,refresh,NOW)[0]

def test_scheduler_refuses_to_initialize_a_passed_deadline():
    from schedule import pipeline_due
    b={"events":[{"id":15,"finished":False,"deadline_time":(NOW-timedelta(minutes=1)).isoformat()}]}
    assert not pipeline_due(b,None,NOW)[0]


def test_interrupted_commit_recovers_without_buying_or_spending_twice(tmp_path, monkeypatch):
    import manager_pipeline as m
    root=tmp_path/"state";site=tmp_path/"site";original=m._write;calls=[]
    def interrupted(path, value):
        if path.name=="model-team.json" and not calls:
            calls.append("interrupted")
            raise OSError("simulated process interruption")
        return original(path,value)
    monkeypatch.setattr(m,"_write",interrupted)
    with pytest.raises(OSError):
        m.run_manager(forecast(2),state_dir=root,site_data=site,now=NOW,planner=planner)
    assert (root/"pending-commit.json").exists()
    result=m.run_manager(forecast(2),state_dir=root,site_data=site,now=NOW,
                         planner=lambda *a:pytest.fail("must recover existing decision"))
    assert result["manager"]["is_committed"]
    assert json.loads((root/"model-team.json").read_text())["bank"]==10
    assert not (root/"pending-commit.json").exists()


def test_scheduler_does_not_refresh_a_committed_week_every_hour():
    from schedule import pipeline_due
    b={"events":[{"id":15,"finished":False,"deadline_time":(NOW+timedelta(hours=1)).isoformat()}]}
    refresh={"generated_at":(NOW-timedelta(hours=1)).isoformat(),"gameweek":15,
             "latest_finished_gameweek":14,"committed_gameweek":15}
    assert not pipeline_due(b,refresh,NOW)[0]
