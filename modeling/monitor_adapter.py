"""Adapter connecting the modeling package to jc_polymarket_monitor.py with zero-crash isolation."""

from __future__ import annotations

import html as html_lib
import re
from itertools import combinations
from typing import Any

from modeling.cache import ModelingCache
from modeling.entity_mapper import cn_to_en_key, match_team_in_candidates
from modeling.signal_engine import MatchInput, analyze_match, format_brief_for_ai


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
    """Compute Betfair bookmaker worst-case net loss divided by total matched volume (currency-based)."""
    if not isinstance(jc, dict):
        return None
    bf500 = jc.get("bf500")
    if isinstance(bf500, dict) and (bf500.get("total_vol") or 0) > 0 and bf500.get("sides"):
        tot = float(bf500["total_vol"])
        pnls: list[float] = []
        for s in bf500["sides"]:
            raw_pnl = str(s.get("pnl") or "").replace(",", "").strip()
            try:
                pnls.append(float(raw_pnl))
            except ValueError:
                continue
        if pnls and min(pnls) < 0:
            return round(abs(min(pnls)) / tot, 4)

    arb = jc.get("bf_arb") or jc.get("arb")
    if isinstance(arb, dict) and (arb.get("total_vol") or 0) > 0 and arb.get("sides"):
        tot = float(arb["total_vol"])
        pnls = []
        for s in arb["sides"]:
            try:
                pnls.append(tot - float(s["vol"]) * float(s["odd"]))
            except (KeyError, TypeError, ValueError):
                continue
        if pnls and min(pnls) < 0:
            return round(abs(min(pnls)) / tot, 4)

    bfi = jc.get("bfindex")
    if isinstance(bfi, dict) and (bfi.get("total_vol") or 0) >= 5000 and len(bfi.get("sides") or []) >= 3:
        tot = float(bfi["total_vol"])
        pnls = []
        for s in bfi["sides"][:3]:
            try:
                v = float(s.get("vol") or 0)
                p = float(s.get("price") or s.get("bid_price") or 0)
                if v > 0 and p > 1.0:
                    pnls.append(tot - v * p)
            except (TypeError, ValueError):
                continue
        if len(pnls) == 3 and min(pnls) < 0:
            return round(abs(min(pnls)) / tot, 4)
    return None


def _extract_pm_signals(pm_data: dict[str, Any] | None, home_name: str, away_name: str) -> tuple[dict[str, float] | None, float | None, float]:
    if not isinstance(pm_data, dict):
        return None, None, 0.0
    vol = float(pm_data.get("total_vol") or 0.0)
    m1x2 = pm_data.get("1x2") or {}
    if not m1x2:
        return None, None, vol

    # Identify top-probability PM outcome for OBI & favorite alignment
    top_k = max(m1x2, key=lambda k: float((m1x2[k] or {}).get("prob") or 0.0))
    top_obj = m1x2.get(top_k) or {}
    pm_fav_obi = top_obj.get("obi")
    try:
        pm_fav_obi = float(pm_fav_obi) if pm_fav_obi is not None else None
    except (TypeError, ValueError):
        pm_fav_obi = None

    pm_probs: dict[str, float] = {}
    non_draw_keys: list[str] = []
    for k, obj in m1x2.items():
        if not isinstance(obj, dict) or obj.get("prob") is None:
            continue
        p = float(obj["prob"]) / 100.0
        kl = str(k).lower()
        if "draw" in kl or "tie" in kl or "平" in kl:
            pm_probs["draw"] = p
        else:
            non_draw_keys.append(k)

    if non_draw_keys:
        h_matched = match_team_in_candidates(home_name, non_draw_keys, min_ratio=0.55)
        a_matched = match_team_in_candidates(away_name, non_draw_keys, min_ratio=0.55)
        if h_matched and h_matched != a_matched:
            pm_probs["home"] = float(m1x2[h_matched]["prob"]) / 100.0
        if a_matched and a_matched != h_matched:
            pm_probs["away"] = float(m1x2[a_matched]["prob"]) / 100.0
        # If one side matched and exactly 2 non-draw keys exist, infer the other side
        if len(non_draw_keys) == 2:
            if "home" in pm_probs and "away" not in pm_probs:
                other = next(k for k in non_draw_keys if k != h_matched)
                pm_probs["away"] = float(m1x2[other]["prob"]) / 100.0
            elif "away" in pm_probs and "home" not in pm_probs:
                other = next(k for k in non_draw_keys if k != a_matched)
                pm_probs["home"] = float(m1x2[other]["prob"]) / 100.0
    return (pm_probs or None), pm_fav_obi, vol


