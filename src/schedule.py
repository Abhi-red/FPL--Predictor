"""Cheap hourly gate for deadline-aware heavy FPL refreshes (stdlib only)."""
import argparse
import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parent.parent

def fetch_bootstrap():
    req=Request("https://fantasy.premierleague.com/api/bootstrap-static/",
                headers={"User-Agent":"fpl-predictor (personal learning project)"})
    with urlopen(req,timeout=30) as response:
        return json.load(response)

def _time(value):
    parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timezone required")
    return parsed.astimezone(timezone.utc)

def pipeline_due(bootstrap, refresh=None, now=None):
    now=now or datetime.now(timezone.utc)
    future=sorted((e for e in bootstrap["events"] if not e.get("finished") and
                   _time(e["deadline_time"])>now),key=lambda e:e["id"])
    if not future:
        return False,"No future gameweek deadline"
    target=future[0];gw=target["id"];until=_time(target["deadline_time"])-now
    if not refresh:
        return True,"Initialize fresh public model squad"
    age=now-_time(refresh["generated_at"])
    latest=max((e["id"] for e in bootstrap["events"] if e.get("finished")),default=0)
    if latest>refresh.get("latest_finished_gameweek",0):
        return True,"New gameweek results available"
    if until<=timedelta(hours=3) and refresh.get("committed_gameweek",0)<gw:
        return True,"Commit next gameweek decision before deadline"
    if until<=timedelta(hours=6) and age>=timedelta(hours=1) and refresh.get("committed_gameweek",0)<gw:
        return True,"Refresh pre-deadline draft"
    if age>=timedelta(hours=24):
        return True,"Refresh future fixture projections"
    return False,"Current plan is fresh"

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--check",action="store_true")
    parser.add_argument("--force",action="store_true")
    args=parser.parse_args()
    force=args.force or os.getenv("FORCE_REFRESH","").lower()=="true"
    refresh_path=ROOT/"state/refresh.json"
    refresh=json.loads(refresh_path.read_text(encoding="utf-8-sig")) if refresh_path.exists() else None
    due,reason=(True,"Manual refresh") if force else pipeline_due(fetch_bootstrap(),refresh)
    print(reason)
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as handle:
            handle.write("run_pipeline="+str(due).lower()+"\n")
    elif not args.check and due:
        from pipeline import main as run
        run()
    return due

if __name__=="__main__":
    main()
