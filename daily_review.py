import csv
import json
import os
import re
import smtplib
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
import requests
from gsheets_manager import settle_sheet_strategies
from urllib.parse import quote
try:
    from modeling.evaluator import evaluate_settled_records, build_evaluation_html
except Exception:
    evaluate_settled_records = lambda *a, **kw: {}
    build_evaluation_html = lambda *a, **kw: ""

# ================= 基础配置 =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "1419589082@qq.com")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL", "1419589082@qq.com")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
PROXY_500_URL = os.getenv("PROXY_500_URL", "").strip()

BJ_TZ = timezone(timedelta(hours=8))
RECORDS_FILE = "records.csv"
# V2 精算+红队+P0-P3 新版战绩分界线（不删 V1 历史数据，但主看板/ROI/CLV/AI复盘从该日期起独立记分）
V2_START_DATE = os.getenv("V2_START_DATE", "2026-12-14").strip()

CSV_FIELDS = [
    "biz_date", "match_num", "league", "home", "away", "kickoff",
    "had_h", "had_d", "had_a", "euro_h", "euro_d", "euro_a", "asian",
    "pm_vol", "pm_top_dir", "pm_top_prob", "pm_top_obi",
    "tags", "ai_verdict", "score", "result", "favorite_hit", "upset_hit", "status",
    "model_h", "model_d", "model_a", "upset_score", "signal_side", "signal_entry_odds",
]

HEADERS_WEB = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://live.500.com/",
}

LEAGUE_TO_ESPN = {
    "英超": "eng.1", "英冠": "eng.2", "英甲": "eng.3", "英乙": "eng.4",
    "足总杯": "eng.fa", "英足总杯": "eng.fa", "英联杯": "eng.league_cup",
    "西甲": "esp.1", "西乙": "esp.2", "国王杯": "esp.copa_del_rey", "西国王杯": "esp.copa_del_rey",
    "德甲": "ger.1", "德乙": "ger.2", "德国杯": "ger.dfb_pokal",
    "意甲": "ita.1", "意乙": "ita.2", "意杯": "ita.coppa_italia", "意大利杯": "ita.coppa_italia",
    "法甲": "fra.1", "法乙": "fra.2", "法国杯": "fra.coupe_de_france",
    "荷甲": "ned.1", "荷乙": "ned.2", "葡超": "por.1",
    "苏超": "sco.1", "土超": "tur.1", "比甲": "bel.1",
    "瑞士超": "sui.1", "奥甲": "aut.1", "希超": "gre.1",
    "挪超": "nor.1", "瑞超": "swe.1",
    "日职": "jpn.1", "日职联": "jpn.1", "J联赛": "jpn.1", "日乙": "jpn.2", "日职乙": "jpn.2",
    "韩职": "kor.1", "澳超": "aus.1", "美职": "usa.1", "美职联": "usa.1",
    "巴甲": "bra.1", "巴西杯": "bra.copa_do_brazil", "墨超": "mex.1",
    "欧冠": "uefa.champions", "欧联": "uefa.europa", "欧罗巴": "uefa.europa",
    "欧协联": "uefa.europa.conf", "欧会杯": "uefa.europa.conf", "欧国联": "uefa.nations",
    "解放者杯": "conmebol.libertadores", "南球杯": "conmebol.sudamericana",
}

try:
    from jc_polymarket_monitor import TEAM_NAME_MAP as _MONITOR_TEAM_MAP, _en_team_match
except Exception:
    _MONITOR_TEAM_MAP = {}
    _en_team_match = None

TEAM_NAME_MAP = {
    **_MONITOR_TEAM_MAP,
    "罗德兹": "rodez",
    "阿尔维卡": "alverca",
    "摩雷伦斯": "moreirense",
}

_LATIN_TRANS = str.maketrans({"ø": "o", "Ø": "o", "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe"})


