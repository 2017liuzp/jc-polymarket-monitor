import json
import os
import re
import smtplib
import time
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
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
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


# ================= 500彩票网多玩法抓取（带重试与防限流） =================
def fetch_html(session: requests.Session, url: str, retries: int = 3) -> tuple[str, str | None]:
    last_err = None
    for i in range(retries):
        try:
            resp = session.get(url, headers=HEADERS_500, timeout=20)
            resp.raise_for_status()
            resp.encoding = "gb18030"
            return resp.text, None
        except Exception as e:
            last_err = str(e)
            time.sleep(2 * (i + 1))
    return "", last_err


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


def fetch_500_jqs(session: requests.Session) -> dict:
    html, _ = fetch_html(session, JC_URLS["jqs"], retries=2)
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
            sp = [n.group(0) for b in btns if (n := re.search(r'\d+\.\d{2}', re.sub(r'<[^>]+>', '', b)))]
        if len(sp) >= 8:
            result[key] = {JQS_LABELS[i]: float(sp[i]) for i in range(8)}
    return result


def fetch_500_bf(session: requests.Session) -> dict:
    html, _ = fetch_html(session, JC_URLS["bf"], retries=2)
    result = {}
    if not html:
        return result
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
        for sm in re.finditer(r'(\d:\d|胜其它|平其它|负其它)\s*</[^>]+>\s*<[^>]+>\s*([\d.]+)', chunk):
            scores[sm.group(1)] = float(sm.group(2))
        if not scores:
            for sm in re.finditer(r'title="(\d:\d|胜其它|平其它|负其它)"[^>]*data-sp="([\d.]+)"', chunk):
                scores[sm.group(1)] = float(sm.group(2))
        if scores:
            result[key] = scores
    return result


def fetch_jc_all() -> tuple[list, str | None]:
    session = requests.Session()
    html, err = fetch_html(session, JC_URLS["main"], retries=3)
    if not html:
        return [], f"500彩票网主页面请求失败：{err}"

    # 间隔 1.5 秒再抓辅助玩法，避免触发限流
    time.sleep(1.5)
    jqs_map = fetch_500_jqs(session)
    time.sleep(1.5)
    bf_map = fetch_500_bf(session)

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

    if not matches:
        return [], f"500彩票网页面已返回（长度 {len(html)}），但未匹配到未开赛场次"
    return matches, None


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


# ================= AI 分析 =================
def build_rule_analysis(item: dict) -> str:
    notes = []
    jc, prev = item["jc"], item["prev"]
    if jc["had"] and prev.get("had"):
        diffs = [jc["had"][i] - prev["had"][i] for i in range(3)]
        labels = ["主胜", "平局", "客胜"]
        min_idx = min(range(3), key=lambda i: diffs[i])
        if diffs[min_idx] <= -0.04:
            notes.append(f"竞彩{labels[min_idx]}水位下调({diffs[min_idx]:+.2f})")
    if item["bf_drops"]:
        top_drop = item["bf_drops"][0]
        notes.append(f"比分{top_drop[0]}显著降水({top_drop[2]:+.2f})")
    if item["pm"]:
        pm_dirs = item["pm"]["dirs"]
        top_k = max(pm_dirs, key=lambda k: pm_dirs[k]["prob"])
        top_v = pm_dirs[top_k]
        if top_v["obi"] < -0.2:
            notes.append(f"Polymarket热门方向({top_k})卖盘压制(OBI {top_v['obi']:+.2f})，谨防冷门")
        elif top_v["obi"] > 0.2:
            notes.append(f"Polymarket买盘托底强劲({top_k} OBI {top_v['obi']:+.2f})")
    return "；".join(notes) if notes else "当前盘口与水位波动平缓，建议关注临场前 1 小时资金异动。"


def fetch_gemini_batch_analysis(items: list) -> tuple[dict, str]:
    if not GEMINI_API_KEY:
        return {}, "内置量化规则（未检测到 GEMINI_API_KEY）"
    if not items:
        return {}, "Gemini 密钥已就绪（本次无比赛数据）"

    brief_list = []
    for it in items[:15]:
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
        "你是足球盘口与预测市场量化分析师。请根据每场比赛的竞彩水位变化（胜平负/让球/总进球/比分）"
        "以及 Polymarket 支持力度变化，为每场比赛输出 1 段简明中文初步分析（50~80字），包含："
        "1) 水位/资金异动解读；2) 赛果或进球数倾向；3) 核心风险点。\n"
        "严格返回纯 JSON 对象，格式为 {\"match_key\": \"分析内容\"}。\n"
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
        return json.loads(text), "Gemini 2.5 Flash AI 实时分析"
    except Exception as e:
        return {}, f"Gemini 调用失败已降级（{type(e).__name__}）"


