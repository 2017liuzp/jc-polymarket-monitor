"""
Academic market-microstructure quantitative factors for football betting markets:
1. Kaunitz, Zhong & Kreiner (2017): Cross-market consensus outlier value factor.
2. Franck, Verbeek & Nuesch (2010): Betting-exchange vs. fixed-odds bookmaker price-discovery spread.
3. Cont et al. / Betfair LOB Microstructure: Limit-Order-Book imbalance (LOB OBI) & Active Big-Trade OFI.
"""

from __future__ import annotations

from typing import Any

from modeling.devig import devig_1x2

SIDE_CN = {"home": "主胜", "draw": "平局", "away": "客胜"}


def calc_kaunitz_factor(
    consensus_probs: dict[str, float] | None,
    jc_odds: tuple[float, float, float] | None = None,
    pm_probs: dict[str, float] | None = None,
    ev_threshold: float = 0.05,
) -> dict[str, Any] | None:
    """
    Kaunitz et al. (2017, arXiv:1710.02824):
    Identify cross-market outlier odds where target bookmaker (JC or Polymarket) offers
    >= ev_threshold (+5%) positive expected value relative to sharp consensus probability,
    within liquid odds range [1.35, 6.0].
    """
    if not consensus_probs:
        return None

    candidates: list[dict[str, Any]] = []
    if jc_odds and all(o and o > 1.0 for o in jc_odds):
        for side, odds in zip(("home", "draw", "away"), jc_odds):
            p = float(consensus_probs.get(side) or 0.0)
            if p <= 0:
                continue
            ev = p * odds - 1.0
            candidates.append(
                {
                    "market": "竞彩",
                    "side": side,
                    "odds": round(odds, 3),
                    "ev": round(ev, 4),
                    "is_signal": ev >= ev_threshold and 1.35 <= odds <= 6.0,
                }
            )

    if pm_probs:
        for side in ("home", "draw", "away"):
            p_pm = pm_probs.get(side)
            p_cons = consensus_probs.get(side)
            if p_pm and 0.05 < p_pm < 0.95 and p_cons:
                odds = 1.0 / p_pm
                ev = p_cons * odds - 1.0
                candidates.append(
                    {
                        "market": "PM",
                        "side": side,
                        "odds": round(odds, 3),
                        "ev": round(ev, 4),
                        "is_signal": ev >= ev_threshold and 1.35 <= odds <= 6.0,
                    }
                )

    if not candidates:
        return None
    best = max(candidates, key=lambda x: x["ev"])
    return best


def calc_exchange_bookie_spread(
    bf_prices: tuple[float, float, float] | None,
    bookie_probs: dict[str, float] | None,
    threshold: float = 0.025,
) -> dict[str, Any] | None:
    """
    Franck, Verbeek & Nuesch (2010, IJF):
    Compare order-driven Betting Exchange (Betfair/BFindex) devigged probabilities against
    quote-driven bookmaker consensus probabilities to detect exchange price-discovery leadership
    and bookmaker sentiment price-shading.
    """
    if not bf_prices or not bookie_probs or not all(p and p > 1.0 for p in bf_prices):
        return None

    exch_probs = devig_1x2(bf_prices[0], bf_prices[1], bf_prices[2], method="power")
    spreads = {
        side: round(exch_probs[side] - float(bookie_probs.get(side) or 0.0), 4)
        for side in ("home", "draw", "away")
    }
    lead_side = max(spreads, key=lambda s: spreads[s])
    fade_side = min(spreads, key=lambda s: spreads[s])

    signal = "neutral"
    note = ""
    if spreads[lead_side] >= threshold:
        signal = "exchange_leads"
        note = f"必发领先看涨{SIDE_CN[lead_side]}({spreads[lead_side]*100:+.1f}%)"
    elif spreads[fade_side] <= -threshold:
        signal = "exchange_fades"
        note = f"必发看淡{SIDE_CN[fade_side]}({spreads[fade_side]*100:+.1f}%)"

    return {
        "exchange_probs": {k: exch_probs[k] for k in ("home", "draw", "away")},
        "spreads": spreads,
        "lead_side": lead_side,
        "lead_diff": spreads[lead_side],
        "fade_side": fade_side,
        "fade_diff": spreads[fade_side],
        "signal": signal,
        "note": note,
    }