def strip_accents(text: str) -> str:
    s = str(text or "").translate(_LATIN_TRANS)
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def _norm_en_text(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", strip_accents(text)).split())


def clean_html_text(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).replace("&nbsp;", " ").strip()


def norm_team_key(name: str) -> str:
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）|\s+", "", name or "")
    s = s.replace("新潟", "新泻").replace("FC", "").replace("fc", "")
    for suffix in (
        "冈萨多", "冈萨", "天鹅", "红钻", "鲸八", "鲸", "樱花", "蜀葵",
        "鹿角", "水手", "三箭", "胜利", "钢巴", "黄蜂", "泽维亚", "泽维", "太阳神",
    ):
        if len(s) > len(suffix) + 1 and s.endswith(suffix):
            s = s[:-len(suffix)]
    return s.strip()


def _parse_had(r: dict) -> list[float] | None:
    try:
        if r.get("had_h") and r.get("had_d") and r.get("had_a"):
            vals = [float(r["had_h"]), float(r["had_d"]), float(r["had_a"])]
            if all(v > 1.0 for v in vals):
                return vals
    except Exception:
        pass
    return None


def _badge(text: str, bg: str, color: str = "#ffffff") -> str:
    return (
        f"<span style='display:inline-block;background:{bg};color:{color};"
        f"padding:2px 7px;border-radius:4px;font-weight:700;font-size:11px;white-space:nowrap;'>{text}</span>"
    )


def _parse_asian_home_line(asian_str: str) -> float | None:
    """解析主队让球数（负数=主让，正数=主受让，如 主(-0.5) -> -0.5）"""
    if not asian_str:
        return None
    m = re.search(r"主\(([+-]?\d+(?:\.\d+)?)\)", asian_str)
    if m:
        return float(m.group(1))
    # 捷报格式：初(...) -> 即(0.5 | ...) 或 即(-0/0.5 | ...)
    part = re.split(r"->|→", asian_str)[-1]
    m2 = re.search(r"即\(\s*([+-]?)(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?", part)
    if m2:
        sign = -1.0 if m2.group(1) == "-" else 1.0
        v1 = float(m2.group(2))
        v = (v1 + float(m2.group(3))) / 2.0 if m2.group(3) else v1
        # 捷报正数表示主队让球，换算为主队盘口符号需取反
        return -sign * v
    return None


def extract_pred_and_eval(r: dict) -> dict:
    """提取赛前预测方向、让球方向，并结合实际比分生成命中色块"""
    home, away = (r.get("home") or "").strip(), (r.get("away") or "").strip()
    ai_v = (r.get("ai_verdict") or "").strip()
    head = ai_v.split("【筹码")[0].split("【多维")[0] if ai_v else ""
    res = (r.get("result") or "").strip()

    # 1. 赛前预测方向（1x2）
    pred_1x2 = ""
    if head:
        # 剥离“由XXX转”旧观点前缀，以及“主胜不追/客胜不单博”等否定表述，防止误截胡
        clean_head = re.sub(r"由[^，,；;。转]{1,12}转", "", head)
        clean_head = re.sub(r"(?:主胜|客胜|平局|主|客)不(?:追|单博|重注|重|博)", "", clean_head)
        # 优先识别显式主/客双选（先判长词“客胜、平/主胜、平”，避免“客胜、平”被短词“胜、平”误截胡）
        explicit_away_dc = (
            "客不败", f"{away}不败",
            "客胜/平", "平/客胜", "客胜、平", "平、客胜",
            "客胜/平局", "平局/客胜", "客胜、平局", "平局、客胜",
            "客/平", "平/客", "客、平", "平、客",
            "平/负", "负/平", "平负", "平、负", "负、平",
            "平局/负", "负/平局", "平局、负", "负、平局",
        )
        explicit_home_dc = (
            "主不败", f"{home}不败",
            "主胜/平", "平/主胜", "主胜、平", "平、主胜",
            "主胜/平局", "平局/主胜", "主胜、平局", "平局、主胜",
            "主/平", "平/主", "主、平", "平、主",
            "胜/平", "平/胜", "胜平", "胜、平", "平、胜",
            "平局/胜", "胜/平局", "平局、胜", "胜、平局",
        )
        if any(k in clean_head for k in explicit_away_dc):
            pred_1x2 = "客不败"
        elif any(k in clean_head for k in explicit_home_dc):
            pred_1x2 = "主不败"
        else:
            if any(k in clean_head for k in ("主胜", f"{home}胜", f"{home}赢")):
                pred_1x2 = "主胜"
            elif any(k in clean_head for k in ("客胜", "主负", f"{away}胜", f"{away}赢")):
                pred_1x2 = "客胜"
            elif "平局" in clean_head or "防平" in clean_head:
                pred_1x2 = "平局"
    if not pred_1x2:
        odds = _parse_had(r)
        if odds:
            pred_1x2 = ["主胜", "平局", "客胜"][min(range(3), key=lambda i: odds[i])]
        elif (line := _parse_asian_home_line(r.get("asian") or "")) is not None:
            pred_1x2 = "主胜" if line < 0 else ("客胜" if line > 0 else "平局")

    # 判定方向是否命中
    hit_1x2 = None
    if pred_1x2 and res:
        if pred_1x2 == "主不败":
            hit_1x2 = res in ("主胜", "平局")
        elif pred_1x2 == "客不败":
            hit_1x2 = res in ("客胜", "平局")
        else:
            hit_1x2 = (pred_1x2 == res)
    if hit_1x2 is True:
        hit_1x2_html = _badge("命中", "#16a34a")
    elif hit_1x2 is False:
        hit_1x2_html = _badge("未中", "#dc2626")
    else:
        hit_1x2_html = _badge("-", "#e2e8f0", "#64748b")

    # 2. 让球方向与判定（优先截取“亚指...”子句避免被竞彩让球+1干扰，再剥离“防xxx”次要防备词）
    line = _parse_asian_home_line(r.get("asian") or "")
    hc_side = ""  # "主" 或 "客"
    if head:
        hc_head = re.sub(r"防[^，,；;。]+", "", head)
        home_short = home[:2] if len(home) >= 2 else home
        away_short = away[:2] if len(away) >= 2 else away

        def _match_hc_clause(clause: str) -> str:
            if any(k in clause for k in ("让胜", "主让", f"{home}让", f"{home}受让", f"{home}+", f"{home}-", f"{home}(+", f"{home}(-")):
                return "主"
            if any(k in clause for k in ("让负", "客让", f"{away}让", f"{away}受让", f"{away}+", f"{away}-", f"{away}(+", f"{away}(-")):
                return "客"
            if home_short and re.search(rf"{re.escape(home_short)}[^\s，,；;。]{{0,4}}(?:受让|平手|[+-]\d|\([+-]?0)", clause):
                return "主"
            if away_short and re.search(rf"{re.escape(away_short)}[^\s，,；;。]{{0,4}}(?:受让|平手|[+-]\d|\([+-]?0)", clause):
                return "客"
            if "上盘" in clause and line is not None:
                return "主" if line < 0 else ("客" if line > 0 else "")
            if "下盘" in clause and line is not None:
                return "客" if line < 0 else ("主" if line > 0 else "")
            return ""

        m_az = re.search(r"亚指([^。；;]+)", hc_head)
        if m_az:
            hc_side = _match_hc_clause(m_az.group(1))
        if not hc_side:
            hc_side = _match_hc_clause(hc_head)
    if not hc_side and line is not None:
        hc_side = "主" if line < 0 else ("客" if line > 0 else "")

    if hc_side and line is not None:
        disp_line = line if hc_side == "主" else -line
        pred_hc = f"{hc_side}({disp_line:+g})" if disp_line != 0 else f"{hc_side}(0)"
    elif hc_side:
        pred_hc = "主让球" if hc_side == "主" else "客让球"
    else:
        pred_hc = "-"

    hit_hc_html = _badge("-", "#e2e8f0", "#64748b")
    sc = (r.get("score") or "").strip()
    if hc_side and line is not None and ":" in sc:
        try:
            hg, ag = map(int, sc.split(":"))
            val = ((hg - ag) + line) if hc_side == "主" else ((ag - hg) - line)
            if val >= 0.5:
                hit_hc_html = _badge("赢盘", "#16a34a")
            elif val > 0:
                hit_hc_html = _badge("赢半", "#22c55e")
            elif val == 0:
                hit_hc_html = _badge("走水", "#d97706")
            elif val > -0.5:
                hit_hc_html = _badge("输半", "#ef4444")
            else:
                hit_hc_html = _badge("输盘", "#dc2626")
        except Exception:
            pass

    return {
        "pred_1x2": pred_1x2 or "-",
        "pred_hc": pred_hc,
        "hit_1x2_html": hit_1x2_html,
        "hit_hc_html": hit_hc_html,
    }


def is_past_finish_window(row: dict, now_bj: datetime) -> bool:
    """时间锁：只有超过开赛时间 2小时20分 的比赛才允许结算，彻底杜绝未开赛场次误结算"""
    biz_date = (row.get("biz_date") or "").strip()
    kickoff = (row.get("kickoff") or "").strip()
    if not biz_date:
        return False
    try:
        biz_dt = datetime.strptime(biz_date, "%Y-%m-%d").replace(tzinfo=BJ_TZ)
    except ValueError:
        return False

    m = re.match(r"(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", kickoff)
    if m:
        mo, dy, hh, mm = map(int, m.groups())
        yr = biz_dt.year
        if biz_dt.month == 12 and mo == 1:
            yr += 1
        elif biz_dt.month == 1 and mo == 12:
            yr -= 1
        try:
            ko_dt = datetime(yr, mo, dy, hh, mm, tzinfo=BJ_TZ)
            return now_bj >= ko_dt + timedelta(hours=2, minutes=20)
        except ValueError:
            pass
    return now_bj >= biz_dt + timedelta(hours=36)


# ================= 1. ESPN 官方完场 JSON（主源：最准，含 completed 严格校验） =================
def fetch_scores_espn(pending_rows: list[dict]) -> list[dict]:
    query_dates = set()
    for r in pending_rows:
        bd = (r.get("biz_date") or "").strip()
        if bd:
            try:
                dt = datetime.strptime(bd, "%Y-%m-%d")
            except ValueError:
                continue
            query_dates.add(dt.strftime("%Y%m%d"))
            query_dates.add((dt + timedelta(days=1)).strftime("%Y%m%d"))

    slugs = sorted({LEAGUE_TO_ESPN[r["league"]] for r in pending_rows if r.get("league") in LEAGUE_TO_ESPN})
    if any(r.get("league") not in LEAGUE_TO_ESPN for r in pending_rows):
        slugs.append("all")
    finished_matches, seen_ids = [], set()
    for slug in slugs:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
        cnt = 0
        for d_str in sorted(query_dates):
            try:
                resp = requests.get(url, params={"dates": d_str}, headers=HEADERS_WEB, timeout=(6, 12))
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                events = (payload.get("events") or []) if isinstance(payload, dict) else []
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    ev_id = ev.get("id")
                    if ev_id in seen_ids:
                        continue
                    comps = ev.get("competitions") or []
                    if not comps or not ((comps[0].get("status") or {}).get("type") or {}).get("completed"):
                        continue
                    competitors = comps[0].get("competitors") or []
                    home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
                    away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
                    if not home_c or not away_c:
                        continue
                    hs, as_ = str(home_c.get("score", "")), str(away_c.get("score", ""))
                    if not (hs.isdigit() and as_.isdigit()):
                        continue
                    seen_ids.add(ev_id)
                    ht, at = home_c.get("team") or {}, away_c.get("team") or {}
                    finished_matches.append({
                        "home": strip_accents(ht.get("displayName", "")),
                        "home_short": strip_accents(ht.get("shortDisplayName", "")),
                        "away": strip_accents(at.get("displayName", "")),
                        "away_short": strip_accents(at.get("shortDisplayName", "")),
                        "score": f"{hs}:{as_}",
                    })
                    cnt += 1
            except Exception as e:
                print(f"[ESPN] {slug} {d_str} 异常: {e}")
        print(f"[ESPN] {slug} 获取完场比分 {cnt} 场")
    return finished_matches


def _team_match_any(en_name: str, full_n: str, short_n: str) -> bool:
    for tgt in (full_n, short_n):
        if not tgt:
            continue
        if _en_team_match:
            if _en_team_match(en_name, tgt):
                return True
        else:
            ne, nt = _norm_en_text(en_name), _norm_en_text(tgt)
            if ne and nt and (ne in nt or (len(nt) >= 3 and nt in ne)):
                return True
    return False


def lookup_espn_score(row: dict, finished_matches: list[dict]) -> str:
    h_en = strip_accents(TEAM_NAME_MAP.get((row.get("home") or "").strip(), ""))
    a_en = strip_accents(TEAM_NAME_MAP.get((row.get("away") or "").strip(), ""))
    if not h_en or not a_en:
        return ""
    for m in finished_matches:
        if _team_match_any(h_en, m.get("home") or "", m.get("home_short") or "") and _team_match_any(a_en, m.get("away") or "", m.get("away_short") or ""):
            return m["score"]
    # 中立场杯赛主客队顺序可能与 ESPN 相反，命中互换时自动翻转比分
    for m in finished_matches:
        if _team_match_any(h_en, m.get("away") or "", m.get("away_short") or "") and _team_match_any(a_en, m.get("home") or "", m.get("home_short") or ""):
            parts = (m.get("score") or "").split(":")
            if len(parts) == 2:
                return f"{parts[1]}:{parts[0]}"
    return ""


# ================= 2. 500完场页抓分（严格校验完场状态 + clt1/clt3 比分标签） =================
def fetch_scores_500_wanchang(pending_rows: list[dict]) -> list[dict]:
    dates = sorted({(r.get("biz_date") or "").strip() for r in pending_rows if (r.get("biz_date") or "").strip()})
    results, seen = [], set()
    for d_str in dates:
        target_url = f"https://live.500.com/wanchang.php?e={d_str}"
        html = ""
        if PROXY_500_URL:
            try:
                sep = "&" if "?" in PROXY_500_URL else "?"
                resp = requests.get(f"{PROXY_500_URL}{sep}url={quote(target_url, safe='')}", timeout=(6, 15))
                if resp.status_code == 200:
                    resp.encoding = "gb18030"
                    html = resp.text
            except Exception as e:
                print(f"[500完场中转] {d_str} 异常: {e}")
        if not html:
            try:
                resp = requests.get(target_url, headers=HEADERS_WEB, timeout=(6, 12))
                if resp.status_code == 200:
                    resp.encoding = "gb18030"
                    html = resp.text
                else:
                    print(f"[500完场] {d_str} HTTP {resp.status_code}")
            except Exception as e:
                print(f"[500完场] {d_str} 异常: {e}")
        if not html:
            continue

        cnt = 0
        for tr_open, tr_body in re.findall(r"<tr\b([^>]*)>(.*?)</tr>", html, re.S):
            m_gy = re.search(r'\bgy=["\']([^"\']+)["\']', tr_open)
            if not m_gy:
                continue
            tds = [clean_html_text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr_body, re.S)]
            if not any(td == "完" for td in tds[:6]):
                continue
            parts = [p.strip() for p in m_gy.group(1).split(",")]
            if len(parts) < 3:
                continue
            nh, na = norm_team_key(parts[1]), norm_team_key(parts[2])
            if not nh or not na:
                continue

            m_h = re.search(r'class=["\'][^"\']*clt1[^"\']*["\'][^>]*>\s*(\d{1,2})\s*<', tr_body)
            m_a = re.search(r'class=["\'][^"\']*clt3[^"\']*["\'][^>]*>\s*(\d{1,2})\s*<', tr_body)
            score = f"{int(m_h.group(1))}:{int(m_a.group(1))}" if (m_h and m_a) else ""
            if not score:
                for td in tds[4:8]:
                    m_sc = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", td)
                    if m_sc:
                        score = f"{int(m_sc.group(1))}:{int(m_sc.group(2))}"
                        break
            if score and (d_str, nh, na) not in seen:
                seen.add((d_str, nh, na))
                results.append({"biz_date": d_str, "home": nh, "away": na, "score": score})
                cnt += 1
        print(f"[500完场] {d_str} 获取完场比分 {cnt} 场")
    return results


