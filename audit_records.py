"""Shared match identity, prediction contract and local durability."""
import csv
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

SIDES = {"HOME": "主胜", "DRAW": "平局", "AWAY": "客胜",
         "HOME_DRAW": "主不败", "DRAW_AWAY": "客不败"}
FIELDS = ["risk_class", "risk_favorite", "risk_line", "event_id", "kickoff_ts", "predicted_at", "primary_1x2", "secondary_1x2",
          "asian_side", "asian_line", "confidence", "risk_level", "goal_line",
          "hhad_h", "hhad_d", "hhad_a", "euro_source", "entry_source",
          "entry_at", "close_source", "close_at", "close_h", "close_d", "close_a",
          "espn_event_id", "phase", "model_version", "hhad_pick"]
SCHEMA = ('每场比赛的值必须是对象 {"text":"完整中文研判","primary_1x2":"HOME",'
          '"secondary_1x2":null,"hhad_pick":null,"asian_side":"HOME","asian_line":-0.25,'
          '"confidence":3,"risk_level":"MEDIUM","risk_class":null}。胜平负仅用HOME/DRAW/AWAY/'
          'HOME_DRAW/DRAW_AWAY，无明确意见填null，不能用让球胜平负代替。'
          'hhad_pick仅在有明确竞彩让球胜平负研判和整数让球时填HOME让胜、DRAW让平、AWAY让负，否则填null，不从亚盘推算。'
          '亚洲盘方向HOME/AWAY，盘口为主队视角。评级1到5，风险LOW/MEDIUM/HIGH。'
          'risk_class依据市场热门选A热门不胜、B热门赢球未赢盘、C退盘反转热门负、D热门胜，证据不足填null。文字和字段必须一致。保留原始比赛key。')


def unpack(value):
    if isinstance(value, str):
        return value.strip(), {}
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        return "", {}
    data = {}
    for key, allowed in (("risk_class", ("A", "B", "C", "D")), ("primary_1x2", SIDES), ("secondary_1x2", SIDES),
                         ("hhad_pick", ("HOME", "DRAW", "AWAY")), ("asian_side", ("HOME", "AWAY")), ("risk_level", ("LOW", "MEDIUM", "HIGH"))):
        choice = str(value.get(key, "")).upper()
        if choice in allowed:
            data[key] = choice
    line = value.get("asian_line")
    if type(line) in (int, float) and abs(line) <= 20 and (line * 4) % 1 == 0:
        data["asian_line"] = line
    stars = value.get("confidence")
    if type(stars) is int and 1 <= stars <= 5:
        data["confidence"] = stars
    return value["text"].strip(), data


def legacy_pick(text, home="", away=""):
    """Only for unversioned history. Never manufacture a pick from prices."""
    head = re.split(r"【筹码|【实战|【多维|\n", text)[0]
    head = re.sub(r"由[^，,；;。转]{1,16}转", "", head)
    head = re.split(r"亚指|让球|让胜|让平|让负|次选|备选|比分", head.replace("胜平负", ""))[0]
    head = re.sub(r"(?:主胜|客胜|平局|主|客)不(?:追|单博|重注|重|博)", "", head)
    if "首选" in head:
        head = head.split("首选", 1)[1]
    for team, side in ((home, "主"), (away, "客")):
        if team:
            head = head.replace(team, side)
    if re.search(r"主不败|主胜?[/、]平|平局?[/、]主|(?<!客)胜[/、]?平|平[/、]胜", head):
        return "主不败"
    if re.search(r"客不败|客胜?[/、]平|平局?[/、]客|负[/、]?平|平[/、]?负", head):
        return "客不败"
    m = re.search(r"主胜|主赢|客胜|客赢|主负|平局|(?:竞彩|单博)([胜平负])|^([胜平负])", head)
    if not m:
        return ""
    pick = m.group(1) or m.group(2) or m.group()
    return {"胜": "主胜", "平": "平局", "负": "客胜", "主赢": "主胜",
            "主负": "客胜", "客赢": "客胜"}.get(pick, pick)


FREEZE_LEAD_SECONDS = 600


def open_for_prediction(jc, now=None):
    return float(jc.get("kickoff_ts") or 0) > (time.time() if now is None else now) + FREEZE_LEAD_SECONDS


def has_frozen_benchmark(row) -> bool:
    ver = str((row or {}).get("model_version") or "").strip().lower()
    return ver.startswith(("v4", "v5", "v6", "v7"))


def freeze_lead_seconds(row) -> int:
    ver = str((row or {}).get("model_version") or "").strip().lower()
    return 1800 if ver in ("v4", "v4.1", "v4.2") else FREEZE_LEAD_SECONDS


def event_key(row):
    if row.get("event_id"):
        return row["event_id"]
    if row.get("fid"):
        return "500:" + str(row["fid"])
    ko = str(row.get("kickoff") or row.get("kickoff_str") or "")
    day = row.get("biz_date", "")
    if re.fullmatch(r"\d\d-\d\d \d\d:\d\d", ko) and day:
        year = int(day[:4]) + (day[5:7] == "12" and ko[:2] == "01") - (day[5:7] == "01" and ko[:2] == "12")
        ko = f"{year}-{ko}"
    else:
        ko = f"{day}:{ko}:{row.get('match_num', '')}"
    return "|".join((row.get("league", ""), row["home"], row["away"], ko))


