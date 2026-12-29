"""
Kalshi 公开市场与逐笔成交流水客户端（无需 API Key）

提供：
1. 竞彩联赛 -> Kalshi 足球系列前缀映射（1X2 / 大小球 / 双方进球）
2. 开放赛事与嵌套盘口拉取（含 yes_bid/ask、last_price、volume_fp、open_interest_fp）
3. 逐笔成交拉取与去噪指标计算（净主动份数、剔除最大单后净方向、成交量加权均价 VWAP）
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

try:
    import requests as _requests
except ImportError:  # pragma: no cover - fallback for minimal Python environments
    _requests = None

KALSHI_API_BASE = "https://api.elections.kalshi.com/trade-api/v2"
DEFAULT_TIMEOUT = 12

# 竞彩常见联赛 -> Kalshi series 前缀（实际系列为 <PREFIX>GAME / <PREFIX>TOTAL / <PREFIX>BTTS）
LEAGUE_TO_KALSHI_PREFIX: dict[str, str] = {
    "英超": "KXEPL",
    "英冠": "KXEFLCHAMPIONSHIP",
    "英甲": "KXEFLL1",
    "英乙": "KXEFLL2",
    "英联杯": "KXEFLCUP",
    "英锦赛": "KXEFLTROPHY",
    "西甲": "KXLALIGA",
    "西乙": "KXLALIGA2",
    "德甲": "KXBUNDESLIGA",
    "德乙": "KXBUNDESLIGA2",
    "德丙": "KXGER3L",
    "意甲": "KXSERIEA",
    "法甲": "KXLIGUE1",
    "葡超": "KXLIGAPORTUGAL",
    "葡甲": "KXLIGAPORTUGAL2",
    "荷甲": "KXEREDIVISIE",
    "澳超": "KXALEAGUE",
    "澳女超": "KXALEAGUEW",
    "日职": "KXJLEAGUE",
    "日联杯": "KXJLEAGUECUP",
    "韩K联": "KXKLEAGUE",
    "欧冠": "KXUCL",
    "欧联": "KXUEL",
    "挪超": "KXELITESERIEN",
    "丹超": "KXDENSUPERLIGA",
    "捷甲": "KXCZEFL",
    "奥甲": "KXAUTBUNDES",
    "墨超": "KXLIGAMX",
}

# 常见缩写/别名归一化（用于将竞彩英文队名与 Kalshi 合约名对齐）
_NOISE_TOKENS = {
    "fc", "afc", "sc", "cf", "ac", "city", "town", "united", "utd",
    "rovers", "wanderers", "albion", "athletic", "hotspur", "county",
    "sporting", "clube", "de", "portugal", "victoria", "victory",
}


def _http_get_json(path: str, params: dict[str, Any] | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    url = f"{KALSHI_API_BASE}{path}"
    clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    headers = {"User-Agent": "jc-polymarket-monitor/1.0", "Accept": "application/json"}
    if _requests is not None:
        resp = _requests.get(url, params=clean_params, headers=headers, timeout=(6, timeout))
        resp.raise_for_status()
        return resp.json()
    if clean_params:
        url = f"{url}?{urllib.parse.urlencode(clean_params)}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _parse_iso_ts(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _norm_tokens(name: str) -> set[str]:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower())
    tokens = [t for t in cleaned.split() if t and t not in _NOISE_TOKENS]
    return set(tokens) or set(cleaned.split())


def _team_match(en_name: str, kalshi_label: str) -> bool:
    if not en_name or not kalshi_label:
        return False
    a_low = re.sub(r"[^a-z0-9\s]", " ", en_name.lower()).strip()
    b_low = re.sub(r"[^a-z0-9\s]", " ", kalshi_label.lower()).strip()
    if not a_low or not b_low:
        return False
    if a_low in b_low or b_low in a_low:
        return True
    ta, tb = _norm_tokens(a_low), _norm_tokens(b_low)
    if not ta or not tb:
        return False
    return bool(ta & tb)


def fetch_series_events(series_ticker: str, status: str = "open", limit: int = 100) -> list[dict]:
    """拉取指定 Kalshi series 下的赛事列表（含嵌套 markets）。"""
    data = _http_get_json(
        "/events",
        params={
            "series_ticker": series_ticker,
            "status": status,
            "limit": limit,
            "with_nested_markets": "true",
        },
    )
    return list(data.get("events") or [])


def fetch_event_markets(event_ticker: str) -> list[dict]:
    """按 event_ticker 拉取盘口列表。"""
    data = _http_get_json("/markets", params={"event_ticker": event_ticker, "limit": 100})
    return list(data.get("markets") or [])


def fetch_market_trades(ticker: str, limit: int = 200, min_ts: int | None = None, max_ts: int | None = None) -> list[dict]:
    """拉取单个合约的逐笔成交流水（按时间倒序）。"""
    params: dict[str, Any] = {"ticker": ticker, "limit": max(1, min(limit, 1000))}
    if min_ts is not None:
        params["min_ts"] = int(min_ts)
    if max_ts is not None:
        params["max_ts"] = int(max_ts)
    data = _http_get_json("/markets/trades", params=params)
    return list(data.get("trades") or [])


def summarize_kalshi_trades(
    trades: list[dict],
    window_minutes: int | None = 30,
    now_ts: float | None = None,
) -> dict:
    """
    计算 Kalshi 逐笔成交流水与去噪指标：
    - net_active_contracts: 主动买是(+count) 减 主动买否(-count)
    - net_active_ex_max: 剔除最大成交额单笔后的净主动份数
    - vwap_yes: 按份数加权的 yes 均价（美元，0~1）
    """
    ref_ts = now_ts if now_ts is not None else time.time()
    cutoff = (ref_ts - window_minutes * 60) if window_minutes is not None else None

    rows = []
    for t in trades or []:
        ts = _parse_iso_ts(t.get("created_time"))
        if cutoff is not None and (ts is None or ts < cutoff):
            continue
        cnt = _to_float(t.get("count_fp") if t.get("count_fp") is not None else t.get("count"))
        if cnt <= 0:
            continue
        yes_p = _to_float(t.get("yes_price_dollars"), -1.0)
        no_p = _to_float(t.get("no_price_dollars"), -1.0)
        if yes_p < 0 and t.get("yes_price") is not None:
            yes_p = _to_float(t.get("yes_price")) / 100.0
        if no_p < 0 and yes_p >= 0:
            no_p = round(1.0 - yes_p, 4)
        side = str(t.get("taker_side") or "").lower()
        signed = cnt if side == "yes" else (-cnt if side == "no" else 0.0)
        taker_p = yes_p if side == "yes" else (no_p if side == "no" else max(yes_p, 0.0))
        usd = cnt * max(taker_p, 0.0)
        rows.append({
            "ts": ts,
            "cnt": cnt,
            "yes_p": max(yes_p, 0.0),
            "usd": usd,
            "signed": signed,
            "is_block": bool(t.get("is_block_trade")),
        })

    if not rows:
        return {
            "trade_count": 0,
            "total_contracts": 0.0,
            "total_usd": 0.0,
            "net_active_contracts": 0.0,
            "net_active_ex_max": 0.0,
            "max_trade_usd": 0.0,
            "vwap_yes": None,
            "block_trades": 0,
            "direction_preserved": False,
        }

    total_cnt = sum(r["cnt"] for r in rows)
    total_usd = sum(r["usd"] for r in rows)
    net_active = sum(r["signed"] for r in rows)
    max_idx = max(range(len(rows)), key=lambda i: rows[i]["usd"])
    net_ex_max = net_active - rows[max_idx]["signed"]
    vwap = sum(r["cnt"] * r["yes_p"] for r in rows) / total_cnt if total_cnt > 0 else None
    dir_preserved = (net_active > 0 and net_ex_max > 0) or (net_active < 0 and net_ex_max < 0)

    return {
        "trade_count": len(rows),
        "total_contracts": round(total_cnt, 2),
        "total_usd": round(total_usd, 2),
        "net_active_contracts": round(net_active, 2),
        "net_active_ex_max": round(net_ex_max, 2),
        "max_trade_usd": round(rows[max_idx]["usd"], 2),
        "vwap_yes": round(vwap, 4) if vwap is not None else None,
        "block_trades": sum(1 for r in rows if r["is_block"]),
        "direction_preserved": dir_preserved,
    }


def _market_snapshot(m: dict) -> dict:
    bid = _to_float(m.get("yes_bid_dollars"), -1.0)
    ask = _to_float(m.get("yes_ask_dollars"), -1.0)
    last = _to_float(m.get("last_price_dollars"), -1.0)
    if 0.0 <= bid <= 1.0 and 0.0 <= ask <= 1.0 and bid <= ask:
        mid = (bid + ask) / 2.0
    elif 0.0 <= last <= 1.0:
        mid = last
    else:
        mid = max(bid, ask, 0.0)
    return {
        "ticker": m.get("ticker", ""),
        "label": m.get("yes_sub_title") or m.get("title") or "",
        "prob": round(mid * 100.0, 2),
        "yes_bid": round(bid, 4) if bid >= 0 else None,
        "yes_ask": round(ask, 4) if ask >= 0 else None,
        "last_price": round(last, 4) if last >= 0 else None,
        "vol": round(_to_float(m.get("volume_fp")), 2),
        "open_interest": round(_to_float(m.get("open_interest_fp")), 2),
    }


def _match_event_to_teams(events: list[dict], home_en: str, away_en: str, kickoff_ts: float | None = None) -> dict | None:
    best = None
    best_score = -1
    for ev in events:
        title_blob = f"{ev.get('title', '')} {ev.get('sub_title', '')}"
        markets = ev.get("markets") or []
        labels = " ".join(str(m.get("yes_sub_title") or "") for m in markets)
        combined = f"{title_blob} {labels}"
        if not (_team_match(home_en, combined) and _team_match(away_en, combined)):
            continue
        score = 10
        if kickoff_ts:
            # Kalshi soccer event_ticker 常带日期如 26DEC29
            exp_ts = _parse_iso_ts(ev.get("strike_date"))
            if exp_ts is None and markets:
                exp_ts = _parse_iso_ts(markets[0].get("expected_expiration_time"))
            if exp_ts is not None:
                # expected_expiration_time 一般为开球后 ~2h，容忍 ±8h 内的匹配加分
                diff = abs(exp_ts - kickoff_ts)
                if diff <= 8 * 3600:
                    score += 5
                elif diff > 36 * 3600:
                    continue
        if score > best_score:
            best_score = score
            best = ev
    return best


def fetch_match_kalshi_data(
    league_cn: str,
    home_en: str,
    away_en: str,
    kickoff_ts: float | None = None,
    include_trades: bool = False,
    trade_window_minutes: int = 30,
    events_cache: dict[str, list[dict]] | None = None,
) -> dict | None:
    """
    为单场竞彩赛事拉取 Kalshi 1X2、大小球、BTTS 盘口，及可选的 1X2 逐笔成交去噪摘要。
    可通过传入 events_cache（按 series_ticker 缓存）避免同联赛多场重复请求。
    """
    prefix = LEAGUE_TO_KALSHI_PREFIX.get(league_cn)
    if not prefix or not home_en or not away_en:
        return None

    cache = events_cache if events_cache is not None else {}

    def _get_events(suffix: str) -> list[dict]:
        sk = f"{prefix}{suffix}"
        if sk not in cache:
            try:
                cache[sk] = fetch_series_events(sk)
            except Exception:
                cache[sk] = []
        return cache[sk]

    game_ev = _match_event_to_teams(_get_events("GAME"), home_en, away_en, kickoff_ts)
    if not game_ev:
        return None

    by_side: dict[str, dict | None] = {"home": None, "draw": None, "away": None}
    for m in game_ev.get("markets") or []:
        snap = _market_snapshot(m)
        lbl = snap["label"]
        tk = snap["ticker"]
        if tk.endswith("-TIE") or lbl.lower() in ("tie", "draw"):
            by_side["draw"] = snap
        elif _team_match(home_en, lbl) and not _team_match(away_en, lbl):
            by_side["home"] = snap
        elif _team_match(away_en, lbl) and not _team_match(home_en, lbl):
            by_side["away"] = snap

    if include_trades:
        for side_key, snap in by_side.items():
            if snap and snap.get("ticker"):
                try:
                    raw_trades = fetch_market_trades(snap["ticker"], limit=200)
                    snap["trade_flow"] = summarize_kalshi_trades(raw_trades, window_minutes=trade_window_minutes)
                except Exception:
                    snap["trade_flow"] = None

    # 可选拉取大小球与双方进球
    totals: dict[str, dict] = {}
    tot_ev = _match_event_to_teams(_get_events("TOTAL"), home_en, away_en, kickoff_ts)
    if tot_ev:
        for m in tot_ev.get("markets") or []:
            snap = _market_snapshot(m)
            m_line = re.search(r"(\d+\.5)", f"{snap['label']} {m.get('title', '')}")
            if m_line:
                totals[m_line.group(1)] = snap

    btts: dict | None = None
    btts_ev = _match_event_to_teams(_get_events("BTTS"), home_en, away_en, kickoff_ts)
    if btts_ev:
        mkts = btts_ev.get("markets") or []
        if mkts:
            btts = _market_snapshot(mkts[0])

    spreads: list[dict] = []
    sp_ev = _match_event_to_teams(_get_events("SPREAD"), home_en, away_en, kickoff_ts)
    if sp_ev:
        for m in sp_ev.get("markets") or []:
            snap = _market_snapshot(m)
            lbl = snap["label"]
            m_line = re.search(r"(\d+\.5)", f"{lbl} {m.get('title', '')}")
            side = "home" if _team_match(home_en, lbl) and not _team_match(away_en, lbl) else (
                "away" if _team_match(away_en, lbl) and not _team_match(home_en, lbl) else ""
            )
            if side and m_line:
                snap["side"] = side
                snap["line"] = m_line.group(1)
                spreads.append(snap)

    return {
        "event_ticker": game_ev.get("event_ticker", ""),
        "title": game_ev.get("title", ""),
        "by_side": by_side,
        "totals": totals,
        "btts": btts,
        "spreads": spreads,
    }
