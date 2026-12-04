import json
import os
import re
import smtplib
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
import requests

# ================= 基础配置（自动读取 GitHub Secrets） =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "你的16位QQ邮箱SMTP授权码")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")

BJ_TZ = timezone(timedelta(hours=8))

JC_500_URL = "https://trade.500.com/jczq/"
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"

EXCLUDE_KEYWORDS = [
    "total goals", "over/under", "both teams", "btts", "halftime",
    "half-time", "first half", "corner", "card", "booking",
    "clean sheet", "to advance", "qualify", "player", "goalscorer", "assist"
]

# 竞彩常见球队中英文映射（可随时按需补充）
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
    "斯图加特": "stuttgart", "比勒菲尔德": "bielefeld", "德累斯顿": "dresden",
    "弗赖堡": "freiburg", "沃尔夫斯堡": "wolfsburg", "门兴": "monchengladbach",
    "国米": "inter", "AC米兰": "ac milan", "尤文": "juventus", "那不勒斯": "napoli",
    "罗马": "roma", "博洛尼亚": "bologna", "拉齐奥": "lazio", "亚特兰大": "atalanta",
    "佛罗伦萨": "fiorentina", "都灵": "torino",
    "巴黎": "psg", "巴黎圣曼": "paris saint-germain", "图卢兹": "toulouse",
    "马赛": "marseille", "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon", "尼斯": "nice",
    "东京FC": "fc tokyo", "川崎前锋": "kawasaki", "莫尔德": "molde", "维京": "viking",
    "特尔斯达": "telstar", "格罗宁根": "groningen", "奥斯": "oss", "阿尔梅勒": "almere",
    "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
    "本菲卡": "benfica", "波尔图": "porto", "葡萄牙体育": "sporting", "布拉加": "braga",
}


