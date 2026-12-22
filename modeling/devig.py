"""Exact odds devigging (Power, Shin, Multiplicative), EV, Kelly sizing, and cross-market edge calculation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class DevigResult:
    probs: tuple[float, ...]
    overround: float
    method: str
    shin_z: float | None = None


def _validate_odds(odds: Sequence[float]) -> list[float]:
    vals = [float(o) for o in odds]
    if len(vals) < 2 or any(o <= 1.0 or not math.isfinite(o) for o in vals):
        raise ValueError(f"Invalid decimal odds: {odds}")
    return vals


def devig_multiplicative(odds: Sequence[float]) -> DevigResult:
    """Simple proportional normalization: p_i = (1/o_i) / sum(1/o_j)."""
    vals = _validate_odds(odds)
    raw = [1.0 / o for o in vals]
    s = sum(raw)
    return DevigResult(probs=tuple(p / s for p in raw), overround=s - 1.0, method="multiplicative")


def devig_power(odds: Sequence[float], tol: float = 1e-10, max_iter: int = 100) -> DevigResult:
    """Power devigging: find k > 0 such that sum((1/o_i)^k) = 1. Handles favorite-longshot bias well."""
    vals = _validate_odds(odds)
    raw = [1.0 / o for o in vals]
    s = sum(raw)
    if abs(s - 1.0) <= tol:
        return DevigResult(probs=tuple(raw), overround=s - 1.0, method="power")

    # If s > 1 (normal positive vig), k > 1 shrinks probabilities; if s < 1 (arb), 0 < k < 1.
    lo, hi = (1.0, 2.0) if s > 1.0 else (0.01, 1.0)
    if s > 1.0:
        while sum(p ** hi for p in raw) > 1.0 and hi < 100.0:
            hi *= 2.0
    else:
        while sum(p ** lo for p in raw) < 1.0 and lo > 1e-6:
            lo /= 2.0

    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        val = sum(p ** mid for p in raw)
        if abs(val - 1.0) <= tol:
            lo = hi = mid
            break
        if val > 1.0:
            lo = mid
        else:
            hi = mid

    k = 0.5 * (lo + hi)
    probs = [p ** k for p in raw]
    norm = sum(probs)
    return DevigResult(probs=tuple(p / norm for p in probs), overround=s - 1.0, method="power")


def devig_shin(odds: Sequence[float], tol: float = 1e-10, max_iter: int = 100) -> DevigResult:
    """Shin (1991/1993) devigging model accounting for insider trading fraction z."""
    vals = _validate_odds(odds)
    raw = [1.0 / o for o in vals]
    s = sum(raw)
    if s <= 1.0 + tol:
        return devig_multiplicative(vals)

    def _shin_probs(z: float) -> list[float]:
        out = []
        for q in raw:
            disc = z * z + 4.0 * (1.0 - z) * (q * q) / s
            p = (math.sqrt(max(disc, 0.0)) - z) / (2.0 * (1.0 - z))
            out.append(max(p, 0.0))
        return out

    lo, hi = 0.0, 0.9999
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        total = sum(_shin_probs(mid))
        if abs(total - 1.0) <= tol:
            lo = hi = mid
            break
        if total > 1.0:
            lo = mid
        else:
            hi = mid

    z = 0.5 * (lo + hi)
    probs = _shin_probs(z)
    norm = sum(probs)
    return DevigResult(probs=tuple(p / norm for p in probs), overround=s - 1.0, method="shin", shin_z=z)


def devig_1x2(
    home_odds: float,
    draw_odds: float,
    away_odds: float,
    method: str = "shin",
) -> dict[str, float]:
    """Devig a 3-way 1X2 market into fair probabilities (exposing Shin insider fraction z when method='shin')."""
    fn = {
        "shin": devig_shin,
        "power": devig_power,
        "multiplicative": devig_multiplicative,
    }.get(method.lower(), devig_shin)
    res = fn([home_odds, draw_odds, away_odds])
    out = {
        "home": round(res.probs[0], 6),
        "draw": round(res.probs[1], 6),
        "away": round(res.probs[2], 6),
        "overround": round(res.overround, 6),
    }
    if res.shin_z is not None:
        out["shin_z"] = round(res.shin_z, 5)
    return out


def devig_two_way(odds_a: float, odds_b: float, method: str = "power") -> dict[str, float]:
    """Devig a 2-way market (Asian Handicap or Over/Under)."""
    fn = devig_power if method.lower() == "power" else devig_multiplicative
    res = fn([odds_a, odds_b])
    return {
        "side_a": round(res.probs[0], 6),
        "side_b": round(res.probs[1], 6),
        "overround": round(res.overround, 6),
    }


def parse_asian_line_str(asian_text: str) -> dict[str, float | str] | None:
    """
    Parse Nowscore/monitor Asian handicap summary string, e.g.:
    '平博：主(+0.75) 1.93 | 客 2.00' or '皇冠：主(-0.5) 1.88 | 客 2.02'
    Returns dict with company, handicap (home perspective), home_odds, away_odds, and devigged probs.
    """
    if not asian_text:
        return None
    m = re.search(
        r"(?:(?P<company>[^：:\s]+)[：:])?\s*主\(\s*(?P<line>[+-]?\d+(?:\.\d+)?)\s*\)\s*(?P<ho>\d+(?:\.\d+)?)\s*\|\s*客\s*(?P<ao>\d+(?:\.\d+)?)",
        str(asian_text),
    )
    if not m:
        # Nowscore: positive means home gives goals. Water is Hong Kong format.
        ns = re.search(r"即\(\s*([+-]?)([0-9.]+)(?:/([0-9.]+))?\s*\|\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*\)", str(asian_text))
        if ns:
            sign, left, right, home, away = ns.groups()
            try:
                low, high = float(left), float(right or left)
            except ValueError:
                return None
            if (right and abs(low - high) != 0.5) or low % 0.25 or high % 0.25:
                return None
            line = (low + high) / 2 * (1 if sign == "-" else -1)
            return parse_asian_line_str(f"捷报：主({line:+g}) {1+float(home):.4f} | 客 {1+float(away):.4f}")
        return None
    ho = float(m.group("ho"))
    ao = float(m.group("ao"))
    if ho <= 1.0 or ao <= 1.0:
        return None
    dv = devig_two_way(ho, ao, method="power")
    return {
        "company": (m.group("company") or "").strip(),
        "home_handicap": float(m.group("line")),
        "home_odds": ho,
        "away_odds": ao,
        "home_fair_prob": dv["side_a"],
        "away_fair_prob": dv["side_b"],
        "overround": dv["overround"],
    }


def calc_ev(true_prob: float, decimal_odds: float) -> float:
    """Expected value per 1 unit staked: p * odds - 1."""
    if true_prob <= 0.0 or decimal_odds <= 1.0:
        return -1.0
    return true_prob * decimal_odds - 1.0


def calc_asian_fair_odds(
    p_win: float,
    p_half_win: float = 0.0,
    p_half_loss: float = 0.0,
    p_loss: float = 0.0,
) -> float | None:
    """
    Exact 5-state Asian settlement fair decimal odds (push cancels out):
    O_fair = 1 + (P_L + 0.5 * P_HL) / (P_W + 0.5 * P_HW)
    """
    eff_win = max(0.0, float(p_win)) + 0.5 * max(0.0, float(p_half_win))
    eff_loss = max(0.0, float(p_loss)) + 0.5 * max(0.0, float(p_half_loss))
    if eff_win <= 1e-12:
        return None
    return 1.0 + eff_loss / eff_win


def calc_asian_ev(
    decimal_odds: float,
    p_win: float,
    p_half_win: float = 0.0,
    p_half_loss: float = 0.0,
    p_loss: float = 0.0,
) -> float:
    """
    Exact 5-state Asian settlement EV per 1 unit staked:
    EV = P_W*(O - 1) + 0.5*P_HW*(O - 1) - 0.5*P_HL - P_L
    """
    if decimal_odds <= 1.0:
        return -1.0
    eff_win = max(0.0, float(p_win)) + 0.5 * max(0.0, float(p_half_win))
    eff_loss = max(0.0, float(p_loss)) + 0.5 * max(0.0, float(p_half_loss))
    return eff_win * (decimal_odds - 1.0) - eff_loss


def calc_kelly(
    true_prob: float,
    decimal_odds: float,
    fraction: float = 0.25,
    max_stake: float = 0.03,
) -> float:
    """Fractional Kelly stake capped at max_stake (returns 0.0 if EV <= 0)."""
    b = decimal_odds - 1.0
    if b <= 0.0 or true_prob <= 0.0 or true_prob >= 1.0:
        return 0.0
    q = 1.0 - true_prob
    full_kelly = (b * true_prob - q) / b
    if full_kelly <= 0.0:
        return 0.0
    return min(full_kelly * fraction, max_stake)


def calc_kelly_baker_mchale(
    true_prob: float,
    decimal_odds: float,
    prob_std: float = 0.0,
    fraction: float = 0.25,
    max_stake: float = 0.03,
) -> tuple[float, float]:
    """
    Baker & McHale (2013) parameter-uncertainty Kelly shrinkage:
      k = EV^2 / (EV^2 + (prob_std * odds)^2)
    Dynamically scales down stake when cross-book / model probability uncertainty is high.
    Returns (shrunk_stake, shrinkage_factor). Reduces identically to calc_kelly when prob_std <= 0.
    """
    base = calc_kelly(true_prob, decimal_odds, fraction=fraction, max_stake=max_stake)
    if base <= 0.0:
        return 0.0, 1.0
    std = max(0.0, float(prob_std or 0.0))
    if std <= 1e-9:
        return base, 1.0
    ev = calc_ev(true_prob, decimal_odds)
    if ev <= 0.0:
        return 0.0, 1.0
    noise = std * float(decimal_odds)
    shrink = (ev * ev) / (ev * ev + noise * noise)
    return min(base * shrink, max_stake), round(shrink, 4)


def pm_liquidity_weight(
    pm_vol: float,
    min_vol: float = 2000.0,
    full_vol: float = 50000.0,
) -> float:
    """
    Continuous log-liquidity confidence weight for prediction markets (2024-2026 arXiv findings):
    thin low-volume contracts carry wide spreads and statistical artifacts; weight rises smoothly
    from 0 below min_vol to 1.0 at full_vol.
    """
    v = float(pm_vol or 0.0)
    if v < min_vol or not math.isfinite(v):
        return 0.0
    denom = math.log1p(max(1.0, full_vol / 1000.0))
    if denom <= 0.0:
        return 1.0
    return round(min(1.0, max(0.0, math.log1p(v / 1000.0) / denom)), 4)


def calc_clv(entry_odds: float, closing_fair_prob: float) -> float:
    """Closing Line Value: (entry_odds * closing_fair_prob) - 1."""
    if entry_odds <= 1.0 or closing_fair_prob <= 0.0:
        return 0.0
    return entry_odds * closing_fair_prob - 1.0


def compare_cross_market_1x2(
    reference_probs: dict[str, float],
    jc_odds: tuple[float, float, float] | None = None,
    pm_probs: dict[str, float] | None = None,
    pm_asks: dict[str, float] | None = None,
    prob_std_map: dict[str, float] | None = None,
    pm_vol: float | None = None,
) -> dict[str, dict[str, float]]:
    """
    Compare a fair reference probability distribution (model or sharp devigged)
    against Jingcai (JC) odds and/or Polymarket implied probabilities.
    Applies Baker-McHale Kelly shrinkage when prob_std_map is supplied, and continuous
    log-liquidity weighting when pm_vol is supplied.
    """
    report: dict[str, dict[str, float]] = {}

    if jc_odds and all(o and o > 1.0 for o in jc_odds):
        jc_map = {"home": jc_odds[0], "draw": jc_odds[1], "away": jc_odds[2]}
        jc_ev: dict[str, float] = {}
        for side, odds in jc_map.items():
            p = reference_probs.get(side, 0.0)
            jc_ev[f"{side}_ev"] = round(calc_ev(p, odds), 4)
            std = float((prob_std_map or {}).get(side) or 0.0)
            stake, shrink = calc_kelly_baker_mchale(p, odds, prob_std=std)
            jc_ev[f"{side}_kelly"] = round(stake, 4)
            if std > 0.0 and stake > 0.0:
                jc_ev[f"{side}_kelly_shrink"] = shrink
        report["jc"] = jc_ev

    if pm_probs:
        pm_edge: dict[str, float] = {}
        liq_w = pm_liquidity_weight(pm_vol, min_vol=500.0) if (pm_vol is not None and pm_vol > 0) else 1.0
        if pm_vol is not None and pm_vol > 0:
            pm_edge["pm_liq_weight"] = liq_w
        for side in ("home", "draw", "away"):
            p_pm = pm_probs.get(side)
            p_ref = reference_probs.get(side)
            if p_pm and 0.01 < p_pm < 0.99 and p_ref is not None:
                pm_edge[f"{side}_theoretical_ev"] = round(p_ref / p_pm - 1, 4)
                pm_edge[f"{side}_prob_gap"] = round(p_ref - p_pm, 4)
                ask = (pm_asks or {}).get(side)
                if not ask or not 0 < ask < 1:
                    continue
                pm_odds = 1.0 / ask
                pm_edge[f"{side}_ask"] = ask
                pm_edge[f"{side}_ev"] = round(calc_ev(p_ref, pm_odds), 4)
                std = float((prob_std_map or {}).get(side) or 0.0)
                stake, shrink = calc_kelly_baker_mchale(p_ref, pm_odds, prob_std=std)
                stake *= liq_w
                pm_edge[f"{side}_kelly"] = round(stake, 4)
                if std > 0.0 and stake > 0.0:
                    pm_edge[f"{side}_kelly_shrink"] = shrink
        if pm_edge:
            report["polymarket"] = pm_edge

    return report
