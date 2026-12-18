import json
import math
from verdict_v61 import handicap
from html import escape
from audit_records import event_key, open_for_prediction
import os
from datetime import datetime, timezone, timedelta

BJ_TZ = timezone(timedelta(hours=8))
DASHBOARD_TAB = "📊 策略战绩看板"
DETAIL_TAB = "📝 每日串关实盘明细"

STRATEGY_RULES = [
    ("稳胆", 1, 1, 1.0),
    ("二串≥2.0", 2, 2, 2.0),
    ("二串≥3.0", 2, 2, 3.0),
    ("博单≥10.0", 2, 6, 10.0),
]

PICK_TO_POOL = {
    "胜": ("had", 0), "平": ("had", 1), "负": ("had", 2),
    "主胜": ("had", 0), "平局": ("had", 1), "客胜": ("had", 2),
    "让胜": ("hhad", 0), "让平": ("hhad", 1), "让负": ("hhad", 2),
}


def _get_sheet():
    creds_raw = os.getenv("GOOGLE_SHEETS_CREDENTIALS", "").strip()
    sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
    if not creds_raw or not sheet_id:
        print("[GSheets] 未配置凭证或 Sheet ID，跳过写入")
        return None
    try:
        import gspread
        from google.oauth2.service_account import Credentials
        creds_dict = json.loads(creds_raw)
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        gc = gspread.authorize(creds)
        if hasattr(gc, "set_timeout"):
            gc.set_timeout(20)
        elif hasattr(gc, "http_client") and hasattr(gc.http_client, "set_timeout"):
            gc.http_client.set_timeout(20)
        return gc.open_by_key(sheet_id)
    except Exception as e:
        print(f"[GSheets] 连接失败: {type(e).__name__}: {e}")
        return None


