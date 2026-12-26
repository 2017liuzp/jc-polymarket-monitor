"""V4: explicit 1X2 identity and observational exchange data. No network I/O."""
import math
from datetime import datetime, timezone

SIDES = ("home", "draw", "away")
LABELS = dict(zip(SIDES, "主平客"))


def number(value):
    try:
        n = float(str(value).replace(",", "").strip().rstrip("%"))
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def triple(values):
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        return None
    out = tuple(map(number, values))
    return out if all(v is not None and v > 1 for v in out) else None


def ordered(rows, *, positional=False):
    """Only accept a complete, unambiguous 1X2 book."""
    if not isinstance(rows, (list, tuple)) or len(rows) != 3 or not all(isinstance(s, dict) for s in rows):
        return []
    if positional and all(not r.get("key") for r in rows):
        return list(rows)
    labels = {v: k for k, v in LABELS.items()}
    book = {labels.get(r.get("key"), r.get("key")): r for r in rows}
    return [book[k] for k in SIDES] if set(book) == set(SIDES) else []


def pm_effective(q):
    if not isinstance(q,dict):
        return False
    p = number(q.get("prob"))
    return p is not None and 0 < p < 100 and (number(q.get("vol")) or 0) >= 2000


def bf_quote_pair(side):
    """Return (executable_back, executable_lay) decimal odds from a BFindex side dict.

    On a betting exchange, executable Back odds <= executable Lay odds.
    BFindex CSV labels resting backers' higher odds as bid_price (Lay) and resting
    layers' lower odds as ask_price (Back).
    """
    if not isinstance(side, dict):
        return None, None
    b = number(side.get("bid_price"))
    a = number(side.get("ask_price"))
    p = number(side.get("price"))
    b = b if b is not None and b > 1.0 else None
    a = a if a is not None and a > 1.0 else None
    p = p if p is not None and p > 1.0 else None
    if b is not None and a is not None:
        return min(b, a), max(b, a)
    return (a or p or b), None


def pm_adjusted_obi(target_quote, hda_quotes=()):
    """Demean Polymarket 1X2 OBI when all quoted effective sides are negative (negRisk offset)."""
    raw_obi = number(target_quote.get("obi")) if isinstance(target_quote, dict) else None
    if raw_obi is None:
        return None
    eff_obis = [
        number(q.get("obi"))
        for q in (hda_quotes or ())
        if pm_effective(q) and number(q.get("obi")) is not None
    ]
    if len(eff_obis) >= 2 and max(eff_obis) < 0.0:
        return round(raw_obi - (sum(eff_obis) / len(eff_obis)), 4)
    return raw_obi


def benchmark(jc):
    for field, name in (("euro_pin", "Pinnacle"), ("euro", "consensus")):
        prices = triple(jc.get(field))
        if prices:
            return name, prices
    rows = ordered((jc.get("bfindex") or {}).get("sides"))
    prices = triple([s.get("price") or bf_quote_pair(s)[0] for s in rows]) or triple(jc.get("bf_back"))
    return ("Betfair", prices) if prices else ("missing", None)


def favorite(jc):
    _, prices = benchmark(jc)
    if not prices or prices.count(min(prices)) != 1 or prices[1] == min(prices):
        return None
    return SIDES[prices.index(min(prices))]


def heat(jc):
    rows = ordered((jc.get("bf500") or {}).get("sides"))
    return {k: number(r.get("hot_num") if r.get("hot_num") is not None else r.get("hot"))
            for k, r in zip(SIDES, rows)}


def exposure(jc):
    """Signed model P/L divided by turnover. Never an input to scoring."""
    for src in ("bfindex", "bf500", "bf_arb"):
        feed = jc.get(src) or (jc.get("arb") if src == "bf_arb" else None) or {}
        total = number(feed.get("total_vol"))
        rows = ordered(feed.get("sides"), positional=src == "bf_arb")
        if not rows or not total or total <= 0:
            continue
        ratios = {}
        for side, r in zip(SIDES, rows):
            if src == "bf500":
                pnl = number(r.get("pnl"))
                if pnl is None:
                    break
                ratio = pnl / total
            else:
                vol = number(r.get("vol"))
                price = number(r.get("odd") or r.get("price") or r.get("bid_price"))
                if vol is None or not 0 <= vol <= total or not price or price <= 1:
                    break
                ratio = 1 - vol * price / total
            ratios[side] = round(ratio, 6)
        if len(ratios) == 3:
            minimum = min(0, *ratios.values())
            return {"source": src, "ratios": ratios, "max_loss": -minimum,
                    "loss_sides": [s for s, v in ratios.items() if v == minimum < 0]}
    return {}


