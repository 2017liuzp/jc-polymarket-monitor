"""Unified pre-match signal engine: blends Dixon-Coles, dynamic/weather context, and market microstructure."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from modeling.cache import ModelingCache
from modeling.data_fetchers.context_fetcher import fetch_kickoff_weather
from modeling.data_fetchers.lineup_fatigue import build_dynamic_context
from modeling.data_fetchers.tactical_fetcher import get_match_tactical_profile
from modeling.devig import (
    calc_ev,
    calc_kelly,
    compare_cross_market_1x2,
    devig_1x2,
    parse_asian_line_str,
)
from modeling.dixon_coles import (
    fit_dixon_coles_from_history,
    predict_from_summary_stats,
)
from modeling.entity_mapper import cn_to_en_key, resolve_league
from modeling.microstructure_factors import evaluate_microstructure_factors


@dataclass
class MatchInput:
    league: str
    home: str
    away: str
    kickoff_utc: datetime | None = None
    euro_odds: tuple[float, float, float] | None = None
    jc_odds: tuple[float, float, float] | None = None
    asian_str: str | None = None
    total_line: float = 2.5
    total_odds: tuple[float, float] | None = None
    pm_probs: dict[str, float] | None = None
    pm_fav_obi: float | None = None  # Order book imbalance on favorite side (negative = sell pressure)
    pm_vol: float = 0.0
    bf_fav_hot_index: float | None = None
    bf_big_trade_std: dict[str, dict[str, int]] | None = None
    bf_prices: tuple[float, float, float] | None = None
    bf_sides: list[dict[str, Any]] | None = None
    extra_tags: list[str] = field(default_factory=list)


def log_opinion_pool(
    p_fund: dict[str, float],
    p_sharp: dict[str, float],
    w_fund: float = 0.35,
) -> dict[str, float]:
    """Blend fundamental and sharp market 1X2 probabilities via geometric/log-opinion pooling."""
    w_s = 1.0 - w_fund
    raw = {}
    for k in ("home", "draw", "away"):
        pf = max(1e-6, float(p_fund.get(k, 1.0 / 3.0)))
        ps = max(1e-6, float(p_sharp.get(k, 1.0 / 3.0)))
        raw[k] = (pf ** w_fund) * (ps ** w_s)
    tot = sum(raw.values()) or 1.0
    return {k: round(v / tot, 6) for k, v in raw.items()}


def compute_upset_score(
    sharp_1x2: dict[str, float] | None,
    fund_1x2: dict[str, float] | None,
    tactical: dict[str, Any],
    dynamic: dict[str, Any],
    weather: dict[str, Any],
    pm_fav_obi: float | None = None,
    pm_probs: dict[str, float] | None = None,
    bf_fav_hot_index: float | None = None,
    bf_big_trade_std: dict[str, dict[str, int]] | None = None,
    microstructure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Compute 0-100 Upset Alert Score when there is a clear market favorite (sharp prob >= 55%).
    Combines 4 independent signals: fundamental gap, xG regression, fatigue/weather, and smart money divergence.
    """
    if not sharp_1x2:
        return {"score": 0, "level": "NONE", "favorite": None, "reasons": []}

    fav_side = "home" if sharp_1x2["home"] >= sharp_1x2["away"] else "away"
    fav_prob = sharp_1x2[fav_side]
    if fav_prob < 0.55:
        return {"score": 0, "level": "NONE", "favorite": None, "reasons": []}

    score = 0.0
    reasons: list[str] = []

    # 1. Fundamental vs Sharp Market Gap (up to 30 pts)
    if fund_1x2:
        gap = fav_prob - fund_1x2.get(fav_side, fav_prob)
        if gap >= 0.04:
            pts = min(30.0, (gap / 0.12) * 30.0)
            score += pts
            reasons.append(f"基本面看淡强队(底模{fund_1x2[fav_side]*100:.1f}% vs 盘口{fav_prob*100:.1f}%)")

    # 2. xG Regression Risk on Favorite (up to 20 pts)
    if tactical.get("available"):
        fav_tact = tactical.get(fav_side) or {}
        reg_risk = float(fav_tact.get("regression_risk") or 0.0)
        if reg_risk >= 0.25:
            pts = min(20.0, (reg_risk / 0.65) * 20.0)
            score += pts
            reasons.append(f"强队近期运气透支(超预期+{reg_risk:.2f}球/场)")

    # 3. Fatigue & Adverse Weather Disruption (up to 20 pts)
    fav_fat = dynamic.get(f"{fav_side}_fatigue") or {}
    dog_side = "away" if fav_side == "home" else "home"
    dog_fat = dynamic.get(f"{dog_side}_fatigue") or {}
    if fav_fat.get("short_rest") and not dog_fat.get("short_rest"):
        score += 12.0
        reasons.append(f"强队短休疲劳({fav_fat.get('rest_days', 0):.0f}天)")
    if weather.get("adverse_weather"):
        score += 8.0
        reasons.append(f"恶劣天气扰动({','.join(weather.get('weather_flags') or [])})")

    # 4. Smart Money / Polymarket / Betfair Divergence (up to 30 pts)
    if pm_fav_obi is not None and pm_fav_obi <= -0.25:
        pts = min(18.0, abs(pm_fav_obi) * 28.0)
        score += pts
        reasons.append(f"PM订单簿卖压(OBI={pm_fav_obi:+.2f})")
    if pm_probs and fav_side in pm_probs:
        pm_gap = fav_prob - float(pm_probs[fav_side])
        if pm_gap >= 0.03:
            pts = min(12.0, (pm_gap / 0.08) * 12.0)
            score += pts
            reasons.append(f"PM定价低于欧赔({pm_probs[fav_side]*100:.1f}% vs {fav_prob*100:.1f}%)")
    if bf_fav_hot_index is not None and bf_fav_hot_index >= 70.0:
        score += 10.0
        reasons.append(f"必发热门过热(指数{bf_fav_hot_index:.0f})")
    if bf_big_trade_std and fav_side in bf_big_trade_std:
        fav_bt = bf_big_trade_std[fav_side]
        net_sell = int(fav_bt.get("sell") or 0) - int(fav_bt.get("buy") or 0)
        if net_sell >= 15000:
            pts = min(22.0, (net_sell / 60000.0) * 22.0)
            score += pts
            reasons.append(f"BF大单出货(净卖${net_sell/1000:.1f}k)")
    if microstructure:
        fr = microstructure.get("franck_spread") or {}
        if fr.get("fade_side") == fav_side and (fr.get("fade_diff") or 0.0) <= -0.025:
            score += 10.0
            reasons.append(f"Franck价差看淡({fr['fade_diff']*100:+.1f}%)")
        lob = microstructure.get("betfair_lob") or {}
        comp_fav = (lob.get("composite") or {}).get(fav_side)
        if comp_fav is not None and comp_fav <= -0.35:
            score += 10.0
            reasons.append(f"必发LOB卖压({comp_fav:+.2f})")

    final_score = int(round(min(100.0, score)))
    level = "HIGH" if final_score >= 55 else ("MEDIUM" if final_score >= 30 else "LOW")
    return {
        "score": final_score,
        "level": level,
        "favorite": fav_side,
        "reasons": reasons,
    }