def _extract_bf_hot_index(jc: dict[str, Any]) -> float | None:
    bf500 = jc.get("bf500") or {}
    sides = bf500.get("sides") or []
    hots = []
    for s in sides:
        try:
            h = float(s.get("hot"))
            hots.append(h)
        except (TypeError, ValueError):
            continue
    return max(hots) if hots else None


def _extract_total_line_and_odds(
    jc: dict[str, Any],
    pm_data: dict[str, Any] | None = None,
) -> tuple[float, tuple[float, float] | None]:
    """Extract real O/U line and (over_odds, under_odds) from BFindex OU or Polymarket totals."""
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
            if isinstance(v, dict) and "半场" not in str(k) and "half" not in str(k).lower()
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


def run_prematch_quant(
    jc: dict[str, Any],
    pm_data: dict[str, Any] | None = None,
    cache: ModelingCache | None = None,
    enable_network: bool = True,
) -> dict[str, Any] | None:
    """Safely run pre-match quantitative modeling for a single monitor item."""
    try:
        euro_odds = _parse_odds_triple(jc.get("euro_pin")) or _parse_odds_triple(jc.get("euro"))
        jc_odds = _parse_odds_triple(jc.get("had"))
        asian_str = str(jc.get("asian") or jc.get("ns_asian") or "").strip() or None
        pm_probs, pm_fav_obi, pm_vol = _extract_pm_signals(pm_data, jc.get("home", ""), jc.get("away", ""))
        bf_hot = _extract_bf_hot_index(jc)
        bf_bt_std = None
        if jc.get("bf_big_trades"):
            try:
                from bfindex_csv_parser import summarize_std_big_trades
                bf_bt_std = summarize_std_big_trades(jc["bf_big_trades"])
            except Exception:
                bf_bt_std = None

        bfi = jc.get("bfindex") if isinstance(jc.get("bfindex"), dict) else {}
        bf_sides = bfi.get("sides") if isinstance(bfi.get("sides"), list) else None
        bf_prices = None
        bf_lay_prices = None
        if bf_sides and len(bf_sides) >= 3:
            bf_prices = _parse_odds_triple([s.get("price") or s.get("bid_price") for s in bf_sides[:3]])
            bf_lay_prices = _parse_odds_triple([s.get("ask_price") for s in bf_sides[:3]])
        if bf_prices is None:
            bf_prices = _parse_odds_triple(jc.get("bf_back"))
        if bf_lay_prices is None:
            bf_lay_prices = _parse_odds_triple(jc.get("bf_lay"))
        # 若 Odds API 缺该联赛/额度耗尽，以必发标盘赔率作为 sharp 市场锚，避免完全裸奔于小样本历史均值
        if euro_odds is None and bf_prices is not None:
            euro_odds = bf_prices

        total_line, total_odds = _extract_total_line_and_odds(jc, pm_data)
        soft_odds = _parse_odds_triple(jc.get("euro_soft"))
        ah_split = jc.get("ah_water_split")
        kelly_var = _parse_float_triple(jc.get("kelly_var"))
        bf_net_loss_ratio = calc_bf_net_loss_ratio(jc)
        espn_event_id = str(jc.get("espn_event_id") or "").strip() or None

        inp = MatchInput(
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
            bf_net_loss_ratio=bf_net_loss_ratio,
            espn_event_id=espn_event_id,
        )
        return analyze_match(inp, cache=cache, enable_network=enable_network)
    except Exception:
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
        brief += f"\n  ⚠ 资金反向冲突预警: 静态底模价值信号与必发真金白银背离（{'、'.join(vb_conflict)}），优先采信必发资金方向，严禁盲信底模高EV"
    return brief


