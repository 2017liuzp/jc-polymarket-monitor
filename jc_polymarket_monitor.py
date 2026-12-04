import json
import os
import re
import smtplib
import time
import unicodedata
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
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

JC_URLS = {
    "main": "https://trade.500.com/jczq/",
    "jqs": "https://trade.500.com/jczq/index.php?playid=270",
    "bf": "https://trade.500.com/jczq/index.php?playid=271",
}
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
GAMMA_SEARCH_URL = "https://gamma-api.polymarket.com/public-search"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"

HEADERS_500 = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://trade.500.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

BF_CODE_MAP = {
    "10": "1:0", "20": "2:0", "21": "2:1", "30": "3:0", "31": "3:1", "32": "3:2",
    "40": "4:0", "41": "4:1", "42": "4:2", "50": "5:0", "51": "5:1", "52": "5:2", "90": "胜其它",
    "00": "0:0", "11": "1:1", "22": "2:2", "33": "3:3", "99": "平其它",
    "01": "0:1", "02": "0:2", "12": "1:2", "03": "0:3", "13": "1:3", "23": "2:3",
    "04": "0:4", "14": "1:4", "24": "2:4", "05": "0:5", "15": "1:5", "25": "2:5", "09": "负其它",
}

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


# ================= 工具函数 & 历史快照 =================
def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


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


def get_dual_history(prev_matches: dict, key: str) -> tuple[dict, dict, str]:
    entry = prev_matches.get(key)
    if not entry:
        return {}, {}, ""
    if "init" in entry and "prev" in entry:
        return entry["init"] or {}, entry["prev"] or {}, entry.get("init_time", "")
    return entry, entry, ""


# ================= 500彩票网抓取 =================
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
    nums = [float(m.group(0)) for b in btns if (m := re.search(r'\d+\.\d{2}', re.sub(r'<[^>]+>', '', b)))]
    return nums[:3] if len(nums) >= 3 else None


