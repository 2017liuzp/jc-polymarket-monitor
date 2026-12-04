import json
import os
import re
import smtplib
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
import requests

# ================= 基础配置 =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

BJ_TZ = timezone(timedelta(hours=8))
SNAPSHOT_FILE = "history_snapshot.json"

JC_URLS = {
    "main": "https://trade.500.com/jczq/",
    "jqs": "https://trade.500.com/jczq/index.php?playid=270",
    "bf": "https://trade.500.com/jczq/index.php?playid=271",
}
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"

HEADERS_500 = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://trade.500.com/",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

EXCLUDE_KEYWORDS = [
    "total goals", "over/under", "both teams", "btts", "halftime",
    "half-time", "first half", "corner", "card", "booking",
    "clean sheet", "to advance", "qualify", "player", "goalscorer", "assist"
]

TEAM_NAME_MAP = {
    "阿森纳": "arsenal", "利物浦": "liverpool", "曼城": "manchester city",
    "曼联": "manchester united", "切尔西": "chelsea", "热刺": "tottenham",
    "纽卡斯尔": "newcastle", "阿斯顿维拉": "aston villa", "布莱顿": "brighton",
    "西汉姆联": "west ham", "西汉姆": "west ham", "谢菲联": "sheffield united",
    "富勒姆": "fulham", "布伦特福德": "brentford", "水晶宫": "crystal palace",
    "埃弗顿": "everton", "狼队": "wolves", "伯恩茅斯": "bournemouth",
    "诺丁汉森林": "nottingham forest", "莱斯特城": "leicester", "南安普顿": "southampton",
    "皇马": "real madrid", "巴萨": "barcelona", "马竞": "atletico madrid",
    "阿拉维斯": "alaves", "西班牙人": "espanyol", "毕尔巴鄂": "athletic bilbao",
    "皇家社会": "real sociedad", "比利亚雷亚尔": "villarreal", "贝蒂斯": "real betis",
    "塞维利亚": "sevilla", "瓦伦西亚": "valencia", "赫罗纳": "girona", "塞尔塔": "celta",
    "拜仁": "bayern", "帕德博恩": "paderborn", "多特蒙德": "dortmund",
    "勒沃库森": "leverkusen", "莱比锡": "leipzig", "法兰克福": "frankfurt",
    "斯图加特": "stuttgart", "比勒菲尔德": "bielefeld", "比勒费": "bielefeld",
    "德累斯顿": "dresden", "弗赖堡": "freiburg", "沃尔夫斯堡": "wolfsburg",
    "门兴": "monchengladbach", "国米": "inter", "AC米兰": "ac milan",
    "尤文": "juventus", "那不勒斯": "napoli", "罗马": "roma", "博洛尼亚": "bologna",
    "拉齐奥": "lazio", "亚特兰大": "atalanta", "佛罗伦萨": "fiorentina", "都灵": "torino",
    "巴黎": "psg", "巴黎圣曼": "paris saint-germain", "图卢兹": "toulouse",
    "马赛": "marseille", "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon", "尼斯": "nice",
    "东京FC": "fc tokyo", "川崎前锋": "kawasaki", "莫尔德": "molde", "维京": "viking",
    "特尔斯达": "telstar", "格罗宁根": "groningen", "奥斯": "oss", "阿尔梅勒": "almere",
    "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
    "本菲卡": "benfica", "波尔图": "porto", "葡萄牙体育": "sporting", "布拉加": "braga",
}

JQS_LABELS = ["0球", "1球", "2球", "3球", "4球", "5球", "6球", "7+球"]


