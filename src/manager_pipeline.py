"""Stage public model-team plans; commit once near the deadline, never from stale data."""
import copy
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT=Path(__file__).resolve().parent.parent
STATE_DIR=ROOT/"state"
SITE_DATA=ROOT/"site/data"
COMMIT_WINDOW=timedelta(hours=3)
LATEST_FORECAST=None

def _time(value):
    if not isinstance(value,str):
        raise ValueError("forecast timestamp is missing")
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("forecast timestamps require UTC offsets")
    return parsed.astimezone(timezone.utc)

def _read(path, label):
    try:
        obj=json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(obj,dict):
            raise ValueError("expected object")
        return obj
    except (ValueError,OSError) as error:
        raise ValueError(f"Invalid {label}: {path.name}") from error

def _write(path, value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=None
    try:
        with NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False,suffix=".tmp") as handle:
            json.dump(value,handle,indent=2,allow_nan=False)
            handle.write("\n")
            temp=Path(handle.name)
        os.replace(temp,path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()

def _recover_commit(state_dir):
    journal=state_dir/"pending-commit.json"
    if not journal.exists():
        return
    pending=_read(journal,"pending state transaction")
    snapshot=pending["snapshot"]
    season=snapshot["season"];gw=snapshot["gameweek"]
    if not isinstance(season,str) or not season.replace("-","").isdigit() or not isinstance(gw,int) or not 1<=gw<=38:
        raise ValueError("Invalid pending state transaction")
    canonical=state_dir/"model-team.json"
    current=_read(canonical,"manager state") if canonical.exists() else None
    if current not in (pending["previous_state"],pending["next_state"]):
        raise ValueError("Manager state changed during pending transaction")
    history=state_dir/"history"/season/f"gw{gw:02}.json"
    if history.exists():
        if _read(history,"decision history")!=snapshot:
            raise ValueError("Decision history conflicts with pending transaction")
    else:
        _write(history,snapshot)
    _write(canonical,pending["next_state"])
    journal.unlink()

def run_manager(forecast=None, *, state_dir=STATE_DIR, site_data=SITE_DATA, now=None, planner=None):
    now=now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now requires a timezone")
    if forecast is None:
        from models.project_horizon import build_horizon
        forecast=build_horizon()
    deadline=_time(forecast.get("deadline_time"))
    if deadline<=now:
        raise ValueError("Cannot publish a new plan after its deadline")
    generated=_time(forecast.get("generated_at"))
    if generated>now+timedelta(minutes=5) or now-generated>timedelta(hours=24):
        raise ValueError("Forecast is stale or future-dated")
    season=forecast.get("season")
    gw=forecast.get("gameweek")
    if not isinstance(season,str) or not season.replace("-","").isdigit() or not isinstance(gw,int) or not 1<=gw<=38:
        raise ValueError("Invalid forecast season/gameweek")
    state_dir=Path(state_dir);site_data=Path(site_data)
    _recover_commit(state_dir)
    state_path=state_dir/"model-team.json"
    state=_read(state_path,"manager state") if state_path.exists() else None
    if state is None and (state_dir/"history").exists() and any((state_dir/"history").rglob("gw*.json")):
        raise ValueError("Manager state missing but prior history exists; refusing a fresh reset")
    history=state_dir/"history"/season/f"gw{gw:02}.json"
    if state is not None and (state.get("season")!=season or state.get("last_gameweek",0)>gw):
        raise ValueError("Manager state season or gameweek is ahead of forecast")
    if state is not None and state.get("last_gameweek")==gw:
        if not history.exists():
            raise ValueError("Committed manager state has no decision history")
        saved=_read(history,"decision history")
        result=copy.deepcopy(saved["decision"])
        result["next_state"]=state
        committed=True
    else:
        if planner is None:
            from optimize.manager import plan_squad
            planner=plan_squad
        result=planner(forecast,state)
        committed=deadline-now<=COMMIT_WINDOW
        manager=result["manager"]
        manager["decision_type"]=manager.get("status")
        manager.update(is_committed=committed,decision_status="committed" if committed else "draft",
                       deadline_time=deadline.isoformat(),forecast_method=forecast.get("method"),
                       frozen_at=now.isoformat() if committed else None)
        result["squad"]["manager"]=manager
        snapshot={"season":season,"gameweek":gw,"deadline_time":deadline.isoformat(),
                  "generated_at":generated.isoformat(),"recorded_at":now.isoformat(),
                  "forecast_method":forecast.get("method"),
                  "decision":{"squad":result["squad"],"manager":manager}}
        if committed:
            if history.exists():
                raise ValueError("Decision history already exists; refusing to overwrite")
            next_state=result["next_state"]
            next_state["last_decision"]=snapshot["decision"]
            _write(state_dir/"pending-commit.json",
                   {"previous_state":state,"next_state":next_state,"snapshot":snapshot})
            _recover_commit(state_dir)
        else:
            _write(state_dir/"drafts"/season/f"gw{gw:02}.json",snapshot)
    result["manager"].update(is_committed=committed,decision_status="committed" if committed else "draft")
    result["squad"]["manager"]=result["manager"]
    _write(site_data/"squad.json",result["squad"])
    _write(site_data/"manager.json",result["manager"])
    if site_data.resolve()==SITE_DATA.resolve():
        _write(ROOT/"data/squad.json",result["squad"])
    return result

def main():
    global LATEST_FORECAST
    from models.project_horizon import build_horizon
    LATEST_FORECAST=build_horizon()
    result=run_manager(LATEST_FORECAST)
    # Use the same light API source as the deadline gate to mark finished-week freshness.
    from schedule import fetch_bootstrap
    bootstrap=fetch_bootstrap()
    finished=max((e["id"] for e in bootstrap["events"] if e.get("finished")),default=0)
    state_path=STATE_DIR/"model-team.json"
    committed=_read(state_path,"manager state").get("last_gameweek",0) if state_path.exists() else 0
    _write(STATE_DIR/"refresh.json",{"generated_at":datetime.now(timezone.utc).isoformat(),
           "gameweek":result["squad"]["gameweek"],"latest_finished_gameweek":finished,
           "committed_gameweek":committed})
    print(f"Model team GW{result['squad']['gameweek']}: {result['manager']['decision_status']}; "
          f"GBP{result['squad']['total_cost']}m, {result['squad']['predicted_points']} projected points")
    return result

if __name__=="__main__":
    main()
