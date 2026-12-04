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

SPORTTERY_URL = (
    "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry"
    "?channel=c&poolCode=hhad,had&isVerify=1"
)
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"

# 排除非胜平负/让球的杂项盘口关键词
EXCLUDE_KEYWORDS = [
    "exact score", "correct score", "total goals", "over/under",
    "both teams", "btts", "halftime", "half-time", "first half",
    "corner", "card", "booking", "clean sheet", "to advance",
    "qualify", "player", "goalscorer", "assist", "shots"
]

TEAM_NAME_MAP = {
    "阿森纳": "arsenal", "利物浦": "liverpool", "曼城": "manchester city",
    "曼联": "manchester united", "切尔西": "chelsea", "热刺": "tottenham",
    "纽卡斯尔": "newcastle", "阿斯顿维拉": "aston villa", "布莱顿": "brighton",
    "西汉姆联": "west ham", "西汉姆": "west ham", "谢菲联": "sheffield united",
    "富勒姆": "fulham", "布伦特福德": "brentford", "水晶宫": "crystal palace",
    "埃弗顿": "everton", "狼队": "wolves", "伯恩茅斯": "bournemouth",
    "皇马": "real madrid", "巴萨": "barcelona", "马竞": "atletico madrid",
    "阿拉维斯": "alaves", "西班牙人": "espanyol", "毕尔巴鄂": "athletic bilbao",
    "皇家社会": "real sociedad", "比利亚雷亚尔": "villarreal", "贝蒂斯": "real betis",
    "塞维利亚": "sevilla", "瓦伦西亚": "valencia", "赫罗纳": "girona",
    "拜仁": "bayern", "帕德博恩": "paderborn", "多特蒙德": "dortmund",
    "勒沃库森": "leverkusen", "莱比锡": "leipzig", "法兰克福": "frankfurt",
    "斯图加特": "stuttgart", "比勒菲尔德": "bielefeld", "德累斯顿": "dresden",
    "国米": "inter", "AC米兰": "ac milan", "尤文": "juventus", "那不勒斯": "napoli",
    "罗马": "roma", "博洛尼亚": "bologna", "拉齐奥": "lazio", "亚特兰大": "atalanta",
    "巴黎": "psg", "巴黎圣曼": "paris saint-germain", "图卢兹": "toulouse",
    "马赛": "marseille", "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon",
    "东京FC": "fc tokyo", "川崎前锋": "kawasaki", "莫尔德": "molde", "维京": "viking",
    "格罗宁根": "groningen", "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
}