# ================= 历史快照读写 =================
def load_snapshot() -> dict:
    if not os.path.exists(SNAPSHOT_FILE):
        return {}
    try:
        with open(SNAPSHOT_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_snapshot(data: dict):
    with open(SNAPSHOT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ================= 500彩票网多玩法抓取 =================
def fetch_html(url: str) -> str:
    try:
        resp = requests.get(url, headers=HEADERS_500, timeout=15)
        resp.raise_for_status()
        resp.encoding = "gb18030"
        return resp.text
    except Exception:
        return ""


def extract_row_odds(row_html: str) -> list | None:
    if "未开售" in row_html:
        return None
    sp = re.findall(r'data-sp="([\d.]+)"', row_html)
    if len(sp) >= 3:
        return [float(x) for x in sp[:3]]
    btns = re.findall(r'class="[^"]*betbtn[^"]*"[^>]*>(.*?)</span>', row_html, re.S)
    nums = []
    for b in btns:
        m = re.search(r'\d+\.\d{2}', re.sub(r'<[^>]+>', '', b))
        if m:
            nums.append(float(m.group(0)))
    return nums[:3] if len(nums) >= 3 else None


def fetch_500_jqs() -> dict:
    """抓取总进球赔率，返回 {match_key: {'0球': 8.5, ...}}"""
    html = fetch_html(JC_URLS["jqs"])
    result = {}
    if not html:
        return result

    tr_pattern = re.compile(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', re.S)
    for m in tr_pattern.finditer(html):
        tr_tag, tr_body = m.group(0), m.group(2)
        home = re.search(r'data-homesxname="([^"]*)"', tr_tag)
        away = re.search(r'data-awaysxname="([^"]*)"', tr_tag)
        if not home or not away:
            continue
        key = f"{home.group(1).strip()}_{away.group(1).strip()}"

        sp = re.findall(r'data-sp="([\d.]+)"', tr_body)
        if len(sp) < 8:
            btns = re.findall(r'class="[^"]*betbtn[^"]*"[^>]*>(.*?)</span>', tr_body, re.S)
            sp = [
                n.group(0) for b in btns
                if (n := re.search(r'\d+\.\d{2}', re.sub(r'<[^>]+>', '', b)))
            ]
        if len(sp) >= 8:
            result[key] = {JQS_LABELS[i]: float(sp[i]) for i in range(8)}
    return result


def fetch_500_bf() -> dict:
    """抓取比分水位，返回 {match_key: {'1:0': 6.5, '2:1': 7.5, ...}}"""
    html = fetch_html(JC_URLS["bf"])
    result = {}
    if not html:
        return result

    # 按每场比赛的主 tr 切分，包含紧随其后的比分展开行
    starts = [m.start() for m in re.finditer(r'<tr[^>]*data-homesxname="[^"]+"', html)]
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else min(st + 18000, len(html))
        chunk = html[st:end]
        home = re.search(r'data-homesxname="([^"]*)"', chunk)
        away = re.search(r'data-awaysxname="([^"]*)"', chunk)
        if not home or not away:
            continue
        key = f"{home.group(1).strip()}_{away.group(1).strip()}"

        scores = {}
        # 方式1：匹配带比分标签和赔率的 span/p 组合（如 1:0 ... 6.50）
        for sm in re.finditer(r'(\d:\d|胜其它|平其它|负其它)\s*</[^>]+>\s*<[^>]+>\s*([\d.]+)', chunk):
            scores[sm.group(1)] = float(sm.group(2))
        # 方式2：兜底匹配 data-value="10" data-sp="6.50" 或类似属性
        if not scores:
            for sm in re.finditer(r'title="(\d:\d|胜其它|平其它|负其它)"[^>]*data-sp="([\d.]+)"', chunk):
                scores[sm.group(1)] = float(sm.group(2))
        if scores:
            result[key] = scores
    return result


def fetch_jc_all() -> list:
    html = fetch_html(JC_URLS["main"])
    if not html:
        return []

    jqs_map = fetch_500_jqs()
    bf_map = fetch_500_bf()
    now_bj = datetime.now(BJ_TZ)
    matches = []

    tr_pattern = re.compile(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', re.S)
    for m in tr_pattern.finditer(html):
        tr_tag, tr_body = m.group(0), m.group(2)

        def get_attr(name: str) -> str:
            r = re.search(rf'{name}="([^"]*)"', tr_tag)
            return r.group(1).strip() if r else ""

        home = get_attr("data-homesxname")
        away = get_attr("data-awaysxname")
        league = get_attr("data-simpleleague")
        match_num = get_attr("data-matchnum") or get_attr("data-processname")
        match_time = get_attr("data-matchtime") or get_attr("data-pendtime")
        if not home or not away:
            continue

        if match_time:
            try:
                fmt = "%Y-%m-%d %H:%M:%S" if len(match_time) > 16 else "%Y-%m-%d %H:%M"
                kickoff = datetime.strptime(match_time, fmt).replace(tzinfo=BJ_TZ)
                if kickoff <= now_bj:
                    continue
                kickoff_str = kickoff.strftime("%m-%d %H:%M")
            except ValueError:
                kickoff_str = match_time
        else:
            kickoff_str = "待定"

        rq_list = re.findall(r'class="[^"]*itm-rang[^"]*"[^>]*>\s*([+-]?\d+)\s*<', tr_body)
        goal_line = next((x for x in rq_list if x not in ("0", "")), "")

        had_odds, hhad_odds = None, None
        bet_rows = re.findall(r'<p[^>]*class="[^"]*betbtn-row[^"]*"[^>]*>(.*?)</p>', tr_body, re.S)
        if len(bet_rows) >= 2:
            had_odds = extract_row_odds(bet_rows[0])
            hhad_odds = extract_row_odds(bet_rows[1])
        else:
            all_sp = [float(x) for x in re.findall(r'data-sp="([\d.]+)"', tr_body)]
            if len(all_sp) >= 6:
                had_odds, hhad_odds = all_sp[:3], all_sp[3:6]
            elif len(all_sp) >= 3:
                hhad_odds = all_sp[:3]

        key = f"{home}_{away}"
        matches.append({
            "key": key,
            "match_num": match_num,
            "league": league,
            "home": home,
            "away": away,
            "kickoff_str": kickoff_str,
            "had": had_odds,
            "goal_line": goal_line,
            "hhad": hhad_odds,
            "jqs": jqs_map.get(key, {}),
            "bf": bf_map.get(key, {}),
        })
    return matches


# ================= Polymarket 抓取 =================
def fetch_polymarket_upcoming(hours: int = 72) -> list:
    now_utc = datetime.now(timezone.utc)
    params = {
        "closed": "false",
        "tag_slug": "soccer",
        "end_date_min": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_date_max": (now_utc + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "limit": 200,
        "order": "volume",
        "ascending": "false",
    }
    resp = requests.get(GAMMA_EVENTS_URL, params=params, timeout=20)
    resp.raise_for_status()

    valid = []
    for ev in resp.json():
        title_l = ev.get("title", "").lower()
        markets = ev.get("markets", [])
        if "vs" not in title_l or not (2 <= len(markets) <= 5):
            continue
        if any(kw in title_l for kw in EXCLUDE_KEYWORDS + ["exact score", "correct score"]):
            continue
        if any(re.search(r"\b\d+-\d+\b", (m.get("groupItemTitle") or m.get("question") or "")) for m in markets):
            continue
        valid.append(ev)
    return valid


def get_orderbook_strength(token_id: str, depth_band: float = 0.05) -> dict:
    try:
        resp = requests.get(CLOB_BOOK_URL, params={"token_id": token_id}, timeout=8)
        if resp.status_code != 200:
            return {"bid_usd": 0.0, "obi": 0.0}
        book = resp.json()
    except requests.RequestException:
        return {"bid_usd": 0.0, "obi": 0.0}

    bids = [(float(b["price"]), float(b["size"])) for b in book.get("bids", []) if float(b["size"]) > 0]
    asks = [(float(a["price"]), float(a["size"])) for a in book.get("asks", []) if float(a["size"]) > 0]
    best_bid = max((p for p, _ in bids), default=None)
    best_ask = min((p for p, _ in asks), default=None)

    bid_usd = sum(p * s for p, s in bids if best_bid and p >= best_bid - depth_band)
    ask_usd = sum(p * s for p, s in asks if best_ask and p <= best_ask + depth_band)
    total = bid_usd + ask_usd
    obi = (bid_usd - ask_usd) / total if total > 0 else 0.0
    return {"bid_usd": round(bid_usd, 0), "obi": round(obi, 2)}


def match_pm_event(jc: dict, pm_events: list) -> dict | None:
    h_en = TEAM_NAME_MAP.get(jc["home"], "").lower()
    a_en = TEAM_NAME_MAP.get(jc["away"], "").lower()
    if not h_en or not a_en:
        return None
    for ev in pm_events:
        t = ev.get("title", "").lower()
        if h_en in t and a_en in t:
            return ev
    return None


def parse_pm_data(pm_ev: dict) -> dict:
    markets = pm_ev.get("markets", [])
    total_vol = sum(float(m.get("volume", 0) or 0) for m in markets)
    dirs = {}
    for m in markets:
        prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices", [])
        tokens = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds", [])
        if not prices or not tokens:
            continue
        name = m.get("groupItemTitle") or m.get("question", "")
        if "draw" in name.lower() or "tie" in name.lower():
            name = "平局"
        ob = get_orderbook_strength(str(tokens[0]))
        dirs[name] = {
            "prob": round(float(prices[0]) * 100, 1),
            "vol": round(float(m.get("volume", 0) or 0), 0),
            "bid": ob["bid_usd"],
            "obi": ob["obi"],
        }
    return {"total_vol": round(total_vol, 0), "dirs": dirs}


# ================= 变化量格式化 =================
def fmt_odds_diff(cur: float, prev: float | None) -> str:
    if prev is None or abs(cur - prev) < 0.005:
        return f"{cur:.2f}"
    diff = cur - prev
    # 赔率下降(↓)通常代表资金流入/看好，标绿色；上升(↑)标红色
    color = "#16a34a" if diff < 0 else "#dc2626"
    arrow = "↓" if diff < 0 else "↑"
    return f'{cur:.2f}<span style="color:{color};font-size:11px;">({arrow}{abs(diff):.2f})</span>'


def fmt_num_diff(cur: float, prev: float | None, unit: str = "", precision: int = 1) -> str:
    base = f"{cur:,.{precision}f}{unit}" if precision > 0 else f"{cur:,.0f}{unit}"
    if prev is None or abs(cur - prev) < (0.01 if precision > 0 else 1):
        return base
    diff = cur - prev
    color = "#16a34a" if diff > 0 else "#dc2626"
    sign = "+" if diff > 0 else ""
    d_str = f"{sign}{diff:,.{precision}f}{unit}" if precision > 0 else f"{sign}{diff:,.0f}{unit}"
    return f'{base} <span style="color:{color};font-size:11px;">({d_str})</span>'


# ================= AI 初步分析（支持 Gemini API，无密钥时自动规则兜底） =================
def build_rule_analysis(item: dict) -> str:
    notes = []
    jc, prev = item["jc"], item["prev"]

    if jc["had"] and prev.get("had"):
        diffs = [jc["had"][i] - prev["had"][i] for i in range(3)]
        labels = ["主胜", "平局", "客胜"]
        min_idx = min(range(3), key=lambda i: diffs[i])
        if diffs[min_idx] <= -0.04:
            notes.append(f"竞彩{labels[min_idx]}水位下调({diffs[min_idx]:+.2f})，资金倾向增强")
    if item["bf_drops"]:
        top_drop = item["bf_drops"][0]
        notes.append(f"比分{top_drop[0]}大幅降水({top_drop[2]:+.2f})")
    if item["pm"]:
        pm_dirs = item["pm"]["dirs"]
        top_k = max(pm_dirs, key=lambda k: pm_dirs[k]["prob"])
        top_v = pm_dirs[top_k]
        if top_v["obi"] < -0.2:
            notes.append(f"Polymarket热门方向({top_k})卖盘压制(OBI {top_v['obi']:+.2f})，谨防冷门")
        elif top_v["obi"] > 0.2:
            notes.append(f"Polymarket买盘托底强劲({top_k} OBI {top_v['obi']:+.2f})")

    return "；".join(notes) if notes else "当前盘口与水位波动平缓，建议持续观察临场前 1 小时资金异动。"


def fetch_gemini_batch_analysis(items: list) -> dict:
    """将重点场次批量发给 Gemini 生成初步分析，返回 {key: 分析文本}"""
    if not GEMINI_API_KEY or not items:
        return {}

    brief_list = []
    for it in items[:15]:  # 最多分析前 15 场重点比赛，节省配额
        jc = it["jc"]
        brief_list.append({
            "key": jc["key"],
            "match": f"[{jc['match_num']}]{jc['league']} {jc['home']} vs {jc['away']}",
            "had": jc["had"],
            "prev_had": it["prev"].get("had"),
            "hhad": f"({jc['goal_line']}){jc['hhad']}",
            "jqs_changes": it["jqs_changes"][:3],
            "bf_top": it["bf_top"][:3],
            "bf_drops": it["bf_drops"][:2],
            "pm": it["pm"],
            "prev_pm": it["prev"].get("pm"),
        })

    prompt = (
        "你是一位专业的足球盘口与预测市场量化分析师。请根据以下每场比赛的竞彩水位变化（胜平负/让球/总进球/比分）"
        "以及 Polymarket 预测市场支持力度变化，为每场比赛输出 1 段简明中文初步分析（50~80字），包含："
        "1) 水位/资金异动解读；2) 赛果或进球数倾向；3) 核心风险点。\n"
        "请严格返回纯 JSON 对象，格式为 {\"match_key\": \"分析内容\"}，不要包含 markdown 代码块。\n"
        f"数据：{json.dumps(brief_list, ensure_ascii=False)}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    try:
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
            timeout=35,
        )
        resp.raise_for_status()
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except Exception as e:
        print(f"Gemini 分析调用跳过（将使用内置规则兜底）: {e}")
        return {}


# ================= 主流程与邮件渲染 =================
def main():
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    prev_snap = load_snapshot()
    prev_time = prev_snap.get("_updated_at", "首次运行（暂无上一小时对比基线）")
    prev_matches = prev_snap.get("matches", {})

    jc_matches = fetch_jc_all()
    pm_events = fetch_polymarket_upcoming(hours=72)

    items = []
    new_matches_snap = {}

    for jc in jc_matches:
        key = jc["key"]
        prev = prev_matches.get(key, {})
        pm_ev = match_pm_event(jc, pm_events)
        pm_data = parse_pm_data(pm_ev) if pm_ev else None

        # 总进球变化筛选
        jqs_changes = []
        prev_jqs = prev.get("jqs", {})
        for gl, val in jc["jqs"].items():
            if gl in prev_jqs and abs(val - prev_jqs[gl]) >= 0.05:
                jqs_changes.append((gl, val, round(val - prev_jqs[gl], 2)))
        jqs_changes.sort(key=lambda x: abs(x[2]), reverse=True)

        # 比分水位：取水位最低的 Top 5 + 降水幅度最大的 Top 3
        bf_top = sorted(jc["bf"].items(), key=lambda x: x[1])[:5]
        bf_drops = []
        prev_bf = prev.get("bf", {})
        for sc, val in jc["bf"].items():
            if sc in prev_bf and (val - prev_bf[sc]) <= -0.1:
                bf_drops.append((sc, val, round(val - prev_bf[sc], 2)))
        bf_drops.sort(key=lambda x: x[2])

        items.append({
            "jc": jc,
            "prev": prev,
            "pm": pm_data,
            "jqs_changes": jqs_changes,
            "bf_top": bf_top,
            "bf_drops": bf_drops,
        })

        new_matches_snap[key] = {
            "had": jc["had"],
            "hhad": jc["hhad"],
            "jqs": jc["jqs"],
            "bf": jc["bf"],
            "pm": pm_data,
        }

    # 保存本次快照供下一小时对比
    save_snapshot({"_updated_at": now_str, "matches": new_matches_snap})

    # 将成功匹配 Polymarket 的比赛排在最前面
    items.sort(key=lambda x: (x["pm"] is None, x["jc"]["match_num"]))

    # 获取 AI 初步分析
    ai_map = fetch_gemini_batch_analysis(items)
    ai_mode = "Gemini AI 实时分析" if ai_map else "内置量化规则分析（配置 GEMINI_API_KEY 可升级大模型分析）"

    cards = []
    matched_cnt = sum(1 for x in items if x["pm"])

    for it in items:
        jc, prev, pm = it["jc"], it["prev"], it["pm"]
        prev_had = prev.get("had") or [None, None, None]
        prev_hhad = prev.get("hhad") or [None, None, None]

        had_html = (
            f"胜 {fmt_odds_diff(jc['had'][0], prev_had[0])} | "
            f"平 {fmt_odds_diff(jc['had'][1], prev_had[1])} | "
            f"负 {fmt_odds_diff(jc['had'][2], prev_had[2])}"
            if jc["had"] else "未开售"
        )
        gl_txt = jc["goal_line"] or "让"
        hhad_html = (
            f"让({gl_txt}) 胜 {fmt_odds_diff(jc['hhad'][0], prev_hhad[0])} | "
            f"平 {fmt_odds_diff(jc['hhad'][1], prev_hhad[1])} | "
            f"负 {fmt_odds_diff(jc['hhad'][2], prev_hhad[2])}"
            if jc["hhad"] else "未开售"
        )

        # 总进球展示（优先展示热门低水 3 项 + 异动项）
        if jc["jqs"]:
            top_jqs = sorted(jc["jqs"].items(), key=lambda x: x[1])[:4]
            jqs_str = " | ".join(f"{k}:{fmt_odds_diff(v, prev.get('jqs', {}).get(k))}" for k, v in top_jqs)
            if it["jqs_changes"]:
                chg_str = "、".join(f"{k}{'↓' if d<0 else '↑'}{abs(d):.2f}" for k, _, d in it["jqs_changes"][:3])
                jqs_str += f" <span style='color:#0369a1;'>[异动: {chg_str}]</span>"
        else:
            jqs_str = "暂未获取"

        # 比分水位展示
        if it["bf_top"]:
            bf_str = " | ".join(f"{k}:{fmt_odds_diff(v, prev.get('bf', {}).get(k))}" for k, v in it["bf_top"][:4])
            if it["bf_drops"]:
                drop_str = "、".join(f"{k}↓{abs(d):.2f}" for k, _, d in it["bf_drops"][:2])
                bf_str += f" <span style='color:#15803d;'>[显著降水: {drop_str}]</span>"
        else:
            bf_str = "暂未获取"

        # Polymarket 区块（含变化量）
        if pm:
            prev_pm = prev.get("pm") or {}
            prev_dirs = prev_pm.get("dirs", {})
            rows = []
            for d_name, d_val in pm["dirs"].items():
                pd = prev_dirs.get(d_name, {})
                obi_color = "#16a34a" if d_val["obi"] >= 0.1 else ("#dc2626" if d_val["obi"] <= -0.1 else "#64748b")
                rows.append(f"""
                <tr>
                  <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{d_name}</td>
                  <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;">{fmt_num_diff(d_val['prob'], pd.get('prob'), '%', 1)}</td>
                  <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmt_num_diff(d_val['vol'], pd.get('vol'), '', 0)}</td>
                  <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmt_num_diff(d_val['bid'], pd.get('bid'), '', 0)}</td>
                  <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:right;color:{obi_color};font-weight:600;">{fmt_num_diff(d_val['obi'], pd.get('obi'), '', 2)}</td>
                </tr>""")
            pm_html = f"""
            <div style="font-size:12px;color:#334155;margin:8px 0 4px;">
              <strong>Polymarket 支持力度变化</strong>（总成交：${fmt_num_diff(pm['total_vol'], prev_pm.get('total_vol'), '', 0)}）
            </div>
            <table style="width:100%;border-collapse:collapse;font-size:12px;">
              <tr style="background:#f8fafc;color:#475569;">
                <th style="padding:5px 6px;text-align:left;">方向</th>
                <th style="padding:5px 6px;text-align:center;">概率变化</th>
                <th style="padding:5px 6px;text-align:right;">成交额变化</th>
                <th style="padding:5px 6px;text-align:right;">买盘深度变化</th>
                <th style="padding:5px 6px;text-align:right;">OBI变化</th>
              </tr>
              {''.join(rows)}
            </table>"""
            badge = '<span style="background:#dcfce7;color:#166534;font-size:11px;padding:2px 6px;border-radius:4px;margin-left:6px;">已匹配 Polymarket</span>'
        else:
            pm_html = "<div style='color:#94a3b8;font-size:12px;margin-top:6px;'>Polymarket 暂未开盘或队名未在映射表中</div>"
            badge = ""

        ai_text = ai_map.get(jc["key"]) or build_rule_analysis(it)

        cards.append(f"""
        <div style="border:1px solid #cbd5e1;border-radius:8px;padding:12px;margin-bottom:14px;background:#fff;">
          <div style="font-size:15px;font-weight:700;color:#0f172a;">
            [{jc['match_num']}] {jc['league']} | {jc['home']} vs {jc['away']}
            <span style="font-weight:400;font-size:12px;color:#64748b;">({jc['kickoff_str']})</span>{badge}
          </div>
          <div style="background:#f0f7ff;padding:8px 10px;border-radius:6px;margin:8px 0;font-size:12.5px;color:#1e3a8a;line-height:1.7;">
            <div><strong>胜平负：</strong>{had_html}</div>
            <div><strong>让球盘：</strong>{hhad_html}</div>
            <div><strong>总进球(热门)：</strong>{jqs_str}</div>
            <div><strong>比分水位(Top4)：</strong>{bf_str}</div>
          </div>
          {pm_html}
          <div style="background:#fffbeb;border-left:3px solid #f59e0b;padding:7px 10px;margin-top:8px;font-size:12.5px;color:#78350f;">
            <strong>🤖 AI 初步分析：</strong>{ai_text}
          </div>
        </div>""")

    html = f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:760px;margin:0 auto;">
        <h2 style="margin:0 0 6px;color:#0f172a;">⚽ 竞彩全玩法水位变动 × Polymarket 资金监控</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:12px;line-height:1.6;">
          本次生成：{now_str} | 对比基线：{prev_time}<br/>
          竞彩未开赛：{len(items)} 场（已匹配 Polymarket：{matched_cnt} 场，已置顶） | 分析引擎：{ai_mode}
        </div>
        {''.join(cards) if cards else '<p>当前暂无未开赛竞彩场次。</p>'}
      </div>
    </body></html>"""

    subject = f"竞彩水位变动×Polymarket AI分析 ({datetime.now(BJ_TZ).strftime('%m-%d %H:00')} | 匹配{matched_cnt}/{len(items)}场)"
    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
    print(f"发送成功 -> {RECEIVER_EMAIL} | 竞彩 {len(items)} 场，匹配 {matched_cnt} 场")


if __name__ == "__main__":
    main()
