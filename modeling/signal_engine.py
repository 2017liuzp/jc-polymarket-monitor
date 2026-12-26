"""Unified pre-match signal engine: blends Dixon-Coles, dynamic/weather context, and market microstructure."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from modeling.cache import ModelingCache
from modeling.data_fetchers.context_fetcher import fetch_kickoff_weather
from modeling.data_fetchers.lineup_fatigue import build_dynamic_context
from modeling.data_fetchers.tactical_fetcher import (
    _compute_league_averages,
    fetch_espn_league_match_history,
    get_match_tactical_profile,
)
from modeling.devig import (
    calc_ev,
    calc_kelly,
    calc_kelly_baker_mchale,
    compare_cross_market_1x2,
    devig_1x2,
    parse_asian_line_str,
    pm_liquidity_weight,
)
from modeling.dixon_coles import (
    build_score_matrix,
    compare_totals_markets,
    compute_goal_tempo_adjustments,
    derive_asian_handicap_from_matrix,
    derive_btts_from_matrix,
    derive_over_under_from_matrix,
    derive_total_goals_distribution,
    diagnose_market_coherence,
    fit_dixon_coles_from_history,
    infer_lambdas_from_markets,
    predict_from_summary_stats,
)
from modeling.entity_mapper import cn_to_en_key, match_team_in_candidates, resolve_league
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
    pm_asks: dict[str, float] = field(default_factory=dict)
    bf_fav_hot_index: float | None = None
    bf_big_trade_std: dict[str, dict[str, int]] | None = None
    bf_prices: tuple[float, float, float] | None = None
    bf_lay_prices: tuple[float, float, float] | None = None
    bf_sides: list[dict[str, Any]] | None = None
    soft_odds: tuple[float, float, float] | None = None
    ah_water_split: float | None = None
    kelly_var: tuple[float, float, float] | None = None
    bf_net_loss_ratio: float | None = None
    espn_event_id: str | None = None
    extra_tags: list[str] = field(default_factory=list)
    anchor_source: str = "unknown"
    jqs_odds: dict[str, float] | None = None
    pm_totals: dict[str, dict[str, Any]] | None = None
    bf_big_trade_ou: dict[str, Any] | None = None
    ou_lean: dict[str, Any] | None = None
    ah_lean: dict[str, Any] | None = None
    bookmaker_prob_std: dict[str, float] | None = None
    bookmaker_shin_z: float | None = None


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


def derive_conditional_scorelines(
    lambda_home: float,
    lambda_away: float,
    blended_1x2: dict[str, float] | None,
    upset_score: int = 0,
    btts_prob: float | None = None,
    lam_shared: float = 0.0,
) -> dict[str, Any]:
    """
    Derive top 3-4 exact scorelines conditioned on O/U 2.5 regime, BTTS, Draw risk, and Upset risk.
    """
    mat = build_score_matrix(lambda_home, lambda_away, max_goals=7, lam_shared=lam_shared)
    ou25 = derive_over_under_from_matrix(mat, total_line=2.5)
    over_25 = float(ou25.get("over_prob") or 0.5)
    if btts_prob is None:
        btts_prob = sum(mat[i][j] for i in range(1, 8) for j in range(1, 8))

    probs_1x2 = blended_1x2 or {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
    h_p = float(probs_1x2.get("home") or 0.33)
    d_p = float(probs_1x2.get("draw") or 0.33)
    a_p = float(probs_1x2.get("away") or 0.33)
    fav_side = "home" if h_p >= a_p else "away"
    fav_p = max(h_p, a_p)
    is_clean_fav = (upset_score < 30) and (fav_p >= 0.48)

    tags: list[str] = []
    if over_25 >= 0.60:
        tags.append(f"大2.5球({over_25*100:.0f}%)")
    elif over_25 <= 0.42:
        tags.append(f"小球({(1.0-over_25)*100:.0f}%)")
    if btts_prob >= 0.56:
        tags.append(f"双方进球({btts_prob*100:.0f}%)")
    elif btts_prob <= 0.44:
        tags.append(f"零封倾向({(1.0-btts_prob)*100:.0f}%)")
    if d_p >= 0.28:
        tags.append(f"防平({d_p*100:.0f}%)")
    tags.append("热门正路" if is_clean_fav else "防冷/胶着")

    scored: list[tuple[float, float, int, int]] = []
    for i in range(6):
        for j in range(6):
            p = float(mat[i][j])
            w = 1.0
            if is_clean_fav:
                is_fav_win = (i > j) if fav_side == "home" else (j > i)
                if is_fav_win:
                    w *= 1.50
                elif i == j:
                    w *= 1.05 if d_p >= 0.28 else 0.70
                else:
                    w *= 0.38
            else:
                is_dog_win = (j > i) if fav_side == "home" else (i > j)
                if i == j:
                    w *= 1.30 if d_p >= 0.26 else 1.05
                elif is_dog_win:
                    w *= 1.25

            tot = i + j
            if over_25 >= 0.60:
                w *= 1.45 if tot >= 3 else 0.60
            elif over_25 <= 0.42:
                w *= 1.45 if tot <= 2 else 0.55

            if btts_prob >= 0.56:
                w *= 1.35 if (i >= 1 and j >= 1) else 0.70
            elif btts_prob <= 0.44:
                w *= 1.35 if (i == 0 or j == 0) else 0.75

            scored.append((p * w, p, i, j))

    scored.sort(key=lambda x: x[0], reverse=True)
    picks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, p, i, j in scored[:3]:
        s = f"{i}:{j}"
        seen.add(s)
        picks.append({"score": s, "prob": round(p, 4)})

    # 若平局概率 >= 28% 且前3名未覆盖平局，补1个最高概率平局比分
    if d_p >= 0.28 and not any(x["score"].split(":")[0] == x["score"].split(":")[1] for x in picks):
        best_draw = max((x for x in scored if x[2] == x[3]), key=lambda x: x[0], default=None)
        if best_draw:
            s = f"{best_draw[2]}:{best_draw[3]}"
            if s not in seen:
                seen.add(s)
                picks.append({"score": s, "prob": round(best_draw[1], 4)})

    # 若有冷门风险 (>=30) 且前3名未覆盖客/弱队爆冷比分，补1个最高概率防冷比分
    if not is_clean_fav and upset_score >= 30:
        has_dog = any(
            (int(x["score"].split(":")[1]) > int(x["score"].split(":")[0]))
            if fav_side == "home"
            else (int(x["score"].split(":")[0]) > int(x["score"].split(":")[1]))
            for x in picks
        )
        if not has_dog:
            best_dog = max(
                (x for x in scored if ((x[3] > x[2]) if fav_side == "home" else (x[2] > x[3]))),
                key=lambda x: x[0],
                default=None,
            )
            if best_dog:
                s = f"{best_dog[2]}:{best_dog[3]}"
                if s not in seen:
                    seen.add(s)
                    picks.append({"score": s, "prob": round(best_dog[1], 4)})

    return {
        "regime": " · ".join(tags),
        "over_25_prob": round(over_25, 4),
        "btts_prob": round(float(btts_prob), 4),
        "draw_prob": round(d_p, 4),
        "is_clean_fav": is_clean_fav,
        "raw_top": [{"score": f"{i}:{j}", "prob": round(p, 4)}
                    for _, p, i, j in sorted(scored, key=lambda x: -x[1])[:3]],
        "picks": picks[:4],
    }


def compute_upset_score(
    sharp_1x2: dict[str, float] | None,
    fund_1x2: dict[str, float] | None,
    tactical: dict[str, Any],
    dynamic: dict[str, Any],
    weather: dict[str, Any],
    pm_fav_obi: float | None = None,
    pm_probs: dict[str, float] | None = None,
    bf_fav_hot_index: float | None = None,
    bf_big_trade_std: dict[str, dict[str, Any]] | None = None,
    microstructure: dict[str, Any] | None = None,
    kelly_var: tuple[float, float, float] | None = None,
    bf_net_loss_ratio: float | None = None,
    tier: int = 2,
    pm_vol: float = 0.0,
    bookmaker_shin_z: float | None = None,
    ah_lean: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Directional risk index, not a probability. Require a unique favorite
    >=40%, with an eight-point lead over the opponent below 50%.
    The legacy net-loss argument is ignored, including for eligibility.
    """
    if not sharp_1x2:
        return {"score": 0, "level": "NONE", "favorite": None, "reasons": []}

    fav_side = "home" if sharp_1x2["home"] >= sharp_1x2["away"] else "away"
    dog_side = "away" if fav_side == "home" else "home"
    fav_prob = sharp_1x2[fav_side]
    prob_edge = fav_prob - sharp_1x2[dog_side]
    if (fav_prob <= sharp_1x2["draw"] or prob_edge <= 0 or fav_prob < 0.40
            or (fav_prob < 0.50 and prob_edge < 0.08)):
        return {"score": 0, "level": "NONE", "favorite": None, "reasons": []}

    groups = {}
    thin = ((microstructure or {}).get("liquidity_guard") or {}).get("is_thin_market")
    bf_mult = 0.5 if thin else 1.0
    pm_mult = pm_liquidity_weight(pm_vol, min_vol=500.0) if (pm_vol and pm_vol > 0) else 1.0

    def add(group, points):
        if group == "exchange":
            points *= bf_mult
        elif group == "pm":
            points *= pm_mult
        groups[group] = max(groups.get(group, 0.0), points)

    reasons: list[str] = []

    # 1. Fundamental vs Sharp Market Gap (up to 30 pts)
    if fund_1x2:
        gap = fav_prob - fund_1x2.get(fav_side, fav_prob)
        if gap >= 0.04:
            pts = min(30.0, (gap / 0.12) * 30.0)
            add("fundamental", pts)
            reasons.append(f"基本面看淡强队(底模{fund_1x2[fav_side]*100:.1f}% vs 盘口{fav_prob*100:.1f}%)")

    # 2. xG Regression Risk on Favorite (up to 20 pts)
    if tactical.get("available"):
        fav_tact = tactical.get(fav_side) or {}
        reg_risk = float(fav_tact.get("regression_risk") or 0.0)
        if reg_risk >= 0.25:
            pts = min(20.0, (reg_risk / 0.65) * 20.0)
            add("fundamental", pts)
            reasons.append(f"强队近期运气透支(超预期+{reg_risk:.2f}球/场)")

    # 3. Fatigue, Injury Depletion & Adverse Weather Disruption (up to 25 pts)
    fav_fat = dynamic.get(f"{fav_side}_fatigue") or {}
    dog_side = "away" if fav_side == "home" else "home"
    dog_fat = dynamic.get(f"{dog_side}_fatigue") or {}
    if fav_fat.get("short_rest") and not dog_fat.get("short_rest"):
        add("context", 12.0)
        reasons.append(f"强队短休疲劳({fav_fat.get('rest_days', 0):.0f}天)")
    if weather.get("adverse_weather"):
        add("context", 8.0)
        reasons.append(f"恶劣天气扰动({','.join(weather.get('weather_flags') or [])})")
    lu = dynamic.get("lineup_injury") or {}
    if lu.get("available"):
        fav_miss = float(lu.get(f"{fav_side}_missing_share") or 0.0)
        dog_miss = float(lu.get(f"{dog_side}_missing_share") or 0.0)
        if fav_miss - dog_miss >= 0.10:
            pts = min(12.0, ((fav_miss - dog_miss) / 0.20) * 12.0)
            add("context", pts)
            fav_injs = lu.get(f"{fav_side}_injuries") or []
            reasons.append(f"强队伤停减员({len(fav_injs)}人)")

    # 4. Smart Money / Polymarket / Betfair Divergence (up to 30 pts)
    pm_gap = (fav_prob - float(pm_probs[fav_side])) if (pm_probs and fav_side in pm_probs) else None
    if pm_gap is not None and pm_fav_obi is not None and pm_fav_obi <= -0.25:
        # 强队PM挂单常态偏负：仅当PM定价也同步低于欧赔(>=2%)时给满权重，否则大幅降权避免误杀正路
        if pm_gap >= 0.02:
            pts = min(18.0, abs(pm_fav_obi) * 28.0)
            add("pm", pts)
            reasons.append(f"PM订单簿卖压(OBI={pm_fav_obi:+.2f})")
        elif pm_fav_obi <= -0.45:
            pts = min(7.0, abs(pm_fav_obi) * 12.0)
            add("pm", pts)
            reasons.append(f"PM重度卖挂(OBI={pm_fav_obi:+.2f},价未跌降权)")
    if pm_gap is not None and pm_gap >= 0.03:
        pts = min(12.0, (pm_gap / 0.08) * 12.0)
        add("pm", pts)
        pm_tag = "(薄盘降权)" if pm_mult < 0.70 else ""
        reasons.append(f"PM定价低于欧赔({pm_probs[fav_side]*100:.1f}% vs {fav_prob*100:.1f}%){pm_tag}")
    if bf_fav_hot_index is not None and bf_fav_hot_index >= 70.0:
        add("exchange", 10.0)
        reasons.append(f"必发热门过热(指数{bf_fav_hot_index:.0f})")
    if bf_big_trade_std and fav_side in bf_big_trade_std:
        fav_bt = bf_big_trade_std[fav_side]
        raw_net_sell = int(fav_bt.get("sell") or 0) - int(fav_bt.get("buy") or 0)
        w_sell = int(fav_bt.get("weighted_sell") or fav_bt.get("sell") or 0)
        w_buy = int(fav_bt.get("weighted_buy") or fav_bt.get("buy") or 0)
        net_sell = w_sell - w_buy
        major_sell = int(fav_bt.get("major_sell") or 0)
        late_sell = int(fav_bt.get("late_sell") or 0)
        max_pct = float(fav_bt.get("max_pct") or 0.0)
        # 按联赛分级设主力门槛（顶级联赛25k，普通12k；若单笔占总成交>=10%则8k即认定主力，结合距开赛时间衰减权重）
        min_sell = 25000 if tier == 1 else 12000
        if major_sell >= 8000 or net_sell >= min_sell:
            scale = 80000.0 if tier == 1 else 50000.0
            pts = min(22.0, (max(net_sell, major_sell) / scale) * 22.0)
            if max_pct >= 10.0:
                pts = min(24.0, pts + 3.0)
            add("exchange", pts)
            pct_tag = f",占比{max_pct:.0f}%" if max_pct >= 5.0 else ""
            late_tag = ",距开赛3h内" if late_sell >= 8000 else ""
            reasons.append(f"BF大单卖压(净卖${raw_net_sell/1000:.1f}k{pct_tag}{late_tag})")
    if microstructure:
        fr = microstructure.get("franck_spread") or {}
        if fr.get("fade_side") == fav_side and (fr.get("fade_diff") or 0.0) <= -0.025:
            add("exchange", 10.0)
            suffix = "(薄市降权)" if bf_mult < 1.0 else ""
            reasons.append(f"Franck价差看淡({fr['fade_diff']*100:+.1f}%){suffix}")
        ss_div = microstructure.get("sharp_soft_divergence") or {}
        if ss_div.get("signal") == "soft_overheated" and ss_div.get("hot_side") == fav_side:
            add("odds", 8.0)
            reasons.append(f"散户庄偏热({(ss_div.get('hot_diff') or 0.0)*100:+.1f}%)")
        parity = microstructure.get("commission_parity") or {}
        if fav_side in (parity.get("lay_pressure_sides") or []):
            add("exchange", 6.0)
            suffix = "(薄市降权)" if bf_mult < 1.0 else ""
            reasons.append(f"必发高水抛压{suffix}")
        lob = microstructure.get("betfair_lob") or {}
        comp_fav = (lob.get("composite") or {}).get(fav_side)
        if comp_fav is not None and comp_fav <= -0.35:
            add("exchange", 10.0)
            suffix = "(薄市降权)" if bf_mult < 1.0 else ""
            reasons.append(f"必发LOB卖压({comp_fav:+.2f}){suffix}")

    # 5. Three-way Kelly dispersion
    if kelly_var and len(kelly_var) >= 3:
        kv = [float(x) for x in kelly_var[:3]]
        fav_kv = kv[0] if fav_side == "home" else kv[2]
        max_kv = max(kv)
        spread_kv = max_kv - min(kv)
        if fav_kv >= 0.15:
            add("odds", min(10.0, (fav_kv / 0.30) * 10.0))
            reasons.append(f"强队凯利方差偏高({fav_kv:.2f})")
        elif max_kv >= 0.22 or spread_kv >= 0.12:
            max_idx = kv.index(max_kv)
            side_lbl = ("主", "平", "客")[max_idx]
            add("odds", min(9.0, (max(max_kv, spread_kv) / 0.30) * 9.0))
            reasons.append(f"三项凯利分歧({side_lbl}项方差{max_kv:.2f}/极差{spread_kv:.2f})")

    # 6. Shin (1993) insider-trading vig alert & AH true-opening trap signal (correlated inside 'odds' group)
    if bookmaker_shin_z is not None and float(bookmaker_shin_z) >= 0.035:
        sz = float(bookmaker_shin_z)
        add("odds", min(10.0, (sz / 0.06) * 10.0))
        reasons.append(f"机构Shin防内幕系数偏高(z={sz:.3f})")
    if isinstance(ah_lean, dict) and ah_lean.get("fav_side") == fav_side:
        ah_sig = str(ah_lean.get("signal") or "")
        if "升盘高水" in ah_sig or "退盘低水" in ah_sig:
            add("odds", 8.0)
            reasons.append(f"亚盘真初警示({ah_sig})")

    # Keep the largest existing contribution per correlated group.
    # Log every observation, but never sum repeated views of the same market.
    score = sum(groups.values())
    final_score = int(round(min(100.0, score)))
    level = "HIGH" if final_score >= 55 else ("MEDIUM" if final_score >= 30 else "LOW")
    return {
        "score": final_score,
        "components": {k: round(v, 4) for k, v in groups.items()},
        "level": level,
        "favorite": fav_side,
        "reasons": reasons,
    }


