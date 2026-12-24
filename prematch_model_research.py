"""Offline research for Jingcai pre-match 1X2 models.

Reads frozen, already-settled ledger rows and compares probability models that
could have been formed before kickoff. It does not refit Dixon-Coles, rewrite
predictions, send mail, or turn a risk score into a stake.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

import audit_records as audit
from modeling.devig import devig_1x2
from modeling.evaluator import (
    RESULT_TO_SIDE,
    brier_score_1x2,
    compute_ece,
    log_loss_1x2,
)

SIDES = ("home", "draw", "away")
WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
MIN_PRIOR = 8
DISCLAIMER = (
    "只比较开赛前已经冻结的报价和当时记下的模型概率，用来观察校准，不是投注建议。"
    "不修改预测、不发送邮件、不回填收盘价。分组样本少时只看 n，不能当成优势已经成立。"
)


def frozen(row):
    """Same lead-time rule as the V4 forward audit."""
    try:
        from datetime import datetime
        at = datetime.fromisoformat(row["predicted_at"])
        return bool(at.tzinfo and float(row["kickoff_ts"]) - at.timestamp() > audit.freeze_lead_seconds(row))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _odds(row, prefix):
    try:
        values = tuple(float(row[f"{prefix}_{k}"]) for k in "hda")
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) and v > 1.0 for v in values):
        return None
    return values


def _core(probs):
    try:
        values = [float(probs[k]) for k in SIDES]
    except (KeyError, TypeError, ValueError):
        return None
    if any((not math.isfinite(v)) or v <= 0.0 for v in values):
        return None
    total = sum(values)
    if total <= 0.0 or abs(total - 1.0) > 0.02:
        return None
    return {k: v / total for k, v in zip(SIDES, values)}


def probs_from_odds(odds):
    if not odds:
        return None
    try:
        raw = devig_1x2(*odds, method="shin")
    except (TypeError, ValueError):
        return None
    return _core({k: raw[k] for k in SIDES})


def recorded_probs(row):
    return _core({"home": row.get("model_h"), "draw": row.get("model_d"), "away": row.get("model_a")})


def favorite_from_odds(odds):
    """Unique shortest price, and never a draw favorite. Matches the V4 rule."""
    if not odds or odds.count(min(odds)) != 1 or odds[1] == min(odds):
        return None
    return SIDES[odds.index(min(odds))]


def blend(jc, euro, weight):
    mixed = {k: weight * jc[k] + (1.0 - weight) * euro[k] for k in SIDES}
    total = sum(mixed.values())
    return {k: mixed[k] / total for k in SIDES}


def best_weight(prior):
    """Pick a Jingcai weight from earlier dates only. Ties keep the smaller weight."""
    if len(prior) < MIN_PRIOR:
        return None
    best_w = None
    best_score = None
    for weight in WEIGHTS:
        total = 0.0
        for match in prior:
            total += brier_score_1x2(blend(match["jc"], match["euro"], weight), match["result"])
        score = total / len(prior)
        if best_score is None or score < best_score - 1e-12 or (
            abs(score - best_score) <= 1e-12 and weight < best_w
        ):
            best_w, best_score = weight, score
    return best_w


def prepare(rows):
    prepared = []
    for row in audit.unique_rows(rows):
        if row.get("status") != "settled" or not frozen(row):
            continue
        result = str(row.get("result") or "").strip()
        if result not in RESULT_TO_SIDE:
            continue
        euro_odds, jc_odds = _odds(row, "euro"), _odds(row, "had")
        euro, jc = probs_from_odds(euro_odds), probs_from_odds(jc_odds)
        prepared.append({
            "event_id": audit.event_key(row),
            "biz_date": row.get("biz_date") or "",
            "phase": row.get("phase") or "missing",
            "model_version": row.get("model_version") or "missing",
            "kickoff_ts": row.get("kickoff_ts") or 0,
            "result": result,
            "euro": euro,
            "jc": jc,
            "model": recorded_probs(row),
            "euro_fav": favorite_from_odds(euro_odds),
            "jc_fav": favorite_from_odds(jc_odds),
            "blend25": blend(jc, euro, 0.25) if jc and euro else None,
            "wf": None,
            "wf_weight": None,
        })
    return prepared


def apply_walk_forward(matches):
    """Choose tomorrow's blend with yesterday's settled dual-book matches only."""
    groups = defaultdict(list)
    for match in matches:
        groups[match["biz_date"]].append(match)
    history = []
    used = {}
    held_out = 0
    for day in sorted(groups):
        weight = best_weight(history)
        for match in groups[day]:
            if not (match["jc"] and match["euro"]):
                continue
            if weight is None:
                held_out += 1
                continue
            match["wf_weight"] = weight
            match["wf"] = blend(match["jc"], match["euro"], weight)
            used[f"{weight:.2f}"] = used.get(f"{weight:.2f}", 0) + 1
        history.extend(match for match in groups[day] if match["jc"] and match["euro"])
    return {
        "jc_weight_grid": list(WEIGHTS),
        "min_prior_matches": MIN_PRIOR,
        "rule": "每个业务日只用更早业务日的双盘样本，按 Brier 选择竞彩权重；并列时取更小权重，也就是更接近外盘。当天样本不参与当天选权。",
        "weights_used": used,
        "held_out_before_min_prior": held_out,
    }


def _avg(values):
    return round(sum(values) / len(values), 4) if values else None


def score_distribution(samples):
    briers, logs, cal, top = [], [], [], []
    hits = ties = 0
    for probs, result in samples:
        brier, loss = brier_score_1x2(probs, result), log_loss_1x2(probs, result)
        if brier is None or loss is None:
            continue
        briers.append(brier)
        logs.append(loss)
        actual = RESULT_TO_SIDE[result]
        for side in SIDES:
            cal.append((probs[side], 1 if side == actual else 0))
        ranked = sorted(SIDES, key=lambda side: (-probs[side], side))
        tied = math.isclose(probs[ranked[0]], probs[ranked[1]], abs_tol=1e-12)
        hit = (not tied) and ranked[0] == actual
        hits += int(hit)
        ties += int(tied)
        top.append((probs[ranked[0]], int(hit)))
    n = len(briers)
    ece = compute_ece(cal, bias_pairs=top) if n else {
        "n": 0, "ece": None, "bias": None, "status": "insufficient",
    }
    return {
        "n": n,
        "brier": _avg(briers),
        "log_loss": _avg(logs),
        "top1_hit_rate": round(hits / n, 4) if n else None,
        "top1_ties": ties,
        "ece": ece.get("ece"),
        "bias": ece.get("bias"),
        "calibration": ece.get("status"),
    }


def subset_metrics(matches, field):
    out = score_distribution([(m[field], m["result"]) for m in matches if m.get(field)])
    if field == "euro":
        return out
    paired = [(m[field], m["euro"], m["result"]) for m in matches if m.get(field) and m.get("euro")]
    if not paired:
        return out
    model_brier = _avg([brier_score_1x2(probs, result) for probs, _, result in paired])
    euro_brier = _avg([brier_score_1x2(euro, result) for _, euro, result in paired])
    out["paired_vs_euro_n"] = len(paired)
    out["paired_brier"] = model_brier
    out["euro_paired_brier"] = euro_brier
    out["brier_skill_vs_euro"] = round(1.0 - model_brier / euro_brier, 4) if model_brier is not None and euro_brier else None
    return out


def _pack(matches):
    return {
        "euro_shin": subset_metrics(matches, "euro"),
        "jc_shin": subset_metrics(matches, "jc"),
        "recorded_quant": subset_metrics(matches, "model"),
        "blend_jc25": subset_metrics(matches, "blend25"),
        "walk_forward_blend": subset_metrics(matches, "wf"),
    }


def hypothesis(matches):
    gaps = []
    heavier = 0
    agree = []
    disagree = {"n": 0, "external_hit": 0, "internal_hit": 0, "draw": 0}
    for match in matches:
        if not (match["euro"] and match["jc"] and match["euro_fav"]):
            continue
        gap = match["jc"][match["euro_fav"]] - match["euro"][match["euro_fav"]]
        gaps.append(gap)
        heavier += int(gap > 0.0)
        actual = RESULT_TO_SIDE[match["result"]]
        external, internal = match["euro_fav"], match["jc_fav"]
        if external and internal and external != internal:
            disagree["n"] += 1
            disagree["external_hit"] += int(actual == external)
            disagree["internal_hit"] += int(actual == internal)
            disagree["draw"] += int(actual == "draw")
        elif external and internal and external == internal:
            agree.append(int(actual == external))
    n, d = len(gaps), disagree["n"]
    return {
        "statement": "外盘（欧赔，优先平博/共识价）的唯一非平热门，当作市场看好方向。竞彩在同一方向上更高的去水概率，当作内盘把热门买得更短的避险拥挤观察，不是资金流的直接证据。",
        "n_with_external_favorite": n,
        "mean_jc_minus_euro_on_external_favorite": _avg(gaps),
        "share_jc_heavier_than_euro_on_external_favorite": round(heavier / n, 4) if n else None,
        "agreement": {
            "n": len(agree),
            "favorite_hit_rate": round(sum(agree) / len(agree), 4) if agree else None,
        },
        "disagreement": {
            "n": d,
            "external_favorite_hit_rate": round(disagree["external_hit"] / d, 4) if d else None,
            "internal_favorite_hit_rate": round(disagree["internal_hit"] / d, 4) if d else None,
            "draw_rate": round(disagree["draw"] / d, 4) if d else None,
        },
        "reading": "概率差为正，只说明竞彩比外盘更看好外盘热门，和「内盘偏避险、热门更短」相容，不能单独证明。分歧场只比较方向是否打出，不是收益率。",
    }


def _slice(matches, key):
    grouped = defaultdict(list)
    for match in matches:
        grouped[match.get(key) or "missing"].append(match)
    return {name: {"n": len(rows), "models": _pack(rows)} for name, rows in sorted(grouped.items())}


def research(rows):
    matches = prepare(rows)
    walk = apply_walk_forward(matches)
    both = [m for m in matches if m["euro"] and m["jc"]]
    divergent = [m for m in both if m["euro_fav"] and m["jc_fav"] and m["euro_fav"] != m["jc_fav"]]
    return {
        "disclaimer": DISCLAIMER,
        "method": {
            "freeze": "v4、v4.1、v4.2 要求开赛前 30 分钟以前写下；其余版本沿用 10 分钟冻结。没有时区或超时的记录排除。",
            "devig": "胜平负用 Shin 去水。平赔最短或并列最低时不指定热门。",
            "models": "外盘欧赔、竞彩胜平负、台账里已经写下的量化概率、固定 25% 竞彩混合，以及只使用更早日期的走步混合。",
            "not_done": "不重训 Dixon-Coles，不把风险分当成概率，不模拟串关或仓位。",
        },
        "sample": {
            "eligible": len(matches),
            "both_books": len(both),
            "recorded_model": sum(1 for m in matches if m["model"]),
            "divergent_favorites": len(divergent),
        },
        "hypothesis": hypothesis(matches),
        "walk_forward": walk,
        "models": _pack(matches),
        "by_phase": _slice(matches, "phase"),
        "by_version": _slice(matches, "model_version"),
    }


def _num(value):
    return "—" if value is None else f"{value:.4f}"


def _rate(value):
    return "—" if value is None else f"{value:.1%}"


def _model_lines(models):
    labels = (
        ("euro_shin", "外盘欧赔 Shin"),
        ("jc_shin", "竞彩胜平负 Shin"),
        ("recorded_quant", "已记录量化概率"),
        ("blend_jc25", "固定混合（竞彩 25%）"),
        ("walk_forward_blend", "走步混合"),
    )
    lines = ["| 模型 | n | Brier | LogLoss | Top1 | 同场技能 |", "|---|---:|---:|---:|---:|---:|"]
    for key, label in labels:
        row = models[key]
        skill = row.get("brier_skill_vs_euro")
        if key == "euro_shin" or skill is None:
            skill_cell = "基准" if key == "euro_shin" and row["n"] else "—"
        else:
            skill_cell = f"{skill:+.4f}（n={row.get('paired_vs_euro_n')}）"
        lines.append(
            f"| {label} | {row['n']} | {_num(row['brier'])} | {_num(row['log_loss'])} | "
            f"{_rate(row['top1_hit_rate'])} | {skill_cell} |"
        )
    return lines


def render_markdown(report):
    sample, hypo = report["sample"], report["hypothesis"]
    disagree = hypo["disagreement"]
    lines = [
        "# 竞彩赛前模型研究",
        "",
        report["disclaimer"],
        "",
        f"冻结已结算 {sample['eligible']} 场，双盘可比 {sample['both_books']} 场，"
        f"有量化概率 {sample['recorded_model']} 场，热门方向分歧 {sample['divergent_favorites']} 场。",
        "",
        "## 外盘看好 / 内盘避险观察",
        "",
        hypo["statement"],
        "",
        f"- 有外盘热门的双盘样本：{hypo['n_with_external_favorite']}",
        f"- 竞彩减外盘、在外盘热门上的平均概率差：{_num(hypo['mean_jc_minus_euro_on_external_favorite'])}",
        f"- 竞彩比外盘更重仓该热门的比例：{_rate(hypo['share_jc_heavier_than_euro_on_external_favorite'])}",
        f"- 两边热门一致：{hypo['agreement']['n']} 场，热门打出 {_rate(hypo['agreement']['favorite_hit_rate'])}",
        f"- 两边热门分歧：{disagree['n']} 场，外盘热门打出 {_rate(disagree['external_favorite_hit_rate'])}，"
        f"竞彩热门打出 {_rate(disagree['internal_favorite_hit_rate'])}，平局 {_rate(disagree['draw_rate'])}",
        "",
        hypo["reading"],
        "",
        "## 模型对比",
        "",
        "Brier、LogLoss 越低越准，按各模型自己有报价的场次计算。同场技能大于 0，才表示在双方都有报价的场次上比欧赔 Shin 更准；括号里的 n 可能和左边不同。走步混合在满 "
        f"{MIN_PRIOR} 场更早双盘样本之前不计分。",
        "",
        *_model_lines(report["models"]),
        "",
    ]
    used = report["walk_forward"]["weights_used"]
    used_text = "、".join(f"竞彩权重 {key} × {count} 场" for key, count in sorted(used.items())) or "还没有"
    lines.extend([
        f"走步选权：{used_text}；预热未计分 {report['walk_forward']['held_out_before_min_prior']} 场。",
        "",
        "## 分阶段",
        "",
    ])
    for name, block in report["by_phase"].items():
        euro, jc = block["models"]["euro_shin"], block["models"]["jc_shin"]
        note = " 样本不足，只作观察。" if block["n"] < 30 else ""
        lines.append(
            f"- {name}：n={block['n']}，外盘 Brier {_num(euro['brier'])}，竞彩 Brier {_num(jc['brier'])}。{note}"
        )
    lines.extend(["", "完整分组在 JSON 的 `by_version`。"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="竞彩足球赛前模型研究（只读）")
    parser.add_argument("--records", default="records.csv")
    parser.add_argument("--out", help="把 JSON 报告写到这个路径")
    parser.add_argument("--json", action="store_true", help="标准输出使用 JSON")
    args = parser.parse_args(argv)
    report = research(audit.read_rows(args.records))
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if args.out:
        dest = Path(args.out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(payload + "\n", encoding="utf-8")
    print(payload if args.json else render_markdown(report))


if __name__ == "__main__":
    main()
