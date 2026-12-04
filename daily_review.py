import csv
import os
import re
import smtplib
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
import requests

SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")

BJ_TZ = timezone(timedelta(hours=8))
RECORDS_FILE = "records.csv"

HEADERS_500 = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://zx.500.com/",
}


def fetch_500_results() -> list[tuple[str, str]]:
    """抓取 500 彩票网竞彩开奖页（今昨两日），返回 (行纯文本, 全场比分) 列表"""
    now_bj = datetime.now(BJ_TZ)
    dates = [
        (now_bj - timedelta(days=1)).strftime("%Y-%m-%d"),
        now_bj.strftime("%Y-%m-%d"),
    ]
    rows_found = []
    session = requests.Session()

    for d_str in dates:
        url = f"https://zx.500.com/jczq/kaijiang.php?d={d_str}"
        try:
            resp = session.get(url, headers=HEADERS_500, timeout=20)
            resp.raise_for_status()
            resp.encoding = "gb18030"
            html = resp.text
        except Exception:
            continue

        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            clean = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", tr)).strip()
            scores = [
                m.group(0)
                for m in re.finditer(r"\b(\d{1,2}):(\d{1,2})\b", clean)
                if int(m.group(1)) <= 12 and int(m.group(2)) <= 12
            ]
            if scores:
                ft_score = scores[-1]
                rows_found.append((clean, ft_score))
    return rows_found


def judge_outcome(score: str, had_h: str, had_d: str, had_a: str) -> tuple[str, str, str]:
    """根据比分与竞彩胜平负赔率，判定：赛果、正路(热门)是否打出、是否爆冷"""
    try:
        hg, ag = [int(x) for x in score.split(":")]
    except Exception:
        return "", "", ""

    result = "主胜" if hg > ag else ("平局" if hg == ag else "客胜")

    try:
        odds = [float(had_h), float(had_d), float(had_a)]
        fav_idx = min(range(3), key=lambda i: odds[i])
        fav_label = ["主胜", "平局", "客胜"][fav_idx]
        fav_hit = "1" if result == fav_label else "0"
        upset_hit = "0" if result == fav_label else "1"
        return result, fav_hit, upset_hit
    except Exception:
        return result, "", ""