def compute_evidence_grade(
    sharp_1x2: dict[str, float] | None,
    has_ah: bool,
    has_ou: bool,
    has_fund_model: bool,
    has_pm: bool,
    has_bf: bool,
    is_thin_bf: bool,
    coherence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Grade pre-match evidence completeness (A / B / C / D) so weak/thin/conflicting
    matches are explicitly flagged instead of over-confidently rated.
    """
    pts = 0
    missing: list[str] = []
    if sharp_1x2:
        pts += 2
    else:
        missing.append("缺欧赔基准")
    if has_ah:
        pts += 1
    else:
        missing.append("缺亚盘")
    if has_ou:
        pts += 1
    if has_fund_model:
        pts += 2
    else:
        missing.append("缺基本面底模")
    if has_pm or (has_bf and not is_thin_bf):
        pts += 2
    elif has_bf and is_thin_bf:
        pts += 1
        missing.append("必发低流动性")
    else:
        missing.append("缺交易所/PM深度")

    has_div = bool(coherence and coherence.get("has_divergence"))
    if not has_div:
        pts += 1

    if pts >= 7 and not has_div:
        grade, label = "A", "证据完整"
    elif pts >= 5:
        grade, label = "B", "部分支持" if not has_div else "部分支持(存在市场分歧)"
    elif pts >= 3:
        grade, label = "C", "弱信号"
    else:
        grade, label = "D", "证据不足"

    return {
        "grade": grade,
        "score": pts,
        "label": label,
        "missing": missing,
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

    # 2. Tactical Data (Layer 1 input) & pre-load match history before dynamic rest-day context
    tactical = (
        get_match_tactical_profile(inp.league, inp.home, inp.away, cache=store, force_refresh=False)
        if enable_network
        else _offline_tactical_profile(inp.league, inp.home, inp.away, store)
    )
    history: list[dict[str, Any]] = []
    if league_info:
        history = store.get_match_history(league_info.code)
        if len(history) < 20 and enable_network and league_info.espn_slug:
            fetch_espn_league_match_history(league_info, cache=store)
            history = store.get_match_history(league_info.code)

    # 3. Dynamic Fatigue/Motivation/Lineups & Weather Context (Layer 2 adjustments)
    dynamic = build_dynamic_context(
        inp.league,
        inp.home,
        inp.away,
        match_date=inp.kickoff_utc,
        cache=store,
        fetch_standings=enable_network,
        espn_event_id=inp.espn_event_id,
        fetch_lineups=enable_network,
    )
    weather = (
        fetch_kickoff_weather(inp.home, inp.kickoff_utc, cache=store)
        if enable_network
        else {"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}
    )

    tempo = compute_goal_tempo_adjustments(tactical)
    lam_shared = float(tempo.get("lam_shared") or 0.0)
    w_mult = float(weather.get("weather_goal_mult", 1.0))
    lam_h_mult = float(dynamic.get("lam_h_mult", 1.0)) * w_mult * float(tempo.get("tempo_mult", 1.0)) * float(tempo.get("reg_h_mult", 1.0))
    lam_a_mult = float(dynamic.get("lam_a_mult", 1.0)) * w_mult * float(tempo.get("tempo_mult", 1.0)) * float(tempo.get("reg_a_mult", 1.0))

    # 4. Dixon-Coles Base Model (Match History MLE -> Summary Stats Fallback)
    dc_pred = None
    dc_mode = "none"
    h_line = asian_parsed["home_handicap"] if asian_parsed else None
    h_odds = (asian_parsed["home_odds"], asian_parsed["away_odds"]) if asian_parsed else None

    if league_info:
        h_key = cn_to_en_key(inp.home)
        a_key = cn_to_en_key(inp.away)
        if len(history) >= 20:
            dc_model = fit_dixon_coles_from_history(history, ref_date=inp.kickoff_utc)
            if h_key not in dc_model.attack:
                h_key = match_team_in_candidates(inp.home, dc_model.attack.keys()) or h_key
            if a_key not in dc_model.attack:
                a_key = match_team_in_candidates(inp.away, dc_model.attack.keys()) or a_key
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
                    lam_shared=lam_shared,
                )
                dc_mode = f"history_mle({dc_model.fitted_matches}m)"

    if dc_pred is None and tactical.get("available"):
        dc_pred = predict_from_summary_stats(
            tactical["home"],
            tactical["away"],
            league_avg_goals=float(tactical.get("league_avg_goals") or 1.32),
            league_avg_metric=tactical.get("league_avg_metric"),
            lam_h_mult=lam_h_mult,
            lam_a_mult=lam_a_mult,
            handicap_line=h_line,
            handicap_odds=h_odds,
            total_line=inp.total_line,
            total_odds=inp.total_odds,
            lam_shared=lam_shared,
        )
        dc_mode = f"summary_stats({tactical.get('source')})"

    # 4.5 Market-Implied (AH + O/U + 1X2) Goal Distribution & Three-Market Coherence
    market_implied = infer_lambdas_from_markets(
        sharp_1x2=sharp_1x2,
        handicap_line=h_line,
        handicap_odds=h_odds,
        total_line=inp.total_line,
        total_odds=inp.total_odds,
    )
    has_fund_model = dc_pred is not None
    if dc_pred is None and market_implied is not None:
        dc_mode = f"market_implied({'+'.join(market_implied['sources'])})"

    coherence = diagnose_market_coherence(
        sharp_1x2=sharp_1x2,
        market_implied=market_implied,
        handicap_line=h_line,
        fund_goals=dc_pred,
    )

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

    # 6. Cross-Market EV & Baker-McHale (2013) Uncertainty-Shrunk Kelly
    prob_std_map: dict[str, float] | None = None
    if inp.bookmaker_prob_std or (fund_1x2 and sharp_1x2):
        prob_std_map = {}
        for k in ("home", "draw", "away"):
            bm_s = float((inp.bookmaker_prob_std or {}).get(k) or 0.0)
            mod_s = 0.35 * abs(float(fund_1x2[k]) - float(sharp_1x2[k])) if (fund_1x2 and sharp_1x2) else 0.0
            comb_s = math.hypot(bm_s, mod_s)
            if comb_s > 1e-5:
                prob_std_map[k] = round(comb_s, 5)
    eff_shin_z = inp.bookmaker_shin_z if inp.bookmaker_shin_z is not None else (
        float(sharp_1x2["shin_z"]) if (sharp_1x2 and sharp_1x2.get("shin_z") is not None) else None
    )
    cross_market = (
        compare_cross_market_1x2(
            blended_1x2,
            jc_odds=inp.jc_odds,
            pm_probs=inp.pm_probs,
            pm_asks=inp.pm_asks,
            prob_std_map=prob_std_map,
            pm_vol=float(inp.pm_vol or 0.0) if (inp.pm_vol and inp.pm_vol > 0) else None,
        )
        if blended_1x2
        else {}
    )

    # Blended goal distribution for non-1X2 markets (keeps dc_pred pure for fundamental_1x2 / coherence / upset_score)
    goals_src = _blend_goal_distributions(
        dc_pred,
        market_implied,
        dc_mode=dc_mode,
        tier=tier,
        h_line=h_line,
        h_odds=h_odds,
        total_line=inp.total_line,
        total_odds=inp.total_odds,
        lam_shared=lam_shared,
    )

    # Identify best actionable value bet across 1X2 (JC/PM) and Asian Handicap / Over-Under
    best_bet = _pick_best_value_bet(cross_market, goals_src, min_ev=0.03, blended_1x2=blended_1x2)

    # 6.5 Academic Market-Microstructure Factors (Kaunitz 2017 / Franck 2010 / Betfair LOB + Sharp-Soft + Commission Parity)
    bf_anchor = inp.anchor_source == "Betfair"
    microstructure = evaluate_microstructure_factors(
        sharp_1x2=None if bf_anchor else sharp_1x2,
        jc_odds=inp.jc_odds,
        pm_probs=inp.pm_asks,
        bf_prices=inp.bf_prices,
        bf_sides=inp.bf_sides,
        bf_big_trade_std=inp.bf_big_trade_std,
        bf_lay_prices=inp.bf_lay_prices,
        euro_odds=None if bf_anchor else inp.euro_odds,
        soft_odds=inp.soft_odds,
        ah_water_split=inp.ah_water_split,
        bf_net_loss_ratio=inp.bf_net_loss_ratio,
    )
    liq_guard = microstructure.get("liquidity_guard") or {}
    evidence = compute_evidence_grade(
        sharp_1x2=sharp_1x2,
        has_ah=asian_parsed is not None,
        has_ou=bool(inp.total_odds and inp.total_odds[0] > 1.0 and inp.total_odds[1] > 1.0),
        has_fund_model=has_fund_model,
        has_pm=bool(inp.pm_probs),
        has_bf=not bf_anchor and bool(inp.bf_prices or inp.bf_sides),
        is_thin_bf=bool(liq_guard.get("is_thin_market")),
        coherence=coherence,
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
        kelly_var=inp.kelly_var,
        bf_net_loss_ratio=inp.bf_net_loss_ratio,
        tier=tier,
        pm_vol=float(inp.pm_vol or 0.0),
        bookmaker_shin_z=eff_shin_z,
        ah_lean=inp.ah_lean,
    )

    no_bet_gate = evaluate_no_bet_gate(
        evidence=evidence,
        coherence=coherence,
        best_bet=best_bet,
        pm_vol=float(inp.pm_vol or 0.0),
    )
    if no_bet_gate["triggered"] and best_bet:
        best_bet = dict(best_bet, kelly=0.0, suppressed_by_no_bet=True)
    eff_lam_shared = float((goals_src or {}).get("lam_shared") or 0.0)
    totals_analysis = None
    if goals_src:
        goals_mat = build_score_matrix(
            float(goals_src["lambda_home"]),
            float(goals_src["lambda_away"]),
            rho=float(goals_src.get("rho") if goals_src.get("rho") is not None else -0.06),
            max_goals=8,
            lam_shared=eff_lam_shared,
        )
        model_dist = derive_total_goals_distribution(goals_mat)
        totals_cmp = compare_totals_markets(
            model_dist,
            jqs_odds=inp.jqs_odds,
            pm_totals=inp.pm_totals,
        )
        if totals_cmp:
            totals_analysis = dict(
                totals_cmp,
                lam_shared=round(eff_lam_shared, 4),
                tempo=tempo,
                weather_goal_mult=round(w_mult, 4),
                bf_ou_flow=inp.bf_big_trade_ou,
                ou_lean=inp.ou_lean,
            )
    rec_scores = (
        derive_conditional_scorelines(
            lambda_home=float(goals_src["lambda_home"]),
            lambda_away=float(goals_src["lambda_away"]),
            blended_1x2=blended_1x2,
            upset_score=int(upset.get("score") or 0),
            btts_prob=goals_src.get("btts_prob"),
            lam_shared=eff_lam_shared,
        )
        if goals_src
        else None
    )
    return {
        "match": {"league": inp.league, "home": inp.home, "away": inp.away, "tier": tier},
        "model_mode": dc_mode,
        "anchor_source": inp.anchor_source,
        "source_label": (("基本面融合" if sharp_1x2 else "仅基本面") if fund_1x2 else
                         ("市场反演" if market_implied else "市场基准" if sharp_1x2 else "无基准"))
                        + " · " + inp.anchor_source,
        "probs": {
            "fundamental_1x2": fund_1x2,
            "sharp_1x2": sharp_1x2,
            "blended_1x2": blended_1x2,
        },
        "goals": (
            {
                "rho": goals_src.get("rho"),
                "lam_shared": round(eff_lam_shared, 4),
                "lambda_home": goals_src["lambda_home"],
                "lambda_away": goals_src["lambda_away"],
                "expected_total": goals_src["expected_total"],
                "btts_prob": goals_src.get("btts_prob"),
                "over_under": goals_src["over_under"],
                "asian_handicap": goals_src.get("asian_handicap"),
                "recommended_scores": rec_scores,
                "totals_analysis": totals_analysis,
            }
            if goals_src
            else None
        ),
        "market_implied": market_implied,
        "coherence": coherence,
        "evidence": evidence,
        "no_bet_gate": no_bet_gate,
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
            "lineup_injury": dynamic.get("lineup_injury"),
            "shin_z": round(eff_shin_z, 5) if eff_shin_z is not None else None,
            "prob_std_map": prob_std_map,
            "pm_liq_weight": pm_liquidity_weight(float(inp.pm_vol or 0.0), min_vol=500.0) if (inp.pm_vol and inp.pm_vol > 0) else None,
            "ah_lean": inp.ah_lean,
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
    lg_goals, lg_metric = _compute_league_averages(rows)
    return {
        "available": True,
        "source": h.get("source"),
        "league_avg_goals": lg_goals,
        "league_avg_metric": lg_metric,
        "home": {
            "matched_name": hm,
            "matches_played": h.get("matches_played"),
            "npxg_for": h.get("npxg_for"),
            "npxg_against": h.get("npxg_against"),
            "xg_for": h.get("xg_for"),
            "xg_against": h.get("xg_against"),
            "goals_for": h.get("goals_for"),
            "goals_against": h.get("goals_against"),
            "regression_risk": round((h.get("finishing_luck") or 0.0) + (h.get("gk_luck") or 0.0), 4),
        },
        "away": {
            "matched_name": am,
            "matches_played": a.get("matches_played"),
            "npxg_for": a.get("npxg_for"),
            "npxg_against": a.get("npxg_against"),
            "xg_for": a.get("xg_for"),
            "xg_against": a.get("xg_against"),
            "goals_for": a.get("goals_for"),
            "goals_against": a.get("goals_against"),
            "regression_risk": round((a.get("finishing_luck") or 0.0) + (a.get("gk_luck") or 0.0), 4),
        },
        "matchup": None,
    }


def _blend_goal_distributions(
    dc_pred: dict[str, Any] | None,
    market_implied: dict[str, Any] | None,
    *,
    dc_mode: str,
    tier: int,
    h_line: float | None,
    h_odds: tuple[float, float] | None,
    total_line: float,
    total_odds: tuple[float, float] | None,
    lam_shared: float,
) -> dict[str, Any] | None:
    """
    Geometrically blend fundamental and market-implied (lambda_home, lambda_away)
    for non-1X2 markets (AH, O/U, JQS totals, conditional scorelines, integer handicap).
    Keeps dc_pred intact for independent fundamental_1x2, coherence, and upset_score.
    """
    if not (dc_pred and market_implied):
        return dc_pred or market_implied

    base_w = (0.35 if tier == 1 else 0.45) if dc_mode.startswith("history_mle(") else (0.25 if tier == 1 else 0.35)
    if market_implied.get("sources") == ["1X2"]:
        w_g = min(0.50, base_w + 0.15)
    else:
        w_g = base_w

    dc_lh = max(0.15, float(dc_pred["lambda_home"]))
    dc_la = max(0.15, float(dc_pred["lambda_away"]))
    mk_lh = max(0.15, float(market_implied["lambda_home"]))
    mk_la = max(0.15, float(market_implied["lambda_away"]))

    lam_h = max(0.15, (dc_lh ** w_g) * (mk_lh ** (1.0 - w_g)))
    lam_a = max(0.15, (dc_la ** w_g) * (mk_la ** (1.0 - w_g)))
    rho = float(dc_pred.get("rho") if dc_pred.get("rho") is not None else -0.06)
    ls = float(lam_shared or 0.0)
    mat = build_score_matrix(lam_h, lam_a, rho=rho, lam_shared=ls)

    out: dict[str, Any] = {
        "lambda_home": round(lam_h, 4),
        "lambda_away": round(lam_a, 4),
        "expected_total": round(lam_h + lam_a, 4),
        "rho": rho,
        "lam_shared": round(ls, 4),
        "btts_prob": derive_btts_from_matrix(mat),
        "over_under": derive_over_under_from_matrix(
            mat,
            total_line=total_line,
            over_odds=total_odds[0] if total_odds else None,
            under_odds=total_odds[1] if total_odds else None,
        ),
        "asian_handicap": (
            derive_asian_handicap_from_matrix(
                mat,
                home_handicap=h_line,
                home_odds=h_odds[0] if h_odds else None,
                away_odds=h_odds[1] if h_odds else None,
            )
            if h_line is not None
            else None
        ),
        "blend_w_fund": round(w_g, 2),
    }
    return out


def evaluate_no_bet_gate(
    evidence: dict[str, Any] | None,
    coherence: dict[str, Any] | None,
    best_bet: dict[str, Any] | None,
    pm_vol: float = 0.0,
    price_warning: str = "",
) -> dict[str, Any]:
    """
    Handbook Ch.19 No-Bet decision gate:
    Returns triggered=True with concrete reasons when data quality, liquidity,
    or market coherence does not support execution (suppressing Kelly sizing).
    """
    reasons: list[str] = []
    grade = (evidence or {}).get("grade")
    if grade in ("C", "D"):
        reasons.append(f"证据等级偏低({grade}级)，模型优势不确定性过大")
    if price_warning:
        reasons.append(f"基准报价陈旧或缺失({price_warning})")
    warnings = (coherence or {}).get("warnings") or []
    if len(warnings) >= 2:
        reasons.append("1X2/AH/OU盘口结构存在多重未解释冲突")
    if best_bet and best_bet.get("market") == "polymarket" and pm_vol < 500.0:
        reasons.append(f"PM流动性不足(${pm_vol:.0f}<$500)，疑似孤立报价而非可执行价值")
    triggered = bool(reasons)
    return {
        "triggered": triggered,
        "action": "放弃/仅观察" if triggered else "可进入研判",
        "reasons": reasons,
    }


def _pick_best_value_bet(
    cross_market: dict[str, dict[str, float]],
    dc_pred: dict[str, Any] | None,
    min_ev: float = 0.03,
    blended_1x2: dict[str, float] | None = None,
    min_prob: float = 0.12,
) -> dict[str, Any] | None:
    """
    Pick highest-EV actionable candidate while filtering extreme-longshot tail noise
    (e.g., p < 12% or >10x lottery prices where a 1-2% model tail error inflates into bogus +30% EV).
    """
    candidates: list[dict[str, Any]] = []

    for market_name in ("polymarket", "jc"):
        m = cross_market.get(market_name) or {}
        for side in ("home", "draw", "away"):
            ev = m.get(f"{side}_ev")
            if ev is not None and ev >= min_ev:
                if blended_1x2 is not None and float(blended_1x2.get(side) or 0.0) < min_prob:
                    continue
                if market_name == "polymarket":
                    ask = m.get(f"{side}_ask")
                    if ask is not None and float(ask) < 0.10:
                        continue
                item: dict[str, Any] = {
                    "market": market_name,
                    "selection": side,
                    "ev": ev,
                    "kelly": m.get(f"{side}_kelly", 0.0),
                }
                if m.get(f"{side}_kelly_shrink") is not None:
                    item["kelly_shrink"] = m[f"{side}_kelly_shrink"]
                candidates.append(item)

    def _asian_quarter_kelly(ev_val: float, w_prob: float | None, l_prob: float | None) -> float:
        if ev_val <= 0.0:
            return 0.0
        if w_prob is not None and l_prob is not None and float(w_prob) > 1e-6 and (ev_val + float(l_prob)) > 1e-6:
            full_k = (ev_val * float(w_prob)) / (ev_val + float(l_prob))
        else:
            full_k = ev_val
        return round(min(0.03, max(0.0, full_k * 0.25)), 4)

    if dc_pred and dc_pred.get("asian_handicap"):
        ah = dc_pred["asian_handicap"]
        for side in ("home", "away"):
            ev = ah.get(f"{side}_ev")
            if ev is not None and ev >= min_ev:
                w_p = ah.get("home_win_prob" if side == "home" else "away_win_prob")
                l_p = ah.get("away_win_prob" if side == "home" else "home_win_prob")
                candidates.append(
                    {
                        "market": "asian_handicap",
                        "selection": f"{side}({ah['home_handicap']:+g})",
                        "ev": ev,
                        "kelly": _asian_quarter_kelly(float(ev), w_p, l_p),
                    }
                )

    if dc_pred and dc_pred.get("over_under"):
        ou = dc_pred["over_under"]
        for side in ("over", "under"):
            ev = ou.get(f"{side}_ev")
            if ev is not None and ev >= min_ev:
                w_p = ou.get("over_prob" if side == "over" else "under_prob")
                l_p = ou.get("under_prob" if side == "over" else "over_prob")
                candidates.append(
                    {
                        "market": "over_under",
                        "selection": f"{side}({ou['total_line']:g})",
                        "ev": ev,
                        "kelly": _asian_quarter_kelly(float(ev), w_p, l_p),
                    }
                )

    if not candidates:
        return None
    return max(candidates, key=lambda x: x["ev"])


def format_brief_for_ai(result: dict[str, Any]) -> str:
    """Format a compact Chinese quantitative summary for injection into AI prompts / emails."""
    m = result["match"]
    probs = result["probs"]
    lines = [f"[量化底模:{result['model_mode']}] {m['league']} {m['home']} vs {m['away']}"]

    b = probs.get("blended_1x2")
    f = probs.get("fundamental_1x2")
    s = probs.get("sharp_1x2")
    lines.append(f"  概率来源：{result.get('source_label', '未知')}。同源反演不能重复验证。")
    if b:
        lines.append(f"  模型1X2: 主{b['home']*100:.1f}% 平{b['draw']*100:.1f}% 客{b['away']*100:.1f}%")
    if f and s:
        lines.append(
            f"  底模vs市场基准: 主{f['home']*100:.1f}%/{s['home']*100:.1f}% | 客{f['away']*100:.1f}%/{s['away']*100:.1f}%"
        )
    if result.get("goals"):
        g = result["goals"]
        ou = g["over_under"]
        btts_str = f" | 双方进球 {g['btts_prob']*100:.1f}%" if g.get("btts_prob") is not None else ""
        lines.append(
            f"  预期进球: {g['lambda_home']:.2f} - {g['lambda_away']:.2f} (总{g['expected_total']:.2f} | 大{ou['total_line']}球 {ou['over_prob']*100:.1f}%{btts_str})"
        )
        rs = g.get("recommended_scores") or {}
        if rs.get("picks"):
            p_str = " / ".join(f"{x['score']}({x['prob']*100:.1f}%)" for x in rs["picks"])
            lines.append(f"  条件推演比分[{rs.get('regime', '')}]: {p_str}")
        ta = g.get("totals_analysis") or {}
        if ta:
            md = ta.get("model_distribution") or {}
            curve = md.get("ou_curve") or {}
            c_parts = [f"大{k}球{curve[k]['over_prob']*100:.0f}%" for k in ("1.5", "2.5", "3.5") if k in curve]
            top_b = " / ".join(f"{x['bucket']}{x['prob']*100:.0f}%" for x in (ta.get("top_model_buckets") or [])[:3])
            ls_tag = f" λ3={ta['lam_shared']:.2f}" if (ta.get("lam_shared") or 0) > 0 else ""
            disp_tag = f" 离散D={md['dispersion']:.2f}" if md.get("dispersion") else ""
            ta_line = f"  总进球/大小球模型: {' · '.join(c_parts)} | 高概率档 {top_b}{ls_tag}{disp_tag}"
            pm_c = [x for x in (ta.get("pm_totals_curve") or []) if x.get("vol", 0) >= 1000]
            if pm_c:
                pm_s = " / ".join(f"大{x['line']:g}球PM={x['pm_over']*100:.0f}%(${x['vol']:,.0f})" for x in pm_c[:2])
                ta_line += f" | {pm_s}"
            lines.append(ta_line)
            if ta.get("top_value_jqs"):
                v_str = " / ".join(f"{x['bucket']}@{x['odds']:.2f}(模型{x['model_prob']*100:.0f}% EV{x['ev']*100:+.1f}%)" for x in ta["top_value_jqs"])
                lines.append(f"  竞彩总球下单EV参考: {v_str}")
            extra_t: list[str] = []
            tempo_info = ta.get("tempo") or {}
            if tempo_info.get("notes"):
                extra_t.append("节奏:" + "；".join(tempo_info["notes"][:2]))
            if (ta.get("weather_goal_mult") or 1.0) < 0.99:
                extra_t.append(f"天气衰减×{ta['weather_goal_mult']:.2f}")
            if (ta.get("ou_lean") or {}).get("text"):
                extra_t.append(f"大小轨迹:{ta['ou_lean']['text']}")
            if (ta.get("bf_ou_flow") or {}).get("summary_text"):
                extra_t.append(f"BF大小大单:{ta['bf_ou_flow']['summary_text']}")
            if ta.get("warnings"):
                extra_t.append("；".join(ta["warnings"]))
            if extra_t:
                lines.append("  大小球微观与节奏: " + " | ".join(extra_t))
        if g.get("asian_handicap"):
            ah = g["asian_handicap"]
            fair_str = (
                f" 公平赔率{ah['home_fair_odds']:.2f}/{ah['away_fair_odds']:.2f}"
                if ah.get("home_fair_odds") and ah.get("away_fair_odds")
                else ""
            )
            if ah.get("home_half_win_prob") or ah.get("home_half_loss_prob"):
                lines.append(
                    f"  亚盘({ah['home_handicap']:+g}): 全赢{ah['home_full_win_prob']*100:.1f}% 半赢{ah['home_half_win_prob']*100:.1f}% 半输{ah['home_half_loss_prob']*100:.1f}% 全输{ah['home_full_loss_prob']*100:.1f}%{fair_str}"
                )
            else:
                lines.append(
                    f"  亚盘({ah['home_handicap']:+g}): 主赢{ah['home_win_prob']*100:.1f}% 走水{ah['push_prob']*100:.1f}% 客赢{ah['away_win_prob']*100:.1f}%{fair_str}"
                )
    coh = result.get("coherence") or {}
    if coh.get("profile") or coh.get("warnings"):
        parts = [p for p in [coh.get("profile"), "；".join(coh.get("warnings") or [])] if p]
        lines.append(f"  盘口结构与相容性: {' | '.join(parts)}")
    ev_info = result.get("evidence") or {}
    if ev_info.get("grade"):
        miss = f"（{'/'.join(ev_info['missing'][:3])}）" if ev_info.get("missing") else ""
        lines.append(f"  证据等级: {ev_info['grade']}级-{ev_info.get('label', '')}{miss}")
    nb = result.get("no_bet_gate") or {}
    if nb.get("triggered"):
        lines.append(f"  No-Bet放弃门控: {nb.get('action', '放弃/仅观察')}（{'；'.join(nb.get('reasons') or [])}）")
    if result.get("best_value_bet"):
        vb = result["best_value_bet"]
        sup = " [No-Bet已抑制仓位]" if vb.get("suppressed_by_no_bet") else ""
        sh_tag = f", BM收缩×{vb['kelly_shrink']:.2f}" if (vb.get("kelly_shrink") is not None and vb["kelly_shrink"] < 0.95) else ""
        lines.append(f"  价值信号: {vb['market']} {vb['selection']} (EV={vb['ev']*100:+.1f}%, 建议仓位={vb['kelly']*100:.1f}%{sh_tag}){sup}")
    ctx_info = result.get("context") or {}
    q_extra: list[str] = []
    if ctx_info.get("shin_z") is not None and float(ctx_info["shin_z"]) >= 0.035:
        q_extra.append(f"Shin防内幕z={float(ctx_info['shin_z']):.3f}")
    if isinstance(ctx_info.get("ah_lean"), dict) and ctx_info["ah_lean"].get("text"):
        q_extra.append(f"亚盘真初:{ctx_info['ah_lean']['text']}")
    if ctx_info.get("pm_liq_weight") is not None and float(ctx_info["pm_liq_weight"]) < 0.70:
        q_extra.append(f"PM流动性权重={float(ctx_info['pm_liq_weight']):.2f}(薄盘谨慎)")
    if q_extra:
        lines.append("  机构微观与风控参数: " + " | ".join(q_extra))
    micro = result.get("microstructure") or {}
    if micro.get("highlights"):
        lines.append(f"  微观因子: {'；'.join(micro['highlights'])}")
    lu = ((result.get("context") or {}).get("lineup_injury")) or {}
    if lu.get("summary_note"):
        lines.append(f"  伤停与首发: {lu['summary_note']}")
    ua = result["upset_alert"]
    if ua["score"] >= 30:
        lines.append(f"  冷门预警[{ua['level']}/{ua['score']}分]: {'；'.join(ua['reasons'])}")
    return "\n".join(lines)
