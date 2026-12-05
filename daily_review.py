import csv
import json
import os
import re
import smtplib
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
from urllib.parse import quote
import requests

# ================= 基础配置 =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")

_raw_relay = os.getenv("PROXY_500_URL", "").strip().strip('"').strip("'")
if not _raw_relay:
    RELAY_BASE = "http://47.96.67.182:8899/?token=my500key888"
elif not _raw_relay.startswith(("http://", "https://")):
    RELAY_BASE = "http://" + _raw_relay
else:
    RELAY_BASE = _raw_relay
RELAY_TOKEN = os.getenv("RELAY_TOKEN", "my500key888").strip()

BJ_TZ = timezone(timedelta(hours=8))
RECORDS_FILE = "records.csv"

CSV_FIELDS = [
    "biz_date", "match_num", "league", "home", "away", "kickoff",
    "had_h", "had_d", "had_a", "euro_h", "euro_d", "euro_a", "asian",
    "pm_vol", "pm_top_dir", "pm_top_prob", "pm_top_obi",
    "tags", "score", "result", "favorite_hit", "upset_hit", "status",
]

HEADERS_WEB = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://live.500.com/",
}

LEAGUE_TO_ESPN = {
    "英超": "eng.1", "英冠": "eng.2",
    "西甲": "esp.1", "西乙": "esp.2",
    "德甲": "ger.1", "德乙": "ger.2",
    "意甲": "ita.1", "意乙": "ita.2",
    "法甲": "fra.1", "法乙": "fra.2",
    "荷甲": "ned.1", "荷乙": "ned.2",
    "葡超": "por.1", "挪超": "nor.1", "瑞超": "swe.1",
    "日职": "jpn.1", "J联赛": "jpn.1", "日乙": "jpn.2",
    "韩职": "kor.1", "澳超": "aus.1", "美职": "usa.1",
    "欧冠": "uefa.champions", "欧联": "uefa.europa", "欧协联": "uefa.europa.conf",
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
    "阿拉维斯": "alaves", "西班牙人": "espanyol", "毕尔巴鄂": "athletic",
    "皇家社会": "real sociedad", "比利亚雷亚尔": "villarreal", "贝蒂斯": "betis",
    "塞维利亚": "sevilla", "瓦伦西亚": "valencia", "赫罗纳": "girona", "塞尔塔": "celta",
    "拜仁": "bayern", "帕德博恩": "paderborn", "多特蒙德": "dortmund",
    "勒沃库森": "leverkusen", "莱比锡": "leipzig", "莱红牛": "leipzig",
    "法兰克福": "frankfurt", "斯图加特": "stuttgart", "比勒菲尔德": "bielefeld",
    "比勒费": "bielefeld", "德累斯顿": "dresden", "弗赖堡": "freiburg",
    "沃尔夫斯堡": "wolfsburg", "门兴": "monchengladbach", "美因茨": "mainz",
    "奥格斯堡": "augsburg", "科隆": "koln",
    "国米": "inter", "AC米兰": "ac milan", "尤文": "juventus", "那不勒斯": "napoli",
    "罗马": "roma", "博洛尼亚": "bologna", "拉齐奥": "lazio", "亚特兰大": "atalanta",
    "佛罗伦萨": "fiorentina", "都灵": "torino",
    "巴黎": "paris", "巴黎圣曼": "paris", "图卢兹": "toulouse",
    "马赛": "marseille", "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon", "尼斯": "nice",
    "东京FC": "tokyo", "川崎前锋": "kawasaki", "莫尔德": "molde", "维京": "viking",
    "浦和红钻": "urawa", "名古屋鲸": "nagoya", "大阪樱花": "cerezo osaka",
    "水户蜀葵": "mito hollyhock", "札幌冈萨": "sapporo",
    "新潟天鹅": "albirex niigata", "新泻天鹅": "albirex niigata",
    "鹿岛鹿角": "kashima", "横滨水手": "yokohama", "广岛三箭": "sanfrecce",
    "神户胜利": "vissel kobe", "大阪钢巴": "gamba osaka", "福冈黄蜂": "avispa fukuoka",
    "町田泽维": "machida zelvia", "柏太阳神": "kashiwa reysol",
    "西悉尼": "western sydney", "珀斯光荣": "perth glory", "珀斯": "perth glory",
    "墨尔本城": "melbourne city", "墨尔本胜": "melbourne victory", "悉尼FC": "sydney fc",
    "中央海岸": "central coast", "布里斯班": "brisbane roar", "阿德莱德": "adelaide united",
    "惠灵顿": "wellington phoenix", "奥克兰FC": "auckland fc",
    "桑坦德竞技": "racing santander", "桑坦德": "racing santander", "拉科": "deportivo",
    "蒙扎": "monza", "科莫": "como",
    "特尔斯达": "telstar", "格罗宁根": "groningen", "奥斯": "oss", "阿尔梅勒": "almere",
    "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
    "本菲卡": "benfica", "波尔图": "porto", "葡萄牙体育": "sporting", "布拉加": "braga",
}


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


