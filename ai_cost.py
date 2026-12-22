"""V6.7: per-run accounting and small, event-scoped caches. No network I/O."""
import hashlib
import json
import re
import time

# CNY per million tokens, list prices before credits. DeepSeek uses peak rates; Gemini converted at ~7.2 CNY/USD.
RATES = {"qwen4-max": (10,30), "qwen3.8-max": (12,36),
         "qwen3.8-flash": (0.8,2.7), "qwen3.7-plus": (2,8),
         "MiniMax-M2.5": (2.1,8.4),
         "deepseek-v4-pro": (9,27),
         "deepseek/deepseek-v4-pro-0813": (9,27),
         "deepseek-v4-pro-0813": (9,27),
         "deepseek/deepseek-v4.1-flash-1214": (2,6),
         "deepseek-v4.1-flash-1214": (2,6),
         "gemini-3.1-pro-preview": (14.4,86.4),
         "gemini-3-flash-preview": (3.6,21.6)}


class Meter:
    def __init__(self):
        self.calls = self.missing = self.unpriced = self.tokens = self.search = 0
        self.estimated = 0.0

    def record(self, data, model, relay, search=False):
        self.calls += 1
        self.search += int(search)
        u = data.get("usage") if isinstance(data,dict) else None
        u = u if isinstance(u,dict) else {}
        inp = u.get("prompt_tokens",u.get("input_tokens"))
        out = u.get("completion_tokens",u.get("output_tokens"))
        if not all(type(v) is int and v >= 0 for v in (inp,out)):
            self.missing += 1
            if type(u.get("total_tokens")) is int:
                self.tokens += max(0,u["total_tokens"])
            return
        self.tokens += inp + out
        if relay or model not in RATES:
            self.unpriced += 1
            return
        a,b = RATES[model]
        if model == "qwen3.7-plus" and inp > 256000:
            a,b = 6,24
        elif model == "gemini-3.1-pro-preview" and inp > 200000:
            a,b = 28.8,129.6
        self.estimated += (inp*a + out*b) / 1e6

    def summary(self):
        msg = f"本轮成功响应{self.calls}次 · 已知{self.tokens:,} Tokens"
        if self.calls > self.missing + self.unpriced:
            msg += f" · 已知标价估算¥{self.estimated:.4f}（未扣赠额及折扣，按高峰价）"
        if self.search:
            msg += " · 不含搜索工具费"
        if self.missing or self.unpriced:
            msg += f" · 用量不全{self.missing}次，未定价{self.unpriced}次"
        return msg


def recent(row, now, ttl):
    return (isinstance(row,dict) and type(row.get("at")) in (int,float)
            and 0 <= now - row["at"] < ttl)


def identity(game):
    if game.get("key") and game.get("kickoff_ts"):
        return json.dumps([game["key"],game["kickoff_ts"],game.get("home"),game.get("away")],ensure_ascii=False)


def injuries(client, targets, state):
    now = time.time()
    old = state.get("injuries",{})
    pending, saved = [], {}
    for game in targets:
        key = identity(game)
        row = old.get(key) if key and isinstance(old,dict) else None
        left = (game.get("kickoff_ts") or now) - now
        ttl = 300 if left <= 3600 else 900 if left <= 23400 else 3600
        if (recent(row,now,ttl) and row.get("phase")==game.get("phase")
                and re.fullmatch(r"伤停引文 [a-z0-9.-]+（内容未独立核实）",str(row.get("note")))):
            saved[key] = row
        else:
            pending.append(game)
    msg = client.injuries(pending)
    return msg, saved


def signature(it, brief):
    # Exact match on market evidence. Ignore only elapsed time and our own narrative.
    data = {k:v for k,v in brief.items() if k not in
            ("hours_to_kickoff","ai_history","prev_ai_verdict","prior_decision")}
    quality = dict(data.get("price_quality") or {})
    age = quality.pop("age_seconds",None)
    if isinstance(age,dict):
        quality["freshness"] = {k:None if v is None else int(v//1800) for k,v in age.items()}
    data["price_quality"] = quality
    data["risk"] = [it.get("alert_level"),it.get("anomalies"),it["jc"].get("web_injury_status")]
    return hashlib.sha256(json.dumps(data,sort_keys=True,default=str).encode()).hexdigest()


def split(items, briefs, state, eligible, previous, unpack):
    now = time.time()
    old = state.get("analysis",{})
    saved, hits, todo, inputs, keys = {}, {}, [], [], {}
    for it,b in zip(items,briefs):
        j = it["jc"]
        key = identity(j)
        if (key and j.get("phase")=="早盘" and j["kickoff_ts"]-now > 23400
                and j.get("match_num") not in eligible and not it.get("anomalies")):
            sig = signature(it,b)
            keys[j["key"]] = (key,sig)
            row = old.get(key) if isinstance(old,dict) else None
            if recent(row,now,1800) and row.get("signature")==sig:
                text, decision = unpack(row.get("value"))
                if text and decision.get("primary_1x2") and decision["primary_1x2"]==previous(it).get("side"):
                    hits[j["key"]] = dict(decision,text=text)
                    saved[key] = row
                    continue
        todo.append(it)
        inputs.append(b)
    state["analysis"] = saved

    def remember(result):
        for it in todo:
            k = it["jc"]["key"]
            if k not in keys or not it.get("cross_review") or not it.get("review_trace"):
                continue
            text, decision = unpack(result.get(k))
            if text and decision.get("primary_1x2"):
                key,sig = keys[k]
                saved[key] = dict(signature=sig,at=now,value=dict(decision,text=text))
    return todo, inputs, hits, remember