def analyze_match(
    inp: MatchInput,
    cache: ModelingCache | None = None,
    enable_network: bool = True,
) -> dict[str, Any]:
    """
    Run the full pre-match quantitative modeling pipeline for a single fixture.
    Gracefully handles missing tactical/weather/market inputs without raising.
    """
    store = cache or ModelingCache()
    league_info = resolve_league(inp.league)
    tier = league_info.tier if league_info else 2

    # 1. Sharp Market Benchmark (Devigged 1X2 & Asian Handicap)
    sharp_1x2 = None
    if inp.euro_odds and all(o and o > 1.0 for o in inp.euro_odds):
        sharp_1x2 = devig_1x2(inp.euro_odds[0], inp.euro_odds[1], inp.euro_odds[2], method="shin")

    asian_parsed = parse_asian_line_str(inp.asian_str) if inp.asian_str else None

    # 2. Tactical Data (Layer 1 input)
    tactical = (
        get_match_tactical_profile(inp.league, inp.home, inp.away, cache=store, force_refresh=False)
        if enable_network
        else _offline_tactical_profile(inp.league, inp.home, inp.away, store)
    )

    # 3. Dynamic Fatigue/Motivation & Weather Context (Layer 2 adjustments)
    dynamic = build_dynamic_context(
        inp.league,
        inp.home,
        inp.away,
        match_date=inp.kickoff_utc,
        cache=store,
        fetch_standings=enable_network,
    )
    weather = (
        fetch_kickoff_weather(inp.home, inp.kickoff_utc, cache=store)
        if enable_network
        else {"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}
    )

    w_mult = float(weather.get("weather_goal_mult", 1.0))
    lam_h_mult = float(dynamic.get("lam_h_mult", 1.0)) * w_mult
    lam_a_mult = float(dynamic.get("lam_a_mult", 1.0)) * w_mult

    # 4. Dixon-Coles Base Model (Match History MLE -> Summary Stats Fallback)
    dc_pred = None
    dc_mode = "none"
    h_line = asian_parsed["home_handicap"] if asian_parsed else None
    h_odds = (asian_parsed["home_odds"], asian_parsed["away_odds"]) if asian_parsed else None

    if league_info:
        history = store.get_match_history(league_info.code)
        h_key = cn_to_en_key(inp.home)
        a_key = cn_to_en_key(inp.away)
        if len(history) >= 20:
            dc_model = fit_dixon_coles_from_history(history, ref_date=inp.kickoff_utc)
            if h_key in dc_model.attack and a_key in dc_model.attack:
                dc_pred = dc_model.predict(
                    h_key,
                    a_key,
                    lam_h_mult=lam_h_mult,
                    lam_a_mult=lam_a_mult,
                    handicap_line=h_line,
                    handicap_odds=h_odds,
                    total_line=inp.total_line,
                    total_odds=inp.total_odds,
                )
                dc_mode = f"history_mle({dc_model.fitted_matches}m)"

    if dc_pred is None and tactical.get("available"):
        dc_pred = predict_from_summary_stats(
            tactical["home"],
            tactical["away"],
            lam_h_mult=lam_h_mult,
            lam_a_mult=lam_a_mult,
            handicap_line=h_line,
            handicap_odds=h_odds,
            total_line=inp.total_line,
            total_odds=inp.total_odds,
        )
        dc_mode = f"summary_stats({tactical.get('source')})"

    # 5. Bayesian Log-Opinion Pool Blending (Fundamental + Sharp Market)
    fund_1x2 = dc_pred["probs_1x2"] if dc_pred else None
    if fund_1x2 and sharp_1x2:
        w_fund = 0.35 if tier == 1 else 0.50
        blended_1x2 = log_opinion_pool(fund_1x2, sharp_1x2, w_fund=w_fund)
    elif sharp_1x2:
        blended_1x2 = {k: sharp_1x2[k] for k in ("home", "draw", "away")}
    elif fund_1x2:
        blended_1x2 = dict(fund_1x2)
    else:
        blended_1x2 = None

    # 6. Cross-Market EV & Kelly
    cross_market = (
        compare_cross_market_1x2(blended_1x2, jc_odds=inp.jc_odds, pm_probs=inp.pm_probs)
        if blended_1x2
        else {}
    )

    # Identify best actionable value bet across 1X2 (JC/PM) and Asian Handicap
    best_bet = _pick_best_value_bet(cross_market, dc_pred, min_ev=0.03)

    # 6.5 Academic Market-Microstructure Factors (Kaunitz 2017 / Franck 2010 / Betfair LOB)
    microstructure = evaluate_microstructure_factors(
        sharp_1x2=sharp_1x2,
        jc_odds=inp.jc_odds,
        pm_probs=inp.pm_probs,
        bf_prices=inp.bf_prices,
        bf_sides=inp.bf_sides,
        bf_big_trade_std=inp.bf_big_trade_std,
    )

    # 7. Upset Alert Score
    upset = compute_upset_score(
        sharp_1x2=sharp_1x2,
        fund_1x2=fund_1x2,
        tactical=tactical,
        dynamic=dynamic,
        weather=weather,
        pm_fav_obi=inp.pm_fav_obi,
        pm_probs=inp.pm_probs,
        bf_fav_hot_index=inp.bf_fav_hot_index,
        bf_big_trade_std=inp.bf_big_trade_std,
        microstructure=microstructure,
    )

    return {
        "match": {"league": inp.league, "home": inp.home, "away": inp.away, "tier": tier},
        "model_mode": dc_mode,
        "probs": {
            "fundamental_1x2": fund_1x2,
            "sharp_1x2": sharp_1x2,
            "blended_1x2": blended_1x2,
        },
        "goals": (
            {
                "lambda_home": dc_pred["lambda_home"],
                "lambda_away": dc_pred["lambda_away"],
                "expected_total": dc_pred["expected_total"],
                "over_under": dc_pred["over_under"],
                "asian_handicap": dc_pred.get("asian_handicap"),
            }
            if dc_pred
            else None
        ),
        "cross_market_ev": cross_market,
        "best_value_bet": best_bet,
        "microstructure": microstructure,
        "upset_alert": upset,
        "context": {
            "tactical_available": bool(tactical.get("available")),
            "tactical_matchup": tactical.get("matchup"),
            "lam_h_mult": round(lam_h_mult, 4),
            "lam_a_mult": round(lam_a_mult, 4),
            "weather_flags": weather.get("weather_flags") or [],
        },
    }


def _offline_tactical_profile(league: str, home: str, away: str, store: ModelingCache) -> dict[str, Any]:
    """Read-only cache lookup when enable_network=False (for offline tests / fast mode)."""
    info = resolve_league(league)
    if not info:
        return {"available": False}
    rows = store.get_league_team_stats(info.code, max_age_seconds=0.0)
    if not rows:
        return {"available": False}
    from modeling.entity_mapper import match_team_in_candidates

    by_name = {r["team_name"]: r for r in rows}
    hm = match_team_in_candidates(home, by_name.keys())
    am = match_team_in_candidates(away, by_name.keys())
    if not hm or not am:
        return {"available": False}
    h, a = by_name[hm], by_name[am]
    return {
        "available": True,
        "source": h.get("source"),
        "home": {
            "matched_name": hm,
            "npxg_for": h.get("npxg_for"),
            "npxg_against": h.get("npxg_against"),
            "goals_for": h.get("goals_for"),
            "goals_against": h.get("goals_against"),
            "regression_risk": round((h.get("finishing_luck") or 0.0) + (h.get("gk_luck") or 0.0), 4),
        },
        "away": {
            "matched_name": am,
            "npxg_for": a.get("npxg_for"),
            "npxg_against": a.get("npxg_against"),
            "goals_for": a.get("goals_for"),
            "goals_against": a.get("goals_against"),
            "regression_risk": round((a.get("finishing_luck") or 0.0) + (a.get("gk_luck") or 0.0), 4),
        },
        "matchup": None,
    }


def _pick_best_value_bet(
    cross_market: dict[str, dict[str, float]],
    dc_pred: dict[str, Any] | None,
    min_ev: float = 0.03,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []

    for market_name in ("polymarket", "jc"):
        m = cross_market.get(market_name) or {}
        for side in ("home", "draw", "away"):
            ev = m.get(f"{side}_ev")
            if ev is not None and ev >= min_ev:
                candidates.append(
                    {
                        "market": market_name,
                        "selection": side,
                        "ev": ev,
                        "kelly": m.get(f"{side}_kelly", 0.0),
                    }
                )

    if dc_pred and dc_pred.get("asian_handicap"):
        ah = dc_pred["asian_handicap"]
        for side in ("home", "away"):
            ev = ah.get(f"{side}_ev")
            if ev is not None and ev >= min_ev:
                candidates.append(
                    {
                        "market": "asian_handicap",
                        "selection": f"{side}({ah['home_handicap']:+g})",
                        "ev": ev,
                        "kelly": round(min(0.03, max(0.0, ev * 0.25)), 4),
                    }
                )

    if not candidates:
        return None
    return max(candidates, key=lambda x: x["ev"])


def format_brief_for_ai(result: dict[str, Any]) -> str:
    """Format a compact Chinese quantitative summary for injection into Gemini AI prompts / emails."""
    m = result["match"]
    probs = result["probs"]
    lines = [f"[量化底模:{result['model_mode']}] {m['league']} {m['home']} vs {m['away']}"]

    b = probs.get("blended_1x2")
    f = probs.get("fundamental_1x2")
    s = probs.get("sharp_1x2")
    if b:
        lines.append(f"  融合1X2: 主{b['home']*100:.1f}% 平{b['draw']*100:.1f}% 客{b['away']*100:.1f}%")
    if f and s:
        lines.append(
            f"  底模vs平博: 主{f['home']*100:.1f}%/{s['home']*100:.1f}% | 客{f['away']*100:.1f}%/{s['away']*100:.1f}%"
        )
    if result.get("goals"):
        g = result["goals"]
        ou = g["over_under"]
        lines.append(
            f"  预期进球: {g['lambda_home']:.2f} - {g['lambda_away']:.2f} (总{g['expected_total']:.2f} | 大{ou['total_line']}球 {ou['over_prob']*100:.1f}%)"
        )
        if g.get("asian_handicap"):
            ah = g["asian_handicap"]
            lines.append(
                f"  亚盘({ah['home_handicap']:+g}): 主赢{ah['home_win_prob']*100:.1f}% 走水{ah['push_prob']*100:.1f}% 客赢{ah['away_win_prob']*100:.1f}%"
            )
    if result.get("best_value_bet"):
        vb = result["best_value_bet"]
        lines.append(f"  价值信号: {vb['market']} {vb['selection']} (EV={vb['ev']*100:+.1f}%, 建议仓位={vb['kelly']*100:.1f}%)")
    micro = result.get("microstructure") or {}
    if micro.get("highlights"):
        lines.append(f"  微观因子: {'；'.join(micro['highlights'])}")
    ua = result["upset_alert"]
    if ua["score"] >= 30:
        lines.append(f"  冷门预警[{ua['level']}/{ua['score']}分]: {'；'.join(ua['reasons'])}")
    return "\n".join(lines)