# ================= 主流程 =================
def main():
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    prev_snap = load_snapshot()
    prev_time = prev_snap.get("_updated_at", "首次运行（暂无上一小时对比基线）")
    prev_matches = prev_snap.get("matches", {})

    jc_matches, jc_err = fetch_jc_all()
    pm_events = fetch_polymarket_upcoming(hours=72)

    items = []
    new_matches_snap = {}

    if jc_matches:
        for jc in jc_matches:
            key = jc["key"]
            prev = prev_matches.get(key, {})
            pm_ev = match_pm_event(jc, pm_events)
            pm_data = parse_pm_data(pm_ev) if pm_ev else None

            jqs_changes = []
            prev_jqs = prev.get("jqs", {})
            for gl, val in jc["jqs"].items():
                if gl in prev_jqs and abs(val - prev_jqs[gl]) >= 0.05:
                    jqs_changes.append((gl, val, round(val - prev_jqs[gl], 2)))
            jqs_changes.sort(key=lambda x: abs(x[2]), reverse=True)

            bf_top = sorted(jc["bf"].items(), key=lambda x: x[1])[:5]
            bf_drops = []
            prev_bf = prev.get("bf", {})
            for sc, val in jc["bf"].items():
                if sc in prev_bf and (val - prev_bf[sc]) <= -0.1:
                    bf_drops.append((sc, val, round(val - prev_bf[sc], 2)))
            bf_drops.sort(key=lambda x: x[2])

            items.append({
                "jc": jc, "prev": prev, "pm": pm_data,
                "jqs_changes": jqs_changes, "bf_top": bf_top, "bf_drops": bf_drops,
            })
            new_matches_snap[key] = {
                "had": jc["had"], "hhad": jc["hhad"],
                "jqs": jc["jqs"], "bf": jc["bf"], "pm": pm_data,
            }
        save_snapshot({"_updated_at": now_str, "matches": new_matches_snap})
        items.sort(key=lambda x: (x["pm"] is None, x["jc"]["match_num"]))
    else:
        # 500 彩票网临时异常时，自动兜底展示 Polymarket 热门场次，不发空邮件
        for idx, ev in enumerate(pm_events[:12], 1):
            title = ev.get("title", "")
            key = f"pm_{title}"
            pm_data = parse_pm_data(ev)
            prev = prev_matches.get(key, {})
            items.append({
                "jc": {
                    "key": key, "match_num": f"PM{idx:02d}", "league": "Polymarket",
                    "home": title, "away": "", "kickoff_str": (ev.get("endDate") or "")[:10],
                    "had": None, "goal_line": "", "hhad": None, "jqs": {}, "bf": {},
                },
                "prev": prev, "pm": pm_data, "jqs_changes": [], "bf_top": [], "bf_drops": [],
            })
            new_matches_snap[key] = {"pm": pm_data}
        save_snapshot({"_updated_at": now_str, "matches": new_matches_snap})

    ai_map, ai_mode = fetch_gemini_batch_analysis(items)
    cards = []
    matched_cnt = sum(1 for x in items if x["pm"])

    for it in items:
        jc, prev, pm = it["jc"], it["prev"], it["pm"]
        prev_had = prev.get("had") or [None, None, None]
        prev_hhad = prev.get("hhad") or [None, None, None]

        title_text = f"[{jc['match_num']}] {jc['league']} | {jc['home']}" + (f" vs {jc['away']}" if jc["away"] else "")

        jc_box = ""
        if jc["away"]:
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
            if jc["jqs"]:
                top_jqs = sorted(jc["jqs"].items(), key=lambda x: x[1])[:4]
                jqs_str = " | ".join(f"{k}:{fmt_odds_diff(v, prev.get('jqs', {}).get(k))}" for k, v in top_jqs)
            else:
                jqs_str = "暂未获取"
            if it["bf_top"]:
                bf_str = " | ".join(f"{k}:{fmt_odds_diff(v, prev.get('bf', {}).get(k))}" for k, v in it["bf_top"][:4])
            else:
                bf_str = "暂未获取"

            jc_box = f"""
            <div style="background:#f0f7ff;padding:8px 10px;border-radius:6px;margin:8px 0;font-size:12.5px;color:#1e3a8a;line-height:1.7;">
              <div><strong>胜平负：</strong>{had_html}</div>
              <div><strong>让球盘：</strong>{hhad_html}</div>
              <div><strong>总进球(热门)：</strong>{jqs_str}</div>
              <div><strong>比分水位(Top4)：</strong>{bf_str}</div>
            </div>"""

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
            {title_text} <span style="font-weight:400;font-size:12px;color:#64748b;">({jc['kickoff_str']})</span>{badge}
          </div>
          {jc_box}
          {pm_html}
          <div style="background:#fffbeb;border-left:3px solid #f59e0b;padding:7px 10px;margin-top:8px;font-size:12.5px;color:#78350f;">
            <strong>🤖 AI 初步分析：</strong>{ai_text}
          </div>
        </div>""")

    err_banner = f"<div style='color:#dc2626;font-size:12px;margin-bottom:8px;'>⚠ 状态提示：{jc_err}（已自动切换为 Polymarket 兜底展示）</div>" if jc_err else ""
    html = f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:760px;margin:0 auto;">
        <h2 style="margin:0 0 6px;color:#0f172a;">⚽ 竞彩全玩法水位变动 × Polymarket 资金监控</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:10px;line-height:1.6;">
          本次生成：{now_str} | 对比基线：{prev_time}<br/>
          监控场次：{len(items)} 场（含 Polymarket：{matched_cnt} 场） | 分析引擎：{ai_mode}
        </div>
        {err_banner}
        {''.join(cards)}
      </div>
    </body></html>"""

    subject = f"竞彩水位变动×Polymarket AI分析 ({datetime.now(BJ_TZ).strftime('%m-%d %H:00')} | {len(items)}场)"
    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
    print(f"发送成功 -> {RECEIVER_EMAIL} | 共 {len(items)} 场 | {ai_mode}")


if __name__ == "__main__":
    main()