def fetch_jc_from_500() -> tuple[list, str | None]:
    """从 500 彩票网抓取当日未开赛竞彩足球场次（含胜平负与让球盘）"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://trade.500.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    try:
        resp = requests.get(JC_500_URL, headers=headers, timeout=15)
        resp.raise_for_status()
        resp.encoding = "gb18030"
        html = resp.text
    except Exception as e:
        return [], f"500彩票网抓取失败（{e}）"

    now_bj = datetime.now(BJ_TZ)
    matches = []

    # 匹配 500.com 竞彩对阵行
    tr_pattern = re.compile(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', re.S)
    for tr_match in tr_pattern.finditer(html):
        tr_tag = tr_match.group(0)
        tr_body = tr_match.group(2)

        def get_attr(name: str) -> str:
            m = re.search(rf'{name}="([^"]*)"', tr_tag)
            return m.group(1).strip() if m else ""

        home = get_attr("data-homesxname")
        away = get_attr("data-awaysxname")
        league = get_attr("data-simpleleague")
        match_num = get_attr("data-matchnum") or get_attr("data-processname")
        match_time = get_attr("data-matchtime") or get_attr("data-pendtime")

        if not home or not away:
            continue

        # 过滤已开赛场次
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

        # 提取让球数（如 -1, +1, -2）
        rq_m = re.search(r'<p[^>]*class="[^"]*itm-rang[^"]*"[^>]*>\s*([+-]?\d+)\s*</p>', tr_body)
        goal_line = rq_m.group(1) if rq_m else ""

        # 提取胜平负与让球胜平负赔率
        nspf_block = re.search(r'data-type="nspf"[^>]*>(.*?)</p>', tr_body, re.S)
        spf_block = re.search(r'data-type="spf"[^>]*>(.*?)</p>', tr_body, re.S)

        nspf_odds = re.findall(r'data-sp="([\d.]+)"', nspf_block.group(1)) if nspf_block else []
        spf_odds = re.findall(r'data-sp="([\d.]+)"', spf_block.group(1)) if spf_block else []

        matches.append({
            "match_num": match_num,
            "league": league,
            "home": home,
            "away": away,
            "kickoff_str": kickoff_str,
            "had": nspf_odds[:3] if len(nspf_odds) >= 3 else None,
            "goal_line": goal_line,
            "hhad": spf_odds[:3] if len(spf_odds) >= 3 else None,
        })

    if not matches:
        return [], "500彩票网返回页面未解析到未开赛场次（可能暂无开售或页面结构变更）"
    return matches, None


def normalize_match_key(title: str) -> str:
    base = re.split(r"\s*[-–|]\s*", title)[0]
    base = base.lower().replace("vs.", "vs").replace("fc ", "").replace(" fc", "")
    return re.sub(r"\s+", " ", base).strip()


def fetch_polymarket_upcoming(hours: int = 72) -> tuple[list, dict]:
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

    main_events, score_map = [], {}
    for ev in resp.json():
        title = ev.get("title", "")
        title_l = title.lower()
        markets = ev.get("markets", [])
        if "vs" not in title_l or not markets:
            continue

        key = normalize_match_key(title)
        if "exact score" in title_l or "correct score" in title_l:
            scores = []
            for m in markets:
                prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices", [])
                if not prices:
                    continue
                label = m.get("groupItemTitle") or m.get("question", "")
                ms = re.search(r"\b\d+-\d+\b", label)
                scores.append((ms.group(0) if ms else label, round(float(prices[0]) * 100, 1)))
            scores.sort(key=lambda x: x[1], reverse=True)
            if scores:
                score_map[key] = scores[:3]
            continue

        if any(kw in title_l for kw in EXCLUDE_KEYWORDS) or not (2 <= len(markets) <= 5):
            continue
        if any(re.search(r"\b\d+-\d+\b", (m.get("groupItemTitle") or m.get("question") or "")) for m in markets):
            continue
        main_events.append(ev)

    return main_events, score_map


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


def render_pm_block(pm_ev: dict, top_scores: list | None) -> str:
    markets = pm_ev.get("markets", [])
    total_vol = sum(float(m.get("volume", 0) or 0) for m in markets)
    rows, dirs = [], []

    for m in markets:
        prices = json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices", [])
        tokens = json.loads(m["clobTokenIds"]) if isinstance(m.get("clobTokenIds"), str) else m.get("clobTokenIds", [])
        if not prices or not tokens:
            continue
        prob = float(prices[0])
        vol = float(m.get("volume", 0) or 0)
        ob = get_orderbook_strength(str(tokens[0]))
        name = m.get("groupItemTitle") or m.get("question", "")
        if "draw" in name.lower() or "tie" in name.lower():
            name = "平局 (Draw)"
        dirs.append({"name": name, "prob": round(prob * 100, 1), "bid": ob["bid_usd"], "obi": ob["obi"]})
        obi_color = "#16a34a" if ob["obi"] >= 0.1 else ("#dc2626" if ob["obi"] <= -0.1 else "#64748b")
        rows.append(f"""
        <tr>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;font-weight:600;">{name}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:center;">{round(prob*100,1)}%</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${vol:,.0f}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${ob['bid_usd']:,.0f}</td>
          <td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:600;color:{obi_color};">{ob['obi']:+.2f}</td>
        </tr>""")

    top = max(dirs, key=lambda x: x["prob"]) if dirs else None
    risk = "流动性相对均衡"
    if total_vol < 5000:
        risk = "总成交偏低(<$5,000)，易受大单影响"
    elif top and top["obi"] < -0.2:
        risk = f"热门方向卖盘压制(OBI {top['obi']:+.2f})，谨防冷门"

    score_html = ""
    if top_scores:
        score_html = f"<div><strong>🎯 热门比分 Top 3：</strong>{' | '.join(f'{s} ({p}%)' for s, p in top_scores)}</div>"

    return f"""
    <div style="font-size:12px;color:#475569;margin:8px 0 4px;">Polymarket 总成交：<strong>${total_vol:,.0f}</strong></div>
    <table style="width:100%;border-collapse:collapse;font-size:12px;">
      <tr style="background:#f8fafc;color:#475569;">
        <th style="padding:5px 8px;text-align:left;">方向</th>
        <th style="padding:5px 8px;text-align:center;">隐含概率</th>
        <th style="padding:5px 8px;text-align:right;">成交额</th>
        <th style="padding:5px 8px;text-align:right;">买盘深度</th>
        <th style="padding:5px 8px;text-align:right;">OBI</th>
      </tr>
      {''.join(rows)}
    </table>
    <div style="margin-top:8px;font-size:12px;line-height:1.6;">
      {score_html}
      <div style="color:#b45309;"><strong>⚠ 风险提示：</strong>{risk}</div>
    </div>"""


def main():
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    jc_matches, jc_err = fetch_jc_from_500()
    pm_events, score_map = fetch_polymarket_upcoming(hours=72)

    cards, matched_cnt = [], 0
    if jc_matches:
        for jc in jc_matches:
            had_str = f"胜 {jc['had'][0]} | 平 {jc['had'][1]} | 负 {jc['had'][2]}" if jc["had"] else "未开售"
            hhad_str = f"让球({jc['goal_line']})：胜 {jc['hhad'][0]} | 平 {jc['hhad'][1]} | 负 {jc['hhad'][2]}" if jc["hhad"] else "未开售"

            pm_ev = match_pm_event(jc, pm_events)
            if pm_ev:
                matched_cnt += 1
                pm_html = render_pm_block(pm_ev, score_map.get(normalize_match_key(pm_ev.get("title", ""))))
            else:
                pm_html = "<div style='color:#94a3b8;font-size:12px;margin-top:6px;'>Polymarket 暂未开盘或队名未在映射表中</div>"

            cards.append(f"""
            <div style="border:1px solid #cbd5e1;border-radius:8px;padding:12px;margin-bottom:14px;background:#fff;">
              <div style="font-size:15px;font-weight:700;color:#0f172a;">[{jc['match_num']}] {jc['league']} | {jc['home']} vs {jc['away']} <span style="font-weight:400;font-size:12px;color:#64748b;">({jc['kickoff_str']})</span></div>
              <div style="background:#f0f7ff;padding:7px 10px;border-radius:6px;margin:8px 0;font-size:13px;color:#1e3a8a;">
                <div><strong>竞彩胜平负：</strong>{had_str}</div>
                <div><strong>竞彩让球盘：</strong>{hhad_str}</div>
              </div>
              {pm_html}
            </div>""")
        header_note = f"数据源：500彩票网 × Polymarket | 竞彩未开赛 {len(jc_matches)} 场，匹配 Polymarket {matched_cnt} 场"
        subject = f"今日竞彩全量×Polymarket ({datetime.now(BJ_TZ).strftime('%m-%d %H:00')} | 竞彩{len(jc_matches)}场)"
    else:
        for idx, ev in enumerate(pm_events[:15], 1):
            pm_html = render_pm_block(ev, score_map.get(normalize_match_key(ev.get("title", ""))))
            cards.append(f"""
            <div style="border:1px solid #cbd5e1;border-radius:8px;padding:12px;margin-bottom:14px;background:#fff;">
              <div style="font-size:15px;font-weight:700;color:#0f172a;">{idx}. {ev.get('title', '')}</div>
              {pm_html}
            </div>""")
        header_note = f"{jc_err}，已降级展示 Polymarket 未来72小时热门胜平负（{len(cards)}场）"
        subject = f"Polymarket足球盘口 ({datetime.now(BJ_TZ).strftime('%m-%d %H:00')} | {len(cards)}场)"

    html = f"""
    <html><body style="font-family:sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:720px;margin:0 auto;">
        <h2 style="margin:0 0 6px;">⚽ 今日竞彩足球 × Polymarket 实时对账</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:12px;">生成时间：{now_str} (北京时间)<br/>{header_note}</div>
        {''.join(cards)}
      </div>
    </body></html>"""

    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
    print(f"发送成功 -> {RECEIVER_EMAIL} | {header_note}")


if __name__ == "__main__":
    main()
