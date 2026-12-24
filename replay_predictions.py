"""Rebuild a local SQLite research database from public, append-only prediction rounds."""
import argparse
from contextlib import closing
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from verdict_v61 import reversal_report
from market_audit_v62 import calibration
from quality_v60 import quality_report
from audit_records import cohort, event_key, freeze_lead_seconds, read_rows, strategy_report
from modeling.evaluator import evaluate_settled_records


def replay(root, database):
    results = {event_key(r): r for r in cohort(read_rows(root / "records.csv"))}
    phases, reversals = {}, {}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS matches(event_id TEXT PRIMARY KEY, result TEXT, score TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS snapshots(event_id TEXT, stamp TEXT, payload TEXT, PRIMARY KEY(event_id, stamp))")
        db.execute("CREATE TABLE IF NOT EXISTS predictions(event_id TEXT, stamp TEXT, phase TEXT, payload TEXT, PRIMARY KEY(event_id, stamp))")
        for event, row in results.items():
            db.execute("INSERT OR REPLACE INTO matches VALUES(?,?,?)", (event, row["result"], row["score"]))
        for src in sorted((root / "predictions").glob("*.jsonl")):
            with src.open(encoding="utf-8") as stream:
                for line in stream:
                    record = json.loads(line)
                    row = record.pop("prediction")
                    event, stamp = row["event_id"], row["predicted_at"]
                    dt = datetime.fromisoformat(stamp)
                    if not dt.tzinfo or float(row["kickoff_ts"]) - dt.timestamp() <= freeze_lead_seconds(row):
                        raise ValueError(f"invalid freeze {event} {stamp}")
                    phase = row["phase"]
                    db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?,?)",
                               (event, stamp, json.dumps(record, ensure_ascii=False)))
                    db.execute("INSERT OR IGNORE INTO predictions VALUES(?,?,?,?)",
                               (event, stamp, phase, json.dumps(row, ensure_ascii=False)))
                    if event in results:
                        selected = phases.setdefault(phase, {})
                        info = ((record.get("inputs") or {}).get("price_quality") or {}).get("verdict") or {}
                        if str(info.get("change","")).startswith(("方向反转","反转待核")):
                            group = reversals.setdefault(phase,{})
                            if event not in group or dt > group[event][0]:
                                group[event] = (dt,info,results[event]["result"])
                        if stamp > selected.get(event, {}).get("predicted_at", ""):
                            inputs = record.get("inputs") or {}
                            ages = (inputs.get("price_quality") or {}).get("age_seconds") or {}
                            quality = inputs.get("price_quality") or {}
                            feeds = {k:quality.get("pin_feed" if k=="euro_pin" else "euro_feed") for k in ages}
                            grade = ((record.get("quant") or {}).get("evidence") or {}).get("grade")
                            selected[event] = dict(row, _market_audit=record.get("market_audit"), _grade=grade, _ages=ages, _feeds=feeds,
                                                   _valid=[k for k in ages if inputs.get(k)],status="settled", score=results[event]["score"],
                                                   result=results[event]["result"])
    output = {}
    for phase, selected in phases.items():
        rows = list(selected.values())
        stats = reversal_report((v,r) for _,v,r in reversals.get(phase,{}).values())
        output[phase] = {"n": len(rows), "reversals":stats, "quality":quality_report(rows), "market_calibration":calibration(rows), "paired": evaluate_settled_records(rows)["paired"],
                         "simulated": strategy_report(rows)}
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="data_cache/research.sqlite")
    args = parser.parse_args()
    Path(args.database).parent.mkdir(exist_ok=True, parents=True)
    print(json.dumps(replay(Path.cwd(), args.database), ensure_ascii=False, indent=2))