def lookup_cn_score(row: dict, cn_matches: list[dict]) -> str:
    h, a = norm_team_key(row.get("home", "")), norm_team_key(row.get("away", ""))
    bd = row.get("biz_date", "")
    if not h or not a:
        return ""
    for m in cn_matches:
        if m["biz_date"] == bd and (h in m["home"] or m["home"] in h) and (a in m["away"] or m["away"] in a):
            return m["score"]
    return ""


# ================= 3. 结算逻辑 =================
def settle_records() -> tuple[list[dict], list[dict]]:
    if not os.path.exists(RECORDS_FILE):
        print("未找到 records.csv")
        return [], []
    with open(RECORDS_FILE, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    now_bj = datetime.now(BJ_TZ)
    pending = [r for r in rows if r.get("status") != "settled" and is_past_finish_window(r, now_bj)]
    if not pending:
        print("无已完场待结算场次")
        return [], [r for r in rows if r.get("status") == "settled"]

    print(f"已过完场窗待结算场次: {len(pending)} 场")
    finished_espn = fetch_scores_espn(pending)
    finished_500 = fetch_scores_500_wanchang(pending)

    newly_settled = []
    for r in rows:
        if r.get("status") == "settled" or not is_past_finish_window(r, now_bj):
            continue
        sc = lookup_espn_score(r, finished_espn) or lookup_cn_score(r, finished_500)
        if not sc or not re.fullmatch(r"\d{1,2}:\d{1,2}", sc.strip()):
            continue
        hg, ag = map(int, sc.strip().split(":"))
        res = "主胜" if hg > ag else ("平局" if hg == ag else "客胜")
        fav_hit, upset_hit = "", ""
        odds = _parse_had(r)
        if odds:
            fav_dir = ["主胜", "平局", "客胜"][min(range(3), key=lambda i: odds[i])]
            fav_hit = "1" if res == fav_dir else "0"
            upset_hit = "0" if res == fav_dir else "1"
        r["score"], r["result"], r["favorite_hit"], r["upset_hit"], r["status"] = sc, res, fav_hit, upset_hit, "settled"
        newly_settled.append(r)

    if newly_settled:
        with open(RECORDS_FILE, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    return newly_settled, [r for r in rows if r.get("status") == "settled"]


# ================= 4. 量化统计（标签 ROI + 赔率区间 + 联赛冷热） =================
def calc_analytics(all_settled: list[dict]) -> tuple[dict, dict, dict, dict]:
    tag_stats = defaultdict(lambda: {"total": 0, "fav": 0, "upset": 0, "pnl": 0.0, "staked": 0.0})
    odds_stats = {
        "深盘 (<1.60)": {"total": 0, "fav": 0, "upset": 0},
        "中盘 (1.60~2.10)": {"total": 0, "fav": 0, "upset": 0},
        "均势 (>2.10)": {"total": 0, "fav": 0, "upset": 0},
    }
    league_stats = defaultdict(lambda: {"total": 0, "fav": 0, "upset": 0})
    overall = {"total": 0, "fav": 0, "upset": 0}

    for r in all_settled:
        if r.get("favorite_hit") not in ("0", "1"):
            continue
        is_fav = r["favorite_hit"] == "1"
        overall["total"] += 1
        overall["fav" if is_fav else "upset"] += 1

        lg = r.get("league") or "其他"
        league_stats[lg]["total"] += 1
        league_stats[lg]["fav" if is_fav else "upset"] += 1

        odds = _parse_had(r)
        fav_odd, dutch_odd = None, None
        if odds:
            fav_idx = min(range(3), key=lambda i: odds[i])
            fav_odd = odds[fav_idx]
            others = [odds[i] for i in range(3) if i != fav_idx]
            dutch_odd = 1.0 / (1.0 / others[0] + 1.0 / others[1])

            bucket = "深盘 (<1.60)" if fav_odd < 1.60 else ("中盘 (1.60~2.10)" if fav_odd <= 2.10 else "均势 (>2.10)")
            odds_stats[bucket]["total"] += 1
            odds_stats[bucket]["fav" if is_fav else "upset"] += 1

        for t in [x for x in (r.get("tags") or "").split("|") if x]:
            st = tag_stats[t]
            st["total"] += 1
            st["fav" if is_fav else "upset"] += 1
            if fav_odd and dutch_odd:
                st["staked"] += 100.0
                if t.startswith("[冷"):
                    st["pnl"] += (100.0 * (dutch_odd - 1.0)) if not is_fav else -100.0
                else:
                    st["pnl"] += (100.0 * (fav_odd - 1.0)) if is_fav else -100.0

    return overall, dict(tag_stats), odds_stats, dict(league_stats)


# ================= 5. Gemini 深度复盘诊断 =================
def discover_best_gemini_models() -> list[str]:
    fallback = ["gemini-2.5-pro", "gemini-2.5-flash"]
    try:
        resp = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=(6, 12))
        if resp.status_code != 200:
            return fallback
        payload = resp.json()
        raw_models = (payload.get("models") or []) if isinstance(payload, dict) else []
        pros, flashes = [], []
        for m in raw_models:
            if not isinstance(m, dict):
                continue
            name = (m.get("name") or "").replace("models/", "")
            nl = name.lower()
            if not nl.startswith("gemini-") or "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            if any(x in nl for x in ["tts", "image", "audio", "vision", "embedding", "lyria", "robotics", "thinking"]):
                continue
            if "pro" in nl:
                pros.append(name)
            elif "flash" in nl:
                flashes.append(name)

        def sort_ver(name: str):
            nl = name.lower()
            ver_m = re.search(r"(\d+\.\d+)", nl)
            return (-float(ver_m.group(1)) if ver_m else 0.0, 1 if ("preview" in nl or "exp" in nl) else 0, 1 if "lite" in nl else 0, name)

        pros.sort(key=sort_ver)
        flashes.sort(key=sort_ver)
        return (pros[:4] + flashes[:4]) or fallback
    except Exception:
        return fallback


def fetch_gemini_review(newly_settled: list[dict], all_settled: list[dict], overall: dict, tag_stats: dict, odds_stats: dict) -> tuple[str, str]:
    def fallback_text() -> str:
        lines = []
        if overall["total"] > 0:
            up_rate = overall["upset"] / overall["total"] * 100
            lines.append(f"• 累计已结算 {overall['total']} 场，整体冷门率 {up_rate:.1f}%。")
        best_tags = sorted(
            [(t, s["pnl"], (s["pnl"] / s["staked"] * 100) if s["staked"] else 0) for t, s in tag_stats.items() if s["total"] >= 3],
            key=lambda x: x[2], reverse=True,
        )
        if best_tags:
            top, bot = best_tags[0], best_tags[-1]
            lines.append(f"• 当前回报率最高标签为 <strong>{top[0]}</strong>（ROI {top[2]:+.1f}%），表现最弱为 <strong>{bot[0]}</strong>（ROI {bot[2]:+.1f}%）。")
        return "<br/>".join(lines) or "样本积累中，待更多完赛数据后生成深度诊断。"

    if not GEMINI_API_KEY:
        return fallback_text(), "内置量化规则（未配置 GEMINI_API_KEY）"

    recent = newly_settled if newly_settled else all_settled[-6:]
    recent_brief = [
        {
            "match": f"{r.get('match_num') or ''} {r.get('league') or ''} {r.get('home') or ''} vs {r.get('away') or ''}",
            "had": f"{r.get('had_h')}/{r.get('had_d')}/{r.get('had_a')}",
            "asian": r.get("asian"),
            "pm": f"{r.get('pm_top_dir')} {r.get('pm_top_prob')}% OBI={r.get('pm_top_obi')} Vol=${r.get('pm_vol')}",
            "tags": r.get("tags"),
            "pre_match_ai": (r.get("ai_verdict") or "")[:180],
            "score": f"{r.get('score')} ({r.get('result')})",
            "attr": "正路" if r.get("favorite_hit") == "1" else "冷门",
        }
        for r in recent[:10]
    ]
    tag_brief = {
        t: {
            "样本": s["total"],
            "命中率": f"{((s['upset'] if t.startswith('[冷') else s['fav']) / s['total'] * 100):.1f}%",
            "均注盈亏": round(s["pnl"], 1),
            "ROI": f"{(s['pnl'] / s['staked'] * 100):+.1f}%" if s["staked"] else "N/A",
        }
        for t, s in tag_stats.items()
    }

    prompt = (
        "你是足球量化交易复盘总监。请根据以下赛果复盘数据（含赛前终版AI研判 pre_match_ai），输出一段干练、直击要害的中文诊断（180~260字，分3点，用【核心复盘】【有效/失效信号】【调优建议】分段，不要使用markdown代码块）：\n"
        "1. 【核心复盘】对照赛前终版研判与真实赛果，点出哪些场次成功识破了散户假象或抓住了机构承接，哪些场次出现了误判；\n"
        "2. 【有效/失效信号】结合各标签的历史命中率与均注ROI，明确指出哪些标签具备实战盈利价值，哪些标签目前亏损需要警惕；\n"
        "3. 【调优建议】结合赔率区间冷热分布，给出1-2条具体的下一阶段过滤或选场建议。\n"
        f"数据：{json.dumps({'overall': overall, 'recent': recent_brief, 'tags': tag_brief, 'odds_buckets': odds_stats}, ensure_ascii=False)}"
    )

    for model_name in discover_best_gemini_models():
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        nl = model_name.lower()
        is_pro = "pro" in nl
        ver_m = re.search(r"(\d+\.\d+)", nl)
        ver_num = float(ver_m.group(1)) if ver_m else 0.0
        use_thinking = (ver_num >= 2.5) and ("lite" not in nl)
        gen_cfg: dict = {"temperature": 0.15}
        if use_thinking:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 12288 if is_pro else 6144}
        try:
            resp = requests.post(
                url,
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg},
                timeout=(10, 150 if is_pro else 90),
            )
            if resp.status_code == 400 and use_thinking:
                resp = requests.post(
                    url,
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.15}},
                    timeout=(10, 90),
                )
            if resp.status_code == 200:
                payload = resp.json()
                cands = (payload.get("candidates") or []) if isinstance(payload, dict) else []
                parts = ((cands[0].get("content") or {}).get("parts") or []) if cands and isinstance(cands[0], dict) else []
                raw_txt = ""
                for pt in reversed(parts):
                    if isinstance(pt, dict) and not pt.get("thought") and pt.get("text"):
                        raw_txt = str(pt["text"]).strip()
                        break
                if not raw_txt and parts and isinstance(parts[0], dict):
                    raw_txt = (parts[0].get("text") or "").strip()
                if not raw_txt:
                    continue
                text = raw_txt.replace("\n", "<br/>")
                text = re.sub(r"(【[^】]+】)", r"<strong style='color:#92400e;'>\1</strong>", text)
                mode_tag = f"{model_name}(满血深度思考) 深度复盘" if use_thinking else f"{model_name} 深度复盘"
                return text, mode_tag
        except Exception as e:
            print(f"[Gemini复盘] {model_name} 异常: {type(e).__name__}: {e}")
            continue

    return fallback_text(), "内置量化规则（Gemini暂不可用）"