def clean_html_text(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).replace("&nbsp;", " ").strip()


def norm_cn_team(name: str) -> str:
    """归一化中文队名（去掉排名括号、后缀及空格，统一常见异体字）"""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）|\s+", "", name or "")
    s = s.replace("新潟", "新泻").replace("FC", "").replace("fc", "")
    for suffix in (
        "冈萨多", "冈萨", "天鹅", "红钻", "鲸八", "鲸", "樱花", "蜀葵",
        "鹿角", "水手", "三箭", "胜利", "钢巴", "黄蜂", "泽维亚", "泽维", "太阳神",
    ):
        if len(s) > len(suffix) + 1 and s.endswith(suffix):
            s = s[:-len(suffix)]
    return s.strip()


def fetch_via_relay(target_url: str, encoding: str = "utf-8") -> tuple[int, str]:
    if "?" in RELAY_BASE:
        req_url = f"{RELAY_BASE}&url={quote(target_url, safe='')}"
    else:
        req_url = f"{RELAY_BASE.rstrip('/')}/?token={RELAY_TOKEN}&url={quote(target_url, safe='')}"
    resp = requests.get(req_url, timeout=20)
    resp.encoding = encoding
    return resp.status_code, resp.text


# ================= 1. 捷报比分接口（走阿里云中转，带响应诊断） =================
def fetch_scores_nowscore(pending_rows: list[dict]) -> list[dict]:
    results = []
    seen = set()

    candidate_urls = [
        "https://m.nowscore.com/phone/txt/bfData.xml",
        "https://m.nowscore.com/phone/txt/change.xml",
    ]
    for d_str in sorted({r["biz_date"] for r in pending_rows if r.get("biz_date")}):
        d_compact = d_str.replace("-", "")
        candidate_urls.append(f"https://m.nowscore.com/phone/txt/bfData_{d_compact}.xml")

    for url in candidate_urls:
        try:
            code, raw = fetch_via_relay(url, encoding="utf-8")
            raw_stripped = (raw or "").strip()
            if code != 200 or len(raw_stripped) < 20:
                print(f"[捷报比分] {url} -> HTTP {code}, len={len(raw_stripped)}, preview={raw_stripped[:120]!r}")
                continue

            matched_here = 0
            if "$$" in raw_stripped:
                domains = raw_stripped.split("$$")
                for dom in domains[1:]:
                    for rec in dom.split("!"):
                        cols = rec.split("^")
                        if len(cols) < 8:
                            continue
                        for i in range(len(cols) - 4):
                            h_raw, a_raw = cols[i].strip(), cols[i + 1].strip()
                            if not (re.search(r"[\u4e00-\u9fa5]", h_raw) and re.search(r"[\u4e00-\u9fa5]", a_raw)):
                                continue
                            for j in range(i + 2, min(i + 6, len(cols) - 2)):
                                if cols[j].strip() in ("-1", "FT", "完"):
                                    hs, as_ = cols[j + 1].strip(), cols[j + 2].strip()
                                    if hs.isdigit() and as_.isdigit():
                                        nh, na = norm_cn_team(h_raw), norm_cn_team(a_raw)
                                        if nh and na and (nh, na) not in seen:
                                            seen.add((nh, na))
                                            results.append({"home": nh, "away": na, "score": f"{int(hs)}:{int(as_)}"})
                                            matched_here += 1
                                        break
                            break

            if raw_stripped.startswith("<"):
                try:
                    root = ET.fromstring(raw_stripped)
                    for elem in root.iter():
                        attr = elem.attrib or {}
                        h_raw = attr.get("home") or attr.get("h") or ""
                        a_raw = attr.get("away") or attr.get("a") or ""
                        hs = attr.get("hscore") or attr.get("hs") or attr.get("homeScore") or ""
                        as_ = attr.get("ascore") or attr.get("as") or attr.get("awayScore") or ""
                        st = str(attr.get("status") or attr.get("state") or "")
                        if h_raw and a_raw and hs.isdigit() and as_.isdigit():
                            if st and st not in ("-1", "FT", "完", "结束", "已完"):
                                continue
                            nh, na = norm_cn_team(h_raw), norm_cn_team(a_raw)
                            if nh and na and (nh, na) not in seen:
                                seen.add((nh, na))
                                results.append({"home": nh, "away": na, "score": f"{int(hs)}:{int(as_)}"})
                                matched_here += 1
                except ET.ParseError:
                    pass

            print(f"[捷报比分] {url} -> HTTP {code}, len={len(raw_stripped)}, 解析 {matched_here} 场, preview={raw_stripped[:120]!r}")

        except Exception as e:
            print(f"[捷报比分] {url} 异常: {e}")

    print(f"[捷报比分] 合计获取完场比分 {len(results)} 场")
    return results