def _ensure_tabs(sh):
    """自动初始化两个精排版分页与公式"""
    titles = [ws.title for ws in sh.worksheets()]

    if DETAIL_TAB not in titles:
        ws_det = sh.add_worksheet(title=DETAIL_TAB, rows=1000, cols=11)
        headers = [
            "日期", "策略类型", "组合明细（含采集竞彩赔率）", "组合总赔率",
            "状态", "赛果明细", "红黑", "均注盈亏(¥100)", "AI核心逻辑",
            "最早开赛(锁)", "legs_json",
        ]
        ws_det.update("A1:K1", [headers], value_input_option="USER_ENTERED")
        ws_det.freeze(rows=1)
        ws_det.format("A1:K1", {
            "backgroundColor": {"red": 0.06, "green": 0.09, "blue": 0.16},
            "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True, "fontSize": 10},
            "horizontalAlignment": "CENTER",
        })
    else:
        ws_det = sh.worksheet(DETAIL_TAB)

    if DASHBOARD_TAB not in titles:
        ws_dash = sh.add_worksheet(title=DASHBOARD_TAB, rows=30, cols=10)
        d_tab = f"'{DETAIL_TAB}'"
        rows = [
            ["⚽ 竞彩量化策略实盘看板（自动结算 · 每单均注 ¥100）", "", "", "", "", "", "", ""],
            ["", "", "", "", "", "", "", ""],
            ["累计出手(单)", "累计命中(单)", "综合胜率", "总投入(¥)", "累计净盈亏(¥)", "综合 ROI", "待开赛(单)", "最后更新"],
            [
                f'=COUNTIF({d_tab}!G:G,"红单")+COUNTIF({d_tab}!G:G,"黑单")',
                f'=COUNTIF({d_tab}!G:G,"红单")',
                '=IFERROR(B4/A4,0)',
                '=A4*100',
                f'=SUM({d_tab}!H2:H)',
                '=IFERROR(E4/D4,0)',
                f'=COUNTIF({d_tab}!E:E,"待开赛")',
                datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M"),
            ],
            ["", "", "", "", "", "", "", ""],
            ["策略类型", "出手次数", "命中次数", "胜率", "平均赔率", "总投入(¥)", "净盈亏(¥)", "ROI"],
        ]
        for idx, (st_name, _, _, _) in enumerate(STRATEGY_RULES, start=7):
            rows.append([
                st_name,
                f'=COUNTIFS({d_tab}!B:B,A{idx},{d_tab}!G:G,"红单")+COUNTIFS({d_tab}!B:B,A{idx},{d_tab}!G:G,"黑单")',
                f'=COUNTIFS({d_tab}!B:B,A{idx},{d_tab}!G:G,"红单")',
                f'=IFERROR(C{idx}/B{idx},0)',
                f'=IFERROR(AVERAGEIFS({d_tab}!D:D,{d_tab}!B:B,A{idx}),0)',
                f'=B{idx}*100',
                f'=SUMIFS({d_tab}!H:H,{d_tab}!B:B,A{idx})',
                f'=IFERROR(G{idx}/F{idx},0)',
            ])
        rows.append([
            "合计", "=SUM(B7:B10)", "=SUM(C7:C10)", "=IFERROR(C11/B11,0)",
            "=IFERROR(AVERAGE(E7:E10),0)", "=SUM(F7:F10)", "=SUM(G7:G10)", "=IFERROR(G11/F11,0)",
        ])
        ws_dash.update("A1:H11", rows, value_input_option="USER_ENTERED")
        ws_dash.format("A1:H1", {
            "backgroundColor": {"red": 0.06, "green": 0.09, "blue": 0.16},
            "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True, "fontSize": 13},
        })
        ws_dash.format("A3:H3", {
            "backgroundColor": {"red": 0.94, "green": 0.96, "blue": 0.99},
            "textFormat": {"bold": True, "fontSize": 10}, "horizontalAlignment": "CENTER",
        })
        ws_dash.format("A4:H4", {"textFormat": {"bold": True, "fontSize": 12}, "horizontalAlignment": "CENTER"})
        ws_dash.format("A6:H6", {
            "backgroundColor": {"red": 0.12, "green": 0.23, "blue": 0.54},
            "textFormat": {"foregroundColor": {"red": 1, "green": 1, "blue": 1}, "bold": True},
            "horizontalAlignment": "CENTER",
        })
        ws_dash.format("A11:H11", {
            "backgroundColor": {"red": 0.95, "green": 0.95, "blue": 0.95},
            "textFormat": {"bold": True},
        })
        ws_dash.format("C4", {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}})
        ws_dash.format("F4", {"numberFormat": {"type": "PERCENT", "pattern": "+0.0%;-0.0%;0.0%"}})
        ws_dash.format("D7:D11", {"numberFormat": {"type": "PERCENT", "pattern": "0.0%"}})
        ws_dash.format("H7:H11", {"numberFormat": {"type": "PERCENT", "pattern": "+0.0%;-0.0%;0.0%"}})
        ws_dash.format("E7:E11", {"numberFormat": {"type": "NUMBER", "pattern": "0.00"}})
    else:
        ws_dash = sh.worksheet(DASHBOARD_TAB)

    # 删掉默认的空白 Sheet1（如果存在且不是唯一工作表）
    for ws in sh.worksheets():
        if ws.title in ("Sheet1", "工作表1") and len(sh.worksheets()) > 2:
            try:
                sh.del_worksheet(ws)
            except Exception:
                pass
    return ws_dash, ws_det


def estimate_strategy(legs, models):
    """Use only complete 1X2 distributions. Joint estimate assumes independent fixtures."""
    probability = 1.0
    rejected_legs = []
    for leg in legs:
        model = models.get(leg["match_num"]) or {}
        if leg["pool"]=="hhad":
            probs = handicap(model,leg.get("goal_line"))
            if not probs:
                return None, leg["match_num"]+leg["pick"]+"缺独立让球概率"
        elif leg["pool"]=="had":
            probs = (model.get("probs") or {}).get("blended_1x2")
        else:
            return None, "未知市场"
        if not isinstance(probs, dict):
            return None, leg["match_num"]+leg["pick"]+"缺模型概率"
        values = [probs.get(k) for k in ("home", "draw", "away")]
        if (any(type(v) not in (int, float) or not 0 <= v <= 1 for v in values)
                or abs(sum(values)-1) > 0.001):
            return None, leg["match_num"]+leg["pick"]+"模型概率不完整或异常"
        p = values[PICK_TO_POOL[leg["pick"]][1]]
        if p*leg["odd"] <= 1:
            rejected_legs.append(leg["match_num"]+leg["pick"])
        probability *= p
    ev = probability * math.prod(x["odd"] for x in legs) - 1
    if not math.isfinite(ev):
        return None, "估值异常"
    if ev <= 0:
        return ev, f"模型EV {ev:+.2%}，未达正值"
    if rejected_legs:
        return ev, "、".join(rejected_legs)+"单项EV未达正值"
    for leg in legs:
        grade = (models[leg["match_num"]].get("evidence") or {}).get("grade")
        if grade not in ("A","B"):
            return ev, f"证据等级不足（{leg['match_num']}，{grade or '未知'}级）"
    return ev, ""