def calc_betfair_lob_imbalance(
    bf_sides: list[dict[str, Any]] | None,
    bf_big_trade_std: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any] | None:
    """
    Betfair Limit-Order-Book Imbalance (LOB OBI) & Active Big-Trade Order Flow Imbalance (OFI):
      LOB_OBI_i = (bid_vol_i - ask_vol_i) / (bid_vol_i + ask_vol_i)
      OFI_i     = (big_buy_i - big_sell_i) / (big_buy_i + big_sell_i)
    Positive = back/buy wall support; Negative = lay/sell pressure (fade/upset signal).
    """
    if not bf_sides:
        return None

    key_map = {"主": "home", "平": "draw", "客": "away"}
    lob_obi: dict[str, float] = {}
    ofi: dict[str, float] = {}

    for s in bf_sides:
        side = key_map.get(str(s.get("key") or ""))
        if not side:
            continue
        bv = float(s.get("bid_vol") or 0.0)
        av = float(s.get("ask_vol") or 0.0)
        if bv + av > 0:
            lob_obi[side] = round((bv - av) / (bv + av), 4)

    if bf_big_trade_std:
        for side in ("home", "draw", "away"):
            bt = bf_big_trade_std.get(side) or {}
            b = float(bt.get("buy") or 0.0)
            sl = float(bt.get("sell") or 0.0)
            if b + sl > 0:
                ofi[side] = round((b - sl) / (b + sl), 4)

    if not lob_obi and not ofi:
        return None

    # Composite pressure per side (weight active big-trade OFI 0.65, resting LOB OBI 0.35 when both exist)
    composite: dict[str, float] = {}
    for side in ("home", "draw", "away"):
        if side in lob_obi and side in ofi:
            composite[side] = round(0.35 * lob_obi[side] + 0.65 * ofi[side], 4)
        elif side in ofi:
            composite[side] = ofi[side]
        elif side in lob_obi:
            composite[side] = lob_obi[side]

    strongest_buy = max(composite, key=lambda s: composite[s]) if composite else None
    strongest_sell = min(composite, key=lambda s: composite[s]) if composite else None

    return {
        "lob_obi": lob_obi,
        "big_ofi": ofi,
        "composite": composite,
        "strongest_buy": strongest_buy,
        "strongest_buy_val": composite.get(strongest_buy) if strongest_buy else None,
        "strongest_sell": strongest_sell,
        "strongest_sell_val": composite.get(strongest_sell) if strongest_sell else None,
    }


def calc_betfair_liquidity_guard(
    bf_sides: list[dict[str, Any]] | None = None,
    bf_back: tuple[float, float, float] | None = None,
    bf_lay: tuple[float, float, float] | None = None,
) -> dict[str, Any] | None:
    """
    Evaluate Betfair Exchange order-book liquidity and Back/Lay bid-ask spread.
    Wide spreads or thin depth indicate noisy/illiquid pricing where exchange signals
    should be down-weighted rather than treated as sharp institutional consensus.
    """
    spreads: dict[str, float] = {}
    total_depth = 0.0
    total_vol = 0.0
    key_map = {"主": "home", "平": "draw", "客": "away"}

    if bf_sides:
        for s in bf_sides:
            side = key_map.get(str(s.get("key") or ""))
            if not side:
                continue
            bp = s.get("bid_price") or s.get("price")
            ap = s.get("ask_price")
            bv = float(s.get("bid_vol") or 0.0)
            av = float(s.get("ask_vol") or 0.0)
            v = float(s.get("vol") or 0.0)
            total_depth += bv + av
            total_vol += v
            if bp and ap and float(bp) > 1.0 and float(ap) > 1.0:
                p_low = min(float(bp), float(ap))
                p_high = max(float(bp), float(ap))
                spreads[side] = round((p_high - p_low) / p_low, 4)

    if not spreads and bf_back and bf_lay:
        for side, bp, ap in zip(("home", "draw", "away"), bf_back, bf_lay):
            if bp and ap and bp > 1.0 and ap > 1.0:
                p_low = min(float(bp), float(ap))
                p_high = max(float(bp), float(ap))
                spreads[side] = round((p_high - p_low) / p_low, 4)

    if not spreads and total_depth <= 0 and total_vol <= 0:
        return None

    # Use minimum/median active spread across sides (favorite side usually has tightest spread)
    fav_spread = min(spreads.values()) if spreads else None
    max_spread = max(spreads.values()) if spreads else None

    reasons: list[str] = []
    if fav_spread is not None and fav_spread >= 0.06:
        reasons.append(f"买卖价差过宽({fav_spread*100:.1f}%)")
    if total_depth > 0 and total_depth < 3000 and total_vol < 30000:
        reasons.append(f"挂单深度薄(深度{total_depth:.0f}/量{total_vol:.0f})")

    is_thin = bool(reasons)
    return {
        "is_thin_market": is_thin,
        "fav_rel_spread": fav_spread,
        "max_rel_spread": max_spread,
        "total_depth": round(total_depth, 1),
        "total_vol": round(total_vol, 1),
        "reason": "，".join(reasons),
    }