def fetch_jc_upcoming_matches() -> tuple[list, str | None]:
    """获取竞彩网当日未开赛场次（含胜平负 had 与让球胜平负 hhad）"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.sporttery.cn/",
    }
    try:
        resp = requests.get(SPORTTERY_URL, headers=headers, timeout=12)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        return [], f"竞彩网接口被海外IP拦截（{type(e).__name__}），当前仅展示 Polymarket 胜平负与让球盘口"

    now_bj = datetime.now(BJ_TZ)
    upcoming = []
    for group in data.get("value", {}).get("matchInfoList", []):
        for m in group.get("subMatchList", []):
            match_date, match_time = m.get("matchDate", ""), m.get("matchTime", "")
            if not match_date or not match_time:
                continue
            try:
                kickoff = datetime.strptime(f"{match_date} {match_time}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ_TZ)
            except ValueError:
                continue
            if kickoff <= now_bj:
                continue

            had = m.get("had") or {}
            hhad = m.get("hhad") or {}
            upcoming.append({
                "match_num": m.get("matchNumStr", ""),
                "league": m.get("leagueAbbName") or m.get("leagueAllName", ""),
                "home": m.get("homeTeamAbbName") or m.get("homeTeamAllName", ""),
                "away": m.get("awayTeamAbbName") or m.get("awayTeamAllName", ""),
                "kickoff_str": kickoff.strftime("%m-%d %H:%M"),
                "had": {"h": had.get("h"), "d": had.get("d"), "a": had.get("a")},
                "hhad": {
                    "goal_line": hhad.get("goalLine", ""),
                    "h": hhad.get("h"), "d": hhad.get("d"), "a": hhad.get("a"),
                },
            })
    return upcoming, None


def fetch_polymarket_1x2_and_spread(limit: int = 150) -> list:
    """拉取 Polymarket 活跃足球赛事，严格过滤掉准确比分等杂项，仅保留胜平负(1X2)与让球(Spread)"""
    params = {
        "closed": "false",
        "tag_slug": "soccer",
        "limit": limit,
        "order": "volume",
        "ascending": "false",
    }
    resp = requests.get(GAMMA_EVENTS_URL, params=params, timeout=15)
    resp.raise_for_status()

    valid_events = []
    for ev in resp.json():
        title = ev.get("title", "")
        title_l = title.lower()
        markets = ev.get("markets", [])

        if "vs" not in title_l:
            continue
        if any(kw in title_l for kw in EXCLUDE_KEYWORDS):
            continue

        # 筛选标准胜平负（通常3个子市场）或带让球盘的比赛（不超过6个子市场，彻底排除20+选项的比分盘）
        if not (2 <= len(markets) <= 6):
            continue

        # 二次校验子市场名称，排除比分格式（如 1-0, 2-1）
        if any(re.search(r"\b\d+-\d+\b", (m.get("groupItemTitle") or m.get("question") or "")) for m in markets):
            continue

        valid_events.append(ev)
    return valid_events


def get_orderbook_strength(token_id: str, depth_band: float = 0.05) -> dict:
    """计算 5% 价格区间内的买盘深度与盘口失衡度 OBI"""
    try:
        resp = requests.get(CLOB_BOOK_URL, params={"token_id": token_id}, timeout=8)
        if resp.status_code != 200:
            return {"bid_usd": 0.0, "ask_usd": 0.0, "obi": 0.0}
        book = resp.json()
    except requests.RequestException:
        return {"bid_usd": 0.0, "ask_usd": 0.0, "obi": 0.0}

    bids = [(float(b["price"]), float(b["size"])) for b in book.get("bids", []) if float(b["size"]) > 0]
    asks = [(float(a["price"]), float(a["size"])) for a in book.get("asks", []) if float(a["size"]) > 0]

    best_bid = max((p for p, _ in bids), default=None)
    best_ask = min((p for p, _ in asks), default=None)

    bid_usd = sum(p * s for p, s in bids if best_bid and p >= best_bid - depth_band)
    ask_usd = sum(p * s for p, s in asks if best_ask and p <= best_ask + depth_band)
    total = bid_usd + ask_usd
    obi = (bid_usd - ask_usd) / total if total > 0 else 0.0

    return {"bid_usd": round(bid_usd, 0), "ask_usd": round(ask_usd, 0), "obi": round(obi, 2)}


def match_polymarket_event(jc_match: dict, pm_events: list) -> dict | None:
    home_en = TEAM_NAME_MAP.get(jc_match["home"], "").lower()
    away_en = TEAM_NAME_MAP.get(jc_match["away"], "").lower()
    if not home_en or not away_en:
        return None
    for ev in pm_events:
        title_l = ev.get("title", "").lower()
        if home_en in title_l and away_en in title_l:
            return ev
    return None


def analyze_event(pm_event: dict, jc_match: dict | None = None) -> dict:
    markets = pm_event.get("markets", [])
    total_vol = sum(float(m.get("volume", 0) or 0) for m in markets)
    directions = []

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
            name = f"平局 ({name})"

        directions.append({
            "name": name,
            "prob_pct": round(prob * 100, 1),
            "odds": round(1 / prob, 2) if prob > 0.01 else "-",
            "vol_usd": round(vol, 0),
            "vol_share_pct": round((vol / total_vol * 100), 1) if total_vol > 0 else 0.0,
            "bid_usd": ob["bid_usd"],
            "obi": ob["obi"],
        })

    top_dir = max(directions, key=lambda x: x["prob_pct"]) if directions else None
    risks = []
    if total_vol < 5000:
        risks.append("总成交量偏低(<$5,000)，盘口易受大单影响")
    if top_dir and top_dir["bid_usd"] < 500:
        risks.append(f"热门方向买盘深度不足(<$500)")
    if top_dir and top_dir["obi"] < -0.2:
        risks.append(f"热门方向卖盘压制明显(OBI {top_dir['obi']:+.2f})，谨防冷门")
    if not risks:
        risks.append("流动性与买卖深度均衡，关注赛前首发异动")

    jc_had_str, jc_hhad_str = None, None
    if jc_match:
        h, d, a = jc_match["had"]["h"], jc_match["had"]["d"], jc_match["had"]["a"]
        jc_had_str = f"胜 {h} | 平 {d} | 负 {a}" if h else "未开售"
        gl = jc_match["hhad"]["goal_line"]
        hh, hd, ha = jc_match["hhad"]["h"], jc_match["hhad"]["d"], jc_match["hhad"]["a"]
        jc_hhad_str = f"让球({gl})：胜 {hh} | 平 {hd} | 负 {ha}" if hh else "未开售"

    end_date = (pm_event.get("endDate") or "")[:10]
    title = f"[{jc_match['match_num']}] {jc_match['league']} | {jc_match['home']} vs {jc_match['away']}" if jc_match else pm_event.get("title", "")
    kickoff = jc_match["kickoff_str"] if jc_match else f"截止 {end_date}"

    return {
        "title": title,
        "kickoff": kickoff,
        "total_vol": round(total_vol, 0),
        "jc_had": jc_had_str,
        "jc_hhad": jc_hhad_str,
        "directions": directions,
        "top_dir": top_dir,
        "risks": "；".join(risks),
    }


def filter_upcoming_pm_events(pm_events: list, max_count: int = 12) -> list:
    now_utc = datetime.now(timezone.utc)
    cutoff_utc = now_utc + timedelta(hours=48)
    selected = []
    for ev in pm_events:
        try:
            end_dt = datetime.fromisoformat((ev.get("endDate") or "").replace("Z", "+00:00"))
            if now_utc <= end_dt <= cutoff_utc:
                selected.append(ev)
        except ValueError:
            continue
    return selected[:max_count] if selected else pm_events[:10]


def build_html_email(analyses: list, mode_note: str) -> str:
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    cards_html = []

    for idx, item in enumerate(analyses, 1):
        jc_html = ""
        if item["jc_had"]:
            jc_html = f"""
            <div style="background:#f0f7ff;padding:8px 12px;border-radius:6px;margin:8px 0;font-size:13px;color:#1e3a8a;">
              <div><strong>竞彩胜平负：</strong>{item['jc_had']}</div>
              <div><strong>竞彩让球盘：</strong>{item['jc_hhad']}</div>
            </div>"""

        rows = []
        for d in item["directions"]:
            obi_color = "#16a34a" if d["obi"] >= 0.1 else ("#dc2626" if d["obi"] <= -0.1 else "#64748b")
            rows.append(f"""
            <tr>
              <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;font-weight:600;">{d['name']}</td>
              <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:center;">{d['prob_pct']}% <span style="color:#64748b;font-size:12px;">(赔{d['odds']})</span></td>
              <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${d['vol_usd']:,.0f} ({d['vol_share_pct']}%)</td>
              <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;">${d['bid_usd']:,.0f}</td>
              <td style="padding:6px 8px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:600;color:{obi_color};">{d['obi']:+.2f}</td>
            </tr>""")

        top = item["top_dir"]
        pred_text = f"{top['name']}（概率 {top['prob_pct']}%，OBI {top['obi']:+.2f}）" if top else "暂无"

        cards_html.append(f"""
        <div style="border:1px solid #cbd5e1;border-radius:8px;padding:14px;margin-bottom:16px;background:#ffffff;">
          <div style="font-size:15px;font-weight:700;color:#0f172a;margin-bottom:4px;">{idx}. {item['title']}</div>
          <div style="font-size:12px;color:#64748b;margin-bottom:8px;">时间：{item['kickoff']} &nbsp;|&nbsp; Polymarket总成交：<strong>${item['total_vol']:,.0f}</strong></div>
          {jc_html}
          <table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:6px;">
            <thead>
              <tr style="background:#f8fafc;color:#475569;text-align:left;">
                <th style="padding:6px 8px;border-bottom:2px solid #cbd5e1;">方向</th>
                <th style="padding:6px 8px;border-bottom:2px solid #cbd5e1;text-align:center;">概率(折算欧赔)</th>
                <th style="padding:6px 8px;border-bottom:2px solid #cbd5e1;text-align:right;">成交额(占比)</th>
                <th style="padding:6px 8px;border-bottom:2px solid #cbd5e1;text-align:right;">买盘深度</th>
                <th style="padding:6px 8px;border-bottom:2px solid #cbd5e1;text-align:right;">OBI失衡度</th>
              </tr>
            </thead>
            <tbody>{''.join(rows)}</tbody>
          </table>
          <div style="margin-top:10px;font-size:13px;line-height:1.6;">
            <div><strong>▶ 资金倾向：</strong>{pred_text}</div>
            <div style="color:#b45309;"><strong>⚠ 风险提示：</strong>{item['risks']}</div>
          </div>
        </div>""")

    return f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#f1f5f9;padding:16px;color:#1e293b;">
      <div style="max-width:720px;margin:0 auto;">
        <h2 style="margin:0 0 6px;color:#0f172a;">⚽ 足球胜平负 × Polymarket 资金监控</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:14px;">
          生成时间：{now_str} (北京时间) &nbsp;|&nbsp; 监控场次：{len(analyses)} 场<br/>
          状态：{mode_note}
        </div>
        {''.join(cards_html) if cards_html else '<p>当前暂无符合条件的胜平负/让球盘口。</p>'}
      </div>
    </body></html>"""