def main():
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    if not os.path.exists(RECORDS_FILE):
        print("尚无 records.csv，跳过复盘。")
        return

    with open(RECORDS_FILE, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)

    if not rows:
        print("records.csv 为空，跳过复盘。")
        return

    result_pool = fetch_500_results()
    newly_settled = []

    for r in rows:
        if r.get("status") == "settled":
            continue
        home, away = r.get("home", ""), r.get("away", "")
        if not home or not away:
            continue

        for clean_tr, ft_score in result_pool:
            if home in clean_tr and away in clean_tr:
                res, fav_hit, upset_hit = judge_outcome(
                    ft_score, r.get("had_h", ""), r.get("had_d", ""), r.get("had_a", "")
                )
                r["score"] = ft_score
                r["result"] = res
                r["favorite_hit"] = fav_hit
                r["upset_hit"] = upset_hit
                r["status"] = "settled"
                newly_settled.append(r)
                break

    with open(RECORDS_FILE, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    settled_all = [r for r in rows if r.get("status") == "settled"]
    tag_stats = {}
    for r in settled_all:
        tags_raw = r.get("tags", "").strip()
        if not tags_raw:
            continue
        for t in tags_raw.split("|"):
            t = t.strip()
            if not t:
                continue
            st = tag_stats.setdefault(t, {"n": 0, "fav_hit": 0, "upset_hit": 0})
            st["n"] += 1
            if r.get("favorite_hit") == "1":
                st["fav_hit"] += 1
            if r.get("upset_hit") == "1":
                st["upset_hit"] += 1

    settled_rows_html = []
    for r in newly_settled:
        badge = (
            '<span style="background:#fee2e2;color:#b91c1c;padding:1px 5px;border-radius:3px;font-weight:700;">爆冷</span>'
            if r.get("upset_hit") == "1"
            else '<span style="background:#dcfce7;color:#166534;padding:1px 5px;border-radius:3px;font-weight:700;">正路</span>'
        )
        settled_rows_html.append(f"""
        <tr>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;">[{r['match_num']}] {r['league']}</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{r['home']} vs {r['away']}</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:700;color:#0f172a;">{r['score']} ({r['result']})</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{badge}</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-size:11.5px;color:#475569;">{r.get('tags') or '无特殊标签'}</td>
        </tr>""")

    tag_rows_html = []
    for t_name, st in sorted(tag_stats.items(), key=lambda x: x[1]["n"], reverse=True):
        n = st["n"]
        fav_rate = st["fav_hit"] / n * 100
        upset_rate = st["upset_hit"] / n * 100
        stage = "观察期(<30场)" if n < 30 else ("试运行(30-50场)" if n < 50 else "✅ 规则已成熟")
        tag_rows_html.append(f"""
        <tr>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-weight:700;">{t_name}</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{n} 场</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#16a34a;font-weight:600;">{fav_rate:.1f}%</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#dc2626;font-weight:600;">{upset_rate:.1f}%</td>
          <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;font-size:11.5px;">{stage}</td>
        </tr>""")

    html = f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f1f5f9;padding:14px;">
      <div style="max-width:760px;margin:0 auto;background:#fff;border-radius:10px;padding:16px;border:1px solid #cbd5e1;">
        <h2 style="margin:0 0 6px;color:#0f172a;">📊 竞彩 × Polymarket 每日赛果复盘与规则统计</h2>
        <div style="font-size:12px;color:#64748b;margin-bottom:14px;">
          复盘时间：{now_str} | 本次新结算：{len(newly_settled)} 场 | 数据库累计已结算：{len(settled_all)} 场
        </div>

        <h3 style="font-size:14px;color:#1e3a8a;margin:12px 0 6px;">1. 最新结算场次明细</h3>
        {'<table style="width:100%;border-collapse:collapse;font-size:12.5px;"><tr style="background:#f8fafc;color:#475569;"><th style="padding:6px;text-align:left;">场次</th><th style="padding:6px;text-align:left;">对阵</th><th style="padding:6px;text-align:center;">赛果</th><th style="padding:6px;text-align:center;">走势</th><th style="padding:6px;text-align:left;">赛前触发标签</th></tr>' + ''.join(settled_rows_html) + '</table>' if settled_rows_html else '<p style="font-size:12.5px;color:#94a3b8;">本次暂无新完赛场次结算。</p>'}

        <h3 style="font-size:14px;color:#1e3a8a;margin:18px 0 6px;">2. 历史规则标签胜率追踪（满 30 场可正式采信）</h3>
        {'<table style="width:100%;border-collapse:collapse;font-size:12.5px;"><tr style="background:#f8fafc;color:#475569;"><th style="padding:6px;text-align:left;">规则标签</th><th style="padding:6px;text-align:center;">累计样本</th><th style="padding:6px;text-align:center;">正路(热门)打出率</th><th style="padding:6px;text-align:center;">冷门(非热门)打出率</th><th style="padding:6px;text-align:center;">置信阶段</th></tr>' + ''.join(tag_rows_html) + '</table>' if tag_rows_html else '<p style="font-size:12.5px;color:#94a3b8;">暂无累计标签统计数据，运行数日后自动生成。</p>'}
      </div>
    </body></html>"""

    subject = f"赛果复盘日报 ({datetime.now(BJ_TZ).strftime('%m-%d')} | 新结算{len(newly_settled)}场 / 累计{len(settled_all)}场)"
    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = SENDER_EMAIL
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=15) as server:
        server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
        server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
    print(f"复盘邮件发送成功 | 新结算 {len(newly_settled)} 场，累计 {len(settled_all)} 场")


if __name__ == "__main__":
    main()
