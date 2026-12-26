"""Post-review checks shared by the mail, snapshot, strategy gate and archive."""
import re
from audit_records import SIDES
from market_v4 import triple
from modeling.dixon_coles import build_score_matrix

SINGLE = ("HOME","DRAW","AWAY")
OUTCOMES = {k:set(k.split("_")) for k in SIDES}
RISK = {"LOW":1,"MEDIUM":2,"HIGH":3}
# Operational thresholds in percentage points, not calibrated accuracy estimates.
MODEL_MOVE, PRICE_MOVE = 3, 2


def handicap(model, line):
    """Integer home handicap, separate from Asian half wins and quoted HHAD prices."""
    if not str(model.get("model_mode","")).startswith(("history_mle(","summary_stats(")):
        return None
    if not re.fullmatch(r"[+-]?[1-9]",str(line).strip()):
        return None
    goals = model.get("goals") or {}
    h,a,r = (goals.get(k) for k in ("lambda_home","lambda_away","rho"))
    if not all(type(v) in (int,float) and .05<=v<=6 for v in (h,a)):
        return None
    if type(r) not in (float,int) or not -.2<=r<=.15:
        return None
    ls_raw = goals.get("lam_shared")
    ls = float(ls_raw) if type(ls_raw) in (int,float) and 0.0 <= float(ls_raw) <= 1.0 else 0.0
    matrix = build_score_matrix(h,a,rho=r,max_goals=24,lam_shared=ls)
    out = dict(home=0.,draw=0.,away=0.)
    for i,row in enumerate(matrix):
        for j,p in enumerate(row):
            margin = i-j+int(line)
            out["home" if margin>0 else "away" if margin<0 else "draw"] += p
    return out


def valid(values):
    return (isinstance(values,(list,tuple)) and len(values)==3 and
            all(type(x) in (int,float) and 0<=x<=100 for x in values) and abs(sum(values)-100)<=.2)


def support(old,new,side):
    if not valid(old) or not valid(new):
        return None
    return sum(b-a for key,a,b in zip(SINGLE,old,new) if key in OUTCOMES[side])


def previous(item):
    history = item.get("ai_history") or []
    last = history[-1] if history else {}
    if last.get("accepted"):
        return last["accepted"]
    side = next((k for k,v in SIDES.items() if v==last.get("dir")),None)
    return dict(side=side,price=last.get("pin_probs"),source=last.get("anchor_source"),
                feed=last.get("anchor_feed"),stars=len(last.get("stars") or ""))