# ================= 6. 生成 HTML 邮件 =================
def build_email_html(newly_settled: list[dict], all_settled: list[dict]) -> str:
    now_str = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M")
    v2_settled = [r for r in all_settled if (r.get("biz_date") or "") >= V2_START_DATE] if V2_START_DATE else list(all_settled)
    v1_count = len(all_settled) - len(v2_settled)
    eval_settled = v2_settled if v2_settled else all_settled
    cohort_note = (
        f"V2新版起算({V2_START_DATE})：<strong>{len(v2_settled)}</strong> 场（V1历史归档 {v1_count} 场已隔离）"
        if v2_settled
        else f"V2新版起算({V2_START_DATE})：待首批完赛（当前暂沿用全量 {len(all_settled)} 场）"
    )

    overall, tag_stats, odds_stats, league_stats = calc_analytics(eval_settled)
    ai_html, ai_mode = fetch_gemini_review(newly_settled, eval_settled, overall, tag_stats, odds_stats)

    fav_rate = (overall["fav"] / overall["total"] * 100) if overall["total"] else 0.0
    upset_rate = (overall["upset"] / overall["total"] * 100) if overall["total"] else 0.0

    # 1. 最新结算场次明细（无新结算时自动展示最近一期已结算场次）
    display_rows = newly_settled
    if not display_rows and all_settled:
        last_date = max((r.get("biz_date") or "") for r in all_settled)
        display_rows = [r for r in all_settled if (r.get("biz_date") or "") == last_date]

    if newly_settled:
        sec1_title = "1. 最新结算场次明细（预测方向 × 让球方向 × 红黑对照）"
    elif display_rows:
        sec1_title = f"1. 最近一期复盘明细（{display_rows[0].get('biz_date', '')} · 预测方向 × 让球方向 × 红黑对照）"
    else:
        sec1_title = "1. 最新结算场次明细（预测方向 × 让球方向 × 红黑对照）"

    if display_rows:
        detail_rows = []
        for r in display_rows:
            ev = extract_pred_and_eval(r)
            had_txt = f"{r.get('had_h')}/{r.get('had_d')}/{r.get('had_a')}" if r.get("had_h") else "-"
            pm_txt = f"PM:{r.get('pm_top_dir')} {r.get('pm_top_prob')}% (OBI {r.get('pm_top_obi')})" if r.get("pm_top_dir") else ""
            other_parts = [f"赔:{had_txt}"]
            if r.get("asian"):
                other_parts.append(r["asian"])
            if pm_txt:
                other_parts.append(pm_txt)
            if r.get("tags"):
                other_parts.append(f"<span style='color:#b45309;'>{r['tags']}</span>")
            other_html = "<br/>".join(other_parts)

            ai_v = (r.get("ai_verdict") or "").strip()
            border_b = "none" if ai_v else "1px solid #e2e8f0"
            detail_rows.append(f"""
            <tr>
              <td style="padding:6px;border-bottom:{border_b};">
                <div style="font-weight:700;color:#0f172a;">{r.get('home') or ''} vs {r.get('away') or ''}</div>
                <div style="font-size:11px;color:#64748b;">{r.get('match_num') or ''} · {r.get('league') or ''}</div>
              </td>
              <td style="padding:6px;border-bottom:{border_b};text-align:center;font-weight:700;color:#1e3a8a;white-space:nowrap;">{ev['pred_1x2']}</td>
              <td style="padding:6px;border-bottom:{border_b};text-align:center;font-weight:600;color:#7e22ce;white-space:nowrap;">{ev['pred_hc']}</td>
              <td style="padding:6px;border-bottom:{border_b};text-align:center;font-weight:700;color:#0f172a;white-space:nowrap;">{r.get('score') or ''}<br/><span style="font-size:11px;font-weight:400;color:#475569;">{r.get('result') or ''}</span></td>
              <td style="padding:6px;border-bottom:{border_b};text-align:center;">{ev['hit_1x2_html']}</td>
              <td style="padding:6px;border-bottom:{border_b};text-align:center;">{ev['hit_hc_html']}</td>
              <td style="padding:6px;border-bottom:{border_b};font-size:11px;color:#475569;line-height:1.45;">{other_html}</td>
            </tr>""")
            if ai_v:
                ai_v_html = re.sub(r"(【[^】]+】)", r"<strong style='color:#92400e;'>\1</strong>", ai_v.replace("\n", " "))
                detail_rows.append(f"""
                <tr>
                  <td colspan="7" style="padding:5px 8px 8px;border-bottom:1px solid #cbd5e1;background:#fffbeb;font-size:11.5px;color:#78350f;line-height:1.55;">
                    🤖 <strong>赛前终版研判：</strong>{ai_v_html}
                  </td>
                </tr>""")
        detail_html = f"""
        <table style="width:100%;border-collapse:collapse;font-size:12px;margin-top:6px;">
          <tr style="background:#f8fafc;color:#475569;font-size:11.5px;border-bottom:1px solid #cbd5e1;">
            <th style="padding:6px;text-align:left;">对阵 / 期次</th>
            <th style="padding:6px;text-align:center;white-space:nowrap;">赛前预测</th>
            <th style="padding:6px;text-align:center;white-space:nowrap;">让球方向</th>
            <th style="padding:6px;text-align:center;white-space:nowrap;">实际比分</th>
            <th style="padding:6px;text-align:center;white-space:nowrap;">方向命中</th>
            <th style="padding:6px;text-align:center;white-space:nowrap;">让球命中</th>
            <th style="padding:6px;text-align:left;">其他数据（盘口 / PM / 标签）</th>
          </tr>
          {''.join(detail_rows)}
        </table>"""
    else:
        detail_html = "<p style='color:#64748b;font-size:13px;'>暂无已完赛场次记录。</p>"

    # 2. 规则标签胜率 + 均注模拟盈亏 & ROI
    if tag_stats:
        stat_rows = []
        for t, s in sorted(tag_stats.items(), key=lambda x: x[1]["total"], reverse=True):
            is_cold = t.startswith("[冷")
            hit_cnt = s["upset"] if is_cold else s["fav"]
            rate = hit_cnt / s["total"] * 100
            roi = (s["pnl"] / s["staked"] * 100) if s["staked"] > 0 else 0.0
            r_color = "#16a34a" if rate >= 55 else ("#dc2626" if rate < 40 else "#0f172a")
            p_color = "#16a34a" if s["pnl"] > 0 else ("#dc2626" if s["pnl"] < 0 else "#475569")
            stat_rows.append(f"""
            <tr>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{t}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{s['total']} 场</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;">{'冷门命中' if is_cold else '正路命中'}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:700;color:{r_color};">{hit_cnt}/{s['total']} ({rate:.1f}%)</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:700;color:{p_color};">{s['pnl']:+.0f}</td>
              <td style="padding:6px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:700;color:{p_color};">{roi:+.1f}%</td>
            </tr>""")
        stat_html = f"""
        <table style="width:100%;border-collapse:collapse;font-size:12.5px;margin-top:6px;">
          <tr style="background:#f8fafc;color:#475569;font-size:11.5px;">
            <th style="padding:6px;text-align:left;">规则标签</th>
            <th style="padding:6px;text-align:center;">样本</th>
            <th style="padding:6px;text-align:center;">考核指标</th>
            <th style="padding:6px;text-align:center;">历史命中率</th>
            <th style="padding:6px;text-align:right;">均注盈亏(¥)</th>
            <th style="padding:6px;text-align:right;">ROI</th>
          </tr>
          {''.join(stat_rows)}
        </table>
        <div style="font-size:11px;color:#94a3b8;margin-top:4px;">* 模拟盈亏按每场均注 ¥100 计算：[稳] 标签买热门正路，[冷] 标签按非热门两项均摊双选（Dutching）计算。</div>"""
    else:
        stat_html = "<p style='color:#64748b;font-size:13px;'>暂无累计标签统计数据。</p>"

    # 3. 赔率区间 & 联赛冷热分布
    odds_rows = []
    for k, s in odds_stats.items():
        if s["total"] == 0:
            continue
        ur = s["upset"] / s["total"] * 100
        odds_rows.append(f"""
        <tr>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{k}</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;">{s['total']} 场</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#16a34a;">{s['fav']} ({100-ur:.0f}%)</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#dc2626;font-weight:700;">{s['upset']} ({ur:.0f}%)</td>
        </tr>""")

    lg_rows = []
    for lg, s in sorted(league_stats.items(), key=lambda x: x[1]["total"], reverse=True)[:8]:
        ur = s["upset"] / s["total"] * 100
        lg_rows.append(f"""
        <tr>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{lg}</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;">{s['total']} 场</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#16a34a;">{s['fav']}</td>
          <td style="padding:5px 6px;border-bottom:1px solid #e2e8f0;text-align:center;color:#dc2626;font-weight:700;">{s['upset']} ({ur:.0f}%)</td>
        </tr>""")

    return f"""
    <html><body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#eef2f6;padding:14px;">
      <div style="max-width:860px;margin:0 auto;background:#fff;border-radius:10px;padding:18px;border:1px solid #cbd5e1;">
        <div style="background:#0f172a;color:#fff;border-radius:8px;padding:14px 16px;margin-bottom:14px;">
          <div style="font-size:17px;font-weight:700;">📊 绿茵风向标 · 每日量化复盘与诊断</div>
          <div style="font-size:12px;color:#cbd5e1;margin-top:4px;line-height:1.6;">
            复盘时间：{now_str} &nbsp;|&nbsp; 本次新结算：<strong>{len(newly_settled)}</strong> 场 &nbsp;|&nbsp; 引擎：{ai_mode}<br/>
            统计口径：{cohort_note}
          </div>
          <table style="width:100%;border-collapse:separate;border-spacing:6px 0;margin-top:10px;">
            <tr>
              <td style="background:#1e293b;border-radius:6px;padding:6px;text-align:center;"><div style="font-size:11px;color:#94a3b8;">有效样本</div><div style="font-size:15px;font-weight:700;">{overall['total']} 场</div></td>
              <td style="background:#1e293b;border-radius:6px;padding:6px;text-align:center;"><div style="font-size:11px;color:#94a3b8;">正路打出</div><div style="font-size:15px;font-weight:700;color:#4ade80;">{overall['fav']} 场 ({fav_rate:.1f}%)</div></td>
              <td style="background:#1e293b;border-radius:6px;padding:6px;text-align:center;"><div style="font-size:11px;color:#94a3b8;">冷门打出</div><div style="font-size:15px;font-weight:700;color:#f87171;">{overall['upset']} 场 ({upset_rate:.1f}%)</div></td>
            </tr>
          </table>
        </div>

        <div style="background:#fffbeb;border:1px solid #fde68a;border-left:4px solid #f59e0b;border-radius:6px;padding:10px 12px;margin-bottom:16px;font-size:12.5px;color:#78350f;line-height:1.7;">
          <div style="font-weight:700;color:#92400e;margin-bottom:4px;">🤖 量化复盘诊断</div>
          {ai_html}
        </div>
        {build_evaluation_html(evaluate_settled_records(eval_settled))}

        <h3 style="margin:14px 0 6px;color:#1e3a8a;font-size:14px;">{sec1_title}</h3>
        {detail_html}

        <h3 style="margin:18px 0 6px;color:#1e3a8a;font-size:14px;">2. 规则标签胜率 & 均注模拟盈亏（满 30 场可正式采信）</h3>
        {stat_html}

        <h3 style="margin:18px 0 6px;color:#1e3a8a;font-size:14px;">3. 赔率区间 & 主要联赛冷热拆解</h3>
        <table style="width:100%;border-collapse:collapse;">
          <tr>
            <td style="width:50%;vertical-align:top;padding-right:8px;">
              <table style="width:100%;border-collapse:collapse;font-size:12px;border:1px solid #e2e8f0;">
                <tr style="background:#f8fafc;color:#475569;"><th style="padding:5px;text-align:left;">热门赔率区间</th><th style="padding:5px;">样本</th><th style="padding:5px;">正路</th><th style="padding:5px;">冷门率</th></tr>
                {''.join(odds_rows) or '<tr><td colspan="4" style="padding:6px;text-align:center;color:#94a3b8;">暂无数据</td></tr>'}
              </table>
            </td>
            <td style="width:50%;vertical-align:top;padding-left:8px;">
              <table style="width:100%;border-collapse:collapse;font-size:12px;border:1px solid #e2e8f0;">
                <tr style="background:#f8fafc;color:#475569;"><th style="padding:5px;text-align:left;">主要联赛(Top8)</th><th style="padding:5px;">样本</th><th style="padding:5px;">正路</th><th style="padding:5px;">冷门率</th></tr>
                {''.join(lg_rows) or '<tr><td colspan="4" style="padding:6px;text-align:center;color:#94a3b8;">暂无数据</td></tr>'}
              </table>
            </td>
          </tr>
        </table>
      </div>
    </body></html>"""