def calc_betfair_commission_parity(
    bf_prices: tuple[float, float, float] | None,
    euro_odds: tuple[float, float, float] | None,
    commission: float = 0.05,
) -> dict[str, Any] | None:
    """
    Betfair commission-adjusted odds parity check (PDF Ch 5.3.5):
    Net Betfair odds = 1 + (bf_price - 1) * (1 - commission).
    - If net_odds <= euro_odds (especially on a side with odds in [1.35, 2.80]),
      exchange buyers accept worse net payout than bookmakers -> strong true-hot conviction ("必发扣佣倒挂").
    - If net_odds >= euro_odds * 1.035, exchange sellers lay generously above bookies -> lay pressure ("必发高水抛压").
    """
    if (
        not bf_prices
        or not euro_odds
        or not all(p and p > 1.0 for p in bf_prices)
        or not all(o and o > 1.0 for o in euro_odds)
    ):
        return None

    details: dict[str, dict[str, float | bool]] = {}
    true_hot_sides: list[str] = []
    lay_pressure_sides: list[str] = []

    for side, bf_p, eu_o in zip(("home", "draw", "away"), bf_prices, euro_odds):
        net_p = 1.0 + (float(bf_p) - 1.0) * (1.0 - commission)
        rel_diff = (net_p - float(eu_o)) / float(eu_o)
        # True inversion requires raw Betfair price itself to be <= 99% of bookmaker odds,
        # avoiding false positives where bf_p >= euro_odds only appears lower after subtracting 5% commission.
        is_true_hot = float(bf_p) <= float(eu_o) * 0.99 and 1.35 <= float(bf_p) <= 2.80
        is_lay_pressure = rel_diff >= 0.035 and float(bf_p) <= 3.50
        details[side] = {
            "bf_price": round(float(bf_p), 3),
            "net_price": round(net_p, 3),
            "euro_odds": round(float(eu_o), 3),
            "rel_diff": round(rel_diff, 4),
            "is_true_hot": is_true_hot,
            "is_lay_pressure": is_lay_pressure,
        }
        if is_true_hot:
            true_hot_sides.append(side)
        if is_lay_pressure:
            lay_pressure_sides.append(side)

    return {
        "commission": commission,
        "details": details,
        "true_hot_sides": true_hot_sides,
        "lay_pressure_sides": lay_pressure_sides,
    }


def detect_betfair_turnover_signals(
    bf_big_trade_std: dict[str, dict[str, Any]] | None,
    bf_prices: tuple[float, float, float] | None = None,
    sharp_1x2: dict[str, float] | None = None,
) -> list[str]:
    """
    Classify Betfair turnover (换手) & two-way buying patterns (PDF Ch 3 & Ch 4.2):
    - Draw turnover -> likely scoring draw (有进球平局)
    - Favorite low-odds turnover (1.45~1.65) -> win likely, handicap cover uncertain (防小胜难穿盘)
    - Favorite ultra-low turnover (<=1.35) -> must-win but slow start / cautious on deep cover
    - Underdog high-odds turnover (>=3.40) -> negates outright big upset, supports underdog goal / draw
    - Two-way major buying (home & away both have strong buys) -> BTTS / Over signal (双向进球能力)
    """
    if not bf_big_trade_std:
        return []

    signals: list[str] = []
    price_map: dict[str, float | None] = {
        "home": float(bf_prices[0]) if bf_prices and bf_prices[0] and bf_prices[0] > 1.0 else None,
        "draw": float(bf_prices[1]) if bf_prices and bf_prices[1] and bf_prices[1] > 1.0 else None,
        "away": float(bf_prices[2]) if bf_prices and bf_prices[2] and bf_prices[2] > 1.0 else None,
    }
    fav_side = None
    if sharp_1x2:
        fav_side = "home" if sharp_1x2.get("home", 0.0) >= sharp_1x2.get("away", 0.0) else "away"
    elif price_map["home"] and price_map["away"]:
        fav_side = "home" if price_map["home"] <= price_map["away"] else "away"

    for side in ("home", "draw", "away"):
        bt = bf_big_trade_std.get(side) or {}
        t_amt = int(bt.get("turnover") or 0)
        if t_amt < 15000:
            continue
        t_prices = [float(p) for p in (bt.get("turnover_prices") or []) if p and float(p) > 1.0]
        ref_p = (sum(t_prices) / len(t_prices)) if t_prices else price_map.get(side)
        if side == "draw":
            signals.append(f"平局换手${t_amt/1000:.0f}k(防有进球平局)")
        elif side == fav_side and ref_p is not None:
            if ref_p <= 1.35:
                signals.append(f"上盘超低位换手@{ref_p:.2f}(强队必胜但慎追深穿)")
            elif 1.45 <= ref_p <= 1.65:
                signals.append(f"上盘低位换手@{ref_p:.2f}(防一球小胜难穿盘)")
        elif side != fav_side and ref_p is not None and ref_p >= 3.40:
            signals.append(f"下盘高位换手@{ref_p:.2f}(否定爆大冷/防进球或平局)")

    # Two-way major buying (home & away both have meaningful active buys)
    h_buy = int((bf_big_trade_std.get("home") or {}).get("buy") or 0)
    a_buy = int((bf_big_trade_std.get("away") or {}).get("buy") or 0)
    if h_buy >= 15000 and a_buy >= 15000:
        signals.append(f"主客双向买单(${h_buy/1000:.0f}k/${a_buy/1000:.0f}k,利好双向进球/大球)")

    return signals