def unique_rows(rows):
    selected = {}
    for r in rows:
        key = event_key(r)
        prev = selected.get(key)
        if prev and prev.get("score") and r.get("score") and prev["score"] != r["score"]:
            raise ValueError(f"冲突比分 {key}")
        def rank(x):
            return (x.get("status") == "settled", x.get("predicted_at") or x.get("biz_date", ""))
        if prev is None or rank(r) > rank(prev):
            selected[key] = r
    return list(selected.values())


def cohort(rows):
    start = os.getenv("V2_START_DATE", "2026-12-20").strip()
    return [r for r in unique_rows(rows) if r.get("status") == "settled" and r["biz_date"] >= start]


@contextmanager
def atomic(path, encoding="utf-8"):
    with tempfile.NamedTemporaryFile("w", encoding=encoding, newline="", delete=False,
                                     dir=Path(path).parent) as out:
        try:
            yield out
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def read_rows(path):
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        keys = reader.fieldnames or []
        if not {"home", "away", "biz_date", "match_num", "status", "kickoff"} <= set(keys) or len(keys) != len(set(keys)):
            raise ValueError("台账表头异常，停止写入")
        rows = list(reader)
        if any(None in r or None in r.values() or r["status"] not in ("pending", "settled") for r in rows):
            raise ValueError("台账记录不完整，停止写入")
        return rows


def write_rows(path, rows, fields):
    rows = list(rows)
    columns = dict.fromkeys(fields + FIELDS)
    for r in rows:
        columns.update(dict.fromkeys(r))
    with atomic(path, "utf-8-sig") as out:
        writer = csv.DictWriter(out, fieldnames=list(columns))
        writer.writeheader()
        writer.writerows(rows)


def archive(path, row, item):
    dest = Path(path).parent / "predictions" / (row["biz_date"] + ".jsonl")
    dest.parent.mkdir(exist_ok=True)
    # Public repository: only persist a fixed whitelist of market fields.
    jc = item["jc"]
    inputs = {k: jc.get(k) for k in ("euro_pin", "euro", "raw_pin", "raw_consensus", "price_quality", "euro_updated", "bf_back", "bf_lay", "kelly_var",
                                     "ns_asian", "ns_euro", "hours_left", "ah_water_split",
                                     "ah_500", "ou_500", "ouzhi_500", "euro_ah_500", "shuju_500", "changes_500")}
    quant = item.get("quant") or {}
    record = {"market_audit":item.get("market_audit"), "strategy_blocks": item.get("strategy_blocks", []), "observation_v4": item.get("observation_v4"), "prediction": row, "inputs": inputs, "pm": (item.get("pm") or {}).get("by_side"),
              "quant": {k: quant.get(k) for k in ("probs", "evidence", "goals", "upset_alert", "cross_market_ev", "source_label", "exchange_observation")}}
    line = json.dumps(record, ensure_ascii=False, default=str, allow_nan=False)
    with dest.open("a", encoding="utf-8") as out:
        out.write(line + "\n")
        out.flush()
        os.fsync(out.fileno())


def outcome_check(r):
    """Score an explicitly frozen risk hypothesis against the matching market."""
    kind = r.get("risk_class")
    side = r.get("risk_favorite")
    if kind not in ("A", "B", "C", "D") or side not in ("HOME", "AWAY"):
        return None
    try:
        h, a = map(int, r["score"].split(":"))
        margin = (h-a) if side == "HOME" else (a-h)
        if kind == "B":
            line = float(r["risk_line"]) * (1 if side == "HOME" else -1)
            return (margin > 0 and margin + line <= 0) if line < 0 else None
        return {"A": margin <= 0, "C": margin < 0, "D": margin > 0}[kind]
    except (KeyError, TypeError, ValueError):
        return None


def strategy_report(rows):
    """Flat unit, three-way singles only. No synthetic odds for double chances."""
    stats = {}
    rows = sorted(rows, key=lambda r: float(r.get("kickoff_ts") or 0))
    for name in ("AI", "量化"):
        pnl = peak = drawdown = 0.0
        n = hits = 0
        for r in rows:
            if not r.get("predicted_at") or r.get("result") not in ("主胜", "平局", "客胜"):
                continue
            try:
                if name == "AI":
                    side = ("HOME", "DRAW", "AWAY").index(r.get("primary_1x2"))
                else:
                    probs = [float(r["model_" + k]) for k in "hda"]
                    if abs(sum(probs) - 1) > .001 or min(probs) < 0 or probs.count(max(probs)) != 1:
                        continue
                    side = probs.index(max(probs))
                price = float(r["had_" + "hda"[side]])
                if not 1 < price < float("inf"):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            hit = ("主胜", "平局", "客胜")[side] == r["result"]
            n += 1
            hits += hit
            pnl += price - 1 if hit else -1
            peak = max(peak, pnl)
            drawdown = max(drawdown, peak - pnl)
        if n:
            stats[name] = f"单选 {hits}/{n} · 模拟ROI {pnl/n:+.1%} · 最大回撤 {drawdown:.2f} 单位"
    for code, label in zip("ABCD", ("热门不胜", "赢球未赢盘（含走水）", "反转热门负", "热门胜")):
        observations = [
            outcome_check(r) for r in rows
            if r.get("risk_class") == code
            and not (code == "B" and r.get("asian_side") and r.get("asian_side") == r.get("risk_favorite"))
        ]
        tested = [v for v in observations if v is not None]
        if tested:
            stats[code + label] = f"{sum(tested)}/{len(tested)}"
    return stats
