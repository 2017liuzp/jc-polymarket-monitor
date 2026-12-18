"""Read-only 1X2 tracking after the existing quality filters."""
from datetime import datetime, timezone, timedelta
import backup_odds
import market_v4 as market

BJ = timezone(timedelta(hours=8))


def _book(label, prices, feed, stamp=None):
    odds = market.triple(prices)
    if odds and feed:
        total = sum(1 / p for p in odds)
        yield f"{label}（{feed}）", [100 / p / total for p in odds], stamp


def _points(jc, pm, now):
    for label, field, prefix in (("平博", "euro_pin", "pin"), ("综合欧赔", "euro", "euro")):
        age = backup_odds.quote_age(jc.get(prefix + "_updated"), now)
        if age is not None and 0 <= age < 3600:
            yield from _book(label, jc.get(field), jc.get(prefix + "_feed"), now - age)

    rows = market.ordered((jc.get("bfindex") or {}).get("sides"))
    prices = market.triple([r.get("price") for r in rows])
    if prices:
        yield from _book("必发", prices, "BFindex")
    else:
        yield from _book("必发", [r.get("bid_price") for r in rows], "BFindex买价")
    if jc.get("bf_back_feed") != "BFindex":
        yield from _book("必发", jc.get("bf_back"), jc.get("bf_back_feed", "The Odds API"))

    sides = (pm or {}).get("by_side") or {}
    if all(market.pm_effective(sides.get(s)) for s in market.SIDES):
        yield "PM支持率", [market.number(sides[s]["prob"]) for s in market.SIDES], None


WINDOWS = (15, 30, 60)
TOLERANCE = 180
MOVE = 0.5  # Display heuristic in percentage points, never a model input.


def _history(last, now):
    """Include the V6.5 last observation, even on the first V6.6 run."""
    history = last.get("history")
    points = {}
    for row in (history if isinstance(history, list) else []) + [last]:
        if not isinstance(row, dict):
            continue
        t = market.number(row.get("time"))
        values = row.get("values")
        if (t and 0 < now - t <= 60 * max(WINDOWS) + TOLERANCE
                and isinstance(values, list) and len(values) == 3
                and all(isinstance(v, (int, float)) and 0 < v < 100 for v in values)):
            points[t] = values
    return [dict(time=t, values=points[t]) for t in sorted(points)[-90:]]


def _compare(history, values, target):
    point = min(history, key=lambda p: abs(p["time"] - target), default=None)
    if point and abs(point["time"] - target) <= TOLERANCE:
        return [b - a for a, b in zip(point["values"], values)]


def _joint(changes):
    # _points yields BFindex before the secondary Betfair quote.
    votes = {}
    for name, delta in changes.items():
        votes.setdefault(name.split("（")[0], delta)
    n = len(votes)
    if n < 2:
        return "仅1路，暂不研判"
    # Focus on the outcome with the most material moves, then total amplitude.
    def score(i):
        moves = [abs(d[i]) for d in votes.values()]
        return sum(v >= MOVE for v in moves), sum(moves)

    i = max(range(3), key=score)
    up = [k for k, d in votes.items() if d[i] >= MOVE]
    down = [k for k, d in votes.items() if d[i] <= -MOVE]
    side = ("主胜", "平局", "客胜")[i]
    if up and down:
        return f"{side}分歧 · {'、'.join(up)}升，{'、'.join(down)}降"
    count = len(up or down)
    if count < 2:
        return f"{n}路无明显共振"
    return f"{side}同向{'增强' if up else '减弱'} {count}/{n}路"


def _trend(buckets):
    # Compare disjoint intervals. Three overlapping deltas alone do not prove a trend.
    short, mid, long = (buckets[w] for w in WINDOWS)
    common = {}
    for name in short:
        if name in mid and name in long:
            common.setdefault(name.split("（")[0], name)
    for i, side in enumerate(("主胜", "平局", "客胜")):
        counts = [0, 0]
        for name in common.values():
            a, b, c = short[name][i], mid[name][i], long[name][i]
            steps = (c - b, b - a, a)
            counts[0] += min(steps) >= MOVE
            counts[1] += max(steps) <= -MOVE
        if max(counts) >= 2 and not min(counts):
            direction = "上升" if counts[0] else "下降"
            return f"{side}连续三段{direction} · {max(counts)}/{len(common)}路"
    return ""


def _windows(buckets):
    lines = ["多价格锚联合研判（采集时间±3分钟，主/平/客，变动≥0.5个百分点计方向）"]
    trend = _trend(buckets)
    if trend:
        lines.append(trend)
    pending = []
    for minutes, changes in buckets.items():
        if not changes:
            pending.append(str(minutes))
            continue
        parts = []
        for name, delta in changes.items():
            label = name.replace("PM支持率", "PM")
            values = [round(v, 1) or 0.0 for v in delta]
            text = "/".join(f"{v:+.1f}" for v in values) if any(values) else "持平"
            parts.append(f"{label} {text}")
        lines.append(f"{minutes}分钟 · {_joint(changes)} · " + "  |  ".join(parts))
    if pending:
        lines.append("/".join(pending) + "分钟 · 暂无同源样本")
    return lines


def track(jc, pm, previous, now):
    identity = [jc.get("event_id"), jc.get("kickoff_ts")]
    if not all(identity):
        return {}, ""
    old = previous if isinstance(previous, dict) else {}
    saved = old.get("feeds") if old.get("identity") == identity else {}
    feeds = {}
    for name, row in (saved if isinstance(saved, dict) else {}).items():
        if not isinstance(row, dict):
            continue
        t = market.number(row.get("time"))
        values = row.get("values")
        if (t and 0 <= now - t <= 86400 and isinstance(values, list) and len(values) == 3
                and all(isinstance(v, (int, float)) and 0 < v < 100 for v in values)):
            feeds[name] = row

    buckets = {w: {} for w in WINDOWS}
    lines, new = [], []
    for name, values, quote in _points(jc, pm, now):
        last = feeds.get(name)
        if last:
            if quote and quote < (market.number(last.get("quote")) or 0):
                continue
            if now > float(last["time"]):
                since = datetime.fromtimestamp(float(last["time"]), BJ).strftime("%m/%d %H:%M")
                delta = [round(b - a, 1) or 0.0 for a, b in zip(last["values"], values)]
                change = "持平" if not any(delta) else " / ".join(f"{v:+.1f}" for v in delta)
                lines.append(f"{name} 较{since} {change}")
        else:
            new.append(name)
        history = _history(last or {}, now)
        for minutes, changes in buckets.items():
            delta = _compare(history, values, now - minutes * 60)
            if delta is not None:
                changes[name] = delta
        feeds[name] = dict(time=now, values=values, quote=quote, history=history)
    if lines:
        lines.insert(0, "同源变化（主/平/客，百分点，赔率去水，PM按支持率）")
    if new:
        lines.append("同源建档 · " + "、".join(new))
    if lines or any(buckets.values()):
        lines.extend(_windows(buckets))
    return dict(identity=identity, feeds=feeds), "\n".join(lines)
