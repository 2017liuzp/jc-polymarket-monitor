"""Adapter connecting the modeling package to jc_polymarket_monitor.py with zero-crash isolation."""

from __future__ import annotations

import html as html_lib
import re
import logging
import market_v4 as market
from datetime import datetime, timezone
from itertools import combinations
from typing import Any

from modeling.cache import ModelingCache
from modeling.entity_mapper import cn_to_en_key, match_team_in_candidates
from modeling.signal_engine import MatchInput, analyze_match, evaluate_no_bet_gate, format_brief_for_ai


def _parse_odds_triple(raw: Any) -> tuple[float, float, float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            vals = (float(raw[0]), float(raw[1]), float(raw[2]))
            if all(v > 1.0 for v in vals):
                return vals
        except (TypeError, ValueError):
            return None
    return None


def _parse_float_triple(raw: Any) -> tuple[float, float, float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) >= 3:
        try:
            vals = (float(raw[0]), float(raw[1]), float(raw[2]))
            if all(v >= 0.0 for v in vals):
                return vals
        except (TypeError, ValueError):
            return None
    return None


def calc_bf_net_loss_ratio(jc: dict[str, Any] | None) -> float | None:
    """Compatibility only. Worst simulated loss, never an alert."""
    return market.exposure(jc or {}).get("max_loss")


def _extract_pm_signals(pm_data):
    if not isinstance(pm_data, dict):
        return None, {}, 0.0
    quotes = pm_data.get("by_side", {})
    probs, asks = {}, {}
    for side, quote in quotes.items():
        if not market.pm_effective(quote):
            continue
        p = float(quote["prob"]) / 100
        if not 0 < p < 1:
            continue
        probs[side] = p
        ask = float(quote.get("best_ask") or 0)
        if 0 < ask < 1 and float(quote.get("ask_size") or 0) >= 1:
            asks[side] = ask
    vol = sum(float(q.get("vol") or 0) for q in quotes.values() if market.pm_effective(q))
    return probs or None, asks, vol


def _extract_bf_hot_index(jc: dict[str, Any]) -> float | None:
    return market.heat(jc).get(market.favorite(jc))


def _extract_total_line_and_odds(
    jc: dict[str, Any],
    pm_data: dict[str, Any] | None = None,
) -> tuple[float, tuple[float, float] | None]:
    """Extract real O/U line and (over_odds, under_odds): BF bookmaker consensus -> BFindex OU -> Polymarket."""
    bf_bm = jc.get("bf_bookmakers") if isinstance(jc.get("bf_bookmakers"), dict) else None
    bm_ou = (bf_bm.get("ou") if isinstance(bf_bm, dict) else None) or None
    if isinstance(bm_ou, dict):
        try:
            bm_line = float(bm_ou.get("line"))
            bm_ov = float(bm_ou.get("over_odds"))
            bm_un = float(bm_ou.get("under_odds"))
            if 0.5 <= bm_line <= 8.0 and bm_ov > 1.0 and bm_un > 1.0:
                return bm_line, (bm_ov, bm_un)
        except (TypeError, ValueError):
            pass

    bfi = jc.get("bfindex") if isinstance(jc.get("bfindex"), dict) else {}
    ou = bfi.get("ou") if isinstance(bfi.get("ou"), dict) else None
    if ou:
        m = re.search(r"(\d+(?:\.\d+)?)", str(ou.get("line") or ""))
        line = float(m.group(1)) if m else 2.5
        ov = ou.get("over") or {}
        un = ou.get("under") or {}
        op = ov.get("price") or ov.get("bid_price")
        up = un.get("price") or un.get("bid_price")
        try:
            if op and up and float(op) > 1.0 and float(up) > 1.0:
                return line, (float(op), float(up))
        except (TypeError, ValueError):
            pass

    if isinstance(pm_data, dict) and isinstance(pm_data.get("totals"), dict):
        # Pick the highest-volume full-time total line (skip half-time lines)
        cands = [
            (k, v)
            for k, v in pm_data["totals"].items()
            if isinstance(v, dict) and re.fullmatch(r"\d+(?:\.\d+)?球", str(k))
        ]
        cands.sort(key=lambda x: float(x[1].get("vol") or 0.0), reverse=True)
        for k, v in cands:
            m = re.search(r"(\d+(?:\.\d+)?)", str(k))
            if not m:
                continue
            line = float(m.group(1))
            op_pct = v.get("over_prob") if v.get("over_prob") is not None else v.get("prob")
            up_pct = v.get("under_prob")
            try:
                if op_pct is not None:
                    op_f = float(op_pct)
                    up_f = float(up_pct) if up_pct is not None else (100.0 - op_f)
                    if 5.0 <= op_f <= 95.0 and 5.0 <= up_f <= 95.0:
                        return line, (round(100.0 / op_f, 4), round(100.0 / up_f, 4))
            except (TypeError, ValueError):
                continue

    return 2.5, None


def limit_price_evidence(jc, evidence):
    """Apply a ceiling only. Other evidence requirements can still lower the grade."""
    if not evidence:
        return
    valid = sum(bool(market.triple(jc.get(k))) for k in ("euro_pin","euro"))
    warning = (jc.get("price_quality") or {}).get("warning")
    reason = ("平博与综合欧赔均无有效报价", "仅一路有效欧赔", "")[valid]
    for detail in (reason,warning):
        if detail and detail not in evidence.setdefault("missing", []):
            evidence["missing"].append(detail)
    ceiling = ("C","B","A")[valid]
    if evidence.get("grade") in ("A","B") and evidence["grade"] < ceiling:
        evidence.update(grade=ceiling,label=reason,score=min(4 if valid==0 else 6,evidence.get("score",0)))


def run_prematch_quant(
    jc: dict[str, Any],
    pm_data: dict[str, Any] | None = None,
    cache: ModelingCache | None = None,
    enable_network: bool = True,
) -> dict[str, Any] | None:
    """Safely run pre-match quantitative modeling for a single monitor item."""
    try:
        source, euro_odds = market.benchmark(jc)
        jc_odds = _parse_odds_triple(jc.get("had"))
        asian_str = str(jc.get("asian") or jc.get("ns_asian") or "").strip() or None
        pm_probs, pm_asks, pm_vol = _extract_pm_signals(pm_data)
        bf_hot = _extract_bf_hot_index(jc)
        bf_bt_std = None
        bf_bt_ou = jc.get("bf_big_trades_ou")
        if jc.get("bf_big_trades"):
            try:
                from bfindex_csv_parser import summarize_std_big_trades, summarize_ou_big_trades
                bf_bt_std = summarize_std_big_trades(jc["bf_big_trades"])
                if bf_bt_ou is None:
                    bf_bt_ou = summarize_ou_big_trades(jc["bf_big_trades"])
            except Exception:
                bf_bt_std = None

        bfi = jc.get("bfindex") if isinstance(jc.get("bfindex"), dict) else {}
        bf_sides = market.ordered(bfi.get("sides")) or None
        bf_prices = None
        bf_lay_prices = None
        if bf_sides and len(bf_sides) >= 3:
            bf_prices = _parse_odds_triple([s.get("price") or s.get("bid_price") for s in bf_sides[:3]])
            bf_lay_prices = _parse_odds_triple([s.get("ask_price") for s in bf_sides[:3]])
        if bf_prices is None:
            bf_prices = _parse_odds_triple(jc.get("bf_back"))
        if bf_lay_prices is None:
            bf_lay_prices = _parse_odds_triple(jc.get("bf_lay"))
        total_line, total_odds = _extract_total_line_and_odds(jc, pm_data)
        soft_odds = _parse_odds_triple(jc.get("euro_soft"))
        ah_split = jc.get("ah_water_split")
        kelly_var = _parse_float_triple(jc.get("kelly_var"))
        exposure = market.exposure(jc)
        espn_event_id = str(jc.get("espn_event_id") or "").strip() or None

        pm_fav_obi = None
        if euro_odds and pm_probs:
            fav = "home" if euro_odds[0] <= euro_odds[2] else "away"
            if fav in pm_probs:
                pm_fav_obi = pm_data["by_side"][fav].get("obi")
        bf_bm = jc.get("bf_bookmakers") if isinstance(jc.get("bf_bookmakers"), dict) else {}
        ts = jc.get("kickoff_ts")
        inp = MatchInput(
            kickoff_utc=datetime.fromtimestamp(float(ts), timezone.utc) if ts else None,
            pm_asks=pm_asks,
            league=str(jc.get("league") or ""),
            home=str(jc.get("home") or ""),
            away=str(jc.get("away") or ""),
            euro_odds=euro_odds,
            jc_odds=jc_odds,
            asian_str=asian_str,
            total_line=total_line,
            total_odds=total_odds,
            pm_probs=pm_probs,
            pm_fav_obi=pm_fav_obi,
            pm_vol=pm_vol,
            bf_fav_hot_index=bf_hot,
            bf_big_trade_std=bf_bt_std,
            bf_prices=bf_prices,
            bf_lay_prices=bf_lay_prices,
            bf_sides=bf_sides,
            soft_odds=soft_odds,
            ah_water_split=float(ah_split) if ah_split is not None else None,
            kelly_var=kelly_var,
            anchor_source=source,
            espn_event_id=espn_event_id,
            jqs_odds=jc.get("jqs") if isinstance(jc.get("jqs"), dict) else None,
            pm_totals=(pm_data or {}).get("totals") if isinstance(pm_data, dict) else None,
            bf_big_trade_ou=bf_bt_ou,
            ou_lean=jc.get("ou_lean") if isinstance(jc.get("ou_lean"), dict) else None,
            ah_lean=bf_bm.get("ah_trajectory") if isinstance(bf_bm.get("ah_trajectory"), dict) else None,
            bookmaker_prob_std=bf_bm.get("euro_prob_std") if isinstance(bf_bm.get("euro_prob_std"), dict) else None,
            bookmaker_shin_z=float(bf_bm["shin_z_median"]) if bf_bm.get("shin_z_median") is not None else None,
        )
        result = analyze_match(inp, cache=cache, enable_network=enable_network)
        if isinstance(result, dict):
            limit_price_evidence(jc, result.get("evidence"))
            pq_warn = str((jc.get("price_quality") or {}).get("warning") or "").strip()
            nb_gate = evaluate_no_bet_gate(
                evidence=result.get("evidence"),
                coherence=result.get("coherence"),
                best_bet=result.get("best_value_bet"),
                pm_vol=float(pm_vol or 0.0),
                price_warning=pq_warn,
            )
            result["no_bet_gate"] = nb_gate
            if nb_gate["triggered"] and isinstance(result.get("best_value_bet"), dict):
                result["best_value_bet"] = dict(result["best_value_bet"], kelly=0.0, suppressed_by_no_bet=True)
            result["exchange_observation"] = {"exposure": exposure, "heat": market.heat(jc)}
        return result
    except Exception:
        logging.exception("量化计算失败 %s", jc.get("match_num"))
        return None


def build_quant_ai_brief(quant: dict[str, Any] | None) -> str | None:
    """Build a compact single-string summary for AI prompt injection (including value-vs-smart-money conflict alert)."""
    if not isinstance(quant, dict):
        return None
    probs = quant.get("probs") or {}
    if not probs.get("blended_1x2") and not probs.get("fundamental_1x2"):
        return None
    brief = format_brief_for_ai(quant)
    vb_conflict = _detect_vb_micro_conflict(quant.get("best_value_bet"), quant.get("microstructure"))
    if vb_conflict:
        brief += f"\n  ⚠ 资金反向冲突预警: 模型价值信号与必发指标背离（{'、'.join(vb_conflict)}），核对成交与价格，不能单凭挂单反向判断"
    return brief


def _format_value_bet_cn(vb: dict[str, Any]) -> str:
    """Translate raw market/selection keys (e.g. asian_handicap away(-0.25)) into intuitive Chinese."""
    market_map = {
        "asian_handicap": "亚盘",
        "over_under": "大小球",
        "jc": "竞彩",
        "polymarket": "PM",
    }
    side_map = {"home": "主胜", "draw": "平局", "away": "客胜"}
    mkt = market_map.get(str(vb.get("market") or ""), str(vb.get("market") or ""))
    sel = str(vb.get("selection") or "")

    if vb.get("market") == "over_under":
        if sel.startswith("over(") and sel.endswith(")"):
            sel_cn = f"大{sel[5:-1]}球"
        elif sel.startswith("under(") and sel.endswith(")"):
            sel_cn = f"小{sel[6:-1]}球"
        else:
            sel_cn = sel
    elif vb.get("market") == "asian_handicap":
        # selection format: "home(-0.25)" or "away(-0.25)" where number is home_handicap
        if sel.startswith("home(") and sel.endswith(")"):
            try:
                val = float(sel[5:-1])
                sel_cn = f"主({val:+g})" if val != 0 else "主(0)"
            except ValueError:
                sel_cn = sel
        elif sel.startswith("away(") and sel.endswith(")"):
            try:
                # Flip sign to away perspective: home -0.25 => away +0.25 (客受让)
                val = -float(sel[5:-1])
                sel_cn = f"客({val:+g})" if val != 0 else "客(0)"
            except ValueError:
                sel_cn = sel
        else:
            sel_cn = sel
    else:
        sel_cn = side_map.get(sel, sel)
    return f"{mkt} {sel_cn}"


def _extract_vb_side(vb: dict[str, Any] | None) -> str | None:
    if not isinstance(vb, dict):
        return None
    sel = str(vb.get("selection") or "").strip().lower()
    if sel.startswith("home"):
        return "home"
    if sel.startswith("away"):
        return "away"
    if sel.startswith("draw"):
        return "draw"
    return None


def _detect_vb_micro_conflict(vb: dict[str, Any] | None, micro: dict[str, Any] | None) -> list[str]:
    """Detect direct conflict between static model value bet and live Betfair microstructure signals."""
    side = _extract_vb_side(vb)
    if side not in ("home", "away") or not isinstance(micro, dict):
        return []
    liq = micro.get("liquidity_guard") or {}
    if liq.get("is_thin_market"):
        return []

    reasons: list[str] = []
    opp = "away" if side == "home" else "home"
    side_cn = {"home": "主胜", "away": "客胜"}[side]
    opp_cn = {"home": "主胜", "away": "客胜"}[opp]

    lob_comp = ((micro.get("betfair_lob") or {}).get("composite") or {}).get(side)
    if lob_comp is not None and float(lob_comp) <= -0.50:
        reasons.append(f"必发{side_cn}重度卖压({float(lob_comp):+.2f})")

    parity = micro.get("commission_parity") or {}
    if opp in (parity.get("true_hot_sides") or []):
        reasons.append(f"必发{opp_cn}扣佣倒挂真热")
    if side in (parity.get("lay_pressure_sides") or []):
        reasons.append(f"必发{side_cn}高水抛压")

    return reasons


def _build_quant_plain_guide(
    quant: dict[str, Any],
    vb_conflict: list[str],
) -> str:
    """Build a concise, jargon-free Chinese interpretation + actionable direction for the bottom of the quant card."""
    probs = quant.get("probs") or {}
    b = probs.get("blended_1x2") or {}
    g = quant.get("goals") or {}
    ua = quant.get("upset_alert") or {}
    micro = quant.get("microstructure") or {}
    coh = quant.get("coherence") or {}
    vb = quant.get("best_value_bet")

    h_p = float(b.get("home") or 0.0)
    a_p = float(b.get("away") or 0.0)
    fav_side = ua.get("favorite") or ("home" if h_p >= a_p else "away")
    fav_prob = h_p if fav_side == "home" else a_p
    fav_cn = "主胜" if fav_side == "home" else "客胜"
    dog_no_lose = "客不败（平/负）" if fav_side == "home" else "主不败（胜/平）"
    fav_no_lose = "主不败（胜/平）" if fav_side == "home" else "客不败（平/负）"

    u_score = int(ua.get("score") or 0)
    liq = micro.get("liquidity_guard") or {}
    is_thin = bool(liq.get("is_thin_market"))
    lob_comp = (micro.get("betfair_lob") or {}).get("composite") or {}
    parity = micro.get("commission_parity") or {}
    true_hots = parity.get("true_hot_sides") or []
    turnovers = micro.get("turnover_signals") or []

    # 1. Plain-language explanation of what the numbers mean (consistent with No-Bet, VB, Upset & LOB)
    explain_parts: list[str] = []
    dir_suggestion = ""
    nb_gate = quant.get("no_bet_gate") or {}
    h_lob = float(lob_comp.get("home") or 0.0)
    a_lob = float(lob_comp.get("away") or 0.0)
    vb_side = _extract_vb_side(vb)
    opp_lob_conflict = ""
    if not is_thin and vb_side == "away" and ("home" in true_hots or h_lob >= 0.50):
        opp_lob_conflict = f"必发主胜存在买墙({h_lob:+.2f})"
    elif not is_thin and vb_side == "home" and ("away" in true_hots or a_lob >= 0.50):
        opp_lob_conflict = f"必发客胜存在买墙({a_lob:+.2f})"

    if nb_gate.get("triggered"):
        nb_reasons = "；".join(nb_gate.get("reasons") or [])
        explain_parts.append(f"触发 No-Bet 放弃门控（{nb_reasons or '数据或结构不确定性偏高'}）")
        dir_suggestion = "<strong>建议放弃 / 仅观察</strong>（不建议执行）"
    elif vb and (vb_conflict or opp_lob_conflict):
        vb_cn = _format_value_bet_cn(vb)
        side_txt = "主队" if vb_side == "home" else ("客队" if vb_side == "away" else "平局")
        conflict_list = list(vb_conflict) + ([opp_lob_conflict] if opp_lob_conflict else [])
        explain_parts.append(
            f"量化底模与价值信号偏{side_txt}（{vb_cn} EV {vb['ev']*100:+.1f}%），但必发盘口存在反向挂单/分歧（{'、'.join(conflict_list)}），挂单不等于最终成交"
        )
        if u_score >= 30 and vb_side != fav_side:
            dir_suggestion = f"底模与盘口分歧且热门防冷（{u_score}分），慎博热门，可观望或轻仓顺应模型方向（<strong>{dog_no_lose}</strong>）"
        else:
            dir_suggestion = f"模型与盘口分歧，<strong>建议观望或轻仓防冷</strong>，避免重注单边"
    elif vb and not vb.get("suppressed_by_no_bet"):
        vb_cn = _format_value_bet_cn(vb)
        explain_parts.append(f"量化底模与市场定价存在正向错价（{vb_cn} EV {vb['ev']*100:+.1f}%）")
        if vb_side == "home":
            dir_suggestion = f"顺应模型价值方向，倾向<strong>主不败 / {vb_cn}</strong>"
        elif vb_side == "away":
            dir_suggestion = f"顺应模型价值方向，倾向<strong>客不败 / {vb_cn}</strong>"
        else:
            dir_suggestion = f"顺应模型价值方向，关注<strong>{vb_cn}</strong>"
    elif not is_thin and (
        any(float(v) >= 0.50 for v in lob_comp.values())
        or any(float(v) <= -0.50 for v in lob_comp.values())
        or true_hots
    ):
        if ("home" in true_hots or h_lob >= 0.50) and a_lob < 0.35:
            explain_parts.append("必发主胜一侧存在较强挂单买墙（注意挂单不等于真实成交）")
            if u_score >= 30 and fav_side == "home":
                dir_suggestion = f"主胜虽有挂单托底但防冷分偏高（{u_score}分），<strong>建议观望或防平</strong>"
            else:
                dir_suggestion = "倾向<strong>主胜</strong>" if h_p >= 0.50 and u_score < 30 else "倾向<strong>主不败（胜/平）</strong>"
        elif ("away" in true_hots or a_lob >= 0.50) and h_lob < 0.35:
            explain_parts.append("必发客胜一侧存在较强挂单买墙（注意挂单不等于真实成交）")
            if u_score >= 30 and fav_side == "away":
                dir_suggestion = f"客胜虽有挂单托底但防冷分偏高（{u_score}分），<strong>建议观望或防平</strong>"
            else:
                dir_suggestion = "倾向<strong>客胜</strong>" if a_p >= 0.50 and u_score < 30 else "倾向<strong>客不败（平/负）</strong>"
        elif h_lob <= -0.50:
            explain_parts.append("必发主胜方向卖压较重，主队难稳胜")
            dir_suggestion = "倾向<strong>客不败（平/负）</strong>"
        elif a_lob <= -0.50:
            explain_parts.append("必发客胜方向卖压较重，客队难稳胜")
            dir_suggestion = "倾向<strong>主不败（胜/平）</strong>"

    if not dir_suggestion:
        if u_score >= 55:
            explain_parts.append(f"热门方向冷门警报偏高（{u_score}分），资金与盘口不支持顺畅打出")
            dir_suggestion = f"倾向防冷，走<strong>{dog_no_lose}</strong>"
        elif u_score >= 30:
            explain_parts.append(f"热门有一定防冷压力（{u_score}分），不建议重注单博")
            dir_suggestion = f"倾向<strong>{fav_no_lose}</strong>或轻仓防受让"
        elif fav_prob >= 0.54:
            explain_parts.append(f"当前估计中{fav_cn}概率较高，需结合数据覆盖判断")
            dir_suggestion = f"倾向正路<strong>{fav_cn}</strong>"
        else:
            explain_parts.append("双方概率接近，属均势胶着局，无单边压倒优势")
            dir_suggestion = f"倾向<strong>{fav_no_lose}</strong>（稳健双选或观望）"

    # Append turnover / narrow-win nuance if present
    joined_t = " ".join(turnovers)
    if "平局换手" in joined_t:
        explain_parts.append("平局有大单换手，防有进球平局（如1-1）")
    elif "低位换手" in joined_t or "深让低总球" in str(coh.get("profile") or ""):
        explain_parts.append("防强队一球小胜难穿盘")
    elif "下盘高位换手" in joined_t:
        explain_parts.append("下盘高位换手否定爆大冷，但防下盘进球或平局")
    elif "双向买单" in joined_t:
        explain_parts.append("主客均有主力买单，利好双方进球")

    # 2. Goals suggestion
    ou_tip = ""
    if isinstance(g, dict) and isinstance(g.get("over_under"), dict):
        ou = g["over_under"]
        ov_p = float(ou.get("over_prob") or 0.5)
        line = ou.get("total_line", 2.5)
        if ov_p >= 0.58:
            ou_tip = f"；大小球偏<strong>大{line}球</strong>（预期总球 {g.get('expected_total', 0):.2f}）"
        elif ov_p <= 0.43:
            ou_tip = f"；大小球偏<strong>小{line}球</strong>（防小比分）"
        else:
            ou_tip = f"；大小球中性（大{line}球 {ov_p*100:.0f}%）"

    explain_txt = "；".join(explain_parts)
    return (
        "<div style='margin-top:6px;padding:7px 9px;background:#ffffff;border:1px solid #bae6fd;border-radius:6px;"
        "font-size:12px;color:#0f172a;line-height:1.6;'>"
        f"<div style='color:#0369a1;font-weight:700;margin-bottom:2px;'>💡 白话解读与建议方向</div>"
        f"<div><strong>怎么看：</strong>{html_lib.escape(explain_txt)}。</div>"
        f"<div><strong>建议方向：</strong>{dir_suggestion}{ou_tip}。</div>"
        "</div>"
    )


def build_quant_html(quant: dict[str, Any] | None, web_injury_note: str | None = None,
                     web_injury_detail: dict[str, Any] | None = None) -> str:
    """Render a clean, balanced HTML card (readable on desktop + fits mobile portrait) with always-visible Upset Index."""
    if not isinstance(quant, dict):
        return ""
    probs = quant.get("probs") or {}
    b = probs.get("blended_1x2")
    if not b:
        return ""

    f = probs.get("fundamental_1x2")
    g = quant.get("goals")
    vb = quant.get("best_value_bet")
    ua = quant.get("upset_alert") or {}

    mode_str = html_lib.escape(str(quant.get("source_label") or quant.get("model_mode") or "无基准"))
    u_score = int(ua.get("score") or 0)
    u_level = str(ua.get("level") or "NONE")

    # Always-visible Upset Index status pill in header
    if u_score >= 55:
        u_pill = f"<span style='display:inline-block;background:#fee2e2;color:#b91c1c;border:1px solid #fca5a5;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🔴 高危冷门 {u_score}分</span>"
    elif u_score >= 30:
        u_pill = f"<span style='display:inline-block;background:#fef3c7;color:#b45309;border:1px solid #fcd34d;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🟡 中危防冷 {u_score}分</span>"
    else:
        u_label = "低风险" if ua.get("favorite") else "均势格局"
        u_pill = f"<span style='display:inline-block;background:#dcfce7;color:#15803d;border:1px solid #86efac;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🟢 冷门指数 {u_score}分 · {u_label}</span>"

    # Row 1: Blended 1X2 + Base Model 1X2
    row1 = (
        f"<strong>融合1X2：</strong>主 <b>{b['home']*100:.1f}%</b> / 平 <b>{b['draw']*100:.1f}%</b> / 客 <b>{b['away']*100:.1f}%</b>"
    )
    if f:
        row1 += f" <span style='color:#64748b;font-size:12px;'>（底模 {f['home']*100:.1f}% / {f['draw']*100:.1f}% / {f['away']*100:.1f}%）</span>"

    # Row 2: Expected Goals + O/U + Asian Handicap (with 5-state breakdown for quarter lines)
    row2_parts: list[str] = []
    quad_pill = ""
    if g:
        ou = g.get("over_under") or {}
        ou_line = ou.get("total_line", 2.5)
        if ou.get("over_half_win_prob") or ou.get("over_half_loss_prob"):
            ou_fair = f" 公平<b>{ou['over_fair_odds']:.2f}</b>" if ou.get("over_fair_odds") else ""
            row2_parts.append(
                f"预期进球 <b>{g['lambda_home']:.2f} - {g['lambda_away']:.2f}</b>"
                f"（大{ou_line}球 全赢<b>{ou.get('over_full_win_prob', 0)*100:.1f}%</b>/半赢{ou.get('over_half_win_prob', 0)*100:.1f}%/半输{ou.get('over_half_loss_prob', 0)*100:.1f}%{ou_fair}）"
            )
        else:
            row2_parts.append(
                f"预期进球 <b>{g['lambda_home']:.2f} - {g['lambda_away']:.2f}</b>（大{ou_line}球 {ou.get('over_prob', 0)*100:.1f}%）"
            )
        ah = g.get("asian_handicap")
        if ah:
            h_line = ah["home_handicap"]
            h_str = f"{h_line:+g}" if h_line != 0 else "0"
            if ah.get("home_half_win_prob") or ah.get("home_half_loss_prob"):
                ah_fair = (
                    f" 公平{ah['home_fair_odds']:.2f}/{ah['away_fair_odds']:.2f}"
                    if ah.get("home_fair_odds") and ah.get("away_fair_odds")
                    else ""
                )
                row2_parts.append(
                    f"亚盘(主{h_str}) 全赢<b>{ah['home_full_win_prob']*100:.1f}%</b>/半赢{ah['home_half_win_prob']*100:.1f}%/半输{ah['home_half_loss_prob']*100:.1f}%/全输<b>{ah['home_full_loss_prob']*100:.1f}%</b>{ah_fair}"
                )
            else:
                row2_parts.append(
                    f"亚盘(主{h_str}) 主赢 <b>{ah['home_win_prob']*100:.1f}%</b> / 客赢 <b>{ah['away_win_prob']*100:.1f}%</b>"
                )
            tot_ref = g.get("expected_total")
            if isinstance(tot_ref, (int, float)):
                if abs(h_line) >= 1.0 and tot_ref <= 2.35:
                    quad_pill = "<span style='display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>⚠️ 深让×低总球·防赢球输盘</span>"
                elif abs(h_line) >= 1.0 and tot_ref >= 2.80:
                    quad_pill = "<span style='display:inline-block;background:#e0f2fe;color:#0369a1;border:1px solid #7dd3fc;padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>📐 深让×高总球</span>"
                elif abs(h_line) <= 0.25 and tot_ref >= 2.80:
                    quad_pill = "<span style='display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>⚡ 浅让×高总球·防开放对攻</span>"
                elif abs(h_line) <= 0.25 and tot_ref <= 2.35:
                    quad_pill = "<span style='display:inline-block;background:#f1f5f9;color:#334155;border:1px solid #cbd5e1;padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>🛡️ 浅让×低总球·偏小/平</span>"

    row2_html = f"<div style='margin-top:4px;color:#334155;'>{' &nbsp;|&nbsp; '.join(row2_parts)}</div>" if row2_parts else ""
    rs = (g or {}).get("recommended_scores") or {}
    rs_picks = rs.get("picks") or []
    score_html = ""
    if rs_picks:
        rs_str = " / ".join(f"<b>{html_lib.escape(str(x['score']))}</b>({float(x['prob'])*100:.1f}%)" for x in rs_picks)
        rs_reg = html_lib.escape(str(rs.get("regime") or ""))
        score_html = (
            "<div style='margin-top:4px;color:#1e293b;font-size:12px;'>"
            f"<strong>🎯 条件推演比分</strong> <span style='color:#64748b;'>[{rs_reg}]</span>：{rs_str}</div>"
        )

    if rs.get("raw_top"):
        score_html += "<div>未加权比分前三 " + " / ".join(
            f"{x['score']} ({x['prob']:.1%})" for x in rs["raw_top"]) + "</div>"
    ta = (g or {}).get("totals_analysis") or {}
    totals_html = ""
    if ta:
        md = ta.get("model_distribution") or {}
        curve = md.get("ou_curve") or {}
        c_str = " · ".join(
            f"大{k}球 <b>{curve[k]['over_prob']*100:.0f}%</b>"
            for k in ("1.5", "2.5", "3.5")
            if k in curve
        )
        top_b = " / ".join(
            f"<b>{html_lib.escape(str(x['bucket']))}</b>({float(x['prob'])*100:.0f}%)"
            for x in (ta.get("top_model_buckets") or [])[:3]
        )
        pm_c = [x for x in (ta.get("pm_totals_curve") or []) if x.get("vol", 0) >= 1000]
        pm_str = (
            " &nbsp;|&nbsp; PM大小 " + " / ".join(f"大{x['line']:g}球 <b>{x['pm_over']*100:.0f}%</b>" for x in pm_c[:2])
            if pm_c
            else ""
        )
        disp_str = f" · 离散D={md['dispersion']:.2f}" if md.get("dispersion") else ""
        sub_parts: list[str] = []
        if ta.get("top_value_jqs") and not (quant.get("no_bet_gate") or {}).get("triggered"):
            v_str = " / ".join(
                f"{html_lib.escape(str(x['bucket']))}@{x['odds']:.2f}(EV{x['ev']*100:+.1f}%)"
                for x in ta["top_value_jqs"]
            )
            sub_parts.append(f"竞彩总球下单EV：{v_str}")
        tempo_notes = ((ta.get("tempo") or {}).get("notes")) or []
        if tempo_notes:
            sub_parts.append("节奏：" + html_lib.escape("；".join(tempo_notes[:2])))
        if (ta.get("ou_lean") or {}).get("text"):
            sub_parts.append("盘口轨迹：" + html_lib.escape(str(ta["ou_lean"]["text"])))
        if (ta.get("bf_ou_flow") or {}).get("summary_text"):
            sub_parts.append("BF大小大单：" + html_lib.escape(str(ta["bf_ou_flow"]["summary_text"])))
        if ta.get("warnings"):
            sub_parts.append(f"<span style='color:#b45309;'>{html_lib.escape('；'.join(ta['warnings']))}</span>")
        sub_line = (
            f"<div style='font-size:11.5px;color:#475569;margin-top:2px;'>{' &nbsp;|&nbsp; '.join(sub_parts)}</div>"
            if sub_parts
            else ""
        )
        totals_html = (
            "<div style='margin-top:4px;color:#1e293b;font-size:12px;'>"
            f"<strong>⚽ 大小球与总进球</strong>：{c_str} &nbsp;|&nbsp; 高概率档 {top_b}{pm_str}"
            f"<span style='color:#64748b;font-size:11px;'>{disp_str}</span>"
            f"{sub_line}</div>"
        )
    if not ua.get("favorite"):
        u_pill = "<span>冷门风险未评估</span>"
    pm_values = (quant.get("cross_market_ev") or {}).get("polymarket", {})
    for side, label in (("home", "主胜"), ("draw", "平局"), ("away", "客胜")):
        theoretical = pm_values.get(side + "_theoretical_ev")
        if theoretical is None:
            continue
        ask_ev = pm_values.get(side + "_ev")
        gross = f"{ask_ev:+.1%}" if ask_ev is not None else "缺少卖价或深度"
        score_html += f"<div>PM {label} · 理论EV {theoretical:+.1%} · 一份卖一价毛EV {gross} · 净EV未核验</div>"
    ev_info = quant.get("evidence") or {}
    ev_grade = str(ev_info.get("grade") or "")
    ev_pill = ""
    if ev_grade:
        ev_colors = {
            "A": ("#e0f2fe", "#0369a1", "#7dd3fc"),
            "B": ("#f1f5f9", "#334155", "#cbd5e1"),
            "C": ("#fef3c7", "#92400e", "#fcd34d"),
            "D": ("#fee2e2", "#991b1b", "#fca5a5"),
        }
        ebg, efg, ebd = ev_colors.get(ev_grade, ("#f1f5f9", "#334155", "#cbd5e1"))
        ev_pill = (
            f"<span style='display:inline-block;background:{ebg};color:{efg};border:1px solid {ebd};"
            f"padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>"
            f"证据{html_lib.escape(ev_grade)}级</span>"
        )

    coh = quant.get("coherence") or {}
    coh_parts = [p for p in [coh.get("profile"), "；".join(coh.get("warnings") or [])] if p]
    coh_html = (
        "<div style='margin-top:4px;color:#475569;font-size:12px;'>"
        f"<strong>🧩 盘口画像：</strong>{html_lib.escape(' · '.join(coh_parts))}</div>"
        if coh_parts
        else ""
    )

    micro = quant.get("microstructure") or {}
    micro_hl = list(micro.get("highlights") or [])
    ctx_q = quant.get("context") or {}
    if ctx_q.get("shin_z") is not None and float(ctx_q["shin_z"]) >= 0.035:
        micro_hl.append(f"机构Shin防内幕z={float(ctx_q['shin_z']):.3f}")
    if isinstance(ctx_q.get("ah_lean"), dict) and ctx_q["ah_lean"].get("signal") not in (None, "", "平盘稳水"):
        micro_hl.append(f"亚盘真初:{ctx_q['ah_lean']['signal']}")
    micro_html = (
        "<div style='margin-top:4px;color:#0369a1;font-size:12px;'>"
        f"<strong>📊 微观因子：</strong>{html_lib.escape(' · '.join(micro_hl))}</div>"
        if micro_hl
        else ""
    )
    lu = ((quant.get("context") or {}).get("lineup_injury")) or {}
    lu_note = str(lu.get("summary_note") or "").strip()
    web_lu_note = str(web_injury_note or (quant.get("context") or {}).get("web_injury_note") or "").strip()
    lu_blocks: list[str] = []
    if lu_note:
        lu_blocks.append(
            "<div style='margin-top:4px;color:#0f766e;font-size:12px;'>"
            f"<strong>🏥 伤停/首发：</strong>{html_lib.escape(lu_note)}</div>"
        )
    if web_lu_note:
        is_risk = any(
            kw in web_lu_note
            for kw in ("缺阵", "伤停", "停赛", "未入", "无缘", "缺席", "前锋", "中锋", "主力", "核心", "门将", "轮换", "out", "injured", "suspended")
        ) and not any(k in web_lu_note for k in ("未见重大","未独立核实","未采信"))
        w_color = "#b45309" if is_risk else "#0f766e"
        w_prefix = "⚠️ 联网伤停/大名单风险：" if is_risk else "🏥 联网伤停检索："
        detail = web_injury_detail if isinstance(web_injury_detail, dict) else {}
        d_text = str(detail.get("text") or "").strip()
        d_url = str(detail.get("url") or "").strip()
        d_host = str(detail.get("host") or "").strip()
        if d_text and d_url.startswith("https://") and d_host:
            body = (
                f"{html_lib.escape(d_text)} "
                f"<a href='{html_lib.escape(d_url, quote=True)}' target='_blank' rel='noopener noreferrer nofollow' "
                f"style='color:inherit;text-decoration:underline;'>来源 {html_lib.escape(d_host)}</a>"
                "（内容未独立核实）"
            )
        else:
            body = html_lib.escape(web_lu_note)
        lu_blocks.append(
            f"<div style='margin-top:4px;color:{w_color};font-size:12px;font-weight:{'700' if is_risk else '400'};'>"
            f"<strong>{w_prefix}</strong>{body}</div>"
        )
    lu_html = "".join(lu_blocks)

    nb_gate = quant.get("no_bet_gate") or {}
    nb_pill = ""
    if nb_gate.get("triggered"):
        nb_pill = (
            "<span style='display:inline-block;background:#fee2e2;color:#991b1b;border:1px solid #fca5a5;"
            "padding:1px 6px;border-radius:10px;font-size:11px;font-weight:700;margin-left:5px;'>"
            "⛔ 建议放弃/观察</span>"
        )

    vb_conflict = _detect_vb_micro_conflict(vb, micro)
    badges: list[str] = []
    if nb_gate.get("triggered") and nb_gate.get("reasons"):
        nb_reasons = html_lib.escape("；".join(nb_gate.get("reasons") or []))
        badges.append(
            "<span style='display:inline-block;background:#fee2e2;color:#991b1b;border:1px solid #fca5a5;"
            "padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
            f"⛔ No-Bet 放弃门控：{nb_reasons}</span>"
        )
    if vb:
        vb_cn = html_lib.escape(_format_value_bet_cn(vb))
        if vb.get("suppressed_by_no_bet"):
            badges.append(
                f"<span style='display:inline-block;background:#f1f5f9;color:#475569;border:1px solid #cbd5e1;padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
                f"🔍 观察信号（No-Bet已抑制仓位）：{vb_cn} EV {vb['ev']*100:+.1f}%（建议仓位 0.0%）</span>"
            )
        elif vb_conflict:
            conf_txt = html_lib.escape("、".join(vb_conflict))
            badges.append(
                f"<span style='display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
                f"⚠️ 价值与资金背离：{vb_cn} EV {vb['ev']*100:+.1f}%（{conf_txt}，慎盲信底模）</span>"
            )
        else:
            sh_s = (
                f" · BM收缩×{float(vb['kelly_shrink']):.2f}"
                if (vb.get("kelly_shrink") is not None and float(vb["kelly_shrink"]) < 0.95)
                else ""
            )
            badges.append(
                f"<span style='display:inline-block;background:#dcfce7;color:#166534;border:1px solid #86efac;padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
                f"💎 价值信号：{vb_cn} EV {vb['ev']*100:+.1f}%（建议仓位 {vb['kelly']*100:.1f}%{sh_s}）</span>"
            )
    if u_score >= 30 and ua.get("reasons"):
        is_high = u_level == "HIGH"
        bg, fg, bd = ("#fee2e2", "#991b1b", "#fca5a5") if is_high else ("#fef3c7", "#92400e", "#fcd34d")
        reasons = html_lib.escape("；".join(ua.get("reasons") or []))
        badges.append(
            f"<span style='display:inline-block;background:{bg};color:{fg};border:1px solid {bd};padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 0;'>"
            f"⚠ 冷门触发项：{reasons}</span>"
        )

    badge_html = f"<div style='margin-top:5px;'>{''.join(badges)}</div>" if badges else ""
    legend_html = (
        "<div style='margin-top:6px;padding-top:5px;border-top:1px dashed #bae6fd;font-size:11.5px;color:#64748b;line-height:1.5;'>"
        "注：市场反演与原始赔率同源，风险分不是概率；亚盘=亚洲让球盘（主-0.25即主让平半，对应客+0.25受让）；Kaunitz=跨市错价EV，Franck=必发vs欧赔领先差，LOB=必发挂牌与大单失衡度。"
        "</div>"
    )

    return (
        "<div style='background:#f0f9ff;border:1px solid #bae6fd;border-left:4px solid #0284c7;"
        "border-radius:8px;padding:9px 12px;margin:8px 0;font-size:12.5px;color:#0f172a;line-height:1.65;'>"
        f"<div style='font-weight:700;color:#0369a1;font-size:13px;margin-bottom:4px;'>📐 赛前量化模型 "
        f"<span style='font-weight:400;color:#64748b;font-size:11.5px;'>[{mode_str}]</span>{u_pill}{ev_pill}{quad_pill}{nb_pill}</div>"
        f"<div>{row1}</div>"
        f"{row2_html}{score_html}{totals_html}{coh_html}{micro_html}{lu_html}{badge_html}{legend_html}</div>"
    )


def build_quant_fallback_strategies(eligible_items: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Pure-quantitative 4-tier strategy builder (fallback when LLM hits 429 or timeout).
    Produces the exact `_strategies` schema expected by gsheets_manager.validate_and_build_strategies:
    稳胆 / 二串≥2.0 / 二串≥3.0 / 博单≥10.0 / 风险避坑.
    """
    if not eligible_items:
        return {}

    all_legs: list[dict[str, Any]] = []
    risk_candidates: list[tuple[float, str]] = []

    for it in eligible_items:
        jc = it.get("jc") or {}
        mnum = str(jc.get("match_num") or "").strip()
        if not mnum:
            continue
        quant = it.get("quant") or {}
        probs_b = (quant.get("probs") or {}).get("blended_1x2") or {}
        ua = quant.get("upset_alert") or {}
        u_score = int(ua.get("score") or 0)
        pin = jc.get("pin_factor") or {}


        favorite = market.favorite(jc)
        evs = pin.get("jc_evs") or pin.get("evs") or []
        fav_ev = evs[market.SIDES.index(favorite)] if favorite and len(evs) == 3 else None
        # Collect 风险避坑 candidates
        if u_score >= 30:
            reasons = "；".join((ua.get("reasons") or [])[:2])
            risk_candidates.append((float(u_score), f"{mnum} {jc.get('home')}vs{jc.get('away')}（冷门指数{u_score}分：{reasons}）"))
        elif fav_ev is not None and fav_ev <= -18.0:
            worst = fav_ev
            risk_candidates.append((abs(worst), f"{mnum} {jc.get('home')}vs{jc.get('away')}（热门竞彩EV低至{worst:.1f}%，赔率严重透支）"))

        # 1. HAD legs (胜 / 平 / 负)
        had = market.triple(jc.get("had"))
        values = [probs_b.get(k) for k in market.SIDES]
        if ((quant.get("evidence") or {}).get("grade") not in ("A","B")
                or not all(type(p) in (int,float) and 0<=p<=1 for p in values)
                or abs(sum(values)-1)>.001):
            continue
        if had:
            for idx, (pick, side_key) in enumerate((("胜", "home"), ("平", "draw"), ("负", "away"))):
                try:
                    odd = float(had[idx])
                except (TypeError, ValueError):
                    continue
                if odd <= 1.0:
                    continue
                p = probs_b[side_key]
                ev = p * odd - 1.0
                is_fav = side_key == favorite
                eff_risk = u_score if is_fav else max(20, u_score)
                if not ua or ("favorite" in ua and not ua["favorite"]):
                    eff_risk = 100
                all_legs.append(
                    {
                        "match_num": mnum,
                        "home": jc.get("home", ""),
                        "away": jc.get("away", ""),
                        "pick": pick,
                        "odd": odd,
                        "prob": p,
                        "ev": ev,
                        "risk": eff_risk, "is_favorite": is_fav,
                    }
                )

        # Do not infer independent HHAD edge by inverting the very same HHAD prices.

    if not all_legs:
        return {"风险避坑": max(risk_candidates)[1]} if risk_candidates else {}

    # Best leg per match for steady / value combos
    strategies: dict[str, Any] = {}

    # Tier 1: 稳胆 (1 leg, MUST be a genuine low-odds steady favorite: odd in [1.18, 1.85], prob >= 54%, low upset risk)
    steady_cands = [
        lg for lg in all_legs
        if lg["ev"]>0 and lg["is_favorite"] and 1.18 <= lg["odd"] <= 1.85 and lg["prob"] >= 0.54 and lg["risk"] < 30
    ]
    if steady_cands:
        best_s = max(steady_cands, key=lambda x: x["prob"] * (1.0 + max(min(x["ev"], 0.15), -0.18)) - x["risk"] * 0.003)
        strategies["稳胆"] = {
            "legs": [{"match_num": best_s["match_num"], "pick": best_s["pick"]}],
            "reason": f"量化兜底精选：融合概率{best_s['prob']*100:.1f}%，赔率{best_s['odd']:.2f}（EV {best_s['ev']*100:+.1f}%），冷门风险低",
        }

    # Helper to pick best 2-leg combo across distinct matches
    def _best_two_leg(min_odd: float, max_odd: float, mode: str) -> tuple[list[dict[str, Any]], float, float] | None:
        # Keep top 2 candidate legs per match to keep combinatorics fast
        by_m: dict[str, list[dict[str, Any]]] = {}
        for lg in all_legs:
            by_m.setdefault(lg["match_num"], []).append(lg)
        pruned: list[dict[str, Any]] = []
        for m_legs in by_m.values():
            m_legs.sort(key=lambda x: (x["prob"] if mode == "safe" else x["ev"]), reverse=True)
            pruned.extend(m_legs[:2])

        best_pair = None
        best_score = -1e9
        for a, b in combinations(pruned, 2):
            if a["match_num"] == b["match_num"]:
                continue
            tot_o = a["odd"] * b["odd"]
            if tot_o < min_odd or tot_o > max_odd:
                continue
            tot_p = a["prob"] * b["prob"]
            tot_ev = tot_p * tot_o - 1.0
            if tot_ev<=0:
                continue
            if mode == "safe":
                if a["risk"] >= 55 or b["risk"] >= 55:
                    continue
                sc = tot_p * (1.0 + max(tot_ev, -0.25))
            else:
                sc = tot_ev + 0.35 * tot_p
            if sc > best_score:
                best_score = sc
                best_pair = ([a, b], tot_o, tot_p)
        return best_pair

    # Tier 2: 二串≥2.0
    c2 = _best_two_leg(2.0, 3.6, mode="safe") or _best_two_leg(2.0, 5.0, mode="value")
    if c2:
        legs2, o2, p2 = c2
        strategies["二串≥2.0"] = {
            "legs": [{"match_num": x["match_num"], "pick": x["pick"]} for x in legs2],
            "reason": f"量化稳健二串：总赔{o2:.2f}，融合命中率{p2*100:.1f}%（EV {(p2*o2-1)*100:+.1f}%）",
        }

    # Tier 3: 二串≥3.0
    c3 = _best_two_leg(3.0, 7.5, mode="value")
    if c3:
        legs3, o3, p3 = c3
        strategies["二串≥3.0"] = {
            "legs": [{"match_num": x["match_num"], "pick": x["pick"]} for x in legs3],
            "reason": f"量化价值三倍串：总赔{o3:.2f}，融合命中率{p3*100:.1f}%（EV {(p3*o3-1)*100:+.1f}%）",
        }

    # Tier 4: 博单≥10.0 (2~4 legs, prioritize highest EV legs)
    by_m_ev: dict[str, dict[str, Any]] = {}
    for lg in all_legs:
        if lg["odd"] < 1.55:
            continue
        cur = by_m_ev.get(lg["match_num"])
        if cur is None or lg["ev"] > cur["ev"]:
            by_m_ev[lg["match_num"]] = lg
    ev_pool = sorted(by_m_ev.values(), key=lambda x: x["ev"], reverse=True)[:6]
    best_bo = None
    best_bo_sc = -1e9
    for k in (3, 4, 2):
        if len(ev_pool) < k:
            continue
        for comb in combinations(ev_pool, k):
            tot_o = 1.0
            tot_p = 1.0
            for x in comb:
                tot_o *= x["odd"]
                tot_p *= x["prob"]
            if 10.0 <= tot_o <= 45.0 and tot_p*tot_o>1:
                sc = (tot_p * tot_o - 1.0) + 0.5 * tot_p
                if sc > best_bo_sc:
                    best_bo_sc = sc
                    best_bo = (list(comb), tot_o, tot_p)
        if best_bo:
            break
    if best_bo:
        legs_b, ob, pb = best_bo
        strategies["博单≥10.0"] = {
            "legs": [{"match_num": x["match_num"], "pick": x["pick"]} for x in legs_b],
            "reason": f"量化高赔价值博单({len(legs_b)}串1)：总赔{ob:.2f}，融合命中率{pb*100:.1f}%（EV {(pb*ob-1)*100:+.1f}%）",
        }

    if risk_candidates:
        risk_candidates.sort(key=lambda x: x[0], reverse=True)
        strategies["风险避坑"] = "；".join(txt for _, txt in risk_candidates[:2])

    return strategies