def send_qq_email(subject: str, html_body: str):
    msg = MIMEText(html_body, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")

    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())


def main():
    pm_events = fetch_polymarket_1x2_and_spread(limit=150)
    jc_matches, jc_err = fetch_jc_upcoming_matches()

    analyses = []
    if jc_matches:
        for jc in jc_matches:
            pm_ev = match_polymarket_event(jc, pm_events)
            if pm_ev:
                analyses.append(analyze_event(pm_ev, jc))
        mode_note = f"竞彩网 × Polymarket 联合对账（竞彩未开赛 {len(jc_matches)} 场，成功匹配 {len(analyses)} 场）"
    else:
        for ev in filter_upcoming_pm_events(pm_events, max_count=12):
            analyses.append(analyze_event(ev))
        mode_note = jc_err or "当前竞彩网无未开赛场次，展示 Polymarket 热门胜平负盘口"

    now_hour = datetime.now(BJ_TZ).strftime("%m-%d %H:00")
    subject = f"足球胜平负×Polymarket 盘口监控 ({now_hour} | {len(analyses)}场)"
    html_body = build_html_email(analyses, mode_note)

    send_qq_email(subject, html_body)
    print(f"[{now_hour}] HTML 邮件发送成功 -> {RECEIVER_EMAIL}（共 {len(analyses)} 场）")


if __name__ == "__main__":
    main()
