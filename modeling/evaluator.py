"""Model verification & CLV (Closing Line Value) / Brier Score / Log-Loss evaluation module."""

from __future__ import annotations

import math
from typing import Any, Sequence

from modeling.devig import calc_clv, devig_1x2

RESULT_TO_SIDE = {
    "主胜": "home",
    "平局": "draw",
    "客胜": "away",
    "home": "home",
    "draw": "draw",
    "away": "away",
}


def brier_score_1x2(probs: dict[str, float], outcome: str) -> float | None:
    """Multi-class Brier score for 1X2 (lower is better; uniform 1/3 gives 0.6667)."""
    side = RESULT_TO_SIDE.get(str(outcome or "").strip())
    if not side or not probs:
        return None
    total = 0.0
    for k in ("home", "draw", "away"):
        y = 1.0 if k == side else 0.0
        p = float(probs.get(k, 1.0 / 3.0))
        total += (p - y) ** 2
    return round(total, 6)


def log_loss_1x2(probs: dict[str, float], outcome: str, eps: float = 1e-6) -> float | None:
    """Multi-class log loss for 1X2 (lower is better; uniform 1/3 gives 1.0986)."""
    side = RESULT_TO_SIDE.get(str(outcome or "").strip())
    if not side or not probs:
        return None
    p = max(eps, min(1.0 - eps, float(probs.get(side, 1.0 / 3.0))))
    return round(-math.log(p), 6)


def compute_calibration_bins(
    prob_outcome_pairs: Sequence[tuple[float, int]],
    edges: Sequence[float] = (0.0, 0.30, 0.50, 0.70, 1.01),
) -> list[dict[str, Any]]:
    """
    Group (predicted_prob, actual_outcome_0_or_1) into probability buckets and compare
    mean predicted probability vs empirical hit rate (Calibration check).
    """
    bins: list[dict[str, Any]] = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        bucket = [(p, y) for p, y in prob_outcome_pairs if lo <= p < hi]
        if not bucket:
            continue
        n = len(bucket)
        avg_p = sum(p for p, _ in bucket) / n
        emp_r = sum(y for _, y in bucket) / n
        hi_lbl = 100 if hi > 1.0 else int(round(hi * 100))
        bins.append(
            {
                "range": f"{int(round(lo * 100))}-{hi_lbl}%",
                "n": n,
                "pred_avg": round(avg_p, 4),
                "actual_rate": round(emp_r, 4),
                "gap": round(emp_r - avg_p, 4),
            }
        )
    return bins