def main():
    newly_settled, all_settled = settle_records()
    settle_sheet_strategies(all_settled)
    html = build_email_html(newly_settled, all_settled)
    today_str = datetime.now(BJ_TZ).strftime("%m-%d")
    subject = f"【绿茵风向标】赛果复盘日报 ({today_str} | 新结算{len(newly_settled)}场 / 累计{len(all_settled)}场)"

    msg = MIMEText(html, "html", "utf-8")
    msg["From"] = formataddr((str(Header("绿茵风向标", "utf-8")), SENDER_EMAIL))
    msg["To"] = RECEIVER_EMAIL
    msg["Subject"] = Header(subject, "utf-8")

    last_smtp_err = None
    for attempt in range(2):
        try:
            with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=20) as server:
                server.login(SENDER_EMAIL, SENDER_AUTH_CODE)
                server.sendmail(SENDER_EMAIL, [RECEIVER_EMAIL], msg.as_string())
            last_smtp_err = None
            break
        except Exception as e:
            last_smtp_err = e
            if attempt == 0:
                time.sleep(2)
    if last_smtp_err is not None:
        raise last_smtp_err

    print(f"复盘邮件发送成功 | 新结算 {len(newly_settled)} 场，累计 {len(all_settled)} 场")


if __name__ == "__main__":
    main()
