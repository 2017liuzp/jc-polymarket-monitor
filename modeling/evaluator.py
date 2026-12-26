"""Model verification & CLV (Closing Line Value) / Brier Score / Log-Loss evaluation module."""

from __future__ import annotations

import math
from datetime import datetime
from audit_records import has_frozen_benchmark, unique_rows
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


def brier_score_ou25(p_over_25: float, total_goals: int) -> float | None:
    """Binary Brier score for Over/Under 2.5 goals (lower is better; 0.50 gives 0.2500)."""
    try:
        p = float(p_over_25)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= p <= 1.0 and math.isfinite(p)):
        return None
    y = 1.0 if int(total_goals) >= 3 else 0.0
    return round((p - y) ** 2, 6)


def log_loss_ou25(p_over_25: float, total_goals: int, eps: float = 1e-6) -> float | None:
    """Binary log loss for Over/Under 2.5 goals (lower is better; 0.50 gives 0.6931)."""
    try:
        p = float(p_over_25)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= p <= 1.0 and math.isfinite(p)):
        return None
    p = max(eps, min(1.0 - eps, p))
    y = 1 if int(total_goals) >= 3 else 0
    return round(-math.log(p if y else (1.0 - p)), 6)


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


def compute_ece(
    prob_outcome_pairs: Sequence[tuple[float, int]],
    edges: Sequence[float] = (0.0, 0.25, 0.40, 0.55, 0.70, 1.01),
    bias_pairs: Sequence[tuple[float, int]] | None = None,
) -> dict[str, Any]:
    """
    Walsh & Joshi (2024) Expected Calibration Error (ECE) & overconfidence diagnostics.
    ECE = sum((n_b / N) * |avg_pred_b - actual_rate_b|).
    For normalized 3-way 1X2 distributions, summing all 3 outcomes forces avg_p == avg_y == 1/3;
    pass Top-1 favorite pairs via `bias_pairs` so signed bias (pred - actual) measures true over/underconfidence.
    """
    total = len(prob_outcome_pairs)
    if total == 0:
        return {"n": 0, "ece": None, "bias": None, "status": "insufficient", "worst_bucket": None}
    bins = compute_calibration_bins(prob_outcome_pairs, edges=edges)
    ece = sum((b["n"] / total) * abs(b["pred_avg"] - b["actual_rate"]) for b in bins)
    b_src = bias_pairs if (bias_pairs is not None and len(bias_pairs) > 0) else prob_outcome_pairs
    b_total = len(b_src)
    avg_p = sum(p for p, _ in b_src) / b_total
    avg_y = sum(y for _, y in b_src) / b_total
    bias = avg_p - avg_y
    worst = max(bins, key=lambda b: abs(b["pred_avg"] - b["actual_rate"])) if bins else None
    status_bins = compute_calibration_bins(b_src, edges=edges) if (bias_pairs is not None and len(bias_pairs) > 0) else bins
    status_worst = max(status_bins, key=lambda b: abs(b["pred_avg"] - b["actual_rate"])) if status_bins else None
    is_small = (b_total < 10 or total < 15) if bias_pairs is not None else (total < 15)
    if is_small:
        status = "small_sample"
    elif bias >= 0.03 or (status_worst and status_worst["n"] >= 5 and (status_worst["pred_avg"] - status_worst["actual_rate"]) >= 0.08):
        status = "overconfident"
    elif bias <= -0.03:
        status = "underconfident"
    else:
        status = "well_calibrated"
    return {
        "n": total,
        "ece": round(ece, 4),
        "bias": round(bias, 4),
        "status": status,
        "worst_bucket": worst,
    }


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
    sharp_top1_pairs: list[tuple[float, int]] = []
    model_cal_pairs: list[tuple[float, int]] = []
    model_top1_pairs: list[tuple[float, int]] = []
    upset_high_total = 0
    upset_high_hits = 0
    ou25_briers: list[float] = []
    ou25_logs: list[float] = []
    ou25_hits = 0
    ou25_cal_pairs: list[tuple[float, int]] = []
    exp_tot_abs_errs: list[float] = []
    exp_tot_biases: list[float] = []

    pairs = {"euro": [], "had": []}
    if all(r.get("home") and r.get("away") and r.get("kickoff") for r in records):
        records = unique_rows(records)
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
                s_top = max(("home", "draw", "away"), key=lambda k: sharp_probs[k])
                sharp_top1_pairs.append((sharp_probs[s_top], 1 if s_top == actual_side else 0))
        except (TypeError, ValueError):
            pass

        # 2. Model 1X2 calibration (if present in extended record / snapshot)
        try:
            mh = float(r.get("model_h") or 0)
            md = float(r.get("model_d") or 0)
            ma = float(r.get("model_a") or 0)
            if min(mh, md, ma) > 0 and abs(mh + md + ma - 1) < 0.001:
                m_probs = {"home": mh, "draw": md, "away": ma}
                if sharp_probs:
                    pairs["euro"].append((res, m_probs, sharp_probs))
                try:
                    odds = [float(r.get("had_" + k) or 0) for k in "hda"]
                except (ValueError, TypeError):
                    odds = []
                if odds and all(math.isfinite(o) and o > 1 for o in odds):
                    z = sum(1 / o for o in odds)
                    jc = {side: 1 / o / z for side, o in zip(("home", "draw", "away"), odds)}
                    pairs["had"].append((res, m_probs, jc))
                bs = brier_score_1x2(m_probs, res)
                ll = log_loss_1x2(m_probs, res)
                if bs is not None:
                    model_briers.append(bs)
                if ll is not None:
                    model_logs.append(ll)
                actual_side = RESULT_TO_SIDE[res]
                for side in ("home", "draw", "away"):
                    model_cal_pairs.append((m_probs[side], 1 if side == actual_side else 0))
                m_top = max(("home", "draw", "away"), key=lambda k: m_probs[k])
                model_top1_pairs.append((m_probs[m_top], 1 if m_top == actual_side else 0))
        except (TypeError, ValueError):
            pass

        # Do not substitute the last pre-match snapshot for a closing quote.
        if r.get("close_source") and r.get("close_source") == r.get("entry_source"):
            try:
                entry = datetime.fromisoformat(r["entry_at"])
                close = datetime.fromisoformat(r["close_at"])
                odds = [float(r["close_" + k]) for k in "hda"]
                price = float(r["signal_entry_odds"])
                side = RESULT_TO_SIDE[r["signal_side"]]
                if (entry.tzinfo and close.tzinfo and entry < close
                        and 0 < float(r["kickoff_ts"]) - close.timestamp() <= 300
                        and all(math.isfinite(x) and x > 1 for x in odds + [price])):
                    clv_values.append(calc_clv(price, devig_1x2(*odds, method="shin")[side]))
            except (KeyError, TypeError, ValueError, OverflowError):
                pass

        # 4. High Upset Alert accuracy
        try:
            u_score = float(r.get("upset_score") or 0)
            if u_score >= 55:
                if has_frozen_benchmark(r):
                    # Settlement is against the actual frozen benchmark, not JC's shortest price.
                    favorite = str(r.get("risk_favorite") or "").lower()
                    if favorite in ("home", "away"):
                        upset_high_total += 1
                        upset_high_hits += int(favorite != RESULT_TO_SIDE[res])
                elif r.get("upset_hit") in ("0", "1"):
                    upset_high_total += 1
                    upset_high_hits += int(r["upset_hit"] == "1")
        except (TypeError, ValueError):
            pass

        # 5. Over/Under 2.5 & Total-Goals calibration
        sc = str(r.get("score") or "").strip()
        if ":" in sc:
            try:
                hg, ag = map(int, sc.split(":", 1))
                tot_g = hg + ag
                raw_o25 = r.get("model_over_25")
                if raw_o25 not in (None, ""):
                    p_o25 = float(raw_o25)
                    bs_ou = brier_score_ou25(p_o25, tot_g)
                    ll_ou = log_loss_ou25(p_o25, tot_g)
                    if bs_ou is not None and ll_ou is not None:
                        ou25_briers.append(bs_ou)
                        ou25_logs.append(ll_ou)
                        actual_over = 1 if tot_g >= 3 else 0
                        ou25_hits += int((p_o25 >= 0.5) == bool(actual_over))
                        ou25_cal_pairs.append((p_o25, actual_over))
                raw_exp = r.get("model_exp_total")
                if raw_exp not in (None, ""):
                    exp_tot = float(raw_exp)
                    if math.isfinite(exp_tot) and 0.2 <= exp_tot <= 10.0:
                        exp_tot_abs_errs.append(abs(exp_tot - tot_g))
                        exp_tot_biases.append(exp_tot - tot_g)
            except (TypeError, ValueError):
                pass

    def _avg(xs: list[float]) -> float | None:
        return round(sum(xs) / len(xs), 4) if xs else None

    comparisons = {}
    for key, sample in pairs.items():
        scores = {"n": len(sample)}
        for i, source in enumerate(("model", "market"), 1):
            scores[source + "_brier"] = _avg([brier_score_1x2(row[i], row[0]) for row in sample])
            scores[source + "_log_loss"] = _avg([log_loss_1x2(row[i], row[0]) for row in sample])
        comparisons[key] = scores
    use_model_cal = bool(model_cal_pairs)
    cal_1x2_ece = compute_ece(
        model_cal_pairs if use_model_cal else sharp_cal_pairs,
        bias_pairs=model_top1_pairs if use_model_cal else sharp_top1_pairs,
    )
    sharp_1x2_ece = compute_ece(sharp_cal_pairs, bias_pairs=sharp_top1_pairs)
    ou25_top1_pairs = [(p if p >= 0.5 else 1.0 - p, y if p >= 0.5 else 1 - y) for p, y in ou25_cal_pairs]
    ou25_ece = compute_ece(ou25_cal_pairs, bias_pairs=ou25_top1_pairs)
    return {
        "paired": comparisons,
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
        "ece_1x2": cal_1x2_ece,
        "ece_sharp_1x2": sharp_1x2_ece,
        "totals_eval": {
            "ou25_n": len(ou25_briers),
            "ou25_brier": _avg(ou25_briers),
            "ou25_log_loss": _avg(ou25_logs),
            "ou25_hit_rate": round(ou25_hits / len(ou25_briers), 4) if ou25_briers else None,
            "ou25_calibration_bins": compute_calibration_bins(ou25_cal_pairs),
            "ou25_ece": ou25_ece,
            "exp_total_n": len(exp_tot_abs_errs),
            "exp_total_mae": _avg(exp_tot_abs_errs),
            "exp_total_bias": _avg(exp_tot_biases),
        },
    }


