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
        yield from _book("必发", [market.bf_quote_pair(r)[0] for r in rows], "BFindex买价")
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


def _stance(current, buckets, step_deltas):
    """Human-readable synthesis of live multi-anchor consensus and short/medium-term momentum."""
    if not current:
        return ""
    n = len(current)
    avg = [sum(v[i] for v in current.values()) / n for i in range(3)]
    order = sorted(range(3), key=lambda i: avg[i], reverse=True)
    lead, second = order[0], order[1]
    side = ("主胜", "平局", "客胜")[lead]
    gap = avg[lead] - avg[second]
    agree = sum(max(range(3), key=lambda i: v[i]) == lead for v in current.values())
    spread = max(v[lead] for v in current.values()) - min(v[lead] for v in current.values())

    if n == 1:
        base = f"单锚暂偏{side}（{avg[lead]:.1f}%）"
    else:
        if agree == n:
            if avg[lead] >= 55 and gap >= 20:
                label = f"明显倾向{side}"
            elif gap >= 8:
                label = f"一致偏{side}"
            else:
                label = f"微弱偏{side}（格局胶着）"
            base = f"{label}（{agree}/{n}路，均值 主{avg[0]:.1f}%/平{avg[1]:.1f}%/客{avg[2]:.1f}%"
        else:
            base = f"多锚静态分歧（均值暂偏{side}，{agree}/{n}路占优，主{avg[0]:.1f}%/平{avg[1]:.1f}%/客{avg[2]:.1f}%"
        if spread >= 3.0:
            base += f"，锚差{spread:.1f}pt"
        base += "）"

    trend = _trend(buckets)
    if trend:
        t_side = trend[:2]
        if "上升" in trend:
            move = f"{t_side}连续三段走强，与倾向共振" if t_side == side else f"{t_side}连续三段逆势走强，警惕变盘"
        else:
            move = f"{t_side}连续三段走弱，优势收窄" if t_side == side else f"{t_side}连续三段走弱"
    else:
        move = ""
        for minutes in WINDOWS:
            changes = buckets.get(minutes) or {}
            if len({k.split("（")[0] for k in changes}) < 2:
                continue
            verdict = _joint(changes)
            if "分歧" in verdict:
                move = f"{minutes}分钟{verdict[:2]}多锚分歧，宜观望"
            elif "同向增强" in verdict:
                m_side = verdict[:2]
                suffix = "，与倾向共振" if m_side == side else "，留意反向变盘"
                move = f"{minutes}分钟{m_side}同向走强{suffix}"
            elif "同向减弱" in verdict:
                m_side = verdict[:2]
                suffix = "，优势减弱" if m_side == side else ""
                move = f"{minutes}分钟{m_side}同向走弱{suffix}"
            else:
                move = f"近{minutes}分钟盘面平稳"
            break
        if not move:
            if step_deltas:
                verdict = _joint(step_deltas) if len(step_deltas) >= 2 else ""
                if "分歧" in verdict:
                    move = f"短线{verdict[:2]}出现分歧，宜观望"
                elif "同向增强" in verdict:
                    m_side = verdict[:2]
                    suffix = "，与倾向共振" if m_side == side else "，留意变盘"
                    move = f"短线{m_side}同向走强{suffix}"
                elif "同向减弱" in verdict:
                    move = f"短线{verdict[:2]}同向走弱"
                else:
                    move = "短线持平，暂以静态倾向参考"
            else:
                move = "首次建档，待后续追踪"
    return f"价格锚观点倾向：{base} · 动向：{move}"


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
    current, step_deltas = {}, {}
    lines, new = [], []
    for name, values, quote in _points(jc, pm, now):
        family = name.split("（")[0]
        last = feeds.get(name)
        if last:
            if quote and quote < (market.number(last.get("quote")) or 0):
                continue
            current.setdefault(family, values)
            if now > float(last["time"]):
                since = datetime.fromtimestamp(float(last["time"]), BJ).strftime("%m/%d %H:%M")
                raw_delta = [b - a for a, b in zip(last["values"], values)]
                step_deltas.setdefault(family, raw_delta)
                delta = [round(v, 1) or 0.0 for v in raw_delta]
                change = "持平" if not any(delta) else " / ".join(f"{v:+.1f}" for v in delta)
                lines.append(f"{name} 较{since} {change}")
        else:
            current.setdefault(family, values)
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
    stance = _stance(current, buckets, step_deltas)
    if stance:
        lines.insert(0, stance)
    return dict(identity=identity, feeds=feeds), "\n".join(lines)