# ================= 2. 500完场比分页直连抓分（备用源） =================
def fetch_scores_500_wanchang(pending_rows: list[dict]) -> list[dict]:
    dates = sorted({r["biz_date"] for r in pending_rows if r.get("biz_date")})
    results = []
    seen = set()

    for d_str in dates:
        url = f"https://live.500.com/wanchang.php?e={d_str}"
        try:
            resp = requests.get(url, headers=HEADERS_WEB, timeout=15)
            if resp.status_code != 200:
                print(f"[500完场] {d_str} HTTP {resp.status_code}")
                continue
            resp.encoding = "gb18030"
            html = resp.text
            cnt = 0
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
                tds = [clean_html_text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
                if len(tds) < 6:
                    continue
                for idx in range(2, len(tds) - 1):
                    m_sc = re.fullmatch(r"(\d{1,2})\s*[-:：]\s*(\d{1,2})", tds[idx])
                    if not m_sc:
                        continue
                    g1, g2 = m_sc.group(1), m_sc.group(2)
                    if len(g2) == 2 and (g2.startswith("0") or int(g2) >= 15):
                        continue
                    h_txt = norm_cn_team(tds[idx - 1])
                    a_txt = norm_cn_team(tds[idx + 1])
                    if len(h_txt) >= 2 and len(a_txt) >= 2:
                        sc = f"{int(g1)}:{int(g2)}"
                        key = (h_txt, a_txt)
                        if key not in seen:
                            seen.add(key)
                            results.append({"home": h_txt, "away": a_txt, "score": sc})
                            cnt += 1
                        break
            print(f"[500完场] {d_str} 获取完场比分 {cnt} 场")
        except Exception as e:
            print(f"[500完场] {d_str} 异常: {e}")

    return results


def lookup_cn_score(row: dict, cn_matches: list[dict]) -> str:
    h = norm_cn_team(row.get("home", ""))
    a = norm_cn_team(row.get("away", ""))
    if not h or not a:
        return ""
    for m in cn_matches:
        mh, ma = m["home"], m["away"]
        if (h in mh or mh in h) and (a in ma or ma in a):
            return m["score"]
    return ""


# ================= 3. ESPN 官方免费 JSON 抓分（备用源） =================
def fetch_scores_espn(pending_rows: list[dict]) -> list[dict]:
    query_dates = set()
    for r in pending_rows:
        if not r.get("biz_date"):
            continue
        dt = datetime.strptime(r["biz_date"], "%Y-%m-%d")
        query_dates.add(dt.strftime("%Y%m%d"))
        query_dates.add((dt + timedelta(days=1)).strftime("%Y%m%d"))

    slugs = sorted({LEAGUE_TO_ESPN[r["league"]] for r in pending_rows if r.get("league") in LEAGUE_TO_ESPN})
    finished_matches = []
    seen_ids = set()

    for slug in slugs:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
        cnt = 0
        for d_str in sorted(query_dates):
            try:
                resp = requests.get(url, params={"dates": d_str}, headers=HEADERS_WEB, timeout=15)
                if resp.status_code != 200:
                    continue
                events = resp.json().get("events") or []
                for ev in events:
                    ev_id = ev.get("id")
                    if ev_id in seen_ids:
                        continue
                    comps = ev.get("competitions") or []
                    if not comps:
                        continue
                    comp = comps[0]
                    status = (comp.get("status") or {}).get("type") or {}
                    if not status.get("completed"):
                        continue
                    competitors = comp.get("competitors") or []
                    home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
                    away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
                    if not home_c or not away_c:
                        continue
                    h_score, a_score = str(home_c.get("score", "")), str(away_c.get("score", ""))
                    if not (h_score.isdigit() and a_score.isdigit()):
                        continue
                    seen_ids.add(ev_id)
                    finished_matches.append({
                        "home": strip_accents((home_c.get("team") or {}).get("displayName", "")),
                        "away": strip_accents((away_c.get("team") or {}).get("displayName", "")),
                        "score": f"{h_score}:{a_score}",
                    })
                    cnt += 1
            except Exception as e:
                print(f"[ESPN] {slug} {d_str} 异常: {e}")
        print(f"[ESPN] {slug} 获取完场比分 {cnt} 场")

    return finished_matches


def lookup_espn_score(row: dict, finished_matches: list[dict]) -> str:
    h_en = strip_accents(TEAM_NAME_MAP.get(row["home"].strip(), ""))
    a_en = strip_accents(TEAM_NAME_MAP.get(row["away"].strip(), ""))
    if not h_en or not a_en:
        return ""
    for m in finished_matches:
        if (h_en in m["home"] or m["home"] in h_en) and (a_en in m["away"] or m["away"] in a_en):
            return m["score"]
    return ""


# ================= 结算与统计 =================
def settle_records() -> tuple[list[dict], list[dict]]:
    if not os.path.exists(RECORDS_FILE):
        print("未找到 records.csv")
        return [], []

    with open(RECORDS_FILE, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    pending = [r for r in rows if r.get("status") != "settled"]
    if not pending:
        print("无待结算场次")
        return [], [r for r in rows if r.get("status") == "settled"]

    print(f"待结算场次: {len(pending)} 场")
    cn_pool = fetch_scores_nowscore(pending) + fetch_scores_500_wanchang(pending)
    finished_espn = fetch_scores_espn(pending)

    newly_settled = []
    for r in rows:
        if r.get("status") == "settled":
            continue
        sc = lookup_cn_score(r, cn_pool) or lookup_espn_score(r, finished_espn)
        if not sc:
            continue

        hg, ag = map(int, sc.split(":"))
        res = "主胜" if hg > ag else ("平局" if hg == ag else "客胜")

        fav_hit, upset_hit = "", ""
        try:
            if r.get("had_h") and r.get("had_d") and r.get("had_a"):
                odds = [float(r["had_h"]), float(r["had_d"]), float(r["had_a"])]
                fav_dir = ["主胜", "平局", "客胜"][min(range(3), key=lambda i: odds[i])]
                fav_hit = "1" if res == fav_dir else "0"
                upset_hit = "0" if res == fav_dir else "1"
        except Exception:
            pass

        r["score"] = sc
        r["result"] = res
        r["favorite_hit"] = fav_hit
        r["upset_hit"] = upset_hit
        r["status"] = "settled"
        newly_settled.append(r)

    if newly_settled:
        with open(RECORDS_FILE, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)

    all_settled = [r for r in rows if r.get("status") == "settled"]
    return newly_settled, all_settled


def build_email_html(newly_settled: list[dict], all_settled: list[dict]) -> str:
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")

    if newly_settled:
        detail_rows = []
        for r in newly_settled:
            hit_txt = "✅ 正路" if r["favorite_hit"] == "1" else ("🚨 冷门" if r["upset_hit"] == "1" else "-")
            detail_rows.append(f"""
            <tr>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;">{r['match_num']} {r['league']}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{r['home']} vs {r['away']}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:700;color:#0f172a;">{r['score']} ({r['result']})</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{hit_txt}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-size:11.5px;color:#475569;">{r.get('tags') or '-'}</td>
            </tr>""")
        detail_html = f"""
        <table style="width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px;">
          <tr style="background:#f8fafc;color:#475569;">
            <th style="padding:6px;text-align:left;">期次/联赛</th>
            <th style="padding:6px;text-align:left;">对阵</th>
            <th style="padding:6px;text-align:center;">完场比分</th>
            <th style="padding:6px;text-align:center;">赛果属性</th>
            <th style="padding:6px;text-align:left;">赛前标签</th>
          </tr>
          {''.join(detail_rows)}
        </table>"""
    else:
        detail_html = "<p style='color:#64748b;font-size:13px;'>本次暂无新完赛场次结算。</p>"

    tag_stats = defaultdict(lambda: {"total": 0, "fav": 0, "upset": 0})
    for r in all_settled:
        if r.get("favorite_hit") not in ("0", "1"):
            continue
        tags = [t for t in (r.get("tags") or "").split("|") if t]
        for t in tags:
            tag_stats[t]["total"] += 1
            if r["favorite_hit"] == "1":
                tag_stats[t]["fav"] += 1
            else:
                tag_stats[t]["upset"] += 1

    if tag_stats:
        stat_rows = []
        for t, s in sorted(tag_stats.items(), key=lambda x: x[1]["total"], reverse=True):
            is_cold = t.startswith("[冷")
            hit_cnt = s["upset"] if is_cold else s["fav"]
            rate = hit_cnt / s["total"] * 100
            metric = "冷门命中率" if is_cold else "正路命中率"
            color = "#16a34a" if rate >= 55 else ("#dc2626" if rate < 40 else "#0f172a")
            stat_rows.append(f"""
            <tr>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{t}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{s['total']} 场</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{metric}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:700;color:{color};">{hit_cnt}/{s['total']} ({rate:.1f}%)</td>
            </tr>""")
        stat_html = f"""
        <table style="width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px;">
          <tr style="background:#f8fafc;color:#475569;">
            <th style="padding:6px;text-align:left;">规则标签</th>
            <th style="padding:6px;text-align:center;">累计样本</th>
            <th style="padding:6px;text-align:center;">考核指标</th>
            <th style="padding:6px;text-align:center;">历史命中率</th>
          </tr>
          {''.join(stat_rows)}
        </table>"""
    else:
        stat_html = "<p style='color:#64748b;font-size:13px;'>暂无累计标签统计数据，运行数日后自动生成。</p>"

    return f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:760px;margin:0 auto;background:#fff;border-radius:8px;padding:16px;border:1px solid #e2e8f0;">
        <h2 style="margin:0 0 6px;color:#0f172a;">📊 竞彩 × Polymarket 每日赛果复盘与规则统计</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:14px;">
          复盘时间：{now_str} | 本次新结算：{len(newly_settled)} 场 | 数据库累计已结算：{len(all_settled)} 场
        </div>
        <h3 style="margin:12px 0 6px;color:#1e3a8a;font-size:14px;">1. 最新结算场次明细</h3>
        {detail_html}
        <h3 style="margin:18px 0 6px;color:#1e3a8a;font-size:14px;">2. 历史规则标签胜率追踪（满 30 场可正式采信）</h3>
        {stat_html}
      </div>
    </body></html>"""


def main():
    newly_settled, all_settled = settle_records()
    html = build_email_html(newly_settled, all_settled)
    today_str = datetime.now(BJ_TZ).strftime("%m-%d")
    subject = f"赛果复盘日报 ({today_str} | 新结算{len(newly_settled)}场 / 累计{len(all_settled)}场)"

    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")

    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())

    print(f"复盘邮件发送成功 | 新结算 {len(newly_settled)} 场，累计 {len(all_settled)} 场")


if __name__ == "__main__":
    main()
