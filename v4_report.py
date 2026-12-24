"""Version-isolated forward audit. No fitting, no prediction or mail side effects."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import audit_records as audit
from market_v4 import number
from modeling.evaluator import evaluate_settled_records

BJ = timezone(timedelta(hours=8))
GROUPS = ("fundamental", "context", "exchange", "pm", "odds")
BANDS = ((0, 20), (20, 30), (30, 40), (40, 55), (55, 70), (70, 101))


def rate(values):
    return {"hits": sum(values), "n": len(values),
            "rate": round(sum(values)/len(values), 4) if values else None}


def frozen(row):
    try:
        at = datetime.fromisoformat(row["predicted_at"])
        return bool(at.tzinfo and float(row["kickoff_ts"]) - at.timestamp() > audit.freeze_lead_seconds(row))
    except (KeyError, TypeError, ValueError):
        return False


def risk_table(rows, omit=None):
    """Ablate risk-score groups only, never claim to retrain AI or 1X2."""
    buckets = defaultdict(list)
    for r in rows:
        fav = r.get("risk_favorite")
        p = number(r.get("favorite_prob"))
        score = number(r.get("upset_score"))
        if fav not in ("HOME", "AWAY") or p is None or not 0 < p < 1 or score is None:
            continue
        parts = json.loads(r.get("risk_components") or "{}")
        if omit:
            score = min(100, round(sum(v for k, v in parts.items() if k != omit)))
        for lo, hi in BANDS:
            if lo <= score < hi:
                buckets[f"{lo}-{hi-1}"].append((r["result"] != audit.SIDES[fav], 1-p))
    table = {}
    for lo, hi in BANDS:
        key = f"{lo}-{hi-1}"
        sample = buckets[key]
        expected = sum(p for _, p in sample) / len(sample) if sample else None
        table[key] = dict(rate([hit for hit, _ in sample]), expected=expected,
                          excess_pp=round(100*sum(hit-p for hit, p in sample)/len(sample), 2) if sample else None)
    return table


def summarize(rows):
    hits = defaultdict(list)
    sources = Counter()
    handicap = Counter()
    for r in rows:
        sources.update(filter(None, r.get("coverage", "").split("|")))
        pick = r.get("primary_1x2")
        if pick in ("HOME", "DRAW", "AWAY"):
            hits["single"].append(audit.SIDES[pick] == r["result"])
        elif pick in ("HOME_DRAW", "DRAW_AWAY"):
            hits["double"].append(r["result"] in {audit.SIDES[k] for k in pick.split("_")})
        hhad, offset = r.get("hhad_pick"), number(r.get("goal_line"))
        if hhad in ("HOME", "DRAW", "AWAY") and offset and offset.is_integer() and all(
                (number(r.get("hhad_" + k)) or 0) > 1 for k in "hda"):
            h, a = map(int, r["score"].split(":"))
            actual = "HOME" if h + offset > a else "AWAY" if h + offset < a else "DRAW"
            hits["hhad"].append(hhad == actual)
        if r.get("score_top3"):
            hits["score_top3"].append(r["score"] in r["score_top3"].split("|"))
        verified = audit.outcome_check(r)
        if verified is not None:
            hits[r["risk_class"]].append(verified)
        side, line = r.get("asian_side"), number(r.get("asian_line"))
        if side in ("HOME", "AWAY") and line is not None and line == number(r.get("risk_line")) and line % .25 == 0:
            h, a = map(int, r["score"].split(":"))
            margin = (h - a + line) * (1 if side == "HOME" else -1)
            tag = "win" if margin > .25 else "loss" if margin < -.25 else {
                .25: "half_win", 0: "push", -.25: "half_loss"}[margin]
            handicap[tag] += 1
    return {
        "settled": len(rows),
        "coverage_counts": dict(sources),
        "model_modes": dict(Counter(r.get("model_mode") or "missing" for r in rows)),
        "accuracy": {key: rate(hits[key]) for key in ("single", "double", "hhad", "score_top3", "A", "B", "C", "D")},
        "asian_outcomes": dict(handicap),
        "simulated": audit.strategy_report(rows),
        "probability": evaluate_settled_records(rows),
        "risk_bands": risk_table(rows),
        "risk_without_group": {k: risk_table(rows, k) for k in GROUPS},
    }


def report(records, today, version="v4"):
    start = today - timedelta(days=7)
    eligible = audit.unique_rows([r for r in records if r.get("model_version") == version])
    settled = [r for r in eligible if r.get("status") == "settled" and frozen(r)
               and r.get("result") in ("主胜", "平局", "客胜") and r.get("biz_date", "") < today.isoformat()]
    recent = [r for r in settled if r["biz_date"] >= start.isoformat()]
    return {"version": version, "from": start.isoformat(), "until_exclusive": today.isoformat(),
            "excluded_or_pending": len(eligible)-len(settled),
            "last_7_business_dates": summarize(recent), "cumulative": summarize(settled),
            "by_phase": {p: summarize([r for r in settled if r.get("phase") == p]) for p in ("早盘", "临场")}}


if __name__ == "__main__":
    rows, today = audit.read_rows(Path("records.csv")), datetime.now(BJ).date()
    result = report(rows, today)
    extra_versions = ["v4.1", "v4.2"]
    for ver in sorted({str(r.get("model_version") or "").strip() for r in rows if audit.has_frozen_benchmark(r)}):
        if ver and ver != "v4" and ver not in extra_versions:
            extra_versions.append(ver)
    for ver in extra_versions:
        result[ver] = report(rows, today, ver)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
