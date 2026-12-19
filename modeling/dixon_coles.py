"""Time-decayed xG-Dixon-Coles goal distribution base model (pure Python stdlib)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence


def _poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0.0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def dixon_coles_tau(x: int, y: int, lam_h: float, lam_a: float, rho: float) -> float:
    """Dixon-Coles (1997) low-score correlation adjustment factor."""
    if x == 0 and y == 0:
        return max(0.01, 1.0 - lam_h * lam_a * rho)
    if x == 0 and y == 1:
        return max(0.01, 1.0 + lam_h * rho)
    if x == 1 and y == 0:
        return max(0.01, 1.0 + lam_a * rho)
    if x == 1 and y == 1:
        return max(0.01, 1.0 - rho)
    return 1.0


def build_score_matrix(
    lam_home: float,
    lam_away: float,
    rho: float = -0.06,
    max_goals: int = 8,
) -> list[list[float]]:
    """Build normalized (max_goals+1)x(max_goals+1) joint scoreline probability matrix."""
    lh = max(0.05, min(float(lam_home), 6.0))
    la = max(0.05, min(float(lam_away), 6.0))
    r = max(-0.20, min(float(rho), 0.15))

    ph = [_poisson_pmf(i, lh) for i in range(max_goals + 1)]
    pa = [_poisson_pmf(j, la) for j in range(max_goals + 1)]

    matrix: list[list[float]] = []
    total = 0.0
    for i in range(max_goals + 1):
        row = []
        for j in range(max_goals + 1):
            p = ph[i] * pa[j] * dixon_coles_tau(i, j, lh, la, r)
            row.append(p)
            total += p
        matrix.append(row)

    if total > 0:
        inv = 1.0 / total
        for i in range(max_goals + 1):
            for j in range(max_goals + 1):
                matrix[i][j] *= inv
    return matrix


def derive_1x2_from_matrix(matrix: Sequence[Sequence[float]]) -> dict[str, float]:
    """Derive 1X2 probabilities from joint scoreline matrix."""
    p_h = p_d = p_a = 0.0
    n = len(matrix)
    for i in range(n):
        for j in range(len(matrix[i])):
            p = matrix[i][j]
            if i > j:
                p_h += p
            elif i == j:
                p_d += p
            else:
                p_a += p
    return {"home": round(p_h, 6), "draw": round(p_d, 6), "away": round(p_a, 6)}


def derive_btts_from_matrix(matrix: Sequence[Sequence[float]]) -> float:
    """Derive Both Teams To Score (BTTS) probability from joint scoreline matrix."""
    p_btts = 0.0
    for i in range(1, len(matrix)):
        row = matrix[i]
        for j in range(1, len(row)):
            p_btts += row[j]
    return round(p_btts, 6)


def _eval_single_handicap(
    matrix: Sequence[Sequence[float]],
    line: float,
) -> tuple[float, float, float]:
    """Evaluate (win_prob, push_prob, loss_prob) for a whole or half-ball handicap from home side."""
    w = push = l = 0.0
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            diff = (i - j) + line
            if diff > 1e-9:
                w += p
            elif abs(diff) <= 1e-9:
                push += p
            else:
                l += p
    return w, push, l


def _eval_five_state_handicap(
    matrix: Sequence[Sequence[float]],
    home_handicap: float,
) -> tuple[float, float, float, float, float]:
    """Return exact (full_win, half_win, exact_push, half_loss, full_loss) for home side."""
    frac = abs(home_handicap * 4.0) % 2.0
    is_quarter = abs(frac - 1.0) < 1e-6
    if not is_quarter:
        w, p, l = _eval_single_handicap(matrix, home_handicap)
        return w, 0.0, p, 0.0, l
    fw = hw = push = hl = fl = 0.0
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            margin = (i - j) + home_handicap
            if margin > 0.25 + 1e-9:
                fw += p
            elif abs(margin - 0.25) <= 1e-9:
                hw += p
            elif abs(margin) <= 1e-9:
                push += p
            elif abs(margin + 0.25) <= 1e-9:
                hl += p
            else:
                fl += p
    return fw, hw, push, hl, fl


def derive_asian_handicap_from_matrix(
    matrix: Sequence[Sequence[float]],
    home_handicap: float,
    home_odds: float | None = None,
    away_odds: float | None = None,
) -> dict[str, float]:
    """
    Derive exact Asian Handicap probabilities (including quarter-ball splits like -0.25, +0.75)
    and expected value if odds are supplied.
    """
    fw, hw, exact_push, hl, fl = _eval_five_state_handicap(matrix, home_handicap)
    h_win = fw + 0.5 * hw
    a_win = fl + 0.5 * hl
    push = exact_push + 0.5 * (hw + hl)

    non_push = max(1e-9, h_win + a_win)
    res: dict[str, float] = {
        "home_handicap": home_handicap,
        "home_win_prob": round(h_win, 6),
        "push_prob": round(push, 6),
        "away_win_prob": round(a_win, 6),
        "home_full_win_prob": round(fw, 6),
        "home_half_win_prob": round(hw, 6),
        "home_exact_push_prob": round(exact_push, 6),
        "home_half_loss_prob": round(hl, 6),
        "home_full_loss_prob": round(fl, 6),
        "home_ex_push_prob": round(h_win / non_push, 6),
        "away_ex_push_prob": round(a_win / non_push, 6),
        # Exact 5-state Asian settlement fair odds: O_fair = 1 + (P_L + 0.5*P_HL) / (P_W + 0.5*P_HW)
        "home_fair_odds": round(1.0 + a_win / max(h_win, 1e-9), 4),
        "away_fair_odds": round(1.0 + h_win / max(a_win, 1e-9), 4),
    }
    if home_odds and home_odds > 1.0:
        # Exact 5-state expected return per 1 unit staked
        res["home_ev"] = round(h_win * (home_odds - 1.0) - a_win, 4)
    if away_odds and away_odds > 1.0:
        res["away_ev"] = round(a_win * (away_odds - 1.0) - h_win, 4)
    return res


def _eval_single_total(
    matrix: Sequence[Sequence[float]],
    line: float,
) -> tuple[float, float, float]:
    ov = push = un = 0.0
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            tot = i + j
            if tot > line + 1e-9:
                ov += p
            elif abs(tot - line) <= 1e-9:
                push += p
            else:
                un += p
    return ov, push, un


def _eval_five_state_total(
    matrix: Sequence[Sequence[float]],
    total_line: float,
) -> tuple[float, float, float, float, float]:
    """Return exact (full_win, half_win, exact_push, half_loss, full_loss) for Over side."""
    frac = abs(total_line * 4.0) % 2.0
    is_quarter = abs(frac - 1.0) < 1e-6
    if not is_quarter:
        ov, p, un = _eval_single_total(matrix, total_line)
        return ov, 0.0, p, 0.0, un
    fw = hw = push = hl = fl = 0.0
    for i, row in enumerate(matrix):
        for j, p in enumerate(row):
            margin = (i + j) - total_line
            if margin > 0.25 + 1e-9:
                fw += p
            elif abs(margin - 0.25) <= 1e-9:
                hw += p
            elif abs(margin) <= 1e-9:
                push += p
            elif abs(margin + 0.25) <= 1e-9:
                hl += p
            else:
                fl += p
    return fw, hw, push, hl, fl


def derive_over_under_from_matrix(
    matrix: Sequence[Sequence[float]],
    total_line: float = 2.5,
    over_odds: float | None = None,
    under_odds: float | None = None,
) -> dict[str, float]:
    """Derive exact Over/Under probabilities (supports quarter lines like 2.25, 2.75)."""
    fw, hw, exact_push, hl, fl = _eval_five_state_total(matrix, total_line)
    ov = fw + 0.5 * hw
    un = fl + 0.5 * hl
    push = exact_push + 0.5 * (hw + hl)

    non_push = max(1e-9, ov + un)
    res: dict[str, float] = {
        "total_line": total_line,
        "over_prob": round(ov, 6),
        "push_prob": round(push, 6),
        "under_prob": round(un, 6),
        "over_full_win_prob": round(fw, 6),
        "over_half_win_prob": round(hw, 6),
        "over_exact_push_prob": round(exact_push, 6),
        "over_half_loss_prob": round(hl, 6),
        "over_full_loss_prob": round(fl, 6),
        "over_ex_push_prob": round(ov / non_push, 6),
        "under_ex_push_prob": round(un / non_push, 6),
        # Exact 5-state Asian total fair odds accounting for push / half-win / half-loss
        "over_fair_odds": round(1.0 + un / max(ov, 1e-9), 4),
        "under_fair_odds": round(1.0 + ov / max(un, 1e-9), 4),
    }
    if over_odds and over_odds > 1.0:
        res["over_ev"] = round(ov * (over_odds - 1.0) - un, 4)
    if under_odds and under_odds > 1.0:
        res["under_ev"] = round(un * (under_odds - 1.0) - ov, 4)
    return res


@dataclass
class DixonColesModel:
    """Fitted time-decayed xG-Dixon-Coles parameters for a single league."""

    attack: dict[str, float]
    defense: dict[str, float]
    home_adv: float
    base_rate: float
    rho: float = -0.06
    fitted_matches: int = 0

    def expected_goals(self, home_key: str, away_key: str) -> tuple[float, float]:
        att_h = self.attack.get(home_key, 1.0)
        def_h = self.defense.get(home_key, 1.0)
        att_a = self.attack.get(away_key, 1.0)
        def_a = self.defense.get(away_key, 1.0)
        lam_h = max(0.15, self.base_rate * self.home_adv * att_h * def_a)
        lam_a = max(0.15, self.base_rate * att_a * def_h)
        return lam_h, lam_a

    def predict(
        self,
        home_key: str,
        away_key: str,
        lam_h_mult: float = 1.0,
        lam_a_mult: float = 1.0,
        handicap_line: float | None = None,
        handicap_odds: tuple[float, float] | None = None,
        total_line: float = 2.5,
        total_odds: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        lam_h, lam_a = self.expected_goals(home_key, away_key)
        lam_h = max(0.10, lam_h * lam_h_mult)
        lam_a = max(0.10, lam_a * lam_a_mult)
        mat = build_score_matrix(lam_h, lam_a, rho=self.rho)

        out: dict[str, Any] = {
            "lambda_home": round(lam_h, 4),
            "lambda_away": round(lam_a, 4),
            "expected_total": round(lam_h + lam_a, 4),
            "rho": round(self.rho, 4),
            "btts_prob": derive_btts_from_matrix(mat),
            "probs_1x2": derive_1x2_from_matrix(mat),
            "over_under": derive_over_under_from_matrix(
                mat,
                total_line=total_line,
                over_odds=total_odds[0] if total_odds else None,
                under_odds=total_odds[1] if total_odds else None,
            ),
        }
        if handicap_line is not None:
            out["asian_handicap"] = derive_asian_handicap_from_matrix(
                mat,
                home_handicap=handicap_line,
                home_odds=handicap_odds[0] if handicap_odds else None,
                away_odds=handicap_odds[1] if handicap_odds else None,
            )
        return out


def _parse_date(date_str: str) -> datetime | None:
    s = str(date_str or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def fit_dixon_coles_from_history(
    matches: Sequence[dict[str, Any]],
    xi: float = 0.0045,
    xg_weight: float = 0.65,
    shrinkage: float = 2.5,
    max_iter: int = 40,
    ref_date: datetime | None = None,
) -> DixonColesModel:
    """
    Fit time-decayed xG-Dixon-Coles attack/defense ratings using stabilized iterative MLE
    with Bayesian shrinkage toward league average (prevents small-sample blowup).
    """
    valid = []
    dates = []
    for m in matches:
        hk = m.get("home_key")
        ak = m.get("away_key")
        if not hk or not ak:
            continue
        hg = m.get("home_goals")
        ag = m.get("away_goals")
        hxg = m.get("home_npxg") if m.get("home_npxg") is not None else m.get("home_xg")
        axg = m.get("away_npxg") if m.get("away_npxg") is not None else m.get("away_xg")
        if hg is None and hxg is None:
            continue
        dt = _parse_date(m.get("match_date", ""))
        if ref_date and (not dt or dt.date() >= ref_date.date()):
            # Day-granularity historical feeds cannot establish order within a day.
            continue
        if dt:
            dates.append(dt)

        # Composite effective goals: blend xG (process) and actual goals (outcome)
        if hxg is not None and axg is not None and hg is not None and ag is not None:
            eff_h = xg_weight * float(hxg) + (1.0 - xg_weight) * float(hg)
            eff_a = xg_weight * float(axg) + (1.0 - xg_weight) * float(ag)
        elif hxg is not None and axg is not None:
            eff_h, eff_a = float(hxg), float(axg)
        else:
            eff_h, eff_a = float(hg or 0.0), float(ag or 0.0)

        valid.append((hk, ak, max(0.0, eff_h), max(0.0, eff_a), hg, ag, dt))

    if len(valid) < 10:
        return DixonColesModel(attack={}, defense={}, home_adv=1.18, base_rate=1.25, rho=-0.06, fitted_matches=len(valid))

    anchor = ref_date.replace(tzinfo=None) if ref_date else (max(dates) if dates else datetime.utcnow())
    weighted = []
    teams: set[str] = set()
    sum_w = sum_h = sum_a = 0.0
    for hk, ak, eh, ea, hg, ag, dt in valid:
        days = max(0.0, (anchor - dt).days) if dt else 30.0
        w = math.exp(-xi * days)
        weighted.append((hk, ak, eh, ea, hg, ag, w))
        teams.add(hk)
        teams.add(ak)
        sum_w += w
        sum_h += w * eh
        sum_a += w * ea

    base_rate = max(0.6, sum_a / max(sum_w, 1e-9))
    home_adv = max(0.95, min(1.50, (sum_h / max(sum_a, 1e-9))))

    attack = {t: 1.0 for t in teams}
    defense = {t: 1.0 for t in teams}

    # Stabilized Poisson MLE coordinate updates with Gamma(shrinkage, shrinkage) prior
    for _ in range(max_iter):
        num_att = {t: shrinkage * base_rate for t in teams}
        den_att = {t: shrinkage * base_rate for t in teams}
        num_def = {t: shrinkage * base_rate for t in teams}
        den_def = {t: shrinkage * base_rate for t in teams}

        for hk, ak, eh, ea, _hg, _ag, w in weighted:
            num_att[hk] += w * eh
            den_att[hk] += w * base_rate * home_adv * defense[ak]
            num_att[ak] += w * ea
            den_att[ak] += w * base_rate * defense[hk]

            num_def[hk] += w * ea
            den_def[hk] += w * base_rate * attack[ak]
            num_def[ak] += w * eh
            den_def[ak] += w * base_rate * home_adv * attack[hk]

        for t in teams:
            attack[t] = max(0.35, min(2.8, num_att[t] / max(den_att[t], 1e-9)))
            defense[t] = max(0.35, min(2.8, num_def[t] / max(den_def[t], 1e-9)))

        # Re-center mean attack/defense to 1.0 for identifiability
        mean_att = sum(attack.values()) / len(attack)
        mean_def = sum(defense.values()) / len(defense)
        for t in teams:
            attack[t] /= mean_att
            defense[t] /= mean_def

    # Estimate rho on actual integer scores via 1D grid search over [-0.15, 0.04]
    best_rho = -0.06
    best_ll = -1e18
    for step in range(-15, 5):
        cand_rho = step * 0.01
        ll = 0.0
        for hk, ak, _eh, _ea, hg, ag, w in weighted:
            if hg is None or ag is None:
                continue
            lh = max(0.10, base_rate * home_adv * attack[hk] * defense[ak])
            la = max(0.10, base_rate * attack[ak] * defense[hk])
            tau = dixon_coles_tau(int(hg), int(ag), lh, la, cand_rho)
            ll += w * math.log(max(tau, 1e-6))
        if ll > best_ll:
            best_ll = ll
            best_rho = cand_rho

    return DixonColesModel(
        attack=attack,
        defense=defense,
        home_adv=round(home_adv, 4),
        base_rate=round(base_rate, 4),
        rho=round(best_rho, 4),
        fitted_matches=len(weighted),
    )


def predict_from_summary_stats(
    home_stats: dict[str, Any],
    away_stats: dict[str, Any],
    league_avg_goals: float = 1.32,
    home_adv: float = 1.15,
    rho: float = -0.06,
    lam_h_mult: float = 1.0,
    lam_a_mult: float = 1.0,
    handicap_line: float | None = None,
    handicap_odds: tuple[float, float] | None = None,
    total_line: float = 2.5,
    total_odds: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """
    Fallback Dixon-Coles prediction when only team-level summary stats (e.g. FotMob / Understat table)
    are available rather than full match-by-match history.
    """
    avg = max(0.8, league_avg_goals)
    hf = home_stats.get("npxg_for") or home_stats.get("xg_for") or home_stats.get("goals_for") or avg
    ha = home_stats.get("npxg_against") or home_stats.get("xg_against") or home_stats.get("goals_against") or avg
    af = away_stats.get("npxg_for") or away_stats.get("xg_for") or away_stats.get("goals_for") or avg
    aa = away_stats.get("npxg_against") or away_stats.get("xg_against") or away_stats.get("goals_against") or avg

    # Sample-size-aware Empirical-Bayes shrinkage toward league average (prevents 2-5 game early-season extremes)
    n_h = float(home_stats.get("matches_played") or 12)
    n_a = float(away_stats.get("matches_played") or 12)
    w_h = min(0.78, max(0.20, n_h / (n_h + 6.0)))
    w_a = min(0.78, max(0.20, n_a / (n_a + 6.0)))
    att_h = w_h * (hf / avg) + (1.0 - w_h)
    def_h = w_h * (ha / avg) + (1.0 - w_h)
    att_a = w_a * (af / avg) + (1.0 - w_a)
    def_a = w_a * (aa / avg) + (1.0 - w_a)

    lam_h = max(0.15, avg * math.sqrt(home_adv) * att_h * def_a * lam_h_mult)
    lam_a = max(0.15, avg / math.sqrt(home_adv) * att_a * def_h * lam_a_mult)

    mat = build_score_matrix(lam_h, lam_a, rho=rho)
    out: dict[str, Any] = {
        "lambda_home": round(lam_h, 4),
        "lambda_away": round(lam_a, 4),
        "expected_total": round(lam_h + lam_a, 4),
        "rho": rho,
        "btts_prob": derive_btts_from_matrix(mat),
        "probs_1x2": derive_1x2_from_matrix(mat),
        "over_under": derive_over_under_from_matrix(
            mat,
            total_line=total_line,
            over_odds=total_odds[0] if total_odds else None,
            under_odds=total_odds[1] if total_odds else None,
        ),
    }
    if handicap_line is not None:
        out["asian_handicap"] = derive_asian_handicap_from_matrix(
            mat,
            home_handicap=handicap_line,
            home_odds=handicap_odds[0] if handicap_odds else None,
            away_odds=handicap_odds[1] if handicap_odds else None,
        )
    return out


def infer_lambdas_from_markets(
    sharp_1x2: dict[str, float] | None = None,
    handicap_line: float | None = None,
    handicap_odds: tuple[float, float] | None = None,
    total_line: float = 2.5,
    total_odds: tuple[float, float] | None = None,
    rho: float = -0.06,
) -> dict[str, Any] | None:
    """
    Invert market prices (AH + O/U, and/or 1X2) into market-implied (lambda_home, lambda_away)
    via fast coarse-to-fine 2D optimization on a Dixon-Coles scoreline matrix.

    Note: For any Asian Handicap or Asian Total line (including quarter/whole lines),
    zero-EV fair odds satisfy 1 / O_fair = win_eff / (win_eff + loss_eff) == ex_push_prob.
    """
    from modeling.devig import devig_two_way

    has_1x2 = bool(
        sharp_1x2
        and sharp_1x2.get("home")
        and sharp_1x2.get("draw")
        and sharp_1x2.get("away")
    )

    ah_target: float | None = None
    if (
        handicap_line is not None
        and handicap_odds
        and handicap_odds[0] > 1.0
        and handicap_odds[1] > 1.0
    ):
        ah_target = devig_two_way(handicap_odds[0], handicap_odds[1], method="power")["side_a"]

    ou_target: float | None = None
    if total_odds and total_odds[0] > 1.0 and total_odds[1] > 1.0:
        ou_target = devig_two_way(total_odds[0], total_odds[1], method="power")["side_a"]

    # Need at least 1X2 (2 degrees of freedom) or both AH and OU to uniquely identify (lam_h, lam_a)
    if not has_1x2 and not (ah_target is not None and ou_target is not None):
        return None

    def _loss(lh: float, la: float) -> float:
        mat = build_score_matrix(lh, la, rho=rho, max_goals=7)
        err = 0.0
        if ah_target is not None:
            ah = derive_asian_handicap_from_matrix(mat, handicap_line)  # type: ignore[arg-type]
            d = ah["home_ex_push_prob"] - ah_target
            err += 2.0 * d * d
        if ou_target is not None:
            ou = derive_over_under_from_matrix(mat, total_line)
            d = ou["over_ex_push_prob"] - ou_target
            err += 2.0 * d * d
        if has_1x2 and sharp_1x2:
            p1 = derive_1x2_from_matrix(mat)
            w1 = 0.8 if (ah_target is not None and ou_target is not None) else 1.5
            err += w1 * (
                (p1["home"] - sharp_1x2["home"]) ** 2
                + (p1["draw"] - sharp_1x2["draw"]) ** 2
                + (p1["away"] - sharp_1x2["away"]) ** 2
            )
        return err

    # Stage 1: Coarse grid search over [0.25, 3.50] step 0.25
    best_lh, best_la = 1.35, 1.15
    best_err = 1e18
    grid = [0.25 + 0.25 * k for k in range(14)]
    for lh in grid:
        for la in grid:
            e = _loss(lh, la)
            if e < best_err:
                best_err = e
                best_lh, best_la = lh, la

    # Stage 2: Pattern search refinement down to ~0.008 resolution
    step = 0.14
    for _ in range(5):
        improved = True
        while improved:
            improved = False
            for dlh, dla in (
                (step, 0.0),
                (-step, 0.0),
                (0.0, step),
                (0.0, -step),
                (step, step),
                (step, -step),
                (-step, step),
                (-step, -step),
            ):
                nlh = max(0.10, min(5.0, best_lh + dlh))
                nla = max(0.10, min(5.0, best_la + dla))
                e = _loss(nlh, nla)
                if e + 1e-12 < best_err:
                    best_err = e
                    best_lh, best_la = nlh, nla
                    improved = True
        step *= 0.5

    mat = build_score_matrix(best_lh, best_la, rho=rho, max_goals=8)
    sources = []
    if has_1x2:
        sources.append("1X2")
    if ah_target is not None:
        sources.append("AH")
    if ou_target is not None:
        sources.append("OU")

    out: dict[str, Any] = {
        "lambda_home": round(best_lh, 4),
        "lambda_away": round(best_la, 4),
        "expected_total": round(best_lh + best_la, 4),
        "expected_diff": round(best_lh - best_la, 4),
        "rho": rho,
        "btts_prob": derive_btts_from_matrix(mat),
        "probs_1x2": derive_1x2_from_matrix(mat),
        "over_under": derive_over_under_from_matrix(
            mat,
            total_line=total_line,
            over_odds=total_odds[0] if total_odds else None,
            under_odds=total_odds[1] if total_odds else None,
        ),
        "fit_rmse": round(math.sqrt(best_err), 5),
        "sources": sources,
    }
    if handicap_line is not None:
        out["asian_handicap"] = derive_asian_handicap_from_matrix(
            mat,
            home_handicap=handicap_line,
            home_odds=handicap_odds[0] if handicap_odds else None,
            away_odds=handicap_odds[1] if handicap_odds else None,
        )
    return out


def diagnose_market_coherence(
    sharp_1x2: dict[str, float] | None,
    market_implied: dict[str, Any] | None,
    handicap_line: float | None = None,
    fund_goals: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Cross-check 1X2 x AH x O/U market structure:
    1. Classify AH x O/U match profile (e.g. deep handicap + low total -> narrow win / hard to cover).
    2. Detect three-market divergence between 1X2 and AH/OU implied probabilities.
    """
    profile = ""
    warnings: list[str] = []
    max_1x2_gap = 0.0

    exp_tot = None
    if market_implied:
        exp_tot = float(market_implied.get("expected_total") or 0.0)
    elif fund_goals:
        exp_tot = float(fund_goals.get("expected_total") or 0.0)

    # 1. AH x O/U Match Profile
    if handicap_line is not None and exp_tot and exp_tot > 0:
        abs_h = abs(handicap_line)
        if abs_h >= 1.0 and exp_tot <= 2.45:
            profile = "深让低总球(小胜难穿盘/防1-0,2-0)"
        elif abs_h >= 1.0 and exp_tot >= 2.85:
            profile = "深让高总球(大胜或对攻格局)"
        elif abs_h <= 0.25 and exp_tot >= 2.75:
            profile = "浅让高总球(开放对攻/防双方进球与大平)"
        elif abs_h <= 0.25 and exp_tot <= 2.35:
            profile = "浅让低总球(胶着小比分/防0-0,1-1)"
        elif exp_tot >= 2.90:
            profile = "高总球开放局"
        elif exp_tot <= 2.25:
            profile = "低总球防守局"

    # 2. 1X2 vs AH/OU market coherence check
    if sharp_1x2 and market_implied and "AH" in (market_implied.get("sources") or []):
        imp_1x2 = market_implied.get("probs_1x2") or {}
        gaps = {
            side: round(float(sharp_1x2.get(side, 0.0)) - float(imp_1x2.get(side, 0.0)), 4)
            for side in ("home", "draw", "away")
        }
        worst_side = max(gaps, key=lambda s: abs(gaps[s]))
        max_1x2_gap = abs(gaps[worst_side])
        if max_1x2_gap >= 0.04:
            side_cn = {"home": "主胜", "draw": "平局", "away": "客胜"}[worst_side]
            warnings.append(
                f"三市场背离:1X2与亚盘/大小球反推{side_cn}偏差{gaps[worst_side]*100:+.1f}%"
            )

    # 3. Fundamental vs Market-Implied total goals divergence
    if fund_goals and market_implied and "OU" in (market_implied.get("sources") or []):
        f_tot = float(fund_goals.get("expected_total") or 0.0)
        m_tot = float(market_implied.get("expected_total") or 0.0)
        if abs(f_tot - m_tot) >= 0.45:
            warnings.append(f"总球预期分歧:底模{f_tot:.2f}球 vs 市场反推{m_tot:.2f}球")

    return {
        "profile": profile,
        "max_1x2_gap": round(max_1x2_gap, 4),
        "has_divergence": bool(warnings),
        "warnings": warnings,
    }
