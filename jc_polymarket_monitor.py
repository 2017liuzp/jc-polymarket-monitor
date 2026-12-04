import json
import os
import smtplib
import time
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

# 常见球队中英文映射表（可根据关注联赛自行扩充）
TEAM_NAME_MAP = {
    "阿森纳": "arsenal", "利物浦": "liverpool", "曼城": "manchester city",
    "曼联": "manchester united", "切尔西": "chelsea", "热刺": "tottenham",
    "纽卡斯尔": "newcastle", "阿斯顿维拉": "aston villa", "布莱顿": "brighton",
    "西汉姆联": "west ham", "富勒姆": "fulham", "布伦特福德": "brentford",
    "水晶宫": "crystal palace", "埃弗顿": "everton", "狼队": "wolves",
    "伯恩茅斯": "bournemouth", "诺丁汉森林": "nottingham forest",
    "皇马": "real madrid", "皇家马德里": "real madrid", "巴萨": "barcelona",
    "巴塞罗那": "barcelona", "马竞": "atletico madrid", "马德里竞技": "atletico madrid",
    "毕尔巴鄂": "athletic bilbao", "皇家社会": "real sociedad", "比利亚雷亚尔": "villarreal",
    "贝蒂斯": "real betis", "塞维利亚": "sevilla", "瓦伦西亚": "valencia", "赫罗纳": "girona",
    "拜仁": "bayern", "拜仁慕尼黑": "bayern", "多特蒙德": "dortmund",
    "勒沃库森": "leverkusen", "莱比锡": "leipzig", "法兰克福": "frankfurt",
    "斯图加特": "stuttgart", "弗赖堡": "freiburg", "沃尔夫斯堡": "wolfsburg",
    "国米": "inter", "国际米兰": "inter", "AC米兰": "ac milan",
    "尤文": "juventus", "尤文图斯": "juventus", "那不勒斯": "napoli",
    "罗马": "roma", "拉齐奥": "lazio", "亚特兰大": "atalanta", "佛罗伦萨": "fiorentina",
    "博洛尼亚": "bologna", "都灵": "torino",
    "巴黎": "psg", "巴黎圣日耳曼": "paris saint-germain", "马赛": "marseille",
    "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon", "尼斯": "nice",
    "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
    "本菲卡": "benfica", "波尔图": "porto", "葡萄牙体育": "sporting",
}