def _format_value_bet_cn(vb: dict[str, Any]) -> str:
    """Translate raw market/selection keys (e.g. asian_handicap away(-0.25)) into intuitive Chinese."""
    market_map = {
        "asian_handicap": "亚盘",
        "jc": "竞彩",
        "polymarket": "PM",
    }
    side_map = {"home": "主胜", "draw": "平局", "away": "客胜"}
    mkt = market_map.get(str(vb.get("market") or ""), str(vb.get("market") or ""))
    sel = str(vb.get("selection") or "")

    if vb.get("market") == "asian_handicap":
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
    fav_side = "home" if h_p >= a_p else "away"
    fav_prob = max(h_p, a_p)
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

    # 1. Plain-language explanation of what the numbers mean
    explain_parts: list[str] = []
    dir_suggestion = ""

    if vb and vb_conflict:
        vb_side = _extract_vb_side(vb)
        vb_cn = "主队" if vb_side == "home" else "客队"
        opp_no_lose = "客不败（平/负）" if vb_side == "home" else "主不败（胜/平）"
        opp_ah = "客(0)/受让" if vb_side == "home" else "主(0)/受让"
        explain_parts.append(f"静态历史底模虽偏看好{vb_cn}，但必发真金白银正在反向走弱（{'、'.join(vb_conflict)}），优先信资金、别盲信历史底模")
        dir_suggestion = f"避开{vb_cn}单胜，倾向<strong>{opp_no_lose}</strong>（亚盘走{opp_ah}）"
    elif not is_thin and (
        any(float(v) >= 0.50 for v in lob_comp.values())
        or any(float(v) <= -0.50 for v in lob_comp.values())
        or true_hots
    ):
        h_lob = float(lob_comp.get("home") or 0.0)
        a_lob = float(lob_comp.get("away") or 0.0)
        if ("home" in true_hots or h_lob >= 0.50) and a_lob < 0.35:
            explain_parts.append("必发盘口资金明显给主胜托底")
            dir_suggestion = "倾向<strong>主胜</strong>" if h_p >= 0.50 and u_score < 30 else "倾向<strong>主不败（胜/平）</strong>"
        elif ("away" in true_hots or a_lob >= 0.50) and h_lob < 0.35:
            explain_parts.append("必发盘口资金明显给客胜托底")
            dir_suggestion = "倾向<strong>客胜</strong>" if a_p >= 0.50 and u_score < 30 else "倾向<strong>客不败（平/负）</strong>"
        elif h_lob <= -0.50:
            explain_parts.append("必发主胜方向卖压很重，主队难稳胜")
            dir_suggestion = "倾向<strong>客不败（平/负）</strong>"
        elif a_lob <= -0.50:
            explain_parts.append("必发客胜方向卖压很重，客队难稳胜")
            dir_suggestion = "倾向<strong>主不败（胜/平）</strong>"

    if not dir_suggestion:
        if u_score >= 55:
            explain_parts.append(f"热门方向冷门警报偏高（{u_score}分），资金与盘口不支持顺畅打出")
            dir_suggestion = f"倾向防冷，走<strong>{dog_no_lose}</strong>"
        elif u_score >= 30:
            explain_parts.append(f"热门有一定防冷压力（{u_score}分），不建议重注单博")
            dir_suggestion = f"倾向<strong>{fav_no_lose}</strong>或轻仓防受让"
        elif fav_prob >= 0.54:
            explain_parts.append(f"市场与底模对{fav_cn}较为一致，属清晰正路格局")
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


