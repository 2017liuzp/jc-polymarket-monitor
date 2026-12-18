"""Observation-only option audit. Never add a leg or change the strategy decision."""
from collections import defaultdict
from html import escape
import math
import re

from audit_records import SIDES
from gsheets_manager import PICK_TO_POOL
from verdict_v61 import handicap

POOLS = {"had":("胜","平","负"), "hhad":("让胜","让平","让负")}


def distribution(values):
    if not isinstance(values,dict):
        return None
    probs = [values.get(k) for k in ("home","draw","away")]
    if all(type(p) in (int,float) and 0<=p<=1 for p in probs) and abs(sum(probs)-1)<=.001:
        return probs
    return None


def nomination_map(raw, passed, blocks):
    result = defaultdict(list)
    outcomes = {s["strategy"]:"已入选" for s in passed}
    outcomes.update({s["strategy"]:s["reason"] for s in blocks})
    for name,strategy in (raw or {}).items():
        if name not in outcomes or not isinstance(strategy,dict) or not isinstance(strategy.get("legs"),list):
            continue
        for leg in strategy["legs"]:
            if not isinstance(leg,dict):
                continue
            spec = PICK_TO_POOL.get(str(leg.get("pick","")).strip())
            if spec:
                result[(str(leg.get("match_num","")).strip(),*spec)].append([name,outcomes[name]])
    return result


def audit_item(item, nominations):
    jc,q = item["jc"],item.get("quant") or {}
    grade = (q.get("evidence") or {}).get("grade")
    line = jc.get("goal_line")
    rows = {}
    for pool,labels in POOLS.items():
        probs = distribution((q.get("probs") or {}).get("blended_1x2") if pool=="had" else handicap(q,line))
        if pool=="had":
            missing = "模型概率缺失或异常"
        elif not re.fullmatch(r"[+-]?[1-9]",str(line).strip()):
            missing = "缺有效整数让球"
        elif str(q.get("model_mode")).startswith("market_implied"):
            missing = "仅有市场反演，缺独立让球模型"
        else:
            missing = "缺基本面比分参数"
        odds = jc.get(pool)
        options = []
        for i,label in enumerate(labels):
            try:
                price = float(odds[i]) if isinstance(odds,(list,tuple)) and len(odds)==3 else None
            except (TypeError,ValueError,OverflowError):
                price = None
            if price is None or not math.isfinite(price) or price<=1:
                price = None
            ev = probs[i]*price-1 if probs and price else None
            proposed = nominations.get((str(jc.get("match_num")),pool,i),[])
            if ev is None:
                status = missing if not probs else "缺有效赔率"
            elif jc.get("phase")!="临场":
                status = "早盘观察"
            elif item.get("direction_blocked"):
                status = "方向待核"
            elif grade not in ("A","B"):
                status = "证据不足"
            elif ev<=0:
                status = "EV未达正值"
            elif not proposed:
                status = "未提名"
            elif any(reason=="已入选" for _,reason in proposed):
                status = "已入选"
            else:
                status = "组合未通过"
            options.append(dict(pick=label,price=price,ev=ev,status=status,nominations=proposed))
        rows[pool]=dict(probs=probs,options=options)
    return dict(markets=rows,model=q.get("model_mode"),line=line,review=item.get("review_trace"))


def review_line(trace):
    if not trace:
        return "本场无完整复核记录"
    def fmt(key):
        return SIDES.get(trace.get(key),"未判定")
    result = f"{trace['author']} 初判{fmt('draft')} · {trace['reviewer']} "
    if not trace["edited"]:
        return result+("明确确认" if trace["confirmed"] else "未改判")
    levels = {"LOW":"低","MEDIUM":"中","HIGH":"高"}
    risks = [levels.get(x,"未知") for x in trace.get("risks",[])]
    if risks and risks[0]!=risks[-1]:
        result += "风险"+"→".join(risks)+" · "
    return result+f"复核{fmt('final')} · "+trace["reason"]