def guard(item, text, decision):
    jc, q = item["jc"],item.get("quant") or {}
    probs = (q.get("probs") or {}).get("blended_1x2") or {}
    model = [probs.get(k.lower()) for k in SINGLE]
    model = [100*v for v in model] if all(type(v) in (float,int) and 0<=v<=1 for v in model) else []
    grade = (q.get("evidence") or {}).get("grade")
    strong = grade in ("A","B")
    prev = previous(item)
    old,side = prev.get("side"),decision.get("primary_1x2")
    price = (jc.get("pin_factor") or {}).get("pin_probs")
    source,feed = jc.get("anchor_source"),jc.get("anchor_feed")
    stars = min(decision.get("confidence",1),5 if strong else 2)
    risk = decision.get("risk_level")
    changed = old in SIDES and side in SIDES and old!=side
    flip = changed and OUTCOMES[old].isdisjoint(OUTCOMES[side])
    label = "首次记录" if not old else "方向反转" if flip else "观点微调" if changed else "观点延续"
    if not changed and old and prev.get("stars") and stars!=prev.get("stars"):
        label = "评级调整"
    if prev.get("risk") in RISK and RISK.get(risk,0)>RISK[prev["risk"]]:
        label += " · 风险升级"
    notes = []
    if flip:
        dm = support(prev.get("model"),model,side)
        same = source in ("Pinnacle","consensus") and feed and (source,feed)==(prev.get("source"),prev.get("feed"))
        dp = support(prev.get("price"),price,side) if same else None
        if dm is not None and prev.get("mode") and prev["mode"]==q.get("model_mode") and same and dm>=MODEL_MOVE-1e-8:
            notes.append(f"同模型支持度增加{dm:.1f}个百分点")
        if dp is not None and dp>=PRICE_MOVE-1e-8:
            notes.append(f"同源欧赔去水支持度增加{dp:.1f}个百分点")
    blocked = flip and (not strong or len(notes)<2 or not item.get("cross_review"))
    if blocked or side not in SIDES:
        label = "反转待核" if blocked else "方向待核"
        why = []
        if not strong:
            why.append("证据不足")
        if len(notes)<2:
            why.append("同模型与同源欧赔未同时达到变化门槛")
        if not item.get("cross_review"):
            why.append("跨模型复核未确认")
        notes.extend(why)
        if old in SIDES:
            notes.append(f"上次记录{SIDES[old]}，本轮不作方向判断")
        decision = {"risk_level":"HIGH","confidence":1}
        stars = 1
        accepted = prev
    else:
        decision = dict(decision,confidence=stars)
        accepted = dict(side=side,source=source,feed=feed,model=model,mode=q.get("model_mode"),
                        price=price,stars=stars,risk=risk)
    item["direction_blocked"] = label.endswith("待核")
    item["accepted"] = accepted
    item["change"] = label
    audit = dict(change=label,previous=old,proposed=side,cross_review=bool(item.get("cross_review")),
                 reasons=list(notes))
    jc.setdefault("price_quality",{})["verdict"] = audit
    odds = triple(jc.get("had"))
    ev = None
    anchor_evs = (jc.get("pin_factor") or {}).get("jc_evs") or []
    anchor = None
    if side in SINGLE and valid(model) and odds:
        i = SINGLE.index(side)
        ev = model[i]/100*odds[i]-1
        notes.append(f"{SIDES[side]}模型EV {ev:+.2%}")
        if len(anchor_evs)==3:
            anchor = anchor_evs[i]
    elif side in ("HOME_DRAW","DRAW_AWAY") and valid(model) and odds:
        idxs = [i for i,k in enumerate(SINGLE) if k in OUTCOMES[side]]
        inv_sum = sum(1.0/odds[i] for i in idxs if odds[i]>1.0)
        if len(idxs)==2 and inv_sum>0:
            dc_odds = 1.0/inv_sum
            ev = (sum(model[i] for i in idxs)/100.0)*dc_odds-1.0
            notes.append(f"{SIDES[side]}合成EV {ev:+.2%}(折合@{dc_odds:.2f})")
            if valid(price):
                anchor = ((sum(price[i] for i in idxs)/100.0)*dc_odds-1.0)*100.0
    audit["ev"] = ev
    conflict = ev is not None and ev>0 and isinstance(anchor,(int,float)) and anchor<=0
    nb_reasons = [
        str(r) for r in ((q.get("no_bet_gate") or {}).get("reasons") or [])
        if "PM流动性不足" not in str(r) and "证据等级偏低" not in str(r)
    ]
    hard_no_bet = bool(nb_reasons)
    if hard_no_bet:
        notes.extend(nb_reasons)
    if conflict:
        notes.append(
            f"价格锚EV {anchor:+.1f}%，估值分歧，仅观察"
            if (item["direction_blocked"] or not strong or hard_no_bet)
            else f"价格锚EV {anchor:+.1f}%，估值分歧（竞彩单关谨慎）"
        )
    if not strong and not blocked:
        notes.append("证据不足，仅观察")
    force_observe = bool(item["direction_blocked"] or not strong or hard_no_bet)
    if force_observe:
        if valid(model):
            notes.append("模型主/平/客 "+" / ".join(f"{x:.1f}%" for x in model))
        if ev is None:
            notes.append("无可核算的单项EV")
        elif ev<=0:
            notes.append("未达正值，仅观察")
        if item["direction_blocked"]:
            decision.pop("confidence",None)
        decision = {k:v for k,v in decision.items() if k in ("primary_1x2","confidence","risk_level")}
        direction = SIDES.get(decision.get("primary_1x2"),"未判定")
        stars_text = "" if item["direction_blocked"] else "★"*stars
        raw_draft = str(text or "")
        text = f"【评级与倾向】{stars_text}{direction}（观察）"
        if blocked:
            text += f" · 拟调整为{SIDES[side]}，未采纳"
        elif not item["direction_blocked"]:
            body_m = re.search(
                r"\n+\s*(?=【(?!评级与倾向|观点延续|观点微调|临场反转|方向反转|评级调整|风险升级)[^】]{2,14}】)",
                raw_draft,
            )
            if body_m:
                preserved = raw_draft[body_m.start():].strip()
                preserved = re.sub(r"★+", "", preserved)
                for src_w, dst_w in (
                    ("可博", "留意"),
                    ("直博", "关注"),
                    ("单博", "关注"),
                    ("重注", "观察"),
                    ("建议投注", "仅供观察"),
                    ("建议出手", "仅供观察"),
                ):
                    preserved = preserved.replace(src_w, dst_w)
                if preserved:
                    text += "\n" + preserved
        facts = [str(x) for x in item.get("anomalies",[]) if "EV" not in x][:3]
        if valid(price):
            facts.append("参考概率主/平/客 "+" / ".join(f"{x:.1f}%" for x in price))
        if odds and valid(model):
            facts.append("模型EV主/平/客 "+" / ".join(f"{p*o/100-1:+.1%}" for p,o in zip(model,odds)))
        if facts:
            text += "\n【盘口观察】"+"；".join(facts)
    else:
        if ev is None:
            notes.append("无竞彩胜平负赔率可核算单项EV")
        elif ev <= 0:
            notes.append("竞彩胜平负抽水偏深(单关负EV)，仅作方向研判")
        if (ev is None or ev <= 0 or conflict) and valid(model):
            notes.append("模型主/平/客 "+" / ".join(f"{x:.1f}%" for x in model))
        alt_notes = []
        bvb = q.get("best_value_bet")
        if isinstance(bvb, dict) and not bvb.get("suppressed_by_no_bet") and float(bvb.get("ev") or 0.0) > 0 and bvb.get("market") != "jc":
            mkt_cn = {"asian_handicap": "亚盘", "polymarket": "PM", "over_under": "大小球"}.get(str(bvb.get("market")), str(bvb.get("market")))
            alt_notes.append(f"{mkt_cn}{bvb.get('selection', '')} EV {float(bvb['ev']):+.1%}")
        hhad_odds = triple(jc.get("hhad"))
        gl = jc.get("goal_line")
        hc = handicap(q, gl)
        if hhad_odds and hc and side in OUTCOMES:
            try:
                gl_i = int(str(gl).strip())
            except (TypeError, ValueError):
                gl_i = 0
            allowed = set()
            if "HOME" in OUTCOMES[side]:
                allowed.add("home")
                if gl_i < 0:
                    allowed.add("draw")
            if "AWAY" in OUTCOMES[side]:
                allowed.add("away")
                allowed.add("draw")
            for k, idx, cn in (("home", 0, "让胜"), ("draw", 1, "让平"), ("away", 2, "让负")):
                if k in allowed:
                    hc_ev = hc[k] * hhad_odds[idx] - 1.0
                    if hc_ev > 0:
                        alt_notes.append(f"竞彩{cn}({gl}) EV {hc_ev:+.1%}")
        if alt_notes:
            notes.append("替代价值参考：" + "、".join(alt_notes))
        text = re.sub(r"【(?:观点延续|观点微调|临场反转|方向反转|评级调整|风险升级)】","",str(text or ""))
        text = re.sub("★+", "★"*stars, text)
        if ev is None or ev <= 0 or conflict:
            text = text.replace("重注", "关注")
    return f"【{label}】"+text+"\n【证据核对】"+"；".join(notes), decision


def reversal_report(events):
    # One most recent reversal proposal per event/phase; never score a held proposal.
    counts = dict(held=0,accepted=0,old_hits=0,new_hits=0)
    for info,result in events:
        old,new = info.get("previous"),info.get("proposed")
        if old not in SIDES or new not in SIDES or result not in SIDES.values():
            continue
        if info.get("change")=="反转待核":
            counts["held"] += 1
        elif str(info.get("change","")).startswith("方向反转"):
            counts["accepted"] += 1
            for key,side in (("old_hits",old),("new_hits",new)):
                counts[key] += int(any(SIDES[x]==result for x in OUTCOMES[side]))
    return counts