def build_quant_html(quant: dict[str, Any] | None, web_injury_note: str | None = None) -> str:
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

    mode_str = html_lib.escape(str(quant.get("model_mode") or "sharp_only"))
    u_score = int(ua.get("score") or 0)
    u_level = str(ua.get("level") or "NONE")

    # Always-visible Upset Index status pill in header
    if u_score >= 55:
        u_pill = f"<span style='display:inline-block;background:#fee2e2;color:#b91c1c;border:1px solid #fca5a5;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🔴 高危冷门 {u_score}分</span>"
    elif u_score >= 30:
        u_pill = f"<span style='display:inline-block;background:#fef3c7;color:#b45309;border:1px solid #fcd34d;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🟡 中危防冷 {u_score}分</span>"
    else:
        u_label = "低危正路" if ua.get("favorite") else "均势格局"
        u_pill = f"<span style='display:inline-block;background:#dcfce7;color:#15803d;border:1px solid #86efac;padding:1px 7px;border-radius:10px;font-size:11.5px;font-weight:700;margin-left:6px;'>🟢 冷门指数 {u_score}分 · {u_label}</span>"

    # Row 1: Blended 1X2 + Base Model 1X2
    row1 = (
        f"<strong>融合1X2：</strong>主 <b>{b['home']*100:.1f}%</b> / 平 <b>{b['draw']*100:.1f}%</b> / 客 <b>{b['away']*100:.1f}%</b>"
    )
    if f:
        row1 += f" <span style='color:#64748b;font-size:12px;'>（底模 {f['home']*100:.1f}% / {f['draw']*100:.1f}% / {f['away']*100:.1f}%）</span>"

    # Row 2: Expected Goals + O/U + Asian Handicap
    row2_parts: list[str] = []
    if g:
        ou = g.get("over_under") or {}
        row2_parts.append(
            f"预期进球 <b>{g['lambda_home']:.2f} - {g['lambda_away']:.2f}</b>（大{ou.get('total_line', 2.5)}球 {ou.get('over_prob', 0)*100:.1f}%）"
        )
        ah = g.get("asian_handicap")
        if ah:
            h_line = ah["home_handicap"]
            h_str = f"{h_line:+g}" if h_line != 0 else "0"
            row2_parts.append(
                f"亚盘(主{h_str}) 主赢 <b>{ah['home_win_prob']*100:.1f}%</b> / 客赢 <b>{ah['away_win_prob']*100:.1f}%</b>"
            )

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
    micro_hl = micro.get("highlights") or []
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
        ) and "未见重大" not in web_lu_note
        w_color = "#b45309" if is_risk else "#0f766e"
        w_prefix = "⚠️ 联网伤停/大名单风险：" if is_risk else "🏥 联网伤停检索："
        lu_blocks.append(
            f"<div style='margin-top:4px;color:{w_color};font-size:12px;font-weight:{'700' if is_risk else '400'};'>"
            f"<strong>{w_prefix}</strong>{html_lib.escape(web_lu_note)}</div>"
        )
    lu_html = "".join(lu_blocks)

    vb_conflict = _detect_vb_micro_conflict(vb, micro)
    badges: list[str] = []
    if vb:
        vb_cn = html_lib.escape(_format_value_bet_cn(vb))
        if vb_conflict:
            conf_txt = html_lib.escape("、".join(vb_conflict))
            badges.append(
                f"<span style='display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #fcd34d;padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
                f"⚠️ 价值与资金背离：{vb_cn} EV {vb['ev']*100:+.1f}%（{conf_txt}，慎盲信底模）</span>"
            )
        else:
            badges.append(
                f"<span style='display:inline-block;background:#dcfce7;color:#166534;border:1px solid #86efac;padding:2px 8px;border-radius:4px;font-size:12px;font-weight:700;margin:2px 6px 2px 0;'>"
                f"💎 价值信号：{vb_cn} EV {vb['ev']*100:+.1f}%（建议仓位 {vb['kelly']*100:.1f}%）</span>"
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
    guide_html = _build_quant_plain_guide(quant, vb_conflict)
    legend_html = (
        "<div style='margin-top:6px;padding-top:5px;border-top:1px dashed #bae6fd;font-size:11.5px;color:#64748b;line-height:1.5;'>"
        "注：底模基于攻防统计与 Dixon-Coles 推导；亚盘=亚洲让球盘（主-0.25即主让平半，对应客+0.25受让）；Kaunitz=跨市错价EV，Franck=必发vs欧赔领先差，LOB=必发挂牌与大单失衡度。"
        "</div>"
    )

    return (
        "<div style='background:#f0f9ff;border:1px solid #bae6fd;border-left:4px solid #0284c7;"
        "border-radius:8px;padding:9px 12px;margin:8px 0;font-size:12.5px;color:#0f172a;line-height:1.65;'>"
        f"<div style='font-weight:700;color:#0369a1;font-size:13px;margin-bottom:4px;'>📐 赛前量化底模 "
        f"<span style='font-weight:400;color:#64748b;font-size:11.5px;'>[{mode_str}]</span>{u_pill}{ev_pill}</div>"
        f"<div>{row1}</div>"
        f"{row2_html}{score_html}{coh_html}{micro_html}{lu_html}{badge_html}{guide_html}{legend_html}</div>"
    )


def build_quant_fallback_strategies(eligible_items: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Pure-quantitative 4-tier strategy builder (fallback when Gemini/LLM hits 429 or timeout).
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
        pin_probs = pin.get("pin_probs") or []

        # Collect 风险避坑 candidates
        if u_score >= 30:
            reasons = "；".join((ua.get("reasons") or [])[:2])
            risk_candidates.append((float(u_score), f"{mnum} {jc.get('home')}vs{jc.get('away')}（冷门指数{u_score}分：{reasons}）"))
        elif pin.get("evs") and min(pin["evs"]) <= -18.0:
            worst = min(pin["evs"])
            risk_candidates.append((abs(worst), f"{mnum} {jc.get('home')}vs{jc.get('away')}（热门竞彩EV低至{worst:.1f}%，赔率严重透支）"))

        # 1. HAD legs (胜 / 平 / 负)
        had = jc.get("had")
        if isinstance(had, (list, tuple)) and len(had) >= 3:
            raw_inv = [1.0 / float(o) for o in had[:3] if o and float(o) > 1.0]
            inv_sum = sum(raw_inv) if len(raw_inv) == 3 else 0.0
            for idx, (pick, side_key) in enumerate((("胜", "home"), ("平", "draw"), ("负", "away"))):
                try:
                    odd = float(had[idx])
                except (TypeError, ValueError):
                    continue
                if odd <= 1.0:
                    continue
                p = probs_b.get(side_key)
                if p is None and len(pin_probs) >= 3:
                    p = float(pin_probs[idx]) / 100.0
                if p is None and inv_sum > 0:
                    p = (1.0 / odd) / inv_sum
                p = float(p or 0.0)
                ev = p * odd - 1.0
                is_fav = (odd == min(float(x) for x in had[:3]))
                eff_risk = u_score if is_fav else max(0, 20 - u_score // 3)
                all_legs.append(
                    {
                        "match_num": mnum,
                        "home": jc.get("home", ""),
                        "away": jc.get("away", ""),
                        "pick": pick,
                        "odd": odd,
                        "prob": p,
                        "ev": ev,
                        "risk": eff_risk,
                    }
                )

        # 2. HHAD legs (让胜 / 让平 / 让负)
        hhad = jc.get("hhad")
        if isinstance(hhad, (list, tuple)) and len(hhad) >= 3:
            valid_hh = [float(o) for o in hhad[:3] if o and float(o) > 1.0]
            if len(valid_hh) == 3:
                inv_s = sum(1.0 / o for o in valid_hh)
                for idx, pick in enumerate(("让胜", "让平", "让负")):
                    odd = valid_hh[idx]
                    p = (1.0 / odd) / inv_s
                    ev = p * odd - 1.0
                    all_legs.append(
                        {
                            "match_num": mnum,
                            "home": jc.get("home", ""),
                            "away": jc.get("away", ""),
                            "pick": pick,
                            "odd": odd,
                            "prob": p,
                            "ev": ev,
                            "risk": max(15, u_score // 2),
                        }
                    )

    if not all_legs:
        return {}

    # Best leg per match for steady / value combos
    strategies: dict[str, Any] = {}

    # Tier 1: 稳胆 (1 leg, MUST be a genuine low-odds steady favorite: odd in [1.18, 1.85], prob >= 54%, low upset risk)
    steady_cands = [
        lg for lg in all_legs
        if 1.18 <= lg["odd"] <= 1.85 and lg["prob"] >= 0.54 and lg["risk"] < 35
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
            if 10.0 <= tot_o <= 45.0:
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