def evaluate_settled_records(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """
    Evaluate settled match records for:
    - Sharp benchmark Brier Score & Log-Loss (from euro_h/euro_d/euro_a)
    - Model Brier Score & Log-Loss (when model_h/model_d/model_a are recorded)
    - Average CLV (Closing Line Value) on recorded value bets
    - Upset Alert hit rate (when upset_score >= 55)
    """
    sharp_briers: list[float] = []
    sharp_logs: list[float] = []
    model_briers: list[float] = []
    model_logs: list[float] = []
    clv_values: list[float] = []
    sharp_cal_pairs: list[tuple[float, int]] = []
    model_cal_pairs: list[tuple[float, int]] = []
    upset_high_total = 0
    upset_high_hits = 0

    for r in records:
        if str(r.get("status") or "").strip().lower() != "settled":
            continue
        res = str(r.get("result") or "").strip()
        if res not in RESULT_TO_SIDE:
            continue

        # 1. Sharp 1X2 benchmark
        sharp_probs = None
        try:
            eh, ed, ea = float(r.get("euro_h") or 0), float(r.get("euro_d") or 0), float(r.get("euro_a") or 0)
            if eh > 1.0 and ed > 1.0 and ea > 1.0:
                sharp_probs = devig_1x2(eh, ed, ea, method="shin")
                bs = brier_score_1x2(sharp_probs, res)
                ll = log_loss_1x2(sharp_probs, res)
                if bs is not None:
                    sharp_briers.append(bs)
                if ll is not None:
                    sharp_logs.append(ll)
                actual_side = RESULT_TO_SIDE[res]
                for side in ("home", "draw", "away"):
                    sharp_cal_pairs.append((sharp_probs[side], 1 if side == actual_side else 0))
        except (TypeError, ValueError):
            pass

        # 2. Model 1X2 calibration (if present in extended record / snapshot)
        try:
            mh = float(r.get("model_h") or 0)
            md = float(r.get("model_d") or 0)
            ma = float(r.get("model_a") or 0)
            if mh > 0 and md > 0 and ma > 0:
                m_probs = {"home": mh, "draw": md, "away": ma}
                bs = brier_score_1x2(m_probs, res)
                ll = log_loss_1x2(m_probs, res)
                if bs is not None:
                    model_briers.append(bs)
                if ll is not None:
                    model_logs.append(ll)
                actual_side = RESULT_TO_SIDE[res]
                for side in ("home", "draw", "away"):
                    model_cal_pairs.append((m_probs[side], 1 if side == actual_side else 0))
        except (TypeError, ValueError):
            pass

        # 3. CLV on Polymarket favorite or recorded entry odds vs sharp devigged closing prob
        if sharp_probs:
            try:
                entry_odds = float(r.get("signal_entry_odds") or 0)
                entry_side = RESULT_TO_SIDE.get(str(r.get("signal_side") or "").strip())
                if entry_odds > 1.0 and entry_side:
                    clv_values.append(calc_clv(entry_odds, sharp_probs[entry_side]))
            except (TypeError, ValueError):
                pass

        # 4. High Upset Alert accuracy
        try:
            u_score = float(r.get("upset_score") or 0)
            if u_score >= 55:
                upset_high_total += 1
                if str(r.get("upset_hit") or "").strip() == "1":
                    upset_high_hits += 1
        except (TypeError, ValueError):
            pass

    def _avg(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 4) if xs else None

    return {
        "sharp_n": len(sharp_briers),
        "sharp_brier": _avg(sharp_briers),
        "sharp_log_loss": _avg(sharp_logs),
        "model_n": len(model_briers),
        "model_brier": _avg(model_briers),
        "model_log_loss": _avg(model_logs),
        "clv_n": len(clv_values),
        "avg_clv": _avg(clv_values),
        "upset_high_total": upset_high_total,
        "upset_high_hits": upset_high_hits,
        "upset_high_rate": (
            round(upset_high_hits / upset_high_total, 4) if upset_high_total > 0 else None
        ),
        "calibration_bins": compute_calibration_bins(model_cal_pairs or sharp_cal_pairs),
    }


def build_evaluation_html(summary: dict[str, Any]) -> str:
    """Render a compact HTML block for daily_review.py email reports."""
    if not summary or (not summary.get("sharp_n") and not summary.get("model_n")):
        return ""

    parts: list[str] = []
    if summary.get("sharp_n"):
        parts.append(
            f"欧赔基准(n={summary['sharp_n']}): Brier <b>{summary['sharp_brier']:.4f}</b> | LogLoss <b>{summary['sharp_log_loss']:.4f}</b>"
        )
    if summary.get("model_n"):
        parts.append(
            f"量化融合模型(n={summary['model_n']}): Brier <b>{summary['model_brier']:.4f}</b> | LogLoss <b>{summary['model_log_loss']:.4f}</b>"
        )
    if summary.get("clv_n"):
        clv_pct = summary["avg_clv"] * 100.0
        color = "#16a34a" if clv_pct >= 0 else "#dc2626"
        parts.append(f"平均收盘线价值 CLV(n={summary['clv_n']}): <b style='color:{color};'>{clv_pct:+.2f}%</b>")
    if summary.get("upset_high_total"):
        rate = (summary["upset_high_rate"] or 0.0) * 100.0
        parts.append(
            f"高危冷门预警命中: <b>{summary['upset_high_hits']}/{summary['upset_high_total']} ({rate:.1f}%)</b>"
        )
    cal_bins = summary.get("calibration_bins") or []
    if cal_bins:
        bin_txt = " | ".join(
            f"{b['range']}: 预{b['pred_avg']*100:.0f}%/实{b['actual_rate']*100:.0f}%(n={b['n']})"
            for b in cal_bins
        )
        parts.append(f"概率校准分箱: {bin_txt}")

    body = "<br/>".join(parts)
    return (
        "<div style='background:#f8fafc;border:1px solid #cbd5e1;border-left:4px solid #0284c7;"
        "border-radius:8px;padding:10px 14px;margin:12px 0;font-size:12.5px;color:#1e293b;line-height:1.75;'>"
        "<div style='font-weight:700;color:#0369a1;margin-bottom:4px;'>📐 量化模型校准与 CLV 验收</div>"
        f"{body}</div>"
    )
