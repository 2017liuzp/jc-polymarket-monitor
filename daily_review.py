import csv
import os
import re
import smtplib
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
import requests

# ================= 基础配置 =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")

BJ_TZ = timezone(timedelta(hours=8))
RECORDS_FILE = "records.csv"

CSV_FIELDS = [
    "biz_date", "match_num", "league", "home", "away", "kickoff",
    "had_h", "had_d", "had_a", "euro_h", "euro_d", "euro_a", "asian",
    "pm_vol", "pm_top_dir", "pm_top_prob", "pm_top_obi",
    "tags", "score", "result", "favorite_hit", "upset_hit", "status",
]

HEADERS_COMMON = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}


# ================= 双源抓取完场比分 =================
def fetch_scores_sporttery(dates: list[str]) -> dict:
    """源1：中国体彩网官方 JSON 开奖接口"""
    if not dates:
        return {}
    min_d, max_d = min(dates), max(dates)
    url = "https://webapi.sporttery.cn/gateway/jc/football/getMatchResultV1.qry"
    params = {
        "matchPage": 1,
        "matchBeginDate": min_d,
        "matchEndDate": max_d,
        "leagueId": "",
        "pageSize": 100,
        "pageNo": 1,
        "isFix": 0,
        "pcOrWap": 1,
    }
    headers = {**HEADERS_COMMON, "Referer": "https://www.sporttery.cn/"}
    results = {}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=15)
        if resp.status_code != 200:
            print(f"[体彩网] HTTP {resp.status_code}")
            return {}
        data = resp.json()
        items = (data.get("value") or {}).get("matchResult") or []
        for it in items:
            score_raw = (it.get("sectionsNo999") or "").strip()
            if not re.fullmatch(r"\d+:\d+", score_raw):
                continue
            m_date = (it.get("matchDate") or "").strip()
            m_num = (it.get("matchNumStr") or "").strip()
            home = (it.get("homeTeam") or "").strip()
            away = (it.get("awayTeam") or "").strip()
            if m_date and m_num:
                results[f"num|{m_date}|{m_num}"] = score_raw
            if home and away:
                results[f"team|{home}|{away}"] = score_raw
        print(f"[体彩网] 获取到 {len(items)} 条开奖记录，有效完场比分 {len(results)//2} 场")
    except Exception as e:
        print(f"[体彩网] 请求异常: {e}")
    return results


def fetch_scores_500(dates: list[str]) -> dict:
    """源2：500彩票网完场比分页面（备用）"""
    results = {}
    headers = {**HEADERS_COMMON, "Referer": "https://live.500.com/"}
    for d in sorted(set(dates)):
        url = f"https://live.500.com/2h1.php?e={d}"
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code != 200:
                print(f"[500比分] {d} HTTP {resp.status_code}")
                continue
            resp.encoding = "gb18030"
            html = resp.text
            cnt = 0
            for m in re.finditer(r'<tr[^>]*id="a\d+"[^>]*>(.*?)</tr>', html, re.S):
                row = m.group(1)
                if "完" not in row:
                    continue
                # 提取编号（如 周五001）
                num_m = re.search(r'(周[一二三四五六日]\d{3})', row)
                # 提取比分（clt1 和 clt3）
                sc_m = re.search(r'class="clt1"[^>]*>(\d+)<.*?class="clt3"[^>]*>(\d+)<', row, re.S)
                if not sc_m:
                    sc_m = re.search(r'>\s*(\d+)\s*</a>\s*-\s*<a[^>]*>\s*(\d+)\s*<', row, re.S)
                if not sc_m:
                    continue
                score = f"{sc_m.group(1)}:{sc_m.group(2)}"
                if num_m:
                    results[f"num|{d}|{num_m.group(1)}"] = score
                    cnt += 1
                # 提取队名用于模糊兜底
                teams = re.findall(r'target="_blank"[^>]*>([^<]{2,15})</a>', row)
                if len(teams) >= 2:
                    results[f"team|{teams[0].strip()}|{teams[1].strip()}"] = score
            print(f"[500比分] {d} 解析到完场比分 {cnt} 场")
        except Exception as e:
            print(f"[500比分] {d} 异常: {e}")
    return results


def lookup_score(row: dict, score_map: dict) -> str:
    # 1. 优先按 期次日期 + 竞彩编号 精确匹配
    k_num = f"num|{row['biz_date']}|{row['match_num']}"
    if k_num in score_map:
        return score_map[k_num]
    # 2. 其次按 队名包含关系 模糊匹配
    h, a = row["home"].strip(), row["away"].strip()
    for k, sc in score_map.items():
        if not k.startswith("team|"):
            continue
        _, th, ta = k.split("|", 2)
        if (h in th or th in h) and (a in ta or ta in a):
            return sc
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

    pending_dates = sorted({r["biz_date"] for r in pending if r.get("biz_date")})
    print(f"待结算场次: {len(pending)} 场，涉及日期: {pending_dates}")

    # 双源抓取
    score_map = fetch_scores_sporttery(pending_dates)
    if len(score_map) < len(pending):
        backup_map = fetch_scores_500(pending_dates)
        for k, v in backup_map.items():
            score_map.setdefault(k, v)

    newly_settled = []
    for r in rows:
        if r.get("status") == "settled":
            continue
        sc = lookup_score(r, score_map)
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

    # 1. 最新结算明细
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

    # 2. 历史规则标签胜率追踪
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