def calc_sharp_vs_soft_divergence(
    pin_odds: tuple[float, float, float] | None,
    soft_odds: tuple[float, float, float] | None,
    ah_water_split: float | None = None,
    threshold: float = 0.025,
) -> dict[str, Any] | None:
    """
    P2 Leader/Follower Signal: compare Sharp bookmaker (Pinnacle) vs Soft/Retail books (Bet365/WH/Unibet).
    - If Pinnacle implies >= threshold higher prob than Soft books -> 'sharp_leads' (尖庄领动)
    - If Soft books imply >= threshold higher prob than Pinnacle -> 'soft_overheated' (散户庄偏热/平博未跟)
    - If Pinnacle vs Soft AH water gap on same line >= 0.08 -> explicit water split warning.
    """
    has_1x2 = (
        pin_odds
        and soft_odds
        and all(p and p > 1.0 for p in pin_odds)
        and all(o and o > 1.0 for o in soft_odds)
    )
    if not has_1x2 and (ah_water_split is None or abs(float(ah_water_split)) < 0.08):
        return None

    diffs: dict[str, float] = {}
    lead_side = None
    hot_side = None
    signal = "neutral"
    notes: list[str] = []

    if has_1x2 and pin_odds and soft_odds:
        p_pin = devig_1x2(pin_odds[0], pin_odds[1], pin_odds[2], method="shin")
        p_soft = devig_1x2(soft_odds[0], soft_odds[1], soft_odds[2], method="shin")
        diffs = {s: round(p_pin[s] - p_soft[s], 4) for s in ("home", "draw", "away")}
        lead_side = max(diffs, key=lambda s: diffs[s])
        hot_side = min(diffs, key=lambda s: diffs[s])
        lead_val = diffs[lead_side]
        hot_val = diffs[hot_side]
        if hot_val <= -threshold and abs(hot_val) >= lead_val:
            signal = "soft_overheated"
            notes.append(f"散户庄偏热(欧盘压低{SIDE_CN[hot_side]}但平博未跟{hot_val*100:.1f}%)")
        elif lead_val >= threshold:
            signal = "sharp_leads"
            notes.append(f"尖庄领动(平博领先欧盘看涨{SIDE_CN[lead_side]}+{lead_val*100:.1f}%)")

    if ah_water_split is not None and abs(float(ah_water_split)) >= 0.08:
        ws = float(ah_water_split)
        if ws <= -0.08:
            notes.append(f"亚盘水差(平博低水{ws:+.2f}挺主)")
        else:
            notes.append(f"亚盘水差(平博高水{ws:+.2f}挺客)")

    if not notes and not diffs:
        return None

    return {
        "diffs": diffs,
        "lead_side": lead_side,
        "hot_side": hot_side,
        "hot_diff": diffs.get(hot_side) if hot_side else None,
        "ah_water_split": round(float(ah_water_split), 3) if ah_water_split is not None else None,
        "signal": signal,
        "note": "；".join(notes),
    }