def validate_and_build_strategies(items: list, ai_strategies: dict | None) -> tuple[list[dict], str]:
    """用采集到的真实竞彩赔率校验 4 档策略，并生成邮件展示 HTML"""
    if not isinstance(ai_strategies, dict) or not items:
        return [], ""

    by_num = {
        it["jc"]["match_num"]: it["jc"]
        for it in items
        if isinstance(it, dict) and isinstance(it.get("jc"), dict) and it["jc"].get("match_num")
    }
    models = {it["jc"]["match_num"]: it.get("quant") for it in items
              if isinstance(it,dict) and isinstance(it.get("jc"),dict) and it["jc"].get("match_num")}
    held = {it["jc"]["match_num"] for it in items if it.get("direction_blocked")}
    owner = next((it for it in items if isinstance(it,dict)), {})
    owner["strategy_blocks"] = []
    empty_status = []
    validated, html_lines = [], []

    def reject(name, reason, legs, ev=None, category="资格校验"):
        entry = dict(strategy=name, reason=reason, category=category, ev=ev,
                     legs=[{k:x[k] for k in ("match_num","pick","odd","goal_line")} for x in legs])
        # One copy per observation batch, including failures before any valid leg.
        (empty_status if category in ("主动空仓","无候选") else owner["strategy_blocks"]).append(entry)
        html_lines.append(f"<div><strong>【{name}】</strong>空仓（{escape(reason)}）</div>")


    for st_name, min_legs, max_legs, min_odd in STRATEGY_RULES:
        raw = ai_strategies.get(st_name)
        legs_raw = raw.get("legs") if isinstance(raw, dict) else None
        if raw and (not isinstance(raw,dict) or ("legs" in raw and not isinstance(legs_raw,list))):
            reject(st_name, "策略格式异常", [])
            continue
        if not legs_raw:
            if st_name in ai_strategies and isinstance(raw,dict):
                reject(st_name, "主动空仓，未提出组合", [], category="主动空仓")
            else:
                reject(st_name, "本轮未生成候选", [], category="无候选")
            continue

        legs_out, total_odd, min_ko_ts = [], 1.0, None
        seen = set()
        failures = []
        for pos,lg in enumerate(legs_raw,1):
            prefix = f"第{pos}项"
            if not isinstance(lg,dict):
                failures.append(prefix+"格式异常")
                continue
            mnum = str(lg.get("match_num","")).strip()
            pick = str(lg.get("pick","")).strip()
            jc = by_num.get(mnum)
            if not jc:
                failures.append(prefix+"比赛编号不在本轮临场名单")
                continue
            prefix += " "+mnum+" "
            pool_info = PICK_TO_POOL.get(pick)
            if not pool_info:
                failures.append(prefix+"选项无法识别")
                continue
            if event_key(jc) in seen:
                failures.append(prefix+"同场重复")
                continue
            if not open_for_prediction(jc):
                failures.append(prefix+"已过预测时限")
                continue
            seen.add(event_key(jc))
            pool_key, idx = pool_info
            odds_arr = jc.get(pool_key)
            if not isinstance(odds_arr,list) or len(odds_arr)<=idx or odds_arr[idx] is None:
                failures.append(prefix+pick+"缺赔率")
                continue
            try:
                odd_val = float(odds_arr[idx])
            except (ValueError,TypeError,OverflowError):
                odd_val = 0
            if not math.isfinite(odd_val) or odd_val<=1:
                failures.append(prefix+pick+"赔率无效")
                continue
            total_odd *= odd_val
            if jc.get("kickoff_ts"):
                min_ko_ts = jc["kickoff_ts"] if min_ko_ts is None else min(min_ko_ts, jc["kickoff_ts"])
            gl_int = 0
            if pool_key == "hhad":
                try:
                    gl_int = int(str(jc.get("goal_line") or "").strip())
                except (ValueError, TypeError):
                    gl_int = 0
                if gl_int == 0:
                    failures.append(prefix+"让球数缺失或无效")
                    continue
            legs_out.append({
                "match_num": mnum, "home": jc["home"], "away": jc["away"],
                "event_id": jc.get("key") if jc.get("kickoff_ts") else None,
                "pick": pick, "pool": pool_key, "goal_line": gl_int, "odd": odd_val,
            })

        if not min_legs <= len(legs_out) <= max_legs:
            required = str(min_legs) if min_legs==max_legs else f"{min_legs}至{max_legs}"
            failures.append(f"需{required}场，有效{len(legs_out)}场")
        if failures:
            reject(st_name, "、".join(failures), legs_out)
            continue
        if not math.isfinite(total_odd) or total_odd < min_odd:
            reject(st_name, "实际赔率未达门槛", legs_out)
            continue
        if any(x["match_num"] in held for x in legs_out):
            pending = "、".join(x["match_num"] for x in legs_out if x["match_num"] in held)
            reject(st_name,pending+"方向待核，暂停纳入组合",legs_out,category="方向待核")
            continue
        ev, block = estimate_strategy(legs_out, models)
        if block:
            category = "非正EV" if ev is not None and (ev<=0 or "单项EV" in block) else "证据不足" if ev is not None else "概率缺失或异常"
            reject(st_name, block, legs_out, ev, category)
            continue
        total_odd = round(total_odd, 2)
        detail_str = " + ".join(
            f"{x['match_num']} {x['home']}({x['pick']}@{x['odd']:.2f})" for x in legs_out
        )
        reason = f"模型估算EV {ev:+.2%}" + ("（按比赛独立估算）" if len(legs_out)>1 else "")
        if any(x["pool"]=="hhad" for x in legs_out):
            reason += " · 让球按基本面比分分布估算，未经校准"
        validated.append({
            "strategy": st_name, "detail": detail_str, "ev":ev, "total_odd": total_odd,
            "reason": reason, "min_ko_ts": min_ko_ts, "legs": legs_out,
        })
        reason_html = f" <span style='color:#475569;'>— {reason}</span>" if reason else ""
        html_lines.append(
            f"<div style='margin-bottom:4px;'><strong style='color:#1e3a8a;'>【{st_name}】</strong>"
            f"<span style='background:#dbeafe;color:#1d4ed8;font-weight:700;padding:1px 6px;border-radius:4px;font-size:12px;margin-right:4px;'>总赔 {total_odd:.2f}</span>"
            f"<strong>{escape(detail_str)}</strong>{reason_html}</div>"
        )

    risk_avoid = ai_strategies.get("风险避坑")
    if risk_avoid:
        html_lines.append(f"<div style='margin-top:4px;'><strong style='color:#dc2626;'>【风险避坑】</strong>{escape(str(risk_avoid))}</div>")

    owner["strategy_blocks"].extend(empty_status)
    return validated, "".join(html_lines)


