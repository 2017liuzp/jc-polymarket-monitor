"""Lightweight observations only. No model calls, sends or prediction writes."""
import json
import time
from pathlib import Path

import audit_records as audit
import market_v4 as market
import jc_polymarket_monitor as monitor


def collect(root=Path("."), closes_only=False):
    matches, _, day, err, session = monitor.fetch_jc_today()
    now = time.time()
    if err:
        raise RuntimeError(err)
    closes = market.save_closes(root / "records.csv", matches, day, now, monitor.CSV_FIELDS)
    if closes_only:
        print(f"V4: {closes} closing references (closes-only)")
        return
    folder = root / "observations"
    path = folder / (day + ".jsonl")
    previous = {}
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                pt = row["snapshot"]
                if now - pt["t"] <= 4 * 3600:
                    previous.setdefault(row["event_id"], []).append(pt)
    due = {}
    for jc in matches:
        if not audit.open_for_prediction(jc, now):
            continue
        event = audit.event_key(dict(jc, biz_date=day))
        history = [p for p in previous.get(event, []) if p["ko"] == jc["kickoff_ts"]]
        minutes = market.interval(jc["kickoff_ts"] - now)
        if minutes is None:
            continue
        if not history or now - history[-1]["t"] >= minutes * 60 - 30:
            due[event] = (jc, history)
    print(f"V4: {closes} closing references, {len(due)} fixtures due")
    if not due:
        return
    data, _ = monitor.load_latest_bfindex_data(day)
    try:
        ns = monitor.fetch_nowscore_odds_summary()
    except Exception as exc:
        print("NowScore unavailable", type(exc).__name__)
        ns = []
    guard = {"tripped": False, "fails": 0, "reason": ""}
    folder.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as out:
        for event, (jc, history) in due.items():
            bfi = data.get(jc["match_num"])
            if (bfi and monitor._cn_team_match(jc["home"], bfi["home"])
                    and monitor._cn_team_match(jc["away"], bfi["away"])
                    and (not bfi.get("kickoff_ts") or abs(bfi["kickoff_ts"] - jc["kickoff_ts"]) <= 900)):
                jc["bfindex"] = bfi
            elif jc.get("fid") and monitor.PROXY_500_URL and not guard["tripped"]:
                jc["bf500"] = monitor.fetch_500_betfair(session, jc["fid"], cb_state=guard)
                time.sleep(0.4)
            jc["ns_asian"] = monitor.match_nowscore_odds(jc["home"], jc["away"], ns)["asian_text"]
            stamp = time.time()
            if not audit.open_for_prediction(jc, stamp):
                continue
            _, observation = market.observe(jc, history, stamp)
            observation.update(event_id=event, jc_observed_at=int(now))
            out.write(json.dumps(observation, ensure_ascii=False, allow_nan=False) + "\n")


if __name__ == "__main__":
    import sys
    collect(closes_only="--closes-only" in sys.argv[1:])
