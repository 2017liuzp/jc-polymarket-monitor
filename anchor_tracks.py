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
        feeds[name] = dict(time=now, values=values, quote=quote)
    if lines:
        lines.insert(0, "同源变化（主/平/客，百分点，赔率去水，PM按支持率）")
    if new:
        lines.append("同源建档 · " + "、".join(new))
    return dict(identity=identity, feeds=feeds), "\n".join(lines)