def upsert_strategies_to_sheet(biz_date: str, strategies: list[dict]):
    """将当日达标策略写入谷歌表格（带开赛时间锁，开赛后永不覆盖）"""
    strategies = [st for st in strategies if type(st.get("ev")) in (int,float)
                  and math.isfinite(st["ev"]) and st["ev"] > 0]
    if not strategies:
        return
    sh = _get_sheet()
    if not sh:
        return
    try:
        ws_dash, ws_det = _ensure_tabs(sh)
        existing = ws_det.get_all_values()
        now_ts = datetime.now(BJ_TZ).timestamp()

        # 建立 (日期, 策略类型) -> 行号(1-based) 索引
        row_idx_map = {}
        for i, row in enumerate(existing[1:], start=2):
            if len(row) >= 2:
                row_idx_map[(row[0], row[1])] = (i, row)

        for st in strategies:
            if not st.get("min_ko_ts") or st["min_ko_ts"] <= now_ts + 1800:
                continue
            key = (biz_date, st["strategy"])
            ko_str = datetime.fromtimestamp(st["min_ko_ts"], BJ_TZ).strftime("%Y-%m-%d %H:%M") if st["min_ko_ts"] else ""
            legs_json = json.dumps(st["legs"], ensure_ascii=False)

            if key in row_idx_map:
                r_idx, old_row = row_idx_map[key]
                old_status = old_row[4] if len(old_row) > 4 else ""
                old_ko_str = old_row[9] if len(old_row) > 9 else ""
                # 已完赛 或 已过最早开赛时间 -> 永久锁定不覆盖
                if old_status in ("已完赛", "已锁定"):
                    continue
                if old_ko_str:
                    try:
                        old_ko_ts = datetime.strptime(old_ko_str, "%Y-%m-%d %H:%M").replace(tzinfo=BJ_TZ).timestamp()
                        if now_ts >= old_ko_ts - 1800:
                            ws_det.update_cell(r_idx, 5, "已锁定")
                            continue
                    except ValueError:
                        pass
                pnl_formula = f'=IF(G{r_idx}="红单",ROUND((D{r_idx}-1)*100,1),IF(G{r_idx}="黑单",-100,0))'
                ws_det.update(
                    f"A{r_idx}:K{r_idx}",
                    [[biz_date, st["strategy"], st["detail"], st["total_odd"], "待开赛", "", "-", pnl_formula, st["reason"], ko_str, legs_json]],
                    value_input_option="USER_ENTERED",
                )
            else:
                new_idx = len(existing) + 1
                pnl_formula = f'=IF(G{new_idx}="红单",ROUND((D{new_idx}-1)*100,1),IF(G{new_idx}="黑单",-100,0))'
                row_data = [biz_date, st["strategy"], st["detail"], st["total_odd"], "待开赛", "", "-", pnl_formula, st["reason"], ko_str, legs_json]
                ws_det.append_row(row_data, value_input_option="USER_ENTERED")
                existing.append(row_data)

        ws_dash.update("H4", [[datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")]], value_input_option="USER_ENTERED")
        print(f"[GSheets] 已同步 {len(strategies)} 条策略到谷歌表格")
    except Exception as e:
        print(f"[GSheets] 写入异常: {type(e).__name__}: {e}")


def _eval_leg(leg: dict, score_str: str) -> bool | None:
    if not isinstance(leg, dict) or not score_str or ":" not in str(score_str):
        return None
    try:
        hg, ag = map(int, str(score_str).split(":", 1))
    except (ValueError, TypeError):
        return None
    pick = str(leg.get("pick") or "").strip()
    try:
        gl = int(leg.get("goal_line") or 0) if leg.get("pool") == "hhad" else 0
    except (ValueError, TypeError):
        return None
    if leg.get("pool") == "hhad" and not gl:
        return None
    diff = (hg + gl) - ag
    if pick in ("胜", "主胜", "让胜"):
        return diff > 0
    if pick in ("平", "平局", "让平"):
        return diff == 0
    if pick in ("负", "客胜", "让负"):
        return diff < 0
    return None


def settle_sheet_strategies(all_settled_rows: list[dict]):
    """早上复盘时自动结算谷歌表格中的待结算串关，并标红/绿背景色"""
    sh = _get_sheet()
    if not sh:
        return
    try:
        ws_dash, ws_det = _ensure_tabs(sh)
        all_vals = ws_det.get_all_values()
        if len(all_vals) <= 1:
            return

        # 建立 (biz_date, match_num) -> score 索引
        score_map = {(r["biz_date"], r["match_num"], r["home"], r["away"]): r["score"]
                     for r in all_settled_rows if r.get("score")}
        by_event = {event_key(r): r["score"] for r in all_settled_rows if r.get("score")}
        settled_cnt = 0

        for r_idx, row in enumerate(all_vals[1:], start=2):
            if len(row) < 11 or row[4] == "已完赛":
                continue
            biz_date = row[0]
            try:
                legs = json.loads(row[10])
            except Exception:
                continue
            if not isinstance(legs, list) or not legs:
                continue

            leg_results, res_texts = [], []
            for lg in legs:
                if not isinstance(lg, dict):
                    leg_results.append(None)
                    continue
                sc = (by_event.get(lg["event_id"]) if lg.get("event_id") else
                      score_map.get((biz_date, lg.get("match_num"), lg.get("home"), lg.get("away"))))
                if not sc:
                    leg_results.append(None)
                else:
                    ok = _eval_leg(lg, sc)
                    leg_results.append(ok)
                    res_texts.append(f"{lg.get('home')} {sc}({'✅' if ok else '❌'})")

            # 只要有一场黑单，或全部完赛，即可结算
            if any(x is False for x in leg_results) or all(x is True for x in leg_results):
                is_win = all(x is True for x in leg_results)
                verdict = "红单" if is_win else "黑单"
                ws_det.update(f"E{r_idx}:G{r_idx}", [["已完赛", " + ".join(res_texts), verdict]], value_input_option="USER_ENTERED")
                bg = {"red": 0.86, "green": 0.98, "blue": 0.89} if is_win else {"red": 0.99, "green": 0.89, "blue": 0.89}
                ws_det.format(f"A{r_idx}:I{r_idx}", {"backgroundColor": bg})
                settled_cnt += 1

        if settled_cnt > 0:
            ws_dash.update("H4", [[datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")]], value_input_option="USER_ENTERED")
        print(f"[GSheets] 串关自动结算完成：{settled_cnt} 单")
    except Exception as e:
        print(f"[GSheets] 结算异常: {type(e).__name__}: {e}")