def market_html(record):
    """Keep the three outcomes side by side, even in narrow mail clients."""
    rows = []
    for pool,book in record["markets"].items():
        name = "胜平负" if pool=="had" else "让球 "+str(record.get("line") or "")
        cells = []
        for i,opt in enumerate(book["options"]):
            p = book["probs"][i] if book["probs"] else None
            prob = "—" if p is None else f"{p:.1%}"
            ev = "—" if opt["ev"] is None else f"{opt['ev']:+.1%}"
            cells.append(
                '<td width="33%" valign="top" style="padding:5px 2px;border-top:1px solid #293650;">'
                f'<b>{escape(opt["pick"])} {prob}</b><br/>EV {ev}<br/>'
                f'<span style="color:#aabad0;">{escape(opt["status"])}</span></td>')
        rows.append(f'<tr><th colspan="3" style="text-align:left;padding:4px;color:#7dd3fc;background:#1a263d;">{escape(name)}</th></tr>'
                    +'<tr>'+''.join(cells)+'</tr>')
    return ('<table width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;'
            'border-collapse:collapse;text-align:center;font-size:12px;line-height:1.6;color:#e2e8f0;">'
            +''.join(rows)+'</table>')


def appendix_html(items, eligible_items):
    if not items:
        return ""
    parts = ['<div style="background:#101624;padding:12px;border-radius:8px;color:#e2e8f0;'
             'font-size:13px;line-height:1.7;overflow-wrap:anywhere;">'
             '<strong style="color:#7dd3fc;">附录 · 单项核算与 AI 复核</strong>']
    if eligible_items:
        parts.append('<div>'+escape(summary(eligible_items))+'</div>')
    for item in items:
        jc,record = item["jc"],item["market_audit"]
        title = " · ".join(str(jc.get(k) or "") for k in ("match_num","phase","home","away"))
        parts.append('<div style="margin-top:14px;padding:8px;background:#131c2e;">'
                     f'<strong>{escape(title)}</strong>'+market_html(record)
                     +'<div style="padding-top:6px;color:#aabad0;word-break:break-all;">AI 复核 · '
                     +escape(review_line(record["review"]))+'</div></div>')
    return ''.join(parts)+'</div>'


def summary(items):
    opts = [opt for it in items for book in it["market_audit"]["markets"].values() for opt in book["options"]]
    priced = sum(o["ev"] is not None for o in opts)
    positive = sum(o["ev"] is not None and o["ev"]>0 for o in opts)
    missing = sum(o["status"]=="未提名" for o in opts)
    return f"临场单项已估值 {priced}/{len(opts)} · 模型正EV {positive}项 · 正EV且证据达标未提名 {missing}项（仅审计，未验证收益）"


def calibration(rows):
    """Each event contributes once per phase, separately for 1X2 and integer handicap."""
    groups = defaultdict(list)
    for row in rows:
        rec = row.get("_market_audit") or {}
        for pool,book in rec.get("markets",{}).items():
            p = book.get("probs")
            if not isinstance(p,list) or len(p)!=3 or not distribution(dict(zip(("home","draw","away"),p))):
                continue
            if pool=="had" and row.get("result") in ("主胜","平局","客胜"):
                actual=("主胜","平局","客胜").index(row["result"])
            elif pool=="hhad" and re.fullmatch(r"[+-]?[1-9]",str(rec.get("line"))):
                score=re.fullmatch(r"(\d+)\s*[:：-]\s*(\d+)",str(row.get("score","")).strip())
                if not score:
                    continue
                diff=int(score[1])-int(score[2])+int(rec["line"])
                actual=0 if diff>0 else 2 if diff<0 else 1
            else:
                continue
            mode = str(rec.get("model") or "unknown").split("(")[0]
            groups[pool+"@"+mode].append((p,actual))
    report={}
    for key,obs in groups.items():
        bins=defaultdict(list)
        for p,y in obs:
            for i,prob in enumerate(p):
                bins[min(9,int(prob*10))].append((prob,int(i==y)))
        report[key]=dict(n=len(obs), brier=sum(sum((v-int(i==y))**2 for i,v in enumerate(p)) for p,y in obs)/len(obs),
                         bins={str(k*10)+"%":dict(n=len(v),predicted=sum(x for x,_ in v)/len(v),
                               observed=sum(hit for _,hit in v)/len(v)) for k,v in sorted(bins.items())})
    return report
