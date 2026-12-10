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


def evaluate_microstructure_factors(
    sharp_1x2: dict[str, float] | None,
    jc_odds: tuple[float, float, float] | None = None,
    pm_probs: dict[str, float] | None = None,
    bf_prices: tuple[float, float, float] | None = None,
    bf_sides: list[dict[str, Any]] | None = None,
    bf_big_trade_std: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    """Compute all 3 paper-backed microstructure factors and return a compact summary."""
    kaunitz = calc_kaunitz_factor(sharp_1x2, jc_odds=jc_odds, pm_probs=pm_probs)
    franck = calc_exchange_bookie_spread(bf_prices, sharp_1x2)
    lob = calc_betfair_lob_imbalance(bf_sides, bf_big_trade_std)

    highlights: list[str] = []
    if kaunitz and kaunitz.get("is_signal"):
        highlights.append(
            f"Kaunitz跨市错价:{kaunitz['market']}{SIDE_CN[kaunitz['side']]}({kaunitz['ev']*100:+.1f}%)"
        )
    if franck and franck.get("note"):
        highlights.append(f"Franck价差:{franck['note']}")
    if lob:
        sb, sbv = lob.get("strongest_buy"), lob.get("strongest_buy_val")
        ss, ssv = lob.get("strongest_sell"), lob.get("strongest_sell_val")
        if ssv is not None and ssv <= -0.35 and ss:
            highlights.append(f"LOB卖压:{SIDE_CN[ss]}({ssv:+.2f})")
        elif sbv is not None and sbv >= 0.35 and sb:
            highlights.append(f"LOB买墙:{SIDE_CN[sb]}({sbv:+.2f})")

    return {
        "kaunitz": kaunitz,
        "franck_spread": franck,
        "betfair_lob": lob,
        "highlights": highlights,
    }