def evaluate_microstructure_factors(
    sharp_1x2: dict[str, float] | None,
    jc_odds: tuple[float, float, float] | None = None,
    pm_probs: dict[str, float] | None = None,
    bf_prices: tuple[float, float, float] | None = None,
    bf_sides: list[dict[str, Any]] | None = None,
    bf_big_trade_std: dict[str, dict[str, Any]] | None = None,
    bf_lay_prices: tuple[float, float, float] | None = None,
    euro_odds: tuple[float, float, float] | None = None,
    soft_odds: tuple[float, float, float] | None = None,
    ah_water_split: float | None = None,
    bf_net_loss_ratio: float | None = None,
) -> dict[str, Any]:
    """Compute all microstructure factors, liquidity guard, commission parity, turnover, and sharp-vs-soft divergence."""
    kaunitz = calc_kaunitz_factor(sharp_1x2, jc_odds=jc_odds, pm_probs=pm_probs)
    franck = calc_exchange_bookie_spread(bf_prices, sharp_1x2)
    lob = calc_betfair_lob_imbalance(bf_sides, bf_big_trade_std)
    liq_guard = calc_betfair_liquidity_guard(bf_sides=bf_sides, bf_back=bf_prices, bf_lay=bf_lay_prices)
    parity = calc_betfair_commission_parity(bf_prices, euro_odds)
    turnover_signals = detect_betfair_turnover_signals(bf_big_trade_std, bf_prices=bf_prices, sharp_1x2=sharp_1x2)
    sharp_soft = calc_sharp_vs_soft_divergence(euro_odds, soft_odds, ah_water_split=ah_water_split)
    is_thin = bool(liq_guard and liq_guard.get("is_thin_market"))

    nlr_val = float(bf_net_loss_ratio) if bf_net_loss_ratio is not None else None
    if parity and nlr_val is not None and nlr_val >= 0.20 and parity.get("true_hot_sides"):
        # Suppress "true hot" label when Betfair bookmaker net-loss ratio is already in >=20% upset alert zone
        parity = dict(parity, true_hot_sides=[], suppressed_by_net_loss=True)

    highlights: list[str] = []
    if kaunitz and kaunitz.get("is_signal"):
        highlights.append(
            f"Kaunitz跨市错价:{kaunitz['market']}{SIDE_CN[kaunitz['side']]}({kaunitz['ev']*100:+.1f}%)"
        )
    if sharp_soft and sharp_soft.get("note"):
        highlights.append(sharp_soft["note"])
    if nlr_val is not None:
        if nlr_val >= 0.20:
            highlights.append(f"必发庄家净亏占比{nlr_val*100:.1f}%(≥20%下盘警报)")
        elif nlr_val >= 0.10:
            highlights.append(f"必发庄家净亏占比{nlr_val*100:.1f}%(10%~20%观察区)")
    if is_thin and liq_guard:
        highlights.append(f"必发低流动性降权({liq_guard['reason']})")
    else:
        if franck and franck.get("note"):
            highlights.append(f"Franck价差:{franck['note']}")
        if parity:
            for side in parity.get("true_hot_sides") or []:
                d = parity["details"][side]
                highlights.append(f"必发真倒挂真热:{SIDE_CN[side]}(必发{d['bf_price']:.2f}<欧{d['euro_odds']:.2f})")
            for side in parity.get("lay_pressure_sides") or []:
                d = parity["details"][side]
                highlights.append(f"必发高水抛压:{SIDE_CN[side]}(净{d['net_price']:.2f}>欧{d['euro_odds']:.2f})")
        if lob:
            sb, sbv = lob.get("strongest_buy"), lob.get("strongest_buy_val")
            ss, ssv = lob.get("strongest_sell"), lob.get("strongest_sell_val")
            if ssv is not None and ssv <= -0.35 and ss:
                highlights.append(f"LOB卖压:{SIDE_CN[ss]}({ssv:+.2f})")
            elif sbv is not None and sbv >= 0.35 and sb:
                highlights.append(f"LOB买墙:{SIDE_CN[sb]}({sbv:+.2f})")
        highlights.extend(turnover_signals)

    return {
        "kaunitz": kaunitz,
        "franck_spread": franck,
        "betfair_lob": lob,
        "liquidity_guard": liq_guard,
        "commission_parity": parity,
        "turnover_signals": turnover_signals,
        "sharp_soft_divergence": sharp_soft,
        "bf_net_loss_ratio": round(float(bf_net_loss_ratio), 4) if bf_net_loss_ratio is not None else None,
        "highlights": highlights,
    }
