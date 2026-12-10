"""Adapter connecting the modeling package to jc_polymarket_monitor.py with zero-crash isolation."""

from __future__ import annotations

import html as html_lib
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
        if bf_sides and len(bf_sides) >= 3:
            bf_prices = _parse_odds_triple([s.get("price") or s.get("bid_price") for s in bf_sides[:3]])
        if bf_prices is None:
            bf_prices = _parse_odds_triple(jc.get("bf_back"))

        inp = MatchInput(
            league=str(jc.get("league") or ""),
            home=str(jc.get("home") or ""),
            away=str(jc.get("away") or ""),
            euro_odds=euro_odds,
            jc_odds=jc_odds,
            asian_str=asian_str,
            pm_probs=pm_probs,
            pm_fav_obi=pm_fav_obi,
            pm_vol=pm_vol,
            bf_fav_hot_index=bf_hot,
            bf_big_trade_std=bf_bt_std,
            bf_prices=bf_prices,
            bf_sides=bf_sides,
        )
        return analyze_match(inp, cache=cache, enable_network=enable_network)
    except Exception:
        return None


def build_quant_ai_brief(quant: dict[str, Any] | None) -> str | None:
    """Build a compact single-string summary for Gemini AI prompt injection (minimizes token usage)."""
    if not isinstance(quant, dict):
        return None
    probs = quant.get("probs") or {}
    if not probs.get("blended_1x2") and not probs.get("fundamental_1x2"):
        return None
    return format_brief_for_ai(quant)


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


def build_quant_html(quant: dict[str, Any] | None) -> str:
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

    micro = quant.get("microstructure") or {}
    micro_hl = micro.get("highlights") or []
    micro_html = (
        "<div style='margin-top:4px;color:#0369a1;font-size:12px;'>"
        f"<strong>📊 微观因子：</strong>{html_lib.escape(' · '.join(micro_hl))}</div>"
        if micro_hl
        else ""
    )

    badges: list[str] = []
    if vb:
        vb_cn = html_lib.escape(_format_value_bet_cn(vb))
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
    legend_html = (
        "<div style='margin-top:6px;padding-top:5px;border-top:1px dashed #bae6fd;font-size:11.5px;color:#64748b;line-height:1.5;'>"
        "注：底模基于攻防统计与 Dixon-Coles 推导；亚盘=亚洲让球盘（主-0.25即主让平半，对应客+0.25受让）；Kaunitz=跨市错价EV，Franck=必发vs欧赔领先差，LOB=必发挂牌与大单失衡度。"
        "</div>"
    )

    return (
        "<div style='background:#f0f9ff;border:1px solid #bae6fd;border-left:4px solid #0284c7;"
        "border-radius:8px;padding:9px 12px;margin:8px 0;font-size:12.5px;color:#0f172a;line-height:1.65;'>"
        f"<div style='font-weight:700;color:#0369a1;font-size:13px;margin-bottom:4px;'>📐 赛前量化底模 "
        f"<span style='font-weight:400;color:#64748b;font-size:11.5px;'>[{mode_str}]</span>{u_pill}</div>"
        f"<div>{row1}</div>"
        f"{row2_html}{micro_html}{badge_html}{legend_html}</div>"
    )