def interval(seconds):
    for limit, minutes in ((1800, None), (3600, 10), (10800, 15), (21600, 30), (86400, 60)):
        if seconds <= limit:
            return minutes
    return 180


def capture_close(rows, matches, day, now):
    """Last observed JC listing within five minutes. Never manufacture a close."""
    import audit_records as audit
    lookup = {audit.event_key(dict(m, biz_date=day)): m for m in matches}
    changed = 0
    for row in rows:
        m = lookup.get(row.get("event_id"))
        if not m or row.get("status") != "pending" or row.get("entry_source") != "JC":
            continue
        ko = number(m.get("kickoff_ts"))
        odds = triple(m.get("had"))
        if not odds or not ko or not 0 < ko - now <= 300 or ko != number(row.get("kickoff_ts")):
            continue
        if any(m.get(k) != row.get(k) for k in ("home", "away", "league")):
            continue
        try:
            before = datetime.fromisoformat(row.get("close_at") or row["entry_at"])
        except (KeyError, ValueError, TypeError):
            continue
        if not before.tzinfo or before.timestamp() >= now:
            continue
        row.update(close_source="JC", close_at=datetime.fromtimestamp(now, timezone.utc).isoformat(),
                   close_h=odds[0], close_d=odds[1], close_a=odds[2])
        changed += 1
    return changed


def save_closes(path, matches, day, now, fields):
    import audit_records as audit
    rows = audit.read_rows(path)
    count = capture_close(rows, matches, day, now)
    if count:
        audit.write_rows(path, rows, fields)
    return count


def _book(jc):
    for src in ("bfindex", "bf500"):
        rows = ordered((jc.get(src) or {}).get("sides"))
        if rows:
            return src, {k: {field: number(row.get(field)) for field in
                             ("vol", "price", "bid_vol", "ask_vol")} for k, row in zip(SIDES, rows)}
    return None, {}


def delta(new, old):
    return round(new - old, 6) if new is not None and old is not None else None


def compare(current, before):
    """Changes between observations. Repeated exports are not fresh trades."""
    result = {"seconds": current["t"] - before["t"]}
    if current["had"] and before["had"]:
        result["jc_change"] = [delta(a, b) for a, b in zip(current["had"], before["had"])]
    a, b = current["asian"], before["asian"]
    if a and b and a["company"] and a["company"] == b["company"]:
        result["line_change"] = delta(a["home_handicap"], b["home_handicap"])
        if not result["line_change"]:
            result["water_change"] = [delta(a[k], b[k]) for k in ("home_odds", "away_odds")]
    if not current["source"] or current["source"] != before["source"]:
        return result
    book, prior = current["book"], before["book"]
    if book == prior:
        result["unchanged_book"] = True
        return result
    volumes = [book[k]["vol"] for k in SIDES]
    previous = [prior[k]["vol"] for k in SIDES]
    if any(v is None or v < 0 for v in volumes + previous) or any(
            v < w for v, w in zip(volumes, previous)):
        result["volume_reset_or_missing"] = True
        return result
    result["exchange"] = {}
    for k, v, w in zip(SIDES, volumes, previous):
        diff = {key: delta(book[k][key], prior[k][key]) for key in book[k]}
        diff["share_pp"] = round(100 * (v/sum(volumes) - w/sum(previous)), 3) if sum(previous) else None
        result["exchange"][k] = diff
    return result


def observe(jc, samples, now):
    from modeling.devig import parse_asian_line_str
    source, book = _book(jc)
    ko = jc.get("kickoff_ts")
    history = [s for s in samples if s.get("ko") == ko and 0 < now - s["t"] <= 3900]
    point = {"t": int(now), "ko": ko, "source": source, "book": book,
             "had": triple(jc.get("had")), "asian": parse_asian_line_str(jc.get("asian") or jc.get("ns_asian") or "")}
    windows = {}
    for minutes in (10, 15, 60):
        target = now - 60 * minutes
        nearest = min(history, key=lambda s: abs(s["t"] - target), default=None)
        if nearest and abs(nearest["t"] - target) <= 90:
            windows[str(minutes)] = compare(point, nearest)
    trades = []
    for tr in jc.get("bf_big_trades") or []:
        if tr.get("is_new") and tr.get("market") == "标盘":
            trades.append({k: tr.get(k) for k in ("record_time", "option", "side", "amount", "price")})
    return (history + [point])[-80:], {"snapshot": point, "windows": windows, "new_trades": trades}