def fetch_500_jqs(session: requests.Session) -> dict:
    html, _ = fetch_html(session, JC_URLS["jqs"], retries=2)
    result = {}
    if not html:
        return result
    for m in re.finditer(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', html, re.S):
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
        end = starts[i + 1] if i + 1 < len(starts) else min(st + 25000, len(html))
        chunk = html[st:end]
        home = re.search(r'data-homesxname="([^"]*)"', chunk)
        away = re.search(r'data-awaysxname="([^"]*)"', chunk)
        if not home or not away:
            continue
        key = f"{home.group(1).strip()}_{away.group(1).strip()}"
        scores = {}
        for tag in re.findall(r'<[^>]+data-sp="[\d.]+"[^>]*>', chunk):
            v_m = re.search(r'data-value="(\d{2})"', tag)
            sp_m = re.search(r'data-sp="([\d.]+)"', tag)
            if v_m and sp_m and v_m.group(1) in BF_CODE_MAP:
                scores[BF_CODE_MAP[v_m.group(1)]] = float(sp_m.group(1))
        if not scores:
            for sm in re.finditer(r'(\d:\d|胜其它|平其它|负其它)(?:<[^>]+>|\s){1,40}?(\d{1,3}\.\d{2})', chunk):
                scores[sm.group(1)] = float(sm.group(2))
        if scores:
            result[key] = scores
    return result


def fetch_jc_today() -> tuple[list, str, str | None]:
    now_bj = datetime.now(BJ_TZ)
    biz_dt = now_bj - timedelta(hours=10)
    target_wk = WEEKDAY_CN[biz_dt.weekday()]

    session = requests.Session()
    html, err = fetch_html(session, JC_URLS["main"], retries=3)
    if not html:
        return [], target_wk, f"500彩票网主页面请求失败：{err}"

    time.sleep(1.5)
    jqs_map = fetch_500_jqs(session)
    time.sleep(1.5)
    bf_map = fetch_500_bf(session)

    today_matches = []
    for m in re.finditer(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', html, re.S):
        tr_tag, tr_body = m.group(0), m.group(2)

        def get_attr(name: str) -> str:
            r = re.search(rf'{name}="([^"]*)"', tr_tag)
            return r.group(1).strip() if r else ""

        home, away = get_attr("data-homesxname"), get_attr("data-awaysxname")
        league = get_attr("data-simpleleague")
        match_num = get_attr("data-matchnum") or get_attr("data-processname")
        match_time = get_attr("data-matchtime") or get_attr("data-pendtime")
        if not home or not away or not match_num.startswith(target_wk):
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
        today_matches.append({
            "key": key, "match_num": match_num, "league": league,
            "home": home, "away": away, "kickoff_str": kickoff_str,
            "had": had_odds, "goal_line": goal_line, "hhad": hhad_odds,
            "jqs": jqs_map.get(key, {}), "bf": bf_map.get(key, {}),
        })

    return today_matches, target_wk, None


# ================= Polymarket 全玩法拉取 + 子盘口精准补全 =================
def fetch_polymarket_all_events(hours: int = 168) -> list:
    now_utc = datetime.now(timezone.utc)
    end_min = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_max = (now_utc + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    all_events = []
    for offset in (0, 200, 400):
        params = {
            "closed": "false", "tag_slug": "soccer",
            "end_date_min": end_min, "end_date_max": end_max,
            "limit": 200, "offset": offset,
            "order": "volume", "ascending": "false",
        }
        try:
            resp = requests.get(GAMMA_EVENTS_URL, params=params, timeout=20)
            resp.raise_for_status()
            batch = resp.json()
            all_events.extend(batch)
            if len(batch) < 200:
                break
        except Exception:
            break
    return [ev for ev in all_events if "vs" in ev.get("title", "").lower() and ev.get("markets")]


def search_pm_fallback(h_en: str, a_en: str) -> list:
    try:
        resp = requests.get(
            GAMMA_SEARCH_URL,
            params={"q": f"{h_en} {a_en}", "limit_per_type": 15},
            timeout=12,
        )
        if resp.status_code != 200:
            return []
        events = resp.json().get("events") or []
        return [
            ev for ev in events
            if not ev.get("closed")
            and h_en in strip_accents(ev.get("title", ""))
            and a_en in strip_accents(ev.get("title", ""))
        ]
    except Exception:
        return []


def fetch_pm_sub_events_by_slug(existing_events: list) -> list:
    """根据已匹配主盘口的 slug，顺藤摸瓜精准拉取 -more-markets(让球/大小球) 和 -exact-score(准确比分)"""
    existing_slugs = {ev.get("slug", "") for ev in existing_events if ev.get("slug")}
    base_slugs = set()
    for s in existing_slugs:
        base_slugs.add(re.sub(r"-(more-markets|exact-score|halftime)$", "", s))

    extra = []
    for base in base_slugs:
        for suffix in ("more-markets", "exact-score"):
            target = f"{base}-{suffix}"
            if target in existing_slugs:
                continue
            try:
                resp = requests.get(GAMMA_EVENTS_URL, params={"slug": target}, timeout=10)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        extra.extend(ev for ev in data if not ev.get("closed") and ev.get("markets"))
            except Exception:
                pass
    return extra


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


def match_all_pm_events(jc: dict, pm_events: list) -> dict | None:
    h_en = strip_accents(TEAM_NAME_MAP.get(jc["home"], ""))
    a_en = strip_accents(TEAM_NAME_MAP.get(jc["away"], ""))
    if not h_en or not a_en:
        return None

    matched_raw = [
        ev for ev in pm_events
        if h_en in strip_accents(ev.get("title", "")) and a_en in strip_accents(ev.get("title", ""))
    ]

    # 若不足 3 个子事件（胜平负 + More Markets + Exact Score），自动补搜 + 按 slug 精准拉取子盘口
    if len(matched_raw) < 3:
        matched_raw.extend(search_pm_fallback(h_en, a_en))
    if matched_raw:
        matched_raw.extend(fetch_pm_sub_events_by_slug(matched_raw))

    # 按事件 id / slug 去重，防止成交额重复累加
    dedup = {}
    for ev in matched_raw:
        uid = str(ev.get("id") or ev.get("slug") or ev.get("title"))
        if uid not in dedup:
            dedup[uid] = ev
    matched = list(dedup.values())

    if not matched:
        return None

    result = {"total_vol": 0.0, "1x2": {}, "totals": {}, "spreads": {}, "scores": {}}

    for ev in matched:
        ev_title_l = ev.get("title", "").lower()
        markets = ev.get("markets", [])
        result["total_vol"] += sum(float(m.get("volume", 0) or 0) for m in markets)

        for m in markets:
            prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices", [])
            tokens = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds", [])
            if not prices:
                continue

            prob = round(float(prices[0]) * 100, 1)
            vol = round(float(m.get("volume", 0) or 0), 0)
            label = (m.get("groupItemTitle") or m.get("question") or "").strip()
            q_text = (m.get("question") or label).strip()
            smt = (m.get("sportsMarketType") or "").lower()
            combined_l = f"{ev_title_l} {label.lower()} {q_text.lower()}"

            # 1. 准确比分
            sc_m = re.search(r"\b(\d+)\s*-\s*(\d+)\b", label)
            if smt == "exact_score" or "exact score" in ev_title_l or "correct score" in ev_title_l or sc_m or "any other score" in label.lower():
                sc_name = f"{sc_m.group(1)}:{sc_m.group(2)}" if sc_m else ("其它比分" if "other" in label.lower() else label)
                result["scores"][sc_name] = {"prob": prob, "vol": vol}
                continue

            # 2. 让球盘（优先识别官方 sportsMarketType == spreads）
            if smt == "spreads" or any(k in combined_l for k in ["spread", "handicap"]) or re.search(r"\([+-]?\d+(?:\.\d+)?\)", label):
                short = re.sub(r"(?i)^spread:\s*", "", label).strip()
                result["spreads"][short] = {"prob": prob, "vol": vol}
                continue

            # 3. 大小球（优先识别官方 sportsMarketType == totals）
            if (smt == "totals" or any(k in combined_l for k in ["o/u", "over/under", "total goals", "over ", "under "])) and not any(k in combined_l for k in ["corner", "card"]):
                short = re.sub(r"(?i)will there be |goals scored.*|\?", "", label).strip()
                result["totals"][short] = {"prob": prob, "vol": vol}
                continue

            # 4. 跳过角球/红黄牌/半场/双方进球等细项，保留标准胜平负
            if any(k in combined_l for k in ["halftime", "half-time", "1st half", "corner", "card", "both teams", "btts", "clean sheet", "more markets"]):
                continue

            if len(result["1x2"]) < 3 and tokens:
                name = "平局" if ("draw" in label.lower() or "tie" in label.lower()) else label
                if name not in result["1x2"]:
                    ob = get_orderbook_strength(str(tokens[0]))
                    result["1x2"][name] = {"prob": prob, "vol": vol, "bid": ob["bid_usd"], "obi": ob["obi"]}

    result["total_vol"] = round(result["total_vol"], 0)
    return result


# ================= 变化量格式化 =================
def fmt_dual_odds(cur: float, prev: float | None, init: float | None) -> str:
    tags = []
    d_prev = (cur - prev) if prev is not None else 0.0
    d_init = (cur - init) if init is not None else 0.0

    if prev is not None and abs(d_prev) >= 0.005:
        c = "#16a34a" if d_prev < 0 else "#dc2626"
        a = "↓" if d_prev < 0 else "↑"
        tags.append(f'<span style="color:{c};">1h{a}{abs(d_prev):.2f}</span>')

    if init is not None and abs(d_init) >= 0.005:
        if not tags or abs(d_init - d_prev) >= 0.005:
            c = "#15803d" if d_init < 0 else "#b91c1c"
            a = "↓" if d_init < 0 else "↑"
            tags.append(f'<span style="color:{c};font-weight:600;">初{a}{abs(d_init):.2f}</span>')

    return f"{cur:.2f}" if not tags else f'{cur:.2f}<span style="font-size:11px;">({"|".join(tags)})</span>'


def fmt_num_diff(cur: float, prev: float | None, unit: str = "", precision: int = 1) -> str:
    base = f"{cur:,.{precision}f}{unit}" if precision > 0 else f"{cur:,.0f}{unit}"
    if prev is None or abs(cur - prev) < (0.01 if precision > 0 else 1):
        return base
    diff = cur - prev
    color = "#16a34a" if diff > 0 else "#dc2626"
    sign = "+" if diff > 0 else ""
    d_str = f"{sign}{diff:,.{precision}f}{unit}" if precision > 0 else f"{sign}{diff:,.0f}{unit}"
    return f'{base} <span style="color:{color};font-size:11px;">({d_str})</span>'


# ================= 异动检测 & 规则兜底 =================
def detect_anomalies(jc: dict, init: dict, prev: dict, pm: dict | None) -> list[str]:
    reasons = []
    if jc["had"]:
        labels = ["主胜", "平局", "客胜"]
        base_had = init.get("had") or prev.get("had")
        if base_had:
            for i in range(3):
                diff = jc["had"][i] - base_had[i]
                if diff <= -0.02:
                    reasons.append(f"胜平负{labels[i]}降水{abs(diff):.2f}")
                elif diff >= 0.08:
                    reasons.append(f"胜平负{labels[i]}大幅升水+{diff:.2f}")

    if jc["hhad"]:
        base_hhad = init.get("hhad") or prev.get("hhad")
        if base_hhad:
            for i, lbl in enumerate(["让胜", "让平", "让负"]):
                diff = jc["hhad"][i] - base_hhad[i]
                if diff <= -0.03:
                    reasons.append(f"{lbl}降水{abs(diff):.2f}")

    if pm:
        prev_pm = prev.get("pm") or {}
        vol_jump = pm["total_vol"] - (prev_pm.get("total_vol") or pm["total_vol"])
        if vol_jump >= 1500:
            reasons.append(f"PM成交激增+${vol_jump:,.0f}")
        for k, v in pm["1x2"].items():
            p_old = (prev_pm.get("1x2") or {}).get(k, {}).get("prob")
            if p_old is not None and abs(v["prob"] - p_old) >= 2.5:
                reasons.append(f"PM({k})概率异动{v['prob'] - p_old:+.1f}%")
    return reasons


def build_clear_rule_analysis(item: dict) -> str:
    jc, pm = item["jc"], item["pm"]
    parts = []

    if jc["had"]:
        inv = [1.0 / o for o in jc["had"]]
        probs = [x / sum(inv) * 100 for x in inv]
        labels = [f"主胜({jc['home']})", "平局", f"客胜({jc['away']})"]
        top_i = max(range(3), key=lambda i: probs[i])
        sec_i = sorted(range(3), key=lambda i: probs[i], reverse=True)[1]
        if probs[top_i] >= 55:
            parts.append(f"【倾向】偏{labels[top_i]}（竞彩隐含胜率{probs[top_i]:.0f}%）")
        else:
            parts.append(f"【倾向】{labels[top_i]}略优（{probs[top_i]:.0f}%），防{labels[sec_i]}（{probs[sec_i]:.0f}%）")
    elif jc["hhad"]:
        inv = [1.0 / o for o in jc["hhad"]]
        probs = [x / sum(inv) * 100 for x in inv]
        lbls = [f"让({jc['goal_line']})胜", f"让({jc['goal_line']})平", f"让({jc['goal_line']})负"]
        top_i = max(range(3), key=lambda i: probs[i])
        parts.append(f"【倾向】深盘看{lbls[top_i]}（隐含概率{probs[top_i]:.0f}%）")

    if item["anomalies"]:
        parts.append(f"【逻辑】{'、'.join(item['anomalies'][:3])}")
    if pm and pm.get("1x2"):
        top_k = max(pm["1x2"], key=lambda k: pm["1x2"][k]["prob"])
        top_v = pm["1x2"][top_k]
        if top_v["obi"] < -0.2:
            parts.append(f"【风险】PM热门({top_k})卖盘压制明显(OBI {top_v['obi']:+.2f})，谨防冷门")
        elif top_v["obi"] > 0.2:
            parts.append(f"【资金】PM买盘托底强劲({top_k} OBI {top_v['obi']:+.2f})")

    if item["bf_top"]:
        sc_ref = "/".join(x[0] for x in item["bf_top"][:2])
        parts.append(f"【比分参考】{sc_ref}")

    return "；".join(parts)


# ================= 动态探测 Gemini 模型 =================
def discover_gemini_models() -> list[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    try:
        resp = requests.get(url, timeout=15)
        if resp.status_code != 200:
            return ["gemini-2.5-flash", "gemini-2.5-flash-lite"]
        models = resp.json().get("models", [])
        usable = []
        for m in models:
            name = m.get("name", "").replace("models/", "")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name.lower() and "tts" not in name.lower() and "image" not in name.lower():
                usable.append(name)
        usable.sort(key=lambda n: ("preview" in n or "exp" in n, "lite" in n, n))
        return usable[:4] if usable else ["gemini-2.5-flash"]
    except Exception:
        return ["gemini-2.5-flash"]


def fetch_gemini_batch_analysis(items: list) -> tuple[dict, str]:
    if not GEMINI_API_KEY:
        return {}, "内置量化规则（未配置 GEMINI_API_KEY）"
    if not items:
        return {}, "无比赛数据"

    focus_items = items[:12]
    brief_list = []
    for it in focus_items:
        jc, pm = it["jc"], it["pm"]
        pm_sc = sorted(pm["scores"].items(), key=lambda x: x[1]["vol"], reverse=True)[:3] if (pm and pm["scores"]) else None
        pm_sp = sorted(pm["spreads"].items(), key=lambda x: x[1]["vol"], reverse=True)[:2] if (pm and pm["spreads"]) else None
        brief_list.append({
            "key": jc["key"],
            "match": f"[{jc['match_num']}]{jc['league']} {jc['home']} vs {jc['away']}",
            "had": jc["had"], "prev_had": it["prev"].get("had"),
            "hhad": f"({jc['goal_line']}){jc['hhad']}",
            "bf_top3": [x[0] for x in it["bf_top"][:3]],
            "anomalies": it["anomalies"],
            "pm_1x2": pm["1x2"] if pm else None,
            "pm_spreads": pm_sp,
            "pm_scores_by_vol": pm_sc,
        })

    prompt = (
        "你是资深足球盘口与预测市场分析师。请结合竞彩水位变化、让球、热门比分以及Polymarket胜平负/让球/比分支持率与OBI，"
        "为每场比赛输出1段明确、果断的中文分析（60~90字），必须严格包含以下格式：\n"
        "【倾向】明确主胜/平/客胜或让球方向；【逻辑】简述水位变化与PM资金面；【防冷/比分】给出1-2个参考比分及风险点。\n"
        "严格返回纯 JSON 对象 {\"match_key\": \"分析内容\"}，不要包含 markdown 代码块。\n"
        f"数据：{json.dumps(brief_list, ensure_ascii=False)}"
    )

    candidate_models = discover_gemini_models()
    last_err = ""

    for model_name in candidate_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            try:
                resp = requests.post(
                    url,
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
                    timeout=60,
                )
                if resp.status_code == 200:
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    text = re.sub(r"^```json\s*|\s*```$", "", text.strip())
                    return json.loads(text), f"{model_name} AI 实时分析"
                last_err = f"{model_name} HTTP {resp.status_code}"
                if resp.status_code in (429, 500, 503):
                    time.sleep(4 * (attempt + 1))
                    continue
                break
            except Exception as e:
                last_err = f"{model_name} {type(e).__name__}"
                time.sleep(3)

    return {}, f"Gemini 暂不可用({last_err})，已使用结构化规则分析"


# ================= 主流程 =================
def main():
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    prev_snap = load_snapshot()
    prev_time = prev_snap.get("_updated_at", "首次运行")
    prev_matches = prev_snap.get("matches", {})

    jc_matches, target_wk, jc_err = fetch_jc_today()
    pm_events = fetch_polymarket_all_events(hours=168) if jc_matches else []

    items = []
    new_matches_snap = dict(prev_matches)

    for jc in jc_matches:
        key = jc["key"]
        init_d, prev_d, init_time = get_dual_history(prev_matches, key)
        pm_data = match_all_pm_events(jc, pm_events)

        cur_state = {
            "had": jc["had"], "hhad": jc["hhad"],
            "jqs": jc["jqs"], "bf": jc["bf"], "pm": pm_data,
        }
        if not init_d:
            init_d, init_time = cur_state, now_str

        anomalies = detect_anomalies(jc, init_d, prev_d, pm_data)
        bf_top = sorted(jc["bf"].items(), key=lambda x: x[1])[:5]

        items.append({
            "jc": jc, "init": init_d, "prev": prev_d, "init_time": init_time,
            "pm": pm_data, "anomalies": anomalies, "bf_top": bf_top,
        })
        new_matches_snap[key] = {"init": init_d, "prev": cur_state, "init_time": init_time}

    if len(new_matches_snap) > 120:
        keep_keys = list(new_matches_snap.keys())[-120:]
        new_matches_snap = {k: new_matches_snap[k] for k in keep_keys}

    save_snapshot({"_updated_at": now_str, "matches": new_matches_snap})

    ai_map, ai_mode = fetch_gemini_batch_analysis(items)
    cards = []
    matched_cnt = sum(1 for x in items if x["pm"])
    anomaly_cnt = sum(1 for x in items if x["anomalies"])

    for it in items:
        jc, init_d, prev_d, pm = it["jc"], it["init"], it["prev"], it["pm"]
        p_had, i_had = prev_d.get("had") or [None, None, None], init_d.get("had") or [None, None, None]
        p_hhad, i_hhad = prev_d.get("hhad") or [None, None, None], init_d.get("hhad") or [None, None, None]

        had_html = (
            f"胜 {fmt_dual_odds(jc['had'][0], p_had[0], i_had[0])} | "
            f"平 {fmt_dual_odds(jc['had'][1], p_had[1], i_had[1])} | "
            f"负 {fmt_dual_odds(jc['had'][2], p_had[2], i_had[2])}"
            if jc["had"] else "未开售"
        )
        gl_txt = jc["goal_line"] or "让"
        hhad_html = (
            f"让({gl_txt}) 胜 {fmt_dual_odds(jc['hhad'][0], p_hhad[0], i_hhad[0])} | "
            f"平 {fmt_dual_odds(jc['hhad'][1], p_hhad[1], i_hhad[1])} | "
            f"负 {fmt_dual_odds(jc['hhad'][2], p_hhad[2], i_hhad[2])}"
            if jc["hhad"] else "未开售"
        )

        jqs_str = " | ".join(
            f"{k}:{fmt_dual_odds(v, (prev_d.get('jqs') or {}).get(k), (init_d.get('jqs') or {}).get(k))}"
            for k, v in sorted(jc["jqs"].items(), key=lambda x: x[1])[:4]
        ) if jc["jqs"] else "暂未获取"

        bf_str = " | ".join(
            f"{k}:{fmt_dual_odds(v, (prev_d.get('bf') or {}).get(k), (init_d.get('bf') or {}).get(k))}"
            for k, v in it["bf_top"][:5]
        ) if it["bf_top"] else "暂未获取"

        badges = []
        if it["anomalies"]:
            badges.append('<span style="background:#fee2e2;color:#b91c1c;font-weight:700;font-size:11px;padding:2px 6px;border-radius:4px;margin-left:6px;">🔥 水位异动</span>')
        if pm:
            badges.append('<span style="background:#dcfce7;color:#166534;font-size:11px;padding:2px 6px;border-radius:4px;margin-left:6px;">已匹配 Polymarket</span>')

        if pm:
            prev_pm = prev_d.get("pm") or {}
            pm_parts = [
                f"<div style='font-size:12px;color:#334155;margin:8px 0 4px;'><strong>Polymarket 全玩法支持力度</strong>（总成交：${fmt_num_diff(pm['total_vol'], prev_pm.get('total_vol'), '', 0)}）</div>"
            ]

            if pm["1x2"]:
                prev_1x2 = prev_pm.get("1x2", {})
                rows = []
                for d_name, d_val in pm["1x2"].items():
                    pd = prev_1x2.get(d_name, {})
                    obi_color = "#16a34a" if d_val["obi"] >= 0.1 else ("#dc2626" if d_val["obi"] <= -0.1 else "#64748b")
                    rows.append(f"""
                    <tr>
                      <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{d_name}</td>
                      <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:center;">{fmt_num_diff(d_val['prob'], pd.get('prob'), '%', 1)}</td>
                      <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmt_num_diff(d_val['vol'], pd.get('vol'), '', 0)}</td>
                      <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;">${fmt_num_diff(d_val['bid'], pd.get('bid'), '', 0)}</td>
                      <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;color:{obi_color};font-weight:600;">{fmt_num_diff(d_val['obi'], pd.get('obi'), '', 2)}</td>
                    </tr>""")
                pm_parts.append(f"""
                <table style="width:100%;border-collapse:collapse;font-size:12px;">
                  <tr style="background:#f8fafc;color:#475569;">
                    <th style="padding:4px 6px;text-align:left;">胜平负方向</th>
                    <th style="padding:4px 6px;text-align:center;">支持率(概率)</th>
                    <th style="padding:4px 6px;text-align:right;">成交额变化</th>
                    <th style="padding:4px 6px;text-align:right;">买盘深度</th>
                    <th style="padding:4px 6px;text-align:right;">OBI</th>
                  </tr>
                  {''.join(rows)}
                </table>""")

            if pm["spreads"]:
                prev_sp = prev_pm.get("spreads", {})
                top_sp = sorted(pm["spreads"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:4]
                sp_items = []
                for k, v in top_sp:
                    p_prob = prev_sp.get(k, {}).get("prob") if isinstance(prev_sp.get(k), dict) else None
                    sp_items.append(
                        f"<span style='color:#6d28d9;font-weight:700;'>{k}</span> "
                        f"<strong style='color:#4c1d95;'>${v['vol']:,.0f}</strong>(支持率 {fmt_num_diff(v['prob'], p_prob, '%', 1)})"
                    )
                pm_parts.append(f"""
                <div style="background:#f5f3ff;border-left:3px solid #7c3aed;padding:6px 10px;margin-top:6px;border-radius:4px;font-size:12.5px;color:#3b0764;">
                  <strong style="color:#6d28d9;">⚖️ PM让球盘(按买量)：</strong>{' &nbsp;|&nbsp; '.join(sp_items)}
                </div>""")

            if pm["totals"]:
                prev_tot = prev_pm.get("totals", {})
                top_tot = sorted(pm["totals"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:4]
                tot_line = " | ".join(
                    f"{k} (${v['vol']:,.0f}, 支持率 {fmt_num_diff(v['prob'], prev_tot.get(k, {}).get('prob') if isinstance(prev_tot.get(k), dict) else None, '%', 1)})"
                    for k, v in top_tot
                )
                pm_parts.append(f"<div style='font-size:12px;margin-top:5px;color:#1e293b;'><strong>⚽ PM大小球(按买量)：</strong>{tot_line}</div>")

            if pm["scores"]:
                prev_sc = prev_pm.get("scores", {})
                top_pm_sc = sorted(pm["scores"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:6]
                sc_items = []
                for s, v in top_pm_sc:
                    p_obj = prev_sc.get(s)
                    p_vol = p_obj.get("vol") if isinstance(p_obj, dict) else None
                    p_prob = p_obj.get("prob") if isinstance(p_obj, dict) else None
                    sc_items.append(
                        f"<span style='background:#ffe4e6;color:#be123c;font-weight:700;padding:1px 5px;border-radius:3px;'>{s}</span> "
                        f"<strong style='color:#9f1239;'>${fmt_num_diff(v['vol'], p_vol, '', 0)}</strong>"
                        f"<span style='color:#881337;'>(支持率 {fmt_num_diff(v['prob'], p_prob, '%', 1)})</span>"
                    )
                pm_parts.append(f"""
                <div style="background:#fff1f2;border-left:3px solid #e11d48;padding:6px 10px;margin-top:6px;border-radius:4px;font-size:12.5px;line-height:1.8;">
                  <strong style="color:#be123c;">🎯 PM比分买量与支持率(高→低)：</strong>{' &nbsp;|&nbsp; '.join(sc_items)}
                </div>""")

            if not pm["spreads"] and not pm["totals"] and not pm["scores"]:
                pm_parts.append("<div style='font-size:11.5px;color:#94a3b8;margin-top:5px;'>注：Polymarket 本场目前仅开出胜平负盘口，暂未开出让球/大小球/比分盘</div>")

            pm_html = "".join(pm_parts)
        else:
            pm_html = "<div style='color:#94a3b8;font-size:12px;margin-top:6px;'>Polymarket 未开此场盘口</div>"

        ai_text = ai_map.get(jc["key"]) or build_clear_rule_analysis(it)
        border_color = "#f87171" if it["anomalies"] else "#cbd5e1"

        cards.append(f"""
        <div style="border:1.5px solid {border_color};border-radius:8px;padding:12px;margin-bottom:14px;background:#fff;">
          <div style="font-size:15px;font-weight:700;color:#0f172a;">
            [{jc['match_num']}] {jc['league']} | {jc['home']} vs {jc['away']}
            <span style="font-weight:400;font-size:12px;color:#64748b;">({jc['kickoff_str']})</span>{''.join(badges)}
          </div>
          <div style="background:#f0f7ff;padding:8px 10px;border-radius:6px;margin:8px 0;font-size:12.5px;color:#1e3a8a;line-height:1.75;">
            <div><strong>胜平负：</strong>{had_html}</div>
            <div><strong>让球盘：</strong>{hhad_html}</div>
            <div><strong>总进球(热门)：</strong>{jqs_str}</div>
            <div><strong>比分水位(Top5)：</strong>{bf_str}</div>
          </div>
          {pm_html}
          <div style="background:#fffbeb;border-left:3px solid #f59e0b;padding:7px 10px;margin-top:8px;font-size:12.5px;color:#78350f;line-height:1.6;">
            <strong>🤖 AI 综合分析：</strong>{ai_text}
          </div>
        </div>""")

    err_banner = f"<div style='color:#dc2626;font-size:12px;margin-bottom:8px;'>⚠ {jc_err}</div>" if jc_err else ""
    empty_msg = f"<p style='color:#64748b;'>今日【{target_wk}】期次比赛已全部开赛或暂未开售。</p>"
    html = f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:760px;margin:0 auto;">
        <h2 style="margin:0 0 6px;color:#0f172a;">⚽ 今日【{target_wk}】期次竞彩 × Polymarket 监控</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:10px;line-height:1.6;">
          本次生成：{now_str} | 上一小时基线：{prev_time}<br/>
          当期未开赛：{len(items)} 场（🔥 异动：{anomaly_cnt} 场 | 匹配 Polymarket：{matched_cnt} 场）<br/>
          分析引擎：{ai_mode}
        </div>
        {err_banner}
        {''.join(cards) if cards else empty_msg}
      </div>
    </body></html>"""

    subject = f"今日【{target_wk}】竞彩×Polymarket ({datetime.now(BJ_TZ).strftime('%m-%d %H:00')} | 异动{anomaly_cnt}/{len(items)}场)"
    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
    print(f"发送成功 -> {RECEIVER_EMAIL} | 今日【{target_wk}】{len(items)} 场，匹配 {matched_cnt} 场 | {ai_mode}")


if __name__ == "__main__":
    main()