def build_evaluation_html(summary: dict[str, Any]) -> str:
    """Render a compact, structured HTML card for daily_review.py email reports."""
    if not summary or (not summary.get("sharp_n") and not summary.get("model_n")):
        return ""

    clv_pill = (
        "<span style='display:inline-block;background:#f1f5f9;color:#64748b;border:1px solid #cbd5e1;"
        "padding:1px 7px;border-radius:10px;font-size:11px;margin-left:6px;'>CLV 暂无已核验收盘数据</span>"
    )
    if summary.get("clv_n"):
        clv_pct = summary["avg_clv"] * 100.0
        bg, fg, bd = ("#dcfce7", "#15803d", "#86efac") if clv_pct >= 0 else ("#fee2e2", "#b91c1c", "#fca5a5")
        clv_pill = (
            f"<span style='display:inline-block;background:{bg};color:{fg};border:1px solid {bd};"
            f"padding:1px 8px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>"
            f"平均收盘线价值 CLV(n={summary['clv_n']}): {clv_pct:+.2f}%</span>"
        )

    upset_pill = ""
    if summary.get("upset_high_total"):
        rate = (summary["upset_high_rate"] or 0.0) * 100.0
        upset_pill = (
            f"<span style='display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;"
            f"padding:1px 7px;border-radius:10px;font-size:11px;font-weight:700;margin-left:6px;'>"
            f"高危冷门预警命中: {summary['upset_high_hits']}/{summary['upset_high_total']} ({rate:.1f}%)</span>"
        )

    pair_rows: list[str] = []
    for key, name in (("euro", "欧赔"), ("had", "竞彩")):
        pair = summary["paired"][key]
        if not pair["n"]:
            pair_rows.append(
                f"<tr><td style='padding:5px 8px;border-bottom:1px solid #e2e8f0;font-weight:600;'>模型 vs {name}</td>"
                f"<td colspan='3' style='padding:5px 8px;border-bottom:1px solid #e2e8f0;color:#94a3b8;text-align:center;'>无共同样本</td></tr>"
            )
            continue
        mb, kb = pair["model_brier"], pair["market_brier"]
        ml, kl = pair["model_log_loss"], pair["market_log_loss"]
        b_col = "#15803d" if mb <= kb else "#475569"
        l_col = "#15803d" if ml <= kl else "#475569"
        pair_rows.append(
            f"<tr>"
            f"<td style='padding:5px 8px;border-bottom:1px solid #e2e8f0;font-weight:600;color:#0f172a;'>模型 / {name} 同场</td>"
            f"<td style='padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:center;color:#475569;'>n={pair['n']}</td>"
            f"<td style='padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:center;'>"
            f"<b style='color:{b_col};'>{mb:.4f}</b> <span style='color:#94a3b8;'>/</span> {kb:.4f}</td>"
            f"<td style='padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:center;'>"
            f"<b style='color:{l_col};'>{ml:.4f}</b> <span style='color:#94a3b8;'>/</span> {kl:.4f}</td>"
            f"</tr>"
        )
    pair_table = (
        "<table style='width:100%;border-collapse:collapse;font-size:12px;margin-top:8px;background:#fff;border:1px solid #e2e8f0;'>"
        "<tr style='background:#f1f5f9;color:#475569;font-size:11px;'>"
        "<th style='padding:5px 8px;text-align:left;'>同场基准对比</th>"
        "<th style='padding:5px 8px;text-align:center;'>样本</th>"
        "<th style='padding:5px 8px;text-align:center;'>Brier（模型 / 市场，越低越准）</th>"
        "<th style='padding:5px 8px;text-align:center;'>LogLoss（模型 / 市场，越低越准）</th>"
        f"</tr>{''.join(pair_rows)}</table>"
    )

    cal_html = ""
    cal_bins = summary.get("calibration_bins") or []
    if cal_bins:
        cells = []
        for b in cal_bins:
            pred_p = b["pred_avg"] * 100.0
            act_p = b["actual_rate"] * 100.0
            diff = act_p - pred_p
            d_col = "#15803d" if abs(diff) <= 8 else "#b45309"
            cells.append(
                "<td style='background:#fff;border:1px solid #e2e8f0;border-radius:6px;padding:6px 4px;text-align:center;'>"
                f"<div style='font-size:11px;color:#64748b;font-weight:600;'>{b['range']}</div>"
                f"<div style='font-size:12px;font-weight:700;color:{d_col};margin-top:2px;'>预{pred_p:.0f}% / 实{act_p:.0f}%</div>"
                f"<div style='font-size:10.5px;color:#94a3b8;'>n={b['n']}</div>"
                "</td>"
            )
        cal_html = (
            "<div style='margin-top:8px;font-size:11.5px;color:#475569;font-weight:600;'>概率校准分箱（预测概率 vs 实际打出率）</div>"
            "<table style='width:100%;border-collapse:separate;border-spacing:6px 0;margin:4px -6px 0;'>"
            f"<tr>{''.join(cells)}</tr></table>"
        )

    totals_html = ""
    te = summary.get("totals_eval") or {}
    if te.get("ou25_n") or te.get("exp_total_n"):
        t_parts: list[str] = []
        if te.get("ou25_n"):
            hit_pct = (te.get("ou25_hit_rate") or 0.0) * 100.0
            t_parts.append(
                f"大/小2.5球(n={te['ou25_n']}): Brier <b>{te['ou25_brier']:.4f}</b> / LogLoss <b>{te['ou25_log_loss']:.4f}</b> / 命中 <b>{hit_pct:.1f}%</b>"
            )
        if te.get("exp_total_n"):
            bias = float(te.get("exp_total_bias") or 0.0)
            t_parts.append(
                f"预期总球(n={te['exp_total_n']}): MAE <b>{te['exp_total_mae']:.2f}球</b> / 偏差 <b>{bias:+.2f}球</b>"
            )
        totals_html = (
            "<div style='margin-top:8px;padding:6px 10px;background:#fff;border:1px solid #e2e8f0;border-radius:6px;font-size:11.5px;color:#334155;'>"
            "<strong>⚽ 大小球/总进球回测校准：</strong>" + " &nbsp;|&nbsp; ".join(t_parts) + "</div>"
        )

    ece_pill = ""
    ece_info = summary.get("ece_1x2") if isinstance(summary.get("ece_1x2"), dict) else None
    if ece_info and ece_info.get("ece") is not None:
        ece_pct = float(ece_info["ece"]) * 100.0
        st = ece_info.get("status")
        if st == "overconfident":
            ebg, efg, ebd, elbl = "#fee2e2", "#b91c1c", "#fca5a5", "⚠偏过度自信"
        elif st == "well_calibrated":
            ebg, efg, ebd, elbl = "#dcfce7", "#15803d", "#86efac", "校准良好"
        elif st == "underconfident":
            ebg, efg, ebd, elbl = "#e0f2fe", "#0369a1", "#7dd3fc", "偏保守"
        else:
            ebg, efg, ebd, elbl = "#f1f5f9", "#475569", "#cbd5e1", "小样本观察"
        ece_pill = (
            f"<span style='display:inline-block;background:{ebg};color:{efg};border:1px solid {ebd};"
            f"padding:1px 7px;border-radius:10px;font-size:11px;font-weight:700;margin-left:6px;'>"
            f"校准ECE {ece_pct:.1f}% · {elbl}</span>"
        )

    return (
        "<div style='background:#f8fafc;border:1px solid #cbd5e1;border-left:4px solid #0284c7;"
        "border-radius:8px;padding:12px 14px;margin-bottom:14px;font-size:12px;color:#334155;line-height:1.6;'>"
        "<div style='margin-bottom:4px;'>"
        "<strong style='color:#0369a1;font-size:13px;'>📐 量化模型校准与 CLV 验收</strong>"
        f"<span style='color:#64748b;font-size:11.5px;margin-left:8px;'>覆盖量 · 模型 {summary['model_n']} 场 / 欧赔 {summary['sharp_n']} 场</span>"
        f"{clv_pill}{ece_pill}{upset_pill}</div>"
        f"{pair_table}{totals_html}{cal_html}</div>"
    )