def fetch_jc_upcoming_matches(retries: int = 3) -> list:
    """获取竞彩网当日尚未开赛的足球场次及胜平负赔率（带重试）"""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.sporttery.cn/",
    }
    data = {}
    for attempt in range(retries):
        try:
            resp = requests.get(SPORTTERY_URL, headers=headers, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            break
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(2)

    now_bj = datetime.now(BJ_TZ)
    upcoming = []

    match_groups = data.get("value", {}).get("matchInfoList", [])
    for group in match_groups:
        for m in group.get("subMatchList", []):
            match_date = m.get("matchDate", "")
            match_time = m.get("matchTime", "")
            if not match_date or not match_time:
                continue

            try:
                kickoff = datetime.strptime(f"{match_date} {match_time}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=BJ_TZ)
            except ValueError:
                continue

            if kickoff <= now_bj:
                continue

            had = m.get("had") or {}
            upcoming.append({
                "match_num": m.get("matchNumStr", ""),
                "league": m.get("leagueAllName") or m.get("leagueAbbName", ""),
                "home": m.get("homeTeamAbbName") or m.get("homeTeamAllName", ""),
                "away": m.get("awayTeamAbbName") or m.get("awayTeamAllName", ""),
                "kickoff_str": kickoff.strftime("%Y-%m-%d %H:%M"),
                "jc_odds": {
                    "H": float(had["h"]) if had.get("h") else None,
                    "D": float(had["d"]) if had.get("d") else None,
                    "A": float(had["a"]) if had.get("a") else None,
                },
            })
    return upcoming


def fetch_polymarket_soccer_events(limit: int = 100) -> list:
    """从 Polymarket Gamma API 拉取活跃足球赛事"""
    params = {
        "closed": "false",
        "tag_slug": "soccer",
        "limit": limit,
        "order": "volume",
        "ascending": "false",
    }
    resp = requests.get(GAMMA_EVENTS_URL, params=params, timeout=15)
    resp.raise_for_status()
    return [ev for ev in resp.json() if "vs" in ev.get("title", "").lower()]


def get_orderbook_strength(token_id: str, depth_band: float = 0.05) -> dict:
    """拉取 CLOB 订单簿，计算 5% 价格区间内的买盘/卖盘深度及盘口失衡度 OBI"""
    try:
        resp = requests.get(CLOB_BOOK_URL, params={"token_id": token_id}, timeout=10)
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

    return {"bid_usd": round(bid_usd, 2), "ask_usd": round(ask_usd, 2), "obi": round(obi, 3)}


def match_polymarket_event(jc_match: dict, pm_events: list) -> dict | None:
    """将竞彩中文队名与 Polymarket 英文赛事标题进行匹配"""
    home_en = TEAM_NAME_MAP.get(jc_match["home"], "").lower()
    away_en = TEAM_NAME_MAP.get(jc_match["away"], "").lower()
    if not home_en and not away_en:
        return None

    for ev in pm_events:
        title_l = ev.get("title", "").lower()
        if (home_en and home_en in title_l) and (away_en and away_en in title_l):
            return ev
    return None


def analyze_match(jc_match: dict, pm_event: dict) -> dict:
    """解析 Polymarket 各方向支持力度，并结合竞彩赔率生成结果倾向与风险提示"""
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

        directions.append({
            "name": m.get("groupItemTitle") or m.get("question", ""),
            "prob_pct": round(prob * 100, 1),
            "vol_usd": round(vol, 2),
            "vol_share_pct": round((vol / total_vol * 100), 1) if total_vol > 0 else 0.0,
            "bid_usd": ob["bid_usd"],
            "obi": ob["obi"],
        })

    directions_sorted = sorted(directions, key=lambda x: x["prob_pct"], reverse=True)
    top_dir = directions_sorted[0] if directions_sorted else None
    risks = []

    if total_vol < 5000:
        risks.append("总成交量偏低(<$5,000)，盘口易受大单操纵")
    if top_dir and top_dir["bid_usd"] < 500:
        risks.append(f"热门方向({top_dir['name']})买盘深度不足(<$500)，滑点风险高")
    if top_dir and top_dir["obi"] < -0.2:
        risks.append(f"热门方向({top_dir['name']})卖盘压制明显(OBI={top_dir['obi']:+.2f})，谨防冷门")

    jc_h = jc_match["jc_odds"]["H"]
    jc_d = jc_match["jc_odds"]["D"]
    jc_a = jc_match["jc_odds"]["A"]
    jc_summary = "暂无胜平负开盘"
    if jc_h and jc_d and jc_a:
        inv_sum = (1 / jc_h) + (1 / jc_d) + (1 / jc_a)
        jc_h_prob = round((1 / jc_h) / inv_sum * 100, 1)
        jc_d_prob = round((1 / jc_d) / inv_sum * 100, 1)
        jc_a_prob = round((1 / jc_a) / inv_sum * 100, 1)
        jc_summary = f"胜 {jc_h}({jc_h_prob}%) / 平 {jc_d}({jc_d_prob}%) / 负 {jc_a}({jc_a_prob}%)"

    prediction = (
        f"资金与概率倾向：{top_dir['name']}（隐含概率 {top_dir['prob_pct']}%，OBI {top_dir['obi']:+.2f}）"
        if top_dir else "暂无有效方向数据"
    )
    if not risks:
        risks.append("盘口流动性与买卖深度相对均衡，建议关注赛前 1 小时首发与临场资金异动")

    return {
        "jc": jc_match,
        "pm_title": pm_event.get("title", ""),
        "total_vol": round(total_vol, 2),
        "directions": directions,
        "jc_summary": jc_summary,
        "prediction": prediction,
        "risks": risks,
    }


def build_email_body(analyses: list, unmatched_count: int) -> str:
    """组装纯文本邮件报告"""
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M (北京时间)")
    lines = [
        "竞彩足球 × Polymarket 实时盘口与风险监控报告",
        f"生成时间：{now_str}",
        f"成功匹配场次：{len(analyses)} 场（未匹配到 Polymarket 的竞彩场次：{unmatched_count} 场）",
        "=" * 55,
    ]

    if not analyses:
        lines.append("\n当前时间段暂无同时覆盖竞彩网与 Polymarket 的未开赛场次。")
        lines.append("提示：可扩充脚本中的 TEAM_NAME_MAP 字典以覆盖更多中小联赛球队。")
        return "\n".join(lines)

    for idx, item in enumerate(analyses, 1):
        jc = item["jc"]
        lines.append(f"\n[{idx}] {jc['match_num']} {jc['league']} | {jc['home']} vs {jc['away']}")
        lines.append(f"    开赛时间：{jc['kickoff_str']} | Polymarket总成交：${item['total_vol']:,.2f}")
        lines.append(f"    竞彩胜平负：{item['jc_summary']}")
        lines.append("    Polymarket 各方向支持力度：")
        for d in item["directions"]:
            lines.append(
                f"      - {d['name']}: 概率 {d['prob_pct']}% | 成交占比 {d['vol_share_pct']}% "
                f"| 买盘深度 ${d['bid_usd']:,.0f} | OBI {d['obi']:+.2f}"
            )
        lines.append(f"    ▶ 赛果倾向：{item['prediction']}")
        lines.append(f"    ⚠ 风险提示：{'；'.join(item['risks'])}")

    return "\n".join(lines)


def send_qq_email(subject: str, body: str):
    """通过 QQ 邮箱 SMTP (SSL 465端口) 发送邮件"""
    msg = MIMEText(body, "plain", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")

    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())


def main():
    jc_matches = fetch_jc_upcoming_matches()
    pm_events = fetch_polymarket_soccer_events(limit=100)

    analyses = []
    unmatched = 0

    for jc in jc_matches:
        pm_ev = match_polymarket_event(jc, pm_events)
        if pm_ev:
            analyses.append(analyze_match(jc, pm_ev))
        else:
            unmatched += 1

    now_hour = datetime.now(BJ_TZ).strftime("%m-%d %H:00")
    subject = f"竞彩×Polymarket 盘口分析 ({now_hour} | 匹配{len(analyses)}场)"
    body = build_email_body(analyses, unmatched)

    send_qq_email(subject, body)
    print(f"[{now_hour}] 邮件发送成功 -> {RECEIVER_EMAIL}（匹配 {len(analyses)} 场）")


if __name__ == "__main__":
    main()
