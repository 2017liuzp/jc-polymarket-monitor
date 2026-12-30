import calendar
import csv
import audit_records as audit
import market_v4 as market
import anchor_tracks
import quality_v60 as quality
import verdict_v61 as verdicts
import market_audit_v62 as market_audit
import backup_odds
from modeling.devig import parse_asian_line_str
import html as html_lib
import json
import os
import re
import smtplib
import time
import unicodedata
from datetime import datetime, timezone, timedelta
from email.header import Header
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from urllib.parse import quote
import requests
from nowscore_client import fetch_nowscore_odds_summary
import kalshi_client
from gsheets_manager import validate_and_build_strategies, upsert_strategies_to_sheet
from bfindex_csv_parser import (
    load_latest_bfindex_data,
    load_latest_bfindex_big_trades,
    match_big_trades_for_match,
    annotate_big_trades_delta, recent_trade_window, window_html,
    build_bfindex_html,
    build_bfindex_ai_brief,
    summarize_ou_big_trades,
    summarize_ah_big_trades,
    analyze_ou_trajectory,
    extract_bfindex_snapshot,
    compute_bfindex_changes,
    load_latest_bfindex_bookmakers,
    match_bf_bookmakers_for_match,
    summarize_bf_bookmakers,
    format_bf_bm_asian,
)
try:
    from modeling.monitor_adapter import (
        run_prematch_quant,
        build_quant_html,
        build_quant_ai_brief,
        build_quant_fallback_strategies,
    )
except Exception:
    run_prematch_quant = lambda *a, **kw: None
    build_quant_html = lambda *a, **kw: ""
    build_quant_ai_brief = lambda *a, **kw: None
    build_quant_fallback_strategies = lambda *a, **kw: {}
try:
    from web_dashboard import generate_dashboard_html
except Exception:
    generate_dashboard_html = None


CN_TEAM_ALIASES = {
    "莱红牛": "莱比锡", "巴萨": "巴塞罗那", "拜仁": "拜仁慕尼黑",
    "多特": "多特蒙德", "国米": "国际米兰", "尤文": "尤文图斯",
    "巴黎圣曼": "巴黎圣日耳曼", "马竞": "马德里竞技", "皇马": "皇家马德里",
    "维拉": "阿斯顿维拉", "纽卡": "纽卡斯尔", "热刺": "托特纳姆热刺",
    "狼队": "伍尔弗汉普顿", "诺丁汉": "诺丁汉森林", "布伦特": "布伦特福德",
    "葡体": "葡萄牙体育", "米堡": "米德尔斯堡", "谢菲联": "谢菲尔德联",
    "马姆洛迪": "马梅洛迪", "马姆洛迪日落": "马梅洛迪日落", "维迪斯": "维特斯",
    "艾禾斯堡": "埃沃斯堡", "埃尔弗斯贝格": "埃沃斯堡", "艾尔弗斯贝格": "埃沃斯堡", "埃弗斯堡": "埃沃斯堡",
    "加的夫城": "卡迪夫城", "加的夫": "卡迪夫城", "里斯本": "葡萄牙体育",
    "雷克斯": "雷克瑟姆", "朴次茅斯": "朴茨茅斯",
}


def _cn_team_match(a: str, b: str) -> bool:
    """支持全称包含、别名映射、以及中文简称有序子序列匹配（如 巴黎圣曼 ∈ 巴黎圣日耳曼）"""
    if not a or not b:
        return False
    a, b = CN_TEAM_ALIASES.get(a, a), CN_TEAM_ALIASES.get(b, b)
    if a in b or b in a:
        return True
    short, long_s = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 2:
        it = iter(long_s)
        if all(ch in it for ch in short):
            return True
    return False


def nowscore_pair(home,away,rows):
    # Rank exact senior team pairs first. Never borrow prices from reserves or youth teams.
    aliases = {"拜仁慕尼黑":"拜仁","拜仁慕尼黑队":"拜仁","拜仁慕尼黑足球俱乐部":"拜仁",
               "云达不莱梅":"不来梅","云达不来梅":"不来梅","不莱梅":"不来梅",
               "雲達不萊梅":"不来梅","拜仁慕尼黑(德甲)":"拜仁","圖盧茲":"图卢兹","尼絲":"尼斯"}
    def norm(name):
        raw = re.sub(r"\s+","",str(name or ""))
        raw = re.sub(r"^\[\d+\]|\[\d+\]$","",raw)
        return aliases.get(raw,raw)
    def kind(name):
        return re.findall(r"女|青年|后备|預備|预备|二队|二隊|U-?\d+|II$|B队",name.upper())
    h,a = norm(home),norm(away)
    exact, fuzzy = [],[]
    for row in rows:
        rh,ra = norm(row.get("home")),norm(row.get("away"))
        if not all((h,a,rh,ra)):
            continue
        if (h,a)==(rh,ra):
            exact.append(row)
        elif kind(h)==kind(rh) and kind(a)==kind(ra) and _cn_team_match(h,rh) and _cn_team_match(a,ra):
            fuzzy.append(row)
    hits = exact or fuzzy
    return (hits[0],"") if len(hits)==1 else (None,"多场匹配待核" if hits else "无匹配对阵")


def match_nowscore_odds(home_name: str, away_name: str, nowscore_rows: list) -> dict:
    """按主客队名模糊匹配捷报欧赔和亚指"""
    h = (home_name or "").strip()
    a = (away_name or "").strip()
    if not h or not a or not nowscore_rows:
        return {"euro_text": "", "asian_text": ""}
    row,_ = nowscore_pair(h,a,nowscore_rows)
    return {key:((row or {}).get(key) or "") if (row or {}).get(key) not in ("无","未匹配") else ""
            for key in ("euro_text","asian_text")}



def nowscore_gaps(items, rows):
    gaps = []
    for item in items:
        jc = item["jc"]
        if jc.get("ns_euro") or jc.get("ns_asian"):
            continue
        _,reason = nowscore_pair(jc["home"],jc["away"],rows)
        gaps.append(str(jc["match_num"])+(reason or "匹配行缺盘口"))
    return " · "+html_lib.escape("、".join(gaps)) if gaps else ""


ASIAN_LINE_MAP = {
    "平手": 0.0, "平/半": 0.25, "平半": 0.25, "半球": 0.5, "半/一": 0.75, "半一": 0.75,
    "一球": 1.0, "一/球半": 1.25, "球半": 1.5, "球半/两": 1.75, "两球": 2.0, "两/两球半": 2.25, "两球半": 2.5,
}


def _parse_cn_handicap(s: str) -> float | None:
    if not s:
        return None
    neg = "受" in s
    clean = s.replace("受", "").replace("让", "").strip()
    for k, v in sorted(ASIAN_LINE_MAP.items(), key=lambda x: -len(x[0])):
        if k in clean:
            return -v if neg else v
    hc_part = clean.split("|", 1)[0]
    m_cmp = re.search(r"([+-]?)(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", hc_part)
    if m_cmp:
        sign = -1.0 if (neg or m_cmp.group(1) == "-") else 1.0
        return sign * (float(m_cmp.group(2)) + float(m_cmp.group(3))) / 2.0
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", hc_part)
    if not m:
        return None
    val = float(m.group(1))
    return -abs(val) if neg else val


def analyze_asian_lean(ns_asian: str, intl_asian: str) -> dict:
    """解析捷报初->即亚指或国际亚指，输出上下盘倾向"""
    if ns_asian and ("→" in ns_asian or "->" in ns_asian):
        parts = re.split(r"→|->", ns_asian, maxsplit=1)
        p0, p1 = parts[0], parts[1]
        l0, l1 = _parse_cn_handicap(p0), _parse_cn_handicap(p1)
        p0_w, p1_w = p0.split("[", 1)[0], p1.split("[", 1)[0]
        if "|" in p0_w:
            p0_w = p0_w.split("|", 1)[1]
        if "|" in p1_w:
            p1_w = p1_w.split("|", 1)[1]
        w0 = [float(x) for x in re.findall(r"\b(0\.\d{2}|1\.\d{2})\b", p0_w)]
        w1 = [float(x) for x in re.findall(r"\b(0\.\d{2}|1\.\d{2})\b", p1_w)]
        if l0 is not None and l1 is not None:
            # _parse_cn_handicap uses home-perspective give-positive (>0 home gives, <0 away gives, 0 pick'em).
            if l0 * l1 < 0:
                if l1 > 0:
                    return {"lean": "上盘", "side": "home", "label": "利好主队(转盘升盘)", "detail": f"盘口反转 客让{abs(l0):g}→主让{abs(l1):g}"}
                return {"lean": "上盘", "side": "away", "label": "利好客队(转盘升盘)", "detail": f"盘口反转 主让{abs(l0):g}→客让{abs(l1):g}"}
            if l1 == 0:
                if l0 > 0:
                    return {"lean": "客队", "side": "away", "label": "利好客队(退至平手)", "detail": f"主让{abs(l0):g}退至平手盘"}
                if l0 < 0:
                    return {"lean": "主队", "side": "home", "label": "利好主队(退至平手)", "detail": f"客让{abs(l0):g}退至平手盘"}
                if w0 and w1:
                    dw = w1[0] - w0[0]
                    if dw <= -0.05:
                        return {"lean": "主队", "side": "home", "label": "利好主队(平手降水)", "detail": f"平手盘 主队水位下降 {w0[0]:.2f}→{w1[0]:.2f}"}
                    if dw >= 0.05:
                        return {"lean": "客队", "side": "away", "label": "利好客队(平手升水)", "detail": f"平手盘 主队水位抬升 {w0[0]:.2f}→{w1[0]:.2f}"}
                return {"lean": "平稳", "label": "盘口平稳", "detail": "平手盘 水位无显著异动"}
            upper = "主队(上盘)" if l1 > 0 else "客队(上盘)"
            diff_l = abs(l1) - abs(l0)
            if diff_l >= 0.25:
                return {"lean": "上盘", "label": "利好上盘(升盘)", "detail": f"{upper} 盘口加深 {abs(l0)}→{abs(l1)}"}
            if diff_l <= -0.25:
                return {"lean": "下盘", "label": "防下盘(退盘)", "detail": f"{upper} 盘口退浅 {abs(l0)}→{abs(l1)}"}
            if w0 and w1:
                idx = 0 if l1 > 0 else -1
                dw = w1[idx] - w0[idx]
                if dw <= -0.05:
                    return {"lean": "上盘", "label": "利好上盘(降水)", "detail": f"{upper} 水位下降 {w0[idx]:.2f}→{w1[idx]:.2f}"}
                if dw >= 0.05:
                    return {"lean": "下盘", "label": "防下盘(升水)", "detail": f"{upper} 水位抬升 {w0[idx]:.2f}→{w1[idx]:.2f}"}
            return {"lean": "平稳", "label": "盘口平稳", "detail": f"{upper} 盘口与水位无显著异动"}
    if intl_asian:
        m = re.search(r"主\(([+-]?\d+(?:\.\d+)?)\)\s*([\d.]+)\s*\|\s*客\s*([\d.]+)", intl_asian)
        if m:
            pt, h_o, a_o = float(m.group(1)), float(m.group(2)), float(m.group(3))
            if pt < 0:
                lean = "上盘" if h_o <= 1.85 else ("下盘" if h_o >= 2.05 else "平稳")
                lbl = "利好上盘(低水)" if lean == "上盘" else ("防下盘(高水)" if lean == "下盘" else "盘口平稳")
                return {"lean": lean, "label": lbl, "detail": f"主让({pt:g}) 欧水 {h_o:.2f}/{a_o:.2f}"}
            if pt > 0:
                lean = "上盘" if a_o <= 1.85 else ("下盘" if a_o >= 2.05 else "平稳")
                lbl = "利好上盘(低水)" if lean == "上盘" else ("防下盘(高水)" if lean == "下盘" else "盘口平稳")
                return {"lean": lean, "label": lbl, "detail": f"客让(-{pt:g}) 欧水 {a_o:.2f}/{h_o:.2f}"}
            if h_o <= 1.85:
                return {"lean": "主队", "side": "home", "label": "利好主队(平手低水)", "detail": f"平手(0) 欧水 {h_o:.2f}/{a_o:.2f}"}
            if a_o <= 1.85:
                return {"lean": "客队", "side": "away", "label": "利好客队(平手低水)", "detail": f"平手(0) 欧水 {h_o:.2f}/{a_o:.2f}"}
            return {"lean": "平稳", "label": "盘口平稳", "detail": f"平手(0) 欧水 {h_o:.2f}/{a_o:.2f}"}
    return {"lean": "", "label": "", "detail": ""}


# ================= 基础配置 =================
SENDER_EMAIL = os.getenv("QQ_EMAIL", "")
SENDER_AUTH_CODE = os.getenv("QQ_AUTH_CODE", "")
RECEIVER_EMAIL = os.getenv("TO_EMAIL") or SENDER_EMAIL
from ai_channels import Channels
import ai_cost
from collector import window
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "").strip()
PROXY_500_URL = os.getenv("PROXY_500_URL", "").strip()

BJ_TZ = timezone(timedelta(hours=8))
SNAPSHOT_FILE = "history_snapshot.json"
RECORDS_FILE = "records.csv"
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
ODDS_CACHE_HOURS = max(1, int(os.getenv("ODDS_CACHE_HOURS", "1")))
MAX_SPREAD_LINE = 2.5
STRATEGY_WINDOW_HOURS = float(os.getenv("STRATEGY_WINDOW_HOURS", "6.5"))

CSV_FIELDS = [
    "biz_date", "match_num", "league", "home", "away", "kickoff",
    "had_h", "had_d", "had_a", "euro_h", "euro_d", "euro_a", "asian",
    "pm_vol", "pm_top_dir", "pm_top_prob", "pm_top_obi",
    "tags", "ai_verdict", "score", "result", "favorite_hit", "upset_hit", "status",
    "model_h", "model_d", "model_a", "upset_score", "signal_side", "signal_entry_odds",
]

JC_URLS = {
    "main": "https://trade.500.com/jczq/",
    "jqs": "https://trade.500.com/jczq/index.php?playid=270",
    "bf": "https://trade.500.com/jczq/index.php?playid=271",
}
SPORTTERY_MATCH_URL = "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry?poolCode=had,hhad,ttg,crs&channel=c"
SPORTTERY_RATE_URL = "https://webapi.sporttery.cn/gateway/jc/common/getSupportRateV1.qry?matchIds={ids}&poolCode=had,hhad&sportType=1"
GAMMA_EVENTS_URL = "https://gamma-api.polymarket.com/events"
GAMMA_SEARCH_URL = "https://gamma-api.polymarket.com/public-search"
CLOB_BOOK_URL = "https://clob.polymarket.com/book"
ARBWORLD_MONEYWAY_URL = "https://arbworld.net/moneyway/football/1x2"

HEADERS_500 = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://trade.500.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

LEAGUE_TO_ODDS_API = {
    "英超": "soccer_epl", "英冠": "soccer_efl_champ",
    "英甲": "soccer_england_league1", "英乙": "soccer_england_league2",
    "英足总杯": "soccer_fa_cup", "足总杯": "soccer_fa_cup", "英联杯": "soccer_efl_cup",
    "西甲": "soccer_spain_la_liga", "西乙": "soccer_spain_segunda_division",
    "德甲": "soccer_germany_bundesliga", "德乙": "soccer_germany_bundesliga2",
    "意甲": "soccer_italy_serie_a", "意乙": "soccer_italy_serie_b",
    "法国杯": "soccer_france_coupe_de_france",
    "法甲": "soccer_france_ligue_one", "法乙": "soccer_france_ligue_two",
    "荷甲": "soccer_netherlands_eredivisie", "葡超": "soccer_portugal_primeira_liga",
    "苏超": "soccer_spl", "土超": "soccer_turkey_super_league",
    "比甲": "soccer_belgium_first_div", "瑞士超": "soccer_switzerland_superleague",
    "奥甲": "soccer_austria_bundesliga", "丹超": "soccer_denmark_superliga",
    "希超": "soccer_greece_super_league", "波兰超": "soccer_poland_ekstraklasa",
    "挪超": "soccer_norway_eliteserien", "瑞超": "soccer_sweden_allsvenskan",
    "日职": "soccer_japan_j_league", "J联赛": "soccer_japan_j_league",
    "韩职": "soccer_korea_kleague1", "澳超": "soccer_australia_aleague",
    "美职": "soccer_usa_mls", "美职足": "soccer_usa_mls", "巴甲": "soccer_brazil_campeonato", "墨超": "soccer_mexico_ligamx",
    "欧冠": "soccer_uefa_champs_league", "欧联": "soccer_uefa_europa_league", "欧罗巴": "soccer_uefa_europa_league",
    "欧协联": "soccer_uefa_europa_conference_league", "欧会杯": "soccer_uefa_europa_conference_league",
    "解放者杯": "soccer_conmebol_copa_libertadores", "南球杯": "soccer_conmebol_copa_sudamericana",
}

BF_CODE_MAP = {
    "10": "1:0", "20": "2:0", "21": "2:1", "30": "3:0", "31": "3:1", "32": "3:2",
    "40": "4:0", "41": "4:1", "42": "4:2", "50": "5:0", "51": "5:1", "52": "5:2", "90": "胜其它",
    "00": "0:0", "11": "1:1", "22": "2:2", "33": "3:3", "99": "平其它",
    "01": "0:1", "02": "0:2", "12": "1:2", "03": "0:3", "13": "1:3", "23": "2:3",
    "04": "0:4", "14": "1:4", "24": "2:4", "05": "0:5", "15": "1:5", "25": "2:5", "09": "负其它",
}

TEAM_NAME_MAP = {
    # 英超 / 英冠 / 英甲
    "阿森纳": "arsenal", "利物浦": "liverpool", "曼城": "manchester city", "曼彻斯特城": "manchester city",
    "曼联": "manchester united", "曼彻斯特联": "manchester united", "切尔西": "chelsea",
    "热刺": "tottenham", "托特纳姆热刺": "tottenham",
    "纽卡斯尔": "newcastle", "纽卡斯尔联": "newcastle", "纽卡": "newcastle",
    "阿斯顿维拉": "aston villa", "维拉": "aston villa",
    "国际米兰": "inter", "弗洛西诺": "frosinone", "弗洛西诺内": "frosinone", "勒芒": "le mans",
    "布莱顿": "brighton", "西汉姆联": "west ham", "西汉姆": "west ham",
    "谢菲联": "sheffield united", "谢菲尔德": "sheffield united", "谢菲尔德联": "sheffield united", "谢周三": "sheffield wednesday",
    "富勒姆": "fulham", "布伦特福德": "brentford", "布伦特": "brentford",
    "水晶宫": "crystal palace", "埃弗顿": "everton", "狼队": "wolves", "伍尔弗汉普顿": "wolves",
    "伯恩茅斯": "bournemouth", "诺丁汉森林": "nottingham forest", "诺丁汉": "nottingham forest",
    "莱斯特城": "leicester", "莱斯特": "leicester", "南安普顿": "southampton", "南安普敦": "southampton",
    "利兹联": "leeds", "伊普斯": "ipswich", "伊普斯维奇": "ipswich",
    "考文垂": "coventry", "赫尔城": "hull", "桑德兰": "sunderland",
    "伯恩利": "burnley", "卢顿": "luton", "米德尔斯": "middlesbrough", "米德尔斯堡": "middlesbrough", "米堡": "middlesbrough",
    "西布朗": "west brom", "诺维奇": "norwich", "沃特福德": "watford",
    "布里斯托": "bristol city", "布里斯托城": "bristol city", "布里斯托尔": "bristol city",
    "斯旺西": "swansea", "米尔沃尔": "millwall",
    "普雷斯顿": "preston", "布莱克本": "blackburn", "斯托克城": "stoke",
    "女王公园": "qpr", "女王巡游": "qpr", "女王公园巡游者": "qpr", "德比郡": "derby", "牛津联": "oxford",
    "朴茨茅斯": "portsmouth", "朴次茅斯": "portsmouth", "卡迪夫城": "cardiff", "加的夫城": "cardiff", "加的夫": "cardiff", "普利茅斯": "plymouth",
    "伯明翰": "birmingham", "雷克瑟姆": "wrexham", "雷克斯": "wrexham", "查尔顿": "charlton",
    "博尔顿": "bolton", "林肯城": "lincoln", "罗瑟汉姆": "rotherham", "维冈": "wigan",
    "布莱克浦": "blackpool", "哈德斯菲": "huddersfield", "雷丁": "reading", "巴恩斯利": "barnsley", "彼得堡联": "peterborough",
    # 西甲 / 西乙
    "皇马": "real madrid", "皇家马德里": "real madrid", "巴萨": "barcelona", "巴塞罗那": "barcelona",
    "马竞": "atletico madrid", "马德里竞技": "atletico madrid",
    "阿拉维斯": "alaves", "西班牙人": "espanyol", "毕尔巴鄂": "athletic",
    "皇家社会": "real sociedad", "比利亚雷亚尔": "villarreal", "比利亚雷": "villarreal",
    "贝蒂斯": "betis", "塞维利亚": "sevilla", "瓦伦西亚": "valencia", "巴伦西亚": "valencia",
    "赫罗纳": "girona", "塞尔塔": "celta", "奥萨苏纳": "osasuna",
    "马洛卡": "mallorca", "赫塔费": "getafe", "巴列卡诺": "rayo vallecano",
    "拉斯帕尔": "las palmas", "莱加内斯": "leganes", "巴拉多利": "valladolid",
    "莱万特": "levante", "埃尔切": "elche", "奥维耶多": "oviedo",
    "桑坦德竞技": "racing santander", "桑坦德": "racing santander", "拉科": "deportivo", "拉科鲁尼亚": "deportivo",
    "阿尔梅里": "almeria", "格拉纳达": "granada", "加的斯": "cadiz",
    "希洪竞技": "sporting gijon", "萨拉戈萨": "zaragoza", "马拉加": "malaga",
    # 德甲 / 德乙
    "拜仁": "bayern", "拜仁慕尼黑": "bayern", "帕德博恩": "paderborn", "多特蒙德": "dortmund", "多特": "dortmund",
    "勒沃库森": "leverkusen", "莱比锡": "leipzig", "莱比锡红牛": "leipzig", "莱红牛": "leipzig",
    "法兰克福": "frankfurt", "斯图加特": "stuttgart", "比勒菲尔德": "bielefeld",
    "比勒费": "bielefeld", "德累斯顿": "dresden", "弗赖堡": "freiburg",
    "沃尔夫斯堡": "wolfsburg", "沃尔夫斯": "wolfsburg", "门兴": "monchengladbach",
    "美因茨": "mainz", "奥格斯堡": "augsburg", "科隆": "koln",
    "霍芬海姆": "hoffenheim", "不来梅": "werder bremen", "柏林联合": "union berlin",
    "海登海姆": "heidenheim", "圣保利": "st. pauli", "波鸿": "bochum",
    "基尔": "holstein kiel", "汉堡": "hamburger", "沙尔克": "schalke", "沙尔克04": "schalke",
    "埃沃斯堡": "elversberg",
    "柏林赫塔": "hertha", "汉诺威": "hannover", "杜塞尔多": "dusseldorf", "杜塞尔多夫": "dusseldorf",
    "凯泽斯劳": "kaiserslautern", "凯泽斯劳滕": "kaiserslautern",
    "卡尔斯鲁": "karlsruher", "卡尔斯鲁厄": "karlsruher", "纽伦堡": "nurnberg",
    "马格德堡": "magdeburg", "达姆施塔": "darmstadt", "达姆施塔特": "darmstadt", "菲尔特": "furth",
    # 意甲 / 意乙
    "国米": "inter", "AC米兰": "ac milan", "尤文": "juventus", "尤文图斯": "juventus", "那不勒斯": "napoli",
    "罗马": "roma", "博洛尼亚": "bologna", "拉齐奥": "lazio", "亚特兰大": "atalanta",
    "佛罗伦萨": "fiorentina", "都灵": "torino", "乌迪内斯": "udinese",
    "热那亚": "genoa", "卡利亚里": "cagliari", "帕尔马": "parma",
    "维罗纳": "verona", "莱切": "lecce", "恩波利": "empoli",
    "威尼斯": "venezia", "蒙扎": "monza", "科莫": "como",
    "萨索洛": "sassuolo", "比萨": "pisa", "斯佩齐亚": "spezia",
    "克雷莫纳": "cremonese", "巴勒莫": "palermo", "桑普多利": "sampdoria", "桑普多利亚": "sampdoria",
    # 法甲 / 法乙
    "巴黎": "paris", "巴黎圣曼": "paris", "巴黎圣日耳曼": "paris", "图卢兹": "toulouse",
    "马赛": "marseille", "摩纳哥": "monaco", "里尔": "lille", "里昂": "lyon", "尼斯": "nice",
    "朗斯": "lens", "雷恩": "rennes", "斯特拉斯": "strasbourg", "斯特拉斯堡": "strasbourg", "布雷斯特": "brest",
    "南特": "nantes", "兰斯": "reims", "欧塞尔": "auxerre", "昂热": "angers",
    "勒阿弗尔": "le havre", "圣埃蒂安": "saint-etienne", "蒙彼利埃": "montpellier",
    "洛里昂": "lorient", "梅斯": "metz", "巴黎FC": "paris fc", "特鲁瓦": "troyes", "罗德兹": "rodez",
    # 荷甲 / 葡超 / 欧战高频球队 / 挪超 / 瑞超 / 巴甲
    "阿贾克斯": "ajax", "埃因霍温": "psv", "费耶诺德": "feyenoord",
    "阿尔克马": "az alkmaar", "阿尔克马尔": "az alkmaar", "特温特": "twente", "乌德勒支": "utrecht",
    "SBV精英": "excelsior", "精英队": "excelsior", "鹿特丹精英": "excelsior",
    "奈梅亨": "nec", "海伦芬": "heerenveen", "前进之鹰": "go ahead",
    "鹿特丹斯": "sparta rotterdam", "鹿特丹斯巴达": "sparta rotterdam",
    "布雷达": "nac breda", "福图纳": "fortuna sittard",
    "兹沃勒": "zwolle", "赫拉克勒": "heracles", "威廉二世": "willem ii",
    "特尔斯达": "telstar", "格罗宁根": "groningen", "奥斯": "oss", "阿尔梅勒": "almere", "坎布尔": "cambuur",
    "本菲卡": "benfica", "波尔图": "porto", "葡萄牙体育": "sporting", "葡体": "sporting", "里斯本": "sporting",
    "布拉加": "braga", "吉马良斯": "guimaraes", "圣克拉拉": "santa clara",
    "法马利康": "famalicao", "莫雷伦斯": "moreirense", "摩雷伦斯": "moreirense", "里奥阿维": "rio ave",
    "卡萨皮亚": "casa pia", "埃斯托里": "estoril", "埃斯托里尔": "estoril", "葡国民": "nacional", "国民队": "nacional",
    "吉尔维森": "gil vicente", "吉维森特": "gil vicente", "吉尔维森特": "gil vicente",
    "阿罗卡": "arouca", "博阿维斯": "boavista", "博阿维斯塔": "boavista",
    "马德拉": "nacional", "阿马多拉": "amadora", "阿尔维卡": "alverca",
    "莫尔德": "molde", "维京": "viking", "博德闪耀": "bodo/glimt", "布兰": "brann", "罗森博格": "rosenborg", "奥勒松": "aalesund",
    "帕梅拉斯": "palmeiras", "格雷米奥": "gremio", "托卢卡": "toluca", "马姆洛迪": "mamelodi sundowns", "马姆洛迪日落": "mamelodi sundowns", "马梅洛迪": "mamelodi sundowns",
    "维迪斯": "vitesse", "维特斯": "vitesse",
    "弗拉门戈": "flamengo", "博塔弗戈": "botafogo", "河床": "river plate", "博卡青年": "boca juniors",
    "墨西哥美洲": "club america", "美洲队": "club america", "蓝十字": "cruz azul", "蒙特雷": "monterrey", "帕丘卡": "pachuca",
    # 欧冠 / 欧联 / 欧协联高频球队
    "萨巴赫": "sabah", "布鲁日": "club brugge", "斯拉维亚": "slavia prague", "布拉格斯拉维亚": "slavia prague",
    "雅典AEK": "aek athens", "加拉塔萨": "galatasaray", "加拉塔萨雷": "galatasaray",
    "费内巴切": "fenerbahce", "贝西克塔": "besiktas", "贝西克塔斯": "besiktas",
    "奥林匹亚": "olympiacos", "奥林匹亚科斯": "olympiacos", "帕纳辛纳": "panathinaikos", "塞萨洛尼": "paok", "PAOK": "paok",
    "凯尔特人": "celtic", "流浪者": "rangers", "格拉斯哥流浪者": "rangers",
    "矿工": "shakhtar", "顿矿工": "shakhtar", "顿涅茨克": "shakhtar", "顿涅茨克矿工": "shakhtar",
    "斯洛万": "slovan bratislava", "布拉迪斯": "slovan bratislava", "布拉迪斯拉发": "slovan bratislava",
    "林茨": "lask", "LASK林茨": "lask", "萨尔茨堡": "salzburg", "萨茨堡": "salzburg",
    "格拉茨": "sturm graz", "格拉茨风": "sturm graz", "格拉茨风暴": "sturm graz", "格风暴": "sturm graz",
    "年轻男孩": "young boys", "年轻人": "young boys", "伯尔尼": "young boys", "巴塞尔": "basel",
    "布拉格斯": "sparta prague", "布拉格斯巴达": "sparta prague", "比尔森": "viktoria plzen", "比尔森胜利": "viktoria plzen",
    "费伦茨瓦": "ferencvaros", "费伦茨瓦罗斯": "ferencvaros", "卡拉巴赫": "qarabag", "卢多戈雷": "ludogorets",
    "安德莱赫": "anderlecht", "安德莱赫特": "anderlecht", "安德莱": "anderlecht", "根特": "gent", "亨克": "genk",
    "圣吉罗斯": "union saint gilloise", "圣吉联": "union saint gilloise", "圣吉联合": "union saint gilloise",
    "比亚韦": "jagiellonia", "比亚韦斯": "jagiellonia", "比亚韦斯托克": "jagiellonia",
    "中日德兰": "midtjylland", "哥本哈根": "copenhagen", "马尔默": "malmo", "佐加顿斯": "djurgarden",
    "贝尔格莱": "red star", "红星": "red star", "贝尔格莱德红星": "red star",
    "萨格勒布": "dinamo zagreb", "萨格勒布迪纳摩": "dinamo zagreb",
    "华沙莱吉": "legia warsaw", "波兹南": "lech poznan",
    # 日职 / 日乙 / 韩职 / 澳超
    "东京FC": "tokyo", "川崎前锋": "kawasaki", "浦和红钻": "urawa",
    "名古屋鲸": "nagoya", "大阪樱花": "cerezo osaka", "水户蜀葵": "mito hollyhock",
    "札幌冈萨": "sapporo", "新泻天鹅": "niigata", "新潟天鹅": "niigata",
    "鹿岛鹿角": "kashima", "横滨水手": "yokohama", "广岛三箭": "sanfrecce",
    "神户胜利": "vissel kobe", "大阪钢巴": "gamba osaka", "福冈黄蜂": "avispa fukuoka",
    "町田泽维": "machida zelvia", "柏太阳神": "kashiwa reysol", "京都不死": "kyoto sanga",
    "湘南海洋": "shonan", "东京绿茵": "tokyo verdy", "清水鼓动": "shimizu",
    "横滨FC": "yokohama fc", "冈山绿雉": "fagiano okayama",
    "西悉尼": "western sydney", "珀斯光荣": "perth glory", "珀斯": "perth glory",
    "墨尔本城": "melbourne city", "墨尔本胜": "melbourne victory", "墨胜利": "melbourne victory",
    "悉尼FC": "sydney fc", "中央海岸": "central coast", "布里斯班": "brisbane roar", "纽喷气机": "newcastle jets", "纽卡斯尔喷气机": "newcastle jets",
    "阿德莱德": "adelaide united", "惠灵顿": "wellington phoenix", "奥克兰FC": "auckland fc",
    "麦克阿瑟": "macarthur", "纽卡喷气": "newcastle jets", "西部联": "western united",
    "全北现代": "jeonbuk", "仁川联": "incheon", "蔚山现代": "ulsan", "蔚山HD": "ulsan",
    "浦项制铁": "pohang", "首尔FC": "seoul", "江原FC": "gangwon", "大邱FC": "daegu",
    "光州FC": "gwangju", "济州联": "jeju", "水原FC": "suwon fc", "大田市民": "daejeon",
    "金泉尚武": "gimcheon",
}

JQS_LABELS = ["0球", "1球", "2球", "3球", "4球", "5球", "6球", "7+球"]


# ================= 工具函数 & 历史快照 =================
_LATIN_TRANS = str.maketrans({"ø": "o", "Ø": "o", "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ß": "ss", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe"})


def strip_accents(text: str) -> str:
    s = str(text or "").translate(_LATIN_TRANS)
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def _norm_en_text(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", strip_accents(text)).split())


def clean_html_text(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).replace("&nbsp;", " ").strip()


def parse_num(s: str) -> float:
    s = str(s).replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except Exception:
        return 0.0


def norm_probs(odds: list | None) -> list | None:
    if not odds or len(odds) < 3 or any(o is None or o <= 0 for o in odds[:3]):
        return None
    inv = [1.0 / o for o in odds[:3]]
    s = sum(inv)
    return [round(x / s * 100.0, 1) for x in inv]


def calc_kelly_variance(h_list: list, d_list: list, a_list: list) -> list | None:
    """Compute payout-rate normalized, longshot-damped Kelly variance across >=3 bookmakers."""
    n = len(h_list)
    if n < 3 or len(d_list) != n or len(a_list) != n:
        return None
    triples = list(zip(h_list, d_list, a_list))
    if any((o is None or o <= 1.0) for row in triples for o in row):
        return None
    return_rates = [1.0 / (1.0 / h + 1.0 / d + 1.0 / a) for h, d, a in triples]
    mean_r = sum(return_rates) / n
    probs = [
        sum(r / o for o, r in zip(o_list, return_rates)) / n
        for o_list in (h_list, d_list, a_list)
    ]
    p_sum = sum(probs)
    if p_sum <= 0:
        return None
    probs = [p / p_sum for p in probs]
    res = []
    for o_list, p in zip((h_list, d_list, a_list), probs):
        norm_o = [o * (mean_r / r) for o, r in zip(o_list, return_rates)]
        scale = min(1.0, p / 0.25)
        k_vals = [mean_r + (no * p - mean_r) * scale for no in norm_o]
        mu = sum(k_vals) / n
        var = sum((k - mu) ** 2 for k in k_vals) / n * 100.0
        res.append(round(var, 2))
    return res

def _parse_ns_live_euro(ns_euro: str) -> list[float] | None:
    """从捷报欧赔摘要中提取即时胜平负欧赔（作为平博缺失时的兜底参考锚）"""
    if not ns_euro:
        return None
    m = re.search(r"即\(\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*\)", ns_euro)
    if not m:
        return None
    try:
        vals = [round(float(m.group(i)), 2) for i in (1, 2, 3)]
        return vals if all(v > 1.0 for v in vals) else None
    except (ValueError, TypeError):
        return None


def _devig_anchor_probs(odds: list) -> list[float]:
    try:
        from modeling.devig import devig_1x2
        dv = devig_1x2(float(odds[0]), float(odds[1]), float(odds[2]), method="shin")
        return [float(dv["home"]), float(dv["draw"]), float(dv["away"])]
    except Exception:
        inv = [1.0 / float(x) for x in odds[:3]]
        overround = sum(inv)
        return [v / overround for v in inv]


def calc_pinnacle_price_discovery(
    pin_odds: list | None,
    jc_odds: list | None,
    init_pin_odds: list | None = None,
    prev_pin_odds: list | None = None,
    source: str = "平博",
) -> dict | None:
    """
    平博/参考价格发现因子：
    1. 静态层 (Pin-EV): 价格锚去水真实概率(Shin) × 竞彩赔率 - 1
    2. 动态层 (Steam): 对比初赔/上期赔率，捕捉锐利资金移线方向
    """
    if not pin_odds or len(pin_odds) < 3 or any((x or 0) <= 1.0 for x in pin_odds[:3]):
        return None

    probs_raw = _devig_anchor_probs(pin_odds[:3])
    pin_probs = [round(p * 100.0, 1) for p in probs_raw]

    labels = ["主胜", "平局", "客胜"]
    tags = []
    steam_dir, steam_delta = None, 0.0

    # 动态层：捕捉锐利资金移线（优先比对首次记录的赔率）
    base_pin = init_pin_odds if (init_pin_odds and len(init_pin_odds) >= 3) else prev_pin_odds
    if base_pin and len(base_pin) >= 3 and all((x or 0) > 1.0 for x in base_pin[:3]):
        b_probs = _devig_anchor_probs(base_pin[:3])
        deltas = [round((probs_raw[i] - b_probs[i]) * 100.0, 1) for i in range(3)]
        max_i = max(range(3), key=lambda i: deltas[i])
        if deltas[max_i] >= 3.0:
            steam_dir = labels[max_i]
            steam_delta = deltas[max_i]
            tags.append(f"[⚡{source}概率上调→{steam_dir}+{steam_delta:.1f}%]")

    # 静态层：计算竞彩三向 EV（价值偏离度）
    jc_evs = None
    ev_parts = []
    if jc_odds and len(jc_odds) >= 3 and all((x or 0) > 1.0 for x in jc_odds[:3]):
        jc_evs = [round((probs_raw[i] * jc_odds[i] - 1.0) * 100.0, 1) for i in range(3)]
        for i, ev in enumerate(jc_evs):
            ev_parts.append(f"{labels[i][0]}{ev:+.1f}%")
            if ev > 0:
                tags.append(f"[★{labels[i]}+EV {ev:+.1f}%]")
            elif ev < -12.0:
                tags.append(f"[⚠{labels[i]}负EV {ev:+.1f}%]")

    src_prefix = "" if source == "平博" else f"[{source}] "
    p_str = f"{src_prefix}去水概率 主{pin_probs[0]}%/平{pin_probs[1]}%/客{pin_probs[2]}%"
    ev_str = f" | 竞彩EV {'/'.join(ev_parts)}" if ev_parts else ""
    tag_str = f" | {' '.join(tags)}" if tags else ""
    return {
        "source": source,
        "pin_probs": pin_probs,
        "jc_evs": jc_evs,
        "steam_dir": steam_dir,
        "steam_delta": steam_delta,
        "tags": tags,
        "summary": f"{p_str}{ev_str}{tag_str}",
    }


def fmt_pin_factor_html(pf: dict | None) -> str:
    if not pf:
        return ""
    pp = pf["pin_probs"]
    src = pf.get("source") or "平博"
    src_badge = "" if src == "平博" else f"<span style='background:#f1f5f9;color:#475569;font-size:11px;padding:0 4px;border-radius:3px;margin-right:4px;'>{src}</span>"
    line1 = f"{src_badge}去水概率 主<strong>{pp[0]}%</strong> / 平<strong>{pp[1]}%</strong> / 客<strong>{pp[2]}%</strong>"
    ev_html = ""
    if pf.get("jc_evs"):
        parts = []
        for lbl, ev in zip(("主", "平", "客"), pf["jc_evs"]):
            if ev > 0:
                parts.append(f"{lbl} <span style='background:#dcfce7;color:#15803d;font-weight:700;padding:0 4px;border-radius:3px;'>{ev:+.1f}% ★</span>")
            elif ev >= -5.0:
                parts.append(f"{lbl} <strong style='color:#0369a1;'>{ev:+.1f}%</strong>")
            elif ev < -12.0:
                parts.append(f"{lbl} <strong style='color:#dc2626;'>{ev:+.1f}%</strong>")
            else:
                parts.append(f"{lbl} <span style='color:#475569;'>{ev:+.1f}%</span>")
        ev_html = f" &nbsp;|&nbsp; 竞彩EV：{' / '.join(parts)}"
    steam_html = ""
    if pf.get("steam_dir"):
        steam_html = f"<div style='margin-top:2px;'><span style='background:#f3e8ff;color:#7e22ce;font-weight:700;font-size:11px;padding:1px 6px;border-radius:3px;'>⚡ 锐利资金移线 → {pf['steam_dir']} (+{pf['steam_delta']:.1f}%)</span></div>"
    return f"<span style='color:#334155;'>{line1}{ev_html}</span>{steam_html}"
def load_snapshot() -> dict:
    if not os.path.exists(SNAPSHOT_FILE):
        return {}
    with open(SNAPSHOT_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_snapshot(data: dict):
    with audit.atomic(SNAPSHOT_FILE) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_dual_history(prev_matches: dict, key: str) -> tuple[dict, dict, str, list]:
    entry = prev_matches.get(key)
    if not entry:
        return {}, {}, "", []
    if "init" in entry and "prev" in entry:
        return entry["init"] or {}, entry["prev"] or {}, entry.get("init_time", ""), list(entry.get("history") or [])
    return entry, entry, "", []


# ================= 竞彩官方接口（优先走阿里云中转）：彩民支持率 + 差异值 + 庄家模拟盈亏 =================
def _get_json_with_relay(url: str, timeout: int = 12) -> dict | None:
    req_timeout = (min(6, timeout), timeout) if isinstance(timeout, (int, float)) else timeout
    if PROXY_500_URL:
        try:
            sep = "&" if "?" in PROXY_500_URL else "?"
            r = requests.get(f"{PROXY_500_URL}{sep}url={quote(url, safe='')}", timeout=req_timeout)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                return r.json()
            print(f"[竞彩中转诊断] status={r.status_code} body={r.text[:120]!r}")
        except Exception as e:
            print(f"[竞彩中转异常] {type(e).__name__}: {e}")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://www.sporttery.cn/",
        "Origin": "https://www.sporttery.cn",
    }
    try:
        r = requests.get(url, headers=headers, timeout=req_timeout)
        if r.status_code == 200 and r.text.strip().startswith("{"):
            return r.json()
    except Exception:
        pass
    return None


def _parse_sporttery_ttg(ttg: dict | None) -> dict[str, float]:
    if not isinstance(ttg, dict):
        return {}
    out = {}
    for i, lbl in enumerate(JQS_LABELS):
        v = parse_num(ttg.get(f"s{i}", 0))
        if v > 1.0:
            out[lbl] = round(v, 2)
    return out


def _parse_sporttery_crs(crs: dict | None) -> dict[str, float]:
    if not isinstance(crs, dict):
        return {}
    out = {}
    special = {"s-1sh": "胜其它", "s-1sd": "平其它", "s-1sa": "负其它"}
    for k, raw_v in crs.items():
        if k.endswith("f"):
            continue
        v = parse_num(raw_v)
        if v <= 1.0:
            continue
        if k in special:
            out[special[k]] = round(v, 2)
        else:
            m = re.fullmatch(r"s(\d{2})s(\d{2})", k)
            if m:
                out[f"{int(m.group(1))}:{int(m.group(2))}"] = round(v, 2)
    return out


def _calc_pool_implied_probs(odds_map: dict | None, top_n: int = 5) -> list[dict]:
    """将总进球/比分赔率字典去水换算为隐含概率 TopN"""
    if not isinstance(odds_map, dict) or not odds_map:
        return []
    valid = [(k, float(v)) for k, v in odds_map.items() if v and float(v) > 1.0]
    if not valid:
        return []
    inv_sum = sum(1.0 / v for _, v in valid)
    if inv_sum <= 0:
        return []
    rows = [{"label": k, "odd": v, "prob": round((1.0 / v) / inv_sum * 100.0, 1)} for k, v in valid]
    rows.sort(key=lambda x: (-x["prob"], x["odd"]))
    return rows[:top_n]


def fetch_sporttery_support_rates() -> tuple[dict, str]:
    """从竞彩官方拉取全量彩民支持率（胜平负 HAD + 让球胜平负 HHAD）及总进球/比分官方赔率兜底，按 match_num 索引"""
    data = _get_json_with_relay(SPORTTERY_MATCH_URL, timeout=15)
    if not data:
        return {}, "竞彩官方暂不可达"
    m_list = (data.get("value") or {}).get("matchInfoList") or []
    id_to_num = {}
    rate_map = {}
    for grp in m_list:
        for sub in grp.get("subMatchList") or []:
            mid = str(sub.get("matchId") or "")
            mnum = str(sub.get("matchNumStr") or "").strip()
            if mid and mnum:
                id_to_num[mid] = mnum
                rate_map[mnum] = {
                    "had": None,
                    "hhad": None,
                    "ttg": _parse_sporttery_ttg(sub.get("ttg")),
                    "crs": _parse_sporttery_crs(sub.get("crs")),
                }
    if not id_to_num:
        return {}, "竞彩官方无在售场次"

    hit_cnt = 0
    all_ids = list(id_to_num.keys())
    for i in range(0, len(all_ids), 30):
        chunk = ",".join(all_ids[i:i + 30])
        rdata = _get_json_with_relay(SPORTTERY_RATE_URL.format(ids=chunk), timeout=15)
        if not rdata:
            continue
        val = rdata.get("value") or {}
        if isinstance(val, dict):
            for mid, info in val.items():
                if not isinstance(info, dict):
                    continue
                clean_mid = str(mid).lstrip("_")
                if clean_mid not in id_to_num:
                    continue
                entry = rate_map[id_to_num[clean_mid]]
                got_any = False
                for p_key, raw_keys in (("had", ("had", "HAD")), ("hhad", ("hhad", "HHAD"))):
                    pool = next((info.get(k) for k in raw_keys if isinstance(info.get(k), dict)), None)
                    if not pool:
                        continue
                    h_s = parse_num(pool.get("hSupportRate") or pool.get("h", 0))
                    d_s = parse_num(pool.get("dSupportRate") or pool.get("d", 0))
                    a_s = parse_num(pool.get("aSupportRate") or pool.get("a", 0))
                    if h_s + d_s + a_s > 0:
                        entry[p_key] = [round(h_s, 1), round(d_s, 1), round(a_s, 1)]
                        got_any = True
                if got_any:
                    hit_cnt += 1
        if hit_cnt == 0:
            print(f"[竞彩选号原始] {str(rdata)[:220]}")
    return rate_map, f"竞彩官方已拉取 {hit_cnt} 场(含让球)"


def calc_jc_official_metrics(had: list | None, dist: list | None) -> dict | None:
    """复刻 vipc.cn 算法：彩民支持率、误差(差异值)、庄家模拟盈亏%"""
    if not had or not dist or len(dist) < 3:
        return None
    probs = norm_probs(had)
    if not probs:
        return None
    diffs = [round(dist[i] - probs[i], 1) for i in range(3)]
    pnls = [round(100.0 - dist[i] * had[i], 2) for i in range(3)]
    return {"dist": dist, "probs": probs, "diffs": diffs, "pnls": pnls}


def _render_jc_rate_rows(labels: tuple[str, str, str], m: dict) -> str:
    rows = []
    for idx_i, (lbl, s, p, err, pnl) in enumerate(zip(labels, m["dist"], m["probs"], m["diffs"], m["pnls"])):
        row_bg = "#ffffff" if idx_i % 2 == 0 else "#f8fafc"
        err_bg = "#fee2e2" if err >= 5 else ("#dcfce7" if err <= -5 else "transparent")
        err_c = "#b91c1c" if err >= 5 else ("#15803d" if err <= -5 else "#475569")
        pnl_c = "#dc2626" if pnl < 0 else "#15803d"
        rows.append(f"""
        <tr style="background:{row_bg};">
          <td style="padding:5px 7px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#0f172a;">{lbl}</td>
          <td style="padding:5px 5px;border-bottom:1px solid #e2e8f0;text-align:center;color:#475569;">{p:.1f}%</td>
          <td style="padding:5px 5px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:700;color:#0f172a;">{s:.1f}%</td>
          <td style="padding:5px 5px;border-bottom:1px solid #e2e8f0;text-align:center;"><span style="background:{err_bg};color:{err_c};font-weight:700;padding:1px 5px;border-radius:3px;">{err:+.1f}%</span></td>
          <td style="padding:5px 7px;border-bottom:1px solid #e2e8f0;text-align:right;color:{pnl_c};font-weight:700;">{pnl:+.2f}%</td>
        </tr>""")
    return "".join(rows)


def build_jc_dist_html(jc: dict) -> str:
    m_had = jc.get("jc_official")
    m_hhad = jc.get("jc_official_hhad")
    jqs_probs = jc.get("jc_jqs_probs") or []
    bf_probs = jc.get("jc_bf_probs") or []
    if not any([m_had, m_hhad, jqs_probs, bf_probs]):
        return ""

    blocks = []
    if m_had:
        rows_had = _render_jc_rate_rows((f"主({jc['home'][:4]})", "平局", f"客({jc['away'][:4]})"), m_had)
        blocks.append(f"""
        <table style="width:100%;table-layout:fixed;border-collapse:collapse;font-size:12.5px;line-height:1.45;background:#ffffff;">
          <tr style="background:#eff6ff;color:#1e40af;font-size:12px;">
            <th style="width:26%;padding:5px 7px;text-align:left;border-bottom:1px solid #bfdbfe;">胜平负</th>
            <th style="width:17%;padding:5px 4px;text-align:center;border-bottom:1px solid #bfdbfe;">概率</th>
            <th style="width:17%;padding:5px 4px;text-align:center;border-bottom:1px solid #bfdbfe;">支持率</th>
            <th style="width:18%;padding:5px 4px;text-align:center;border-bottom:1px solid #bfdbfe;">差异</th>
            <th style="width:22%;padding:5px 7px;text-align:right;border-bottom:1px solid #bfdbfe;">模拟盈亏</th>
          </tr>
          {rows_had}
        </table>""")

    if m_hhad:
        gl = jc.get("goal_line") or "让"
        rows_hhad = _render_jc_rate_rows((f"让({gl})胜", f"让({gl})平", f"让({gl})负"), m_hhad)
        top_border = "border-top:1.5px solid #93c5fd;" if blocks else ""
        blocks.append(f"""
        <table style="width:100%;table-layout:fixed;border-collapse:collapse;font-size:12.5px;line-height:1.45;background:#ffffff;{top_border}">
          <tr style="background:#eef2ff;color:#3730a3;font-size:12px;">
            <th style="width:26%;padding:5px 7px;text-align:left;border-bottom:1px solid #c7d2fe;">让球({gl})</th>
            <th style="width:17%;padding:5px 4px;text-align:center;border-bottom:1px solid #c7d2fe;">概率</th>
            <th style="width:17%;padding:5px 4px;text-align:center;border-bottom:1px solid #c7d2fe;">支持率</th>
            <th style="width:18%;padding:5px 4px;text-align:center;border-bottom:1px solid #c7d2fe;">差异</th>
            <th style="width:22%;padding:5px 7px;text-align:right;border-bottom:1px solid #c7d2fe;">模拟盈亏</th>
          </tr>
          {rows_hhad}
        </table>""")

    if jqs_probs:
        j_items = [
            f"<span style='display:inline-block;margin:1px 6px 1px 0;'><span style='background:#dbeafe;color:#1e40af;font-weight:700;padding:1px 5px;border-radius:3px;'>{x['label']}</span> <b>{x['prob']:.1f}%</b><span style='color:#64748b;font-size:11.5px;'>(@{x['odd']:.2f})</span></span>"
            for x in jqs_probs
        ]
        blocks.append(
            f"<div style='padding:6px 10px;background:#f8fafc;border-top:1px solid #bfdbfe;font-size:12px;color:#1e293b;line-height:1.6;'>"
            f"<strong style='color:#1d4ed8;'>⚽ 总进球Top5：</strong>{''.join(j_items)}</div>"
        )

    if bf_probs:
        b_items = [
            f"<span style='display:inline-block;margin:1px 6px 1px 0;'><span style='background:#e0e7ff;color:#3730a3;font-weight:700;padding:1px 5px;border-radius:3px;'>{x['label']}</span> <b>{x['prob']:.1f}%</b><span style='color:#64748b;font-size:11.5px;'>(@{x['odd']:.2f})</span></span>"
            for x in bf_probs
        ]
        blocks.append(
            f"<div style='padding:6px 10px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#1e293b;line-height:1.6;'>"
            f"<strong style='color:#3730a3;'>🎯 比分Top5：</strong>{''.join(b_items)}</div>"
        )

    return f"""
    <div style="border:1px solid #93c5fd;border-radius:8px;overflow:hidden;margin:8px 0;font-size:12.5px;">
      <div style="background:#dbeafe;padding:6px 10px;font-weight:700;color:#1e3a8a;font-size:13px;border-bottom:1px solid #93c5fd;">
        👥 竞彩官方选号分布（胜平负 × 让球）&amp; 总进球/比分概率
        <span style="font-weight:400;color:#2563eb;font-size:11.5px;margin-left:4px;">(盈亏为负=庄家赔付压力)</span>
      </div>
      {''.join(blocks)}
    </div>"""


def build_charts_html(jc: dict, history: list, pm: dict | None) -> str:
    """已关闭折线图与圆盘图，保持纯数字简洁展示"""
    return ""


# ================= Arbworld Moneyway：必发全球资金流 =================
def fetch_arbworld_moneyway() -> tuple[list, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        resp = requests.get(ARBWORLD_MONEYWAY_URL, headers=headers, timeout=(6, 15))
        if resp.status_code != 200:
            return [], f"Arbworld HTTP {resp.status_code}"
        page = resp.text
    except Exception as e:
        return [], f"Arbworld 异常({type(e).__name__})"

    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        txt = html_lib.unescape(re.sub(r"<[^>]+>", " ", tr))
        txt = " ".join(txt.split())
        if "—" not in txt:
            continue
        triples = re.findall(r"(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)%\s*[£€$](\d[\d,]*)", txt)
        if len(triples) < 3:
            continue
        first_m = re.search(r"\d+(?:\.\d+)?\s+\d+(?:\.\d+)?%\s*[£€$]\d[\d,]*", txt)
        match_part = txt[:first_m.start()].strip() if first_m else txt
        parts = match_part.split("—", 1)
        if len(parts) != 2:
            continue
        sides, total_vol = [], 0
        try:
            for odd_s, pct_s, vol_s in triples[:3]:
                v = int(vol_s.replace(",", ""))
                total_vol += v
                sides.append({"odd": float(odd_s), "pct": float(pct_s), "vol": v})
        except (ValueError, TypeError):
            continue
        if total_vol <= 0:
            continue
        rows.append({"left": parts[0].strip(), "right": parts[1].strip(), "total_vol": total_vol, "sides": sides})
    return rows, f"Arbworld已拉取 {len(rows)} 场"


ARB_EN_ALIASES = {
    "paris": ["psg", "paris sg", "paris saint germain", "paris"],
    "manchester united": ["man utd", "man united", "manchester utd", "manchester united"],
    "manchester city": ["man city", "manchester city"],
    "tottenham": ["spurs", "tottenham"],
    "wolves": ["wolverhampton wanderers", "wolverhampton", "wolves"],
    "qpr": ["queens park rangers", "qpr"],
    "west brom": ["west bromwich albion", "west bromwich", "west brom"],
    "nottingham forest": ["nottm forest", "nott forest", "nottingham"],
    "sheffield united": ["sheff utd", "sheffield utd", "sheffield united"],
    "aston villa": ["a villa", "aston villa", "villa"],
    "newcastle": ["newcastle utd", "newcastle"],
    "west ham": ["west ham utd", "west ham"],
    "bolton": ["bolton wanderers", "bolton"],
    "lincoln": ["lincoln city", "lincoln"],
    "atletico madrid": ["atl madrid", "atletico", "atl"],
    "real madrid": ["r madrid", "real madrid"],
    "athletic": ["ath bilbao", "athletic bilbao", "athletic club"],
    "real sociedad": ["r sociedad", "real sociedad", "sociedad"],
    "racing santander": ["real racing club de santander", "racing de santander", "racing santander", "santander"],
    "excelsior": ["sbv excelsior", "excelsior rotterdam", "excelsior"],
    "bayern": ["bayern munich", "bayern munchen", "bayern"],
    "dortmund": ["borussia dortmund", "b dortmund", "dortmund"],
    "monchengladbach": ["b monchengladbach", "gladbach", "monchengladbach"],
    "leverkusen": ["bayer leverkusen", "leverkusen"],
    "leipzig": ["rb leipzig", "leipzig"],
    "koln": ["fc koln", "cologne", "koln"],
    "werder bremen": ["werder bremen", "bremen"],
    "inter": ["inter milan", "internazionale", "inter"],
    "ac milan": ["ac milan", "milan"],
    "psv": ["psv eindhoven", "psv"],
    "az alkmaar": ["az alkmaar", "alkmaar"],
    "sporting": ["sporting cp", "sporting lisbon", "sporting"],
    "club brugge": ["club brugge", "brugge"],
    "slavia prague": ["slavia prague", "slavia praha", "slavia"],
    "sparta prague": ["sparta prague", "sparta praha"],
    "aek athens": ["aek athens", "aek"],
    "sabah": ["sabah fk", "sabah baku", "sabah"],
    "slovan bratislava": ["slovan bratislava", "bratislava"],
    "shakhtar": ["shakhtar donetsk", "shakhtar"],
    "fenerbahce": ["fenerbahce", "fenerbache"],
    "olympiacos": ["olympiacos", "olympiakos"],
    "red star": ["crvena zvezda", "red star belgrade", "red star"],
    "union saint gilloise": ["union saint gilloise", "union sg", "saint gilloise"],
    "viktoria plzen": ["viktoria plzen", "plzen"],
    "copenhagen": ["fc copenhagen", "kobenhavn", "copenhagen"],
    "salzburg": ["rb salzburg", "red bull salzburg", "salzburg"],
    "lask": ["lask linz", "lask"],
}


_AMBIGUOUS_FC_BASES = frozenset({"巴黎", "横滨", "东京", "洛杉矶", "首尔", "水原"})


def resolve_team_en_name(team: str, team_map: dict | None = None, explicit_en: str = "") -> str:
    t = str(team or "").strip()
    tmap = TEAM_NAME_MAP if team_map is None else team_map
    raw = tmap.get(t) or explicit_en or backup_odds.ALIASES.get(t, ("",))[0]
    if not raw and t:
        base = re.sub(r"(?i)fc$", "", t).strip()
        if base and base != t and base not in _AMBIGUOUS_FC_BASES:
            raw = tmap.get(base) or backup_odds.ALIASES.get(base, ("",))[0]
        elif t not in _AMBIGUOUS_FC_BASES:
            raw = tmap.get(t + "FC") or backup_odds.ALIASES.get(t + "FC", ("",))[0]
    return strip_accents(raw)


def _get_en_pair(jc: dict) -> tuple[str, str]:
    def english(side):
        return resolve_team_en_name(jc.get(side, ""), TEAM_NAME_MAP, jc.get("en_" + side) or "")
    return english("home"), english("away")


def _tokens_contain_seq(needle: str, haystack: str) -> bool:
    n_toks = needle.split()
    h_toks = haystack.split()
    if not n_toks or not h_toks or len(n_toks) > len(h_toks):
        return False
    w = len(n_toks)
    return any(h_toks[i:i + w] == n_toks for i in range(len(h_toks) - w + 1))


def _en_team_match(mapped_en: str, target_raw: str) -> bool:
    if not mapped_en or not target_raw:
        return False
    tgt = _norm_en_text(target_raw)
    if not tgt:
        return False
    norm_mapped = _norm_en_text(mapped_en)
    tgt_toks = set(tgt.split())
    # Prevent classic same-city / shared-prefix club collisions before alias matching
    if norm_mapped in ("paris", "psg", "paris sg", "paris saint germain") and _tokens_contain_seq("paris fc", tgt):
        return False
    if norm_mapped in ("ac milan", "milan") and ({"inter", "internazionale"} & tgt_toks):
        return False
    if norm_mapped in ("inter", "inter milan", "internazionale") and (
        ({"miami", "turku", "escaldes", "ac"} & tgt_toks) or "internacional" in tgt_toks
    ):
        return False
    if norm_mapped in ("sporting", "sporting cp", "sporting lisbon") and (
        {"gijon", "kansas", "cristal", "charleroi", "braga"} & tgt_toks
    ):
        return False
    cands = ARB_EN_ALIASES.get(mapped_en) or ARB_EN_ALIASES.get(norm_mapped) or [mapped_en]
    for c in cands:
        nc = _norm_en_text(c)
        if not nc:
            continue
        if _tokens_contain_seq(nc, tgt) or (len(tgt) >= 3 and _tokens_contain_seq(tgt, nc)):
            return True
    return False


def match_arbworld_event(jc: dict, arb_rows: list) -> dict | None:
    h_en, a_en = _get_en_pair(jc)
    if not h_en or not a_en or not arb_rows:
        return None
    for r in arb_rows:
        if _en_team_match(h_en, r["left"]) and _en_team_match(a_en, r["right"]):
            return r
    return None


# ================= 高清官方队标 & 联赛/杯赛 Logo（ESPN 500px 原图） =================
ESPN_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
_ESPN_LEAGUE_CDN = "https://a.espncdn.com/i/leaguelogos/soccer/500/{lid}.png"
LEAGUE_LOGO_IDS = {
    "英超": 23, "英冠": 24, "英甲": 25, "英乙": 26,
    "英足总杯": 40, "足总杯": 40, "英联杯": 41, "联赛杯": 41,
    "西甲": 15, "西乙": 107, "国王杯": 80, "西国王杯": 80,
    "德甲": 10, "德乙": 97, "德国杯": 2061,
    "意甲": 12, "意乙": 99, "意杯": 2192, "意大利杯": 2192,
    "法甲": 9, "法乙": 96, "法国杯": 182,
    "荷甲": 11, "荷乙": 105, "葡超": 14,
    "欧冠": 2, "欧联": 2310, "欧罗巴": 2310, "欧协联": 20296, "欧会杯": 20296, "欧国联": 2317,
    "解放者杯": 58, "南美解放者杯": 58, "南球杯": 1208, "南美杯": 1208,
    "日职": 2199, "日职联": 2199, "J联赛": 2199, "J1联赛": 2199,
    "澳超": 1308, "美职": 19, "美职联": 19,
    "巴甲": 85, "墨超": 22, "阿甲": 1,
    "苏超": 45, "土超": 18, "比甲": 6, "瑞超": 16,
    "瑞士超": 17, "奥甲": 5, "希超": 98,
    "亚冠": 2200, "亚冠精英": 2200, "中超": 2350,
    "世界杯": 4, "欧洲杯": 74, "美洲杯": 83, "世俱杯": 1932,
    "世预赛": 63, "世欧预": 63,
}


def get_league_logo_url(league_name: str) -> str:
    lg = (league_name or "").strip()
    if not lg:
        return ""
    if lg in LEAGUE_LOGO_IDS:
        return _ESPN_LEAGUE_CDN.format(lid=LEAGUE_LOGO_IDS[lg])
    for k, lid in sorted(LEAGUE_LOGO_IDS.items(), key=lambda x: -len(x[0])):
        if k in lg:
            return _ESPN_LEAGUE_CDN.format(lid=lid)
    return ""


def _clean_espn_logo(url: str) -> str:
    u = (url or "").strip()
    if not u or "default-team-logo" in u:
        return ""
    if u.startswith("http://"):
        u = "https://" + u[7:]
    return u


def fetch_espn_scoreboard_events(jc_matches: list) -> list[dict]:
    """按竞彩开赛日期拉取 ESPN 全量足球赛程，提取主客队 500x500 官方高清原图队标"""
    if not jc_matches:
        return []
    dates = set()
    now_utc = datetime.now(timezone.utc)
    dates.add(now_utc.strftime("%Y%m%d"))
    for m in jc_matches:
        ts = m.get("kickoff_ts")
        if ts:
            dt_u = datetime.fromtimestamp(ts, tz=timezone.utc)
            dates.add(dt_u.strftime("%Y%m%d"))
            dates.add((dt_u - timedelta(hours=6)).strftime("%Y%m%d"))
    query_dates = sorted(dates)[:3]
    rows, seen_ids = [], set()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    for d in query_dates:
        try:
            r = requests.get(f"{ESPN_SCOREBOARD_URL}?dates={d}", headers=headers, timeout=(5, 10))
            if r.status_code != 200:
                continue
            for ev in (r.json().get("events") or []):
                eid = str(ev.get("id") or "")
                if eid and eid in seen_ids:
                    continue
                if eid:
                    seen_ids.add(eid)
                comp = (ev.get("competitions") or [{}])[0]
                cs = comp.get("competitors") or []
                h_c = next((c for c in cs if c.get("homeAway") == "home"), None)
                a_c = next((c for c in cs if c.get("homeAway") == "away"), None)
                if not h_c or not a_c:
                    continue
                ht, at = h_c.get("team") or {}, a_c.get("team") or {}
                ev_ko_ts = None
                raw_date = str(comp.get("date") or ev.get("date") or "").strip()
                if raw_date:
                    try:
                        ev_ko_ts = datetime.fromisoformat(raw_date.replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        ev_ko_ts = None
                rows.append({
                    "event_id": eid,
                    "title": f"{ev.get('name') or ''} {(ev.get('season') or {}).get('slug') or ''}".strip(),
                    "kickoff_ts": ev_ko_ts,
                    "home": ht.get("displayName") or ht.get("name") or "",
                    "home_short": ht.get("shortDisplayName") or "",
                    "away": at.get("displayName") or at.get("name") or "",
                    "away_short": at.get("shortDisplayName") or "",
                    "home_logo": _clean_espn_logo(ht.get("logo") or ""),
                    "away_logo": _clean_espn_logo(at.get("logo") or ""),
                })
        except Exception:
            continue
    return rows


def match_espn_event(jc: dict, espn_events: list[dict]) -> dict:
    h_en, a_en = _get_en_pair(jc)
    if not h_en or not a_en or not espn_events:
        return {"home_logo": "", "away_logo": "", "event_id": ""}
    jc_ts = jc.get("kickoff_ts")

    def _eligible(ev: dict) -> bool:
        ev_label = f"{ev.get('title') or ''} {ev.get('home') or ''} {ev.get('away') or ''}"
        if _is_pm_category_mismatch(jc, ev_label):
            return False
        if jc_ts and ev.get("kickoff_ts"):
            try:
                if abs(float(jc_ts) - float(ev["kickoff_ts"])) > 36 * 3600:
                    return False
            except (TypeError, ValueError):
                pass
        return True

    valid_events = [ev for ev in espn_events if _eligible(ev)]
    for ev in valid_events:
        h_ok = _en_team_match(h_en, ev["home"]) or _en_team_match(h_en, ev["home_short"])
        a_ok = _en_team_match(a_en, ev["away"]) or _en_team_match(a_en, ev["away_short"])
        if h_ok and a_ok:
            return {"home_logo": ev["home_logo"], "away_logo": ev["away_logo"], "event_id": ev.get("event_id") or ""}
    # 中立场杯赛主客顺序可能与国际源相反，做一次互换兜底
    for ev in valid_events:
        h_ok = _en_team_match(h_en, ev["away"]) or _en_team_match(h_en, ev["away_short"])
        a_ok = _en_team_match(a_en, ev["home"]) or _en_team_match(a_en, ev["home_short"])
        if h_ok and a_ok:
            return {"home_logo": ev["away_logo"], "away_logo": ev["home_logo"], "event_id": ev.get("event_id") or ""}
    return {"home_logo": "", "away_logo": "", "event_id": ""}


def match_espn_logos(jc: dict, espn_events: list[dict]) -> tuple[str, str]:
    ev = match_espn_event(jc, espn_events)
    return ev["home_logo"], ev["away_logo"]


def calc_arb_pnl(arb: dict | None) -> list[int] | None:
    if not arb or not arb.get("sides") or arb.get("total_vol", 0) <= 0:
        return None
    tot = arb["total_vol"]
    return [round(tot - s["vol"] * s["odd"]) for s in arb["sides"]]


def fmt_arbworld_html(arb: dict | None) -> str:
    if not arb or not arb.get("sides"):
        return ""
    pnls = calc_arb_pnl(arb) or [0, 0, 0]
    parts, pnl_parts = [], []
    for lbl, s, pnl in zip(("主", "平", "客"), arb["sides"], pnls):
        pct_c = "#dc2626" if (s["pct"] >= 80.0 and arb["total_vol"] >= 3000) else ("#0369a1" if s["pct"] >= 50.0 else "#475569")
        parts.append(f"{lbl} <strong style='color:{pct_c};'>{s['pct']:.1f}%</strong> <span style='color:#64748b;font-size:11px;'>(£{s['vol']:,})</span>")
        pnl_c = "#dc2626" if pnl < 0 else "#16a34a"
        pnl_parts.append(f"{lbl} <strong style='color:{pnl_c};'>{pnl:+,}</strong>")
    return (
        f"<strong style='color:#9a3412;'>总£{arb['total_vol']:,}</strong> &nbsp;|&nbsp; " + " &nbsp;|&nbsp; ".join(parts)
        + f"<div style='margin-top:2px;font-size:11.5px;color:#475569;'>必发模拟盈亏(£)：{' &nbsp;|&nbsp; '.join(pnl_parts)}</div>"
    )


# ================= 500彩票网：通过国内中转抓必发成交 + 大单明细（带自动熔断） =================
def breaker_500(previous, now):
    # Only persist the cooldown. The first eligible game is the recovery probe.
    until = previous.get("until", 0)
    if now < until <= now + 1800:
        return dict(previous, tripped=True)
    return dict(tripped=False, fails=0, reason="", probe=bool(until or previous.get("probe")))


def trip_500(state, reason, delay):
    if state is not None:
        state.update(tripped=True, probe=False, reason=reason, until=time.time()+delay)


def fetch_500_betfair(session: requests.Session, fid: str, debug_log: list | None = None, cb_state: dict | None = None) -> dict | None:
    if not fid or not PROXY_500_URL or (cb_state and cb_state.get("tripped")):
        return None
    target_url = f"https://odds.500.com/fenxi/touzhu-{fid}.shtml"
    sep = "&" if "?" in PROXY_500_URL else "?"
    req_url = f"{PROXY_500_URL}{sep}url={quote(target_url, safe='')}"

    html, last_status, last_err = "", None, ""
    try:
        resp = session.get(req_url, timeout=(6, 12))
        last_status = resp.status_code
        if resp.status_code == 200:
            resp.encoding = "gb18030"
            html = resp.text
    except Exception as e:
        last_err = type(e).__name__

    if last_status in (401,403,429) or "Security Verification" in html or ("EO_Bot_Ssid" in html and len(html)<5000):
        reason = f"HTTP {last_status}" if last_status in (401,403,429) else "人机验证"
        trip_500(cb_state, reason, 1800)
        return None
    if not html:
        failure = last_err or (f"HTTP {last_status}" if last_status != 200 else "空响应")
        if debug_log is not None and len(debug_log)<2:
            debug_log.append(f"fid={fid} {failure}")
        if cb_state is not None:
            cb_state["fails"] = cb_state.get("fails",0)+1
            if cb_state["fails"] >= 2 or cb_state.get("probe"):
                trip_500(cb_state, "请求失败 "+failure, 600)
        return None

    res = {"total_vol": 0, "sides": [], "euro_500": None, "big_summary": {"主": [0, 0], "平": [0, 0], "客": [0, 0]}, "big_trades": []}
    hd_m = re.search(r'<tr[^>]*class="odds-table-heading"[^>]*>.*?</tr>', html, re.S)
    if hd_m:
        trs = re.findall(r'<tr[^>]*>(.*?)</tr>', html[hd_m.end():hd_m.end() + 6500], re.S)
        side_keys, eu_vals = ["主", "平", "客"], []
        for idx, tr in enumerate(trs[:3]):
            tds = [clean_html_text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)]
            if len(tds) >= 10:
                eu_v = parse_num(tds[1])
                if eu_v > 1.0:
                    eu_vals.append(round(eu_v, 2))
                vol = int(parse_num(tds[6]))
                res["total_vol"] += vol
                res["sides"].append({"key": side_keys[idx], "name": tds[0], "prop": tds[4], "price": tds[5], "vol": vol, "pnl": tds[7], "hot": tds[9], "hot_num": parse_num(tds[9])})
        if len(eu_vals) == 3:
            res["euro_500"] = eu_vals

    det_m = re.search(r'id="touzhu-trade-details"(.*?)</table>', html, re.S)
    if det_m:
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', det_m.group(1), re.S):
            tds = [clean_html_text(x) for x in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)]
            if len(tds) == 5 and tds[0] in ("主", "平", "客") and tds[1] in ("买", "卖"):
                amt = int(parse_num(tds[2]))
                if amt > 0:
                    res["big_summary"][tds[0]][0 if tds[1] == "买" else 1] += amt
                    res["big_trades"].append({"dir": tds[0], "side": tds[1], "vol": amt, "time": tds[3][-5:], "prop": tds[4]})

    if res["total_vol"] <= 0 and not res["big_trades"] and not res["euro_500"]:
        if cb_state is not None:
            if hd_m:
                cb_state.update(fails=0, empty_probe=bool(cb_state.get("probe") or cb_state.get("empty_probe")), probe=False)
            else:
                cb_state["fails"] = cb_state.get("fails",0)+1
                if cb_state["fails"] >= 2 or cb_state.get("probe"):
                    trip_500(cb_state, "未解析到必发表格", 900)
        return None
    if cb_state is not None:
        cb_state.update(fails=0, recovered=bool(cb_state.get("probe") or cb_state.get("empty_probe") or cb_state.get("recovered")), empty_probe=False, probe=False)
    res["big_trades"].sort(key=lambda x: x["vol"], reverse=True)
    return res


_500_BOOK_RANK = (("平博", ("pinnacle", "平博")), ("皇冠", ("crown", "皇冠")), ("Bet365", ("bet365", "365")), ("沙巴", ("sbo", "沙巴")))

_500_AH_WORDS = {
    **ASIAN_LINE_MAP,
    "两球/两球半": 2.25, "两球半/三球": 2.75, "三球": 3.0, "三/三球半": 3.25,
    "三球半": 3.5, "三球半/四球": 3.75, "四球": 4.0, "球半/两球": 1.75,
}
_500_AH_MAG_CN = {
    0.0: "平手", 0.25: "平/半", 0.5: "半球", 0.75: "半/一", 1.0: "一球",
    1.25: "一/球半", 1.5: "球半", 1.75: "球半/两", 2.0: "两球", 2.25: "两/两球半",
    2.5: "两球半", 2.75: "两半/三", 3.0: "三球",
}


def _500_book(name: str) -> tuple[int, str]:
    raw = (name or "").strip()
    raw_low = raw.lower()
    low = raw_low.replace("*", "")
    for i, (label, keys) in enumerate(_500_BOOK_RANK):
        if (
            any(k in low or k in raw for k in keys)
            or (label == "平博" and (raw.startswith("平") or re.fullmatch(r"p\*{7,9}", raw_low)))
            or (label == "皇冠" and (raw.startswith("皇") or raw.endswith("冠")))
            or (label == "Bet365" and re.fullmatch(r"b\*{4,6}", raw_low))
            or (label == "沙巴" and raw.startswith("沙"))
        ):
            return i, label
    return 9, raw or "机构"


def _500_consensus_book(name: str, is_main: bool = False) -> tuple[str | None, bool]:
    """Return (canonical_name, is_asian_core) for multi-book consensus aggregation."""
    raw = (name or "").strip()
    raw_low = raw.lower()
    low = raw_low.replace("*", "")
    if not raw:
        return None, False
    rank, label = _500_book(raw)
    if rank < 9:
        return label, True
    if any(k in low or k in raw for k in ("澳门", "澳彩", "macau", "macauslot")) or raw.endswith("门") or raw.startswith("澳"):
        return "澳门", True
    if any(k in low or k in raw for k in ("易胜博", "easybet", "ysb")) or re.fullmatch(r"易\*+", raw):
        return "易胜博", True
    if any(k in low or k in raw for k in ("伟德", "vcbet", "betvictor")) or re.fullmatch(r"伟\*+", raw):
        return "伟德", True
    if any(k in low or k in raw for k in ("利记", "12bet")) or re.fullmatch(r"利\*+", raw):
        return "利记", True
    if any(k in low or k in raw for k in ("明陞", "明升", "m88", "188", "金宝博")) or re.fullmatch(r"明\*+", raw):
        return "明陞", True
    if any(k in low or k in raw for k in ("威廉", "william")) or re.fullmatch(r"威\*+", raw):
        return "威廉希尔", False
    if any(k in low or k in raw for k in ("立博", "ladbrokes")) or re.fullmatch(r"立\*+", raw):
        return "立博", False
    if "interwetten" in low or re.fullmatch(r"i\*{7,12}", raw_low):
        return "Interwetten", False
    if "bwin" in low:
        return "Bwin", False
    if "竞彩" in raw:
        return "竞彩官方", False
    if is_main:
        return raw, False
    return None, False


def _500_water(raw: str) -> tuple[float | None, str]:
    text = re.sub(r"[↑↓\s]", "", clean_html_text(raw or ""))
    val = parse_num(text)
    if val <= 0:
        return None, ""
    if val <= 1.15:
        return round(1 + val, 3), text
    if val >= 1.50:
        return round(val, 3), text
    return None, ""


def _500_handicap_model(text: str) -> float | None:
    """500 亚盘盘口转到主队视角：主让为负，主受让为正。"""
    s = re.sub(r"[↑↓升降\s]", "", text or "")
    if not s or s in ("-", "—"):
        return None
    receive = s.startswith("受")
    core = s[1:] if receive else s
    if core in _500_AH_WORDS:
        mag = _500_AH_WORDS[core]
    elif "/" in core and not re.fullmatch(r"\d+(?:\.\d+)?/\d+(?:\.\d+)?", core):
        parts = core.split("/", 1)
        if parts[0] in _500_AH_WORDS and parts[1] in _500_AH_WORDS:
            a, b = _500_AH_WORDS[parts[0]], _500_AH_WORDS[parts[1]]
            if abs(a - b) in (0.0, 0.5):
                mag = (a + b) / 2
            else:
                return None
        else:
            return None
    else:
        slash = re.fullmatch(r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", core)
        if slash:
            a, b = float(slash.group(1)), float(slash.group(2))
            if not (0 <= a <= 6 and 0 <= b <= 6 and abs(a - b) in (0.0, 0.5)):
                return None
            mag = (a + b) / 2
        elif re.fullmatch(r"\d+(?:\.\d+)?", core):
            mag = float(core)
            if not 0 <= mag <= 6 or abs(mag * 4 - round(mag * 4)) > 1e-6:
                return None
        else:
            return None
    signed = mag if receive else -mag
    return signed if -6 <= signed <= 6 else None


def _fmt_500_ah_line_cn(home_line: float) -> str:
    mag = round(abs(home_line) * 4) / 4
    base = _500_AH_MAG_CN.get(mag, f"{mag:g}球")
    if mag == 0:
        return "平手"
    return f"受{base}" if home_line > 0 else base


def _500_total_line(text: str) -> float | None:
    s = re.sub(r"[↑↓升降\s]", "", text or "")
    slash = re.fullmatch(r"(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)", s)
    if slash:
        a, b = float(slash.group(1)), float(slash.group(2))
        if 0.5 <= a <= 8 and 0.5 <= b <= 8 and abs(a - b) in (0.0, 0.5):
            return (a + b) / 2
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        val = float(s)
        if 0.5 <= val <= 8:
            return val
    return None


def _500_modal_line(values: list[float]) -> float:
    counts: dict[float, int] = {}
    for v in values:
        key = round(v * 4) / 4
        counts[key] = counts.get(key, 0) + 1
    best_cnt = max(counts.values())
    tied = sorted(k for k, c in counts.items() if c == best_cnt)
    return tied[len(tied) // 2]


def _500_quote_rows(html: str) -> list[dict]:
    found = []
    text = html or ""
    marks = [m.start() for m in re.finditer(r'<tr\b[^>]*\bxls="row"', text, re.I)]
    if marks:
        chunks = [text[start:marks[i + 1] if i + 1 < len(marks) else len(text)] for i, start in enumerate(marks)]
    else:
        chunks = [tr for tr in re.findall(r"<tr\b[^>]*>.*?</tr>", text, re.S | re.I) if "pl_table_data" in tr or 'dt="' in tr]
    for tr in chunks:
        title = ""
        titled = re.search(r'title="([^"]+)"', tr)
        if titled:
            title = clean_html_text(titled.group(1))
        link = re.search(r"<a[^>]*>(.*?)</a>", tr, re.S)
        name = title or (clean_html_text(link.group(1)) if link else "")
        triples = []
        for table in re.findall(r"<table[^>]*pl_table_data[^>]*>(.*?)</table>", tr, re.S | re.I):
            cells = [clean_html_text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", table, re.S)]
            cells = [c for c in cells if c and c not in ("-", "—")]
            if len(cells) >= 3:
                triples.append(cells[:3])
        if not triples:
            stamped = re.search(r'\bdt="([^"]+)"', tr)
            parts = [p.strip() for p in stamped.group(1).split(",")] if stamped else []
            if len(parts) >= 6:
                triples = [parts[:3], parts[3:6]]
        if name and triples:
            m_t = re.search(r"\b(\d{2}-\d{2}\s+\d{2}:\d{2})\b", tr)
            found.append({
                "name": name,
                "live": triples[0],
                "open": triples[1] if len(triples) > 1 else None,
                "is_main": bool(re.search(r'>\s*主\s*<|\bttl="zy"', tr)),
                "updated": m_t.group(1) if m_t else "",
            })
    return found


def _500_pick_book(rows: list[dict]) -> dict | None:
    ranked = sorted(rows, key=lambda row: _500_book(row["name"])[0])
    return ranked[0] if ranked and _500_book(ranked[0]["name"])[0] < 9 else None


def _500_cell(text: str) -> str:
    return re.sub(r"[↑↓\s]", "", text or "")


def _format_500_move(book: str, live: str, open_txt: str) -> str:
    return f"{book} 初{open_txt} → 即{live}" if open_txt else f"{book} 即{live}"


def summarize_500_asian_consensus(rows: list[dict]) -> dict | None:
    """Aggregate multi-bookmaker Asian handicap line movement and core water."""
    books: dict[str, dict] = {}
    for row in rows:
        canon, is_core = _500_consensus_book(row.get("name", ""), bool(row.get("is_main")))
        if not canon or canon in books:
            continue
        live_cells = row.get("live") or []
        if len(live_cells) < 3:
            continue
        live_h = _500_water(live_cells[0])[0]
        live_line = _500_handicap_model(live_cells[1])
        live_a = _500_water(live_cells[2])[0]
        if live_h is None or live_line is None or live_a is None:
            continue
        open_line = None
        open_cells = row.get("open")
        if open_cells and len(open_cells) >= 3:
            open_line = _500_handicap_model(open_cells[1])
        books[canon] = {
            "is_core": is_core,
            "live_h": live_h, "live_line": live_line, "live_a": live_a,
            "open_line": open_line,
        }
    if len(books) < 2:
        return None
    all_books = list(books.values())
    core_books = [b for b in all_books if b["is_core"]]
    ref_books = core_books if len(core_books) >= 2 else all_books
    modal_live = _500_modal_line([b["live_line"] for b in ref_books])
    open_vals = [b["open_line"] for b in ref_books if b["open_line"] is not None]
    modal_open = _500_modal_line(open_vals) if open_vals else None
    if modal_live < 0:
        fav_side = "HOME"
    elif modal_live > 0:
        fav_side = "AWAY"
    else:
        avg_h = sum(b["live_h"] for b in ref_books) / len(ref_books)
        avg_a = sum(b["live_a"] for b in ref_books) / len(ref_books)
        fav_side = "HOME" if avg_h <= avg_a else "AWAY"

    with_open = [b for b in all_books if b["open_line"] is not None]
    n_with_open = len(with_open)
    if fav_side == "HOME":
        deepen_cnt = sum(1 for b in with_open if b["live_line"] < b["open_line"] - 1e-6)
        shallow_cnt = sum(1 for b in with_open if b["live_line"] > b["open_line"] + 1e-6)
    else:
        deepen_cnt = sum(1 for b in with_open if b["live_line"] > b["open_line"] + 1e-6)
        shallow_cnt = sum(1 for b in with_open if b["live_line"] < b["open_line"] - 1e-6)

    on_modal = [b for b in ref_books if abs(b["live_line"] - modal_live) < 1e-6] or ref_books
    if fav_side == "HOME":
        fav_water = round(sum(b["live_h"] - 1.0 for b in on_modal) / len(on_modal), 3)
        dog_water = round(sum(b["live_a"] - 1.0 for b in on_modal) / len(on_modal), 3)
    else:
        fav_water = round(sum(b["live_a"] - 1.0 for b in on_modal) / len(on_modal), 3)
        dog_water = round(sum(b["live_h"] - 1.0 for b in on_modal) / len(on_modal), 3)

    if n_with_open >= 2 and deepen_cnt >= max(2, (n_with_open + 1) // 2):
        if fav_water >= 0.95:
            signal = "集体升盘配高水(防强拉阻诱/赢球输盘)"
        elif fav_water <= 0.89:
            signal = "集体升盘配低水(真强正路)"
        else:
            signal = "主流集体升盘"
    elif n_with_open >= 2 and shallow_cnt >= max(2, (n_with_open + 1) // 2):
        signal = "主流集体退盘(热门走弱防冷)"
    elif fav_water >= 0.97:
        signal = "让球方顶高水(穿盘阻力大)"
    elif fav_water <= 0.86:
        signal = "让球方压低水(实盘防范)"
    else:
        signal = "盘水均衡"

    fav_lbl = "主让" if fav_side == "HOME" else "客让"
    live_cn = _fmt_500_ah_line_cn(modal_live)
    line_txt = f"{_fmt_500_ah_line_cn(modal_open)}→{live_cn}" if modal_open is not None else live_cn
    move_txt = f"升{deepen_cnt}/退{shallow_cnt}" if n_with_open else "无初盘"
    summary = (
        f"主流{len(all_books)}家(核{len(core_books)}) {line_txt} [{move_txt}] · "
        f"{fav_lbl}核心均水{fav_water:.2f}/受让{dog_water:.2f} · {signal}"
    )
    return {
        "n_books": len(all_books), "n_core": len(core_books), "fav_side": fav_side,
        "modal_open_line": modal_open, "modal_live_line": modal_live,
        "deepen_cnt": deepen_cnt, "shallow_cnt": shallow_cnt,
        "fav_water": fav_water, "dog_water": dog_water,
        "signal": signal, "summary": summary,
    }


def summarize_500_total_consensus(rows: list[dict]) -> dict | None:
    """Aggregate multi-bookmaker Over/Under totals movement and core water."""
    books: dict[str, dict] = {}
    for row in rows:
        canon, is_core = _500_consensus_book(row.get("name", ""), bool(row.get("is_main")))
        if not canon or canon in books:
            continue
        live_cells = row.get("live") or []
        if len(live_cells) < 3:
            continue
        live_ov = _500_water(live_cells[0])[0]
        live_line = _500_total_line(live_cells[1])
        live_un = _500_water(live_cells[2])[0]
        if live_ov is None or live_line is None or live_un is None:
            continue
        open_line = None
        open_cells = row.get("open")
        if open_cells and len(open_cells) >= 3:
            open_line = _500_total_line(open_cells[1])
        books[canon] = {
            "is_core": is_core,
            "live_ov": live_ov, "live_line": live_line, "live_un": live_un,
            "open_line": open_line,
        }
    if len(books) < 2:
        return None
    all_books = list(books.values())
    core_books = [b for b in all_books if b["is_core"]]
    ref_books = core_books if len(core_books) >= 2 else all_books
    modal_live = _500_modal_line([b["live_line"] for b in ref_books])
    open_vals = [b["open_line"] for b in ref_books if b["open_line"] is not None]
    modal_open = _500_modal_line(open_vals) if open_vals else None

    with_open = [b for b in all_books if b["open_line"] is not None]
    n_with_open = len(with_open)
    up_cnt = sum(1 for b in with_open if b["live_line"] > b["open_line"] + 1e-6)
    down_cnt = sum(1 for b in with_open if b["live_line"] < b["open_line"] - 1e-6)
    on_modal = [b for b in ref_books if abs(b["live_line"] - modal_live) < 1e-6] or ref_books
    over_water = round(sum(b["live_ov"] - 1.0 for b in on_modal) / len(on_modal), 3)
    under_water = round(sum(b["live_un"] - 1.0 for b in on_modal) / len(on_modal), 3)

    if n_with_open >= 2 and up_cnt >= max(2, (n_with_open + 1) // 2):
        signal = "升盘但大球顶高水防诱大" if over_water >= 0.96 else "集体升大球线配低水"
    elif n_with_open >= 2 and down_cnt >= max(2, (n_with_open + 1) // 2):
        signal = "集体降盘看小球"
    elif over_water <= 0.86:
        signal = "平盘大球低水"
    elif under_water <= 0.86:
        signal = "平盘小球低水"
    else:
        signal = "大小均衡"

    line_txt = f"{modal_open:g}→{modal_live:g}" if modal_open is not None else f"{modal_live:g}"
    move_txt = f"升{up_cnt}/降{down_cnt}" if n_with_open else "无初盘"
    summary = (
        f"主流{len(all_books)}家(核{len(core_books)}) {line_txt}球 [{move_txt}] · "
        f"大均水{over_water:.2f}/小均水{under_water:.2f} · {signal}"
    )
    return {
        "n_books": len(all_books), "n_core": len(core_books),
        "modal_open_line": modal_open, "modal_live_line": modal_live,
        "up_cnt": up_cnt, "down_cnt": down_cnt,
        "over_water": over_water, "under_water": under_water,
        "signal": signal, "summary": summary,
    }


def parse_500_asian_html(html: str) -> dict | None:
    rows = _500_quote_rows(html)
    row = _500_pick_book(rows)
    if not row:
        return None
    rank, book = _500_book(row["name"])
    if rank >= 9:
        return None
    live_h, live_line, live_a = _500_water(row["live"][0]), _500_handicap_model(row["live"][1]), _500_water(row["live"][2])
    if live_h[0] is None or live_line is None or live_a[0] is None:
        return None
    open_txt = ""
    if row["open"]:
        open_line = _500_handicap_model(row["open"][1])
        oh, oa = _500_water(row["open"][0]), _500_water(row["open"][2])
        if open_line is not None and oh[1] and oa[1]:
            open_txt = f"{_500_cell(row['open'][1])} {oh[1]}/{oa[1]}"
    live_txt = f"{_500_cell(row['live'][1])} {live_h[1]}/{live_a[1]}"
    text = f"{book}：主({live_line:+g}) {live_h[0]:.3f} | 客 {live_a[0]:.3f}"
    cons = summarize_500_asian_consensus(rows)
    return {"company": book, "line": live_line, "home": live_h[0], "away": live_a[0], "text": text,
            "display": _format_500_move(book, live_txt, open_txt),
            "consensus": cons, "consensus_text": cons["summary"] if cons else ""}


def parse_500_total_html(html: str) -> dict | None:
    rows = _500_quote_rows(html)
    row = _500_pick_book(rows)
    if not row:
        return None
    rank, book = _500_book(row["name"])
    if rank >= 9:
        return None
    over, line, under = _500_water(row["live"][0]), _500_total_line(row["live"][1]), _500_water(row["live"][2])
    if over[0] is None or line is None or under[0] is None:
        return None
    open_txt = ""
    if row["open"] and _500_total_line(row["open"][1]) is not None:
        oh, oa = _500_water(row["open"][0]), _500_water(row["open"][2])
        if oh[1] and oa[1]:
            open_txt = f"{_500_cell(row['open'][1])} {oh[1]}/{oa[1]}"
    live_txt = f"{_500_cell(row['live'][1])} {over[1]}/{under[1]}"
    cons = summarize_500_total_consensus(rows)
    return {"company": book, "line": line, "over": over[0], "under": under[0],
            "display": _format_500_move(book, live_txt, open_txt),
            "consensus": cons, "consensus_text": cons["summary"] if cons else ""}


def _is_1x2_triple(vals: list[float]) -> bool:
    return len(vals) == 3 and all(1.01 < v <= 60.0 for v in vals) and 0.80 <= sum(1.0 / v for v in vals) <= 1.30


def _is_kelly_triple(vals: list[float]) -> bool:
    return len(vals) == 3 and all(0.45 <= v <= 1.55 for v in vals) and 2.15 <= sum(vals) <= 3.50 and sum(1.0 / v for v in vals) > 2.0


def _extract_plain_float_triple(raw_cells: list[str]) -> list[float] | None:
    vals = []
    for c in raw_cells:
        if "%" in c:
            return None
        s = re.sub(r"[↑↓\s初即]", "", c)
        if not re.fullmatch(r"\d+(?:\.\d+)?", s):
            return None
        vals.append(float(s))
    return vals if len(vals) == 3 else None


def parse_500_ouzhi_html(html: str) -> dict | None:
    """Parse 500.com ouzhi-{fid}.shtml mainstream 1X2 odds, dispersion, and Kelly."""
    text = html or ""
    if not text:
        return None
    head = text[:12000]
    idx_live, idx_open = head.find("即时"), head.find("初始")
    side_by_side_live_first = idx_live >= 0 and idx_open >= 0 and idx_live < idx_open

    marks = [m.start() for m in re.finditer(r'<tr\b[^>]*\b(?:xls="row"|ttl="zy")', text, re.I)]
    if marks:
        chunks = [text[start:marks[i + 1] if i + 1 < len(marks) else len(text)] for i, start in enumerate(marks)]
    else:
        chunks = [tr for tr in re.findall(r"<tr\b[^>]*>.*?</tr>", text, re.S | re.I) if "pl_table_data" in tr or 'dt="' in tr]

    books: dict[str, dict] = {}
    for tr in chunks:
        title = ""
        titled = re.search(r'title="([^"]+)"', tr)
        if titled:
            title = clean_html_text(titled.group(1))
        link = re.search(r"<a[^>]*>(.*?)</a>", tr, re.S)
        name = title or (clean_html_text(link.group(1)) if link else "")
        is_main = bool(re.search(r'>\s*主\s*<|\bttl="zy"', tr))
        canon, is_core = _500_consensus_book(name, is_main)
        if not canon or canon in books:
            continue

        open_1x2, live_1x2, kelly_live = None, None, None
        single_1x2_tables = []
        for table in re.findall(r"<table[^>]*pl_table_data[^>]*>(.*?)</table>", tr, re.S | re.I):
            t_rows = []
            for sub_tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S | re.I):
                cells = [clean_html_text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", sub_tr, re.S)]
                cells = [c for c in cells if c and c not in ("-", "—")]
                if len(cells) < 3:
                    continue
                vals = _extract_plain_float_triple(cells[:3])
                if not vals:
                    continue
                if _is_1x2_triple(vals):
                    t_rows.append((vals, sub_tr))
                elif _is_kelly_triple(vals):
                    kelly_live = vals
            if len(t_rows) >= 2 and live_1x2 is None:
                r0_raw, r1_raw = t_rows[0][1], t_rows[1][1]
                r0_live = ("即" in r0_raw or "↑" in r0_raw or "↓" in r0_raw) and ("初" in r1_raw or ("↑" not in r1_raw and "↓" not in r1_raw))
                if r0_live:
                    live_1x2, open_1x2 = t_rows[0][0], t_rows[1][0]
                else:
                    open_1x2, live_1x2 = t_rows[0][0], t_rows[1][0]
            elif len(t_rows) == 1:
                single_1x2_tables.append((t_rows[0][0], table))

        if live_1x2 is None and single_1x2_tables:
            if len(single_1x2_tables) >= 2:
                t0_vals, t0_raw = single_1x2_tables[0]
                t1_vals, _ = single_1x2_tables[1]
                if side_by_side_live_first or "↑" in t0_raw or "↓" in t0_raw or "kl_" in t0_raw:
                    live_1x2, open_1x2 = t0_vals, t1_vals
                else:
                    open_1x2, live_1x2 = t0_vals, t1_vals
            else:
                live_1x2 = single_1x2_tables[0][0]

        if live_1x2 is None:
            stamped = re.search(r'\bdt="([^"]+)"', tr)
            parts = [p.strip() for p in stamped.group(1).split(",")] if stamped else []
            if len(parts) >= 6:
                v0 = _extract_plain_float_triple(parts[:3])
                v1 = _extract_plain_float_triple(parts[3:6])
                if v0 and v1 and _is_1x2_triple(v0) and _is_1x2_triple(v1):
                    if side_by_side_live_first:
                        live_1x2, open_1x2 = v0, v1
                    else:
                        open_1x2, live_1x2 = v0, v1
        if live_1x2:
            books[canon] = {"is_core": is_core, "open": open_1x2, "live": live_1x2, "kelly": kelly_live}

    has_sharp = any(k in books for k in ("平博", "皇冠", "Bet365", "沙巴"))
    if len(books) < 2 and not has_sharp:
        return None
    all_b = list(books.values())
    n_books = len(all_b)
    live_avg = [round(sum(b["live"][i] for b in all_b) / n_books, 2) for i in range(3)]
    open_b = [b for b in all_b if b["open"]]
    open_avg = [round(sum(b["open"][i] for b in open_b) / len(open_b), 2) for i in range(3)] if open_b else None
    delta = [round(live_avg[i] - open_avg[i], 2) for i in range(3)] if open_avg else None
    fav_idx = min(range(3), key=lambda i: live_avg[i])
    fav_drop_cnt = sum(1 for b in open_b if b["live"][fav_idx] < b["open"][fav_idx] - 0.01)
    fav_rise_cnt = sum(1 for b in open_b if b["live"][fav_idx] > b["open"][fav_idx] + 0.01)

    probs_list = []
    for b in all_b:
        invs = [1.0 / v for v in b["live"]]
        s_inv = sum(invs)
        probs_list.append([x / s_inv for x in invs])
    prob_std = []
    for i in range(3):
        mean_p = sum(p[i] for p in probs_list) / n_books
        var_p = sum((p[i] - mean_p) ** 2 for p in probs_list) / n_books
        prob_std.append(round(var_p ** 0.5, 4))

    kelly_b = [b["kelly"] for b in all_b if b["kelly"]]
    kelly_avg = [round(sum(k[i] for k in kelly_b) / len(kelly_b), 3) for i in range(3)] if kelly_b else None
    kelly_max = [round(max(k[i] for k in kelly_b), 3) for i in range(3)] if kelly_b else None
    kelly_warn = bool(kelly_avg and kelly_max and (kelly_avg[fav_idx] >= 0.98 or kelly_max[fav_idx] >= 1.02))

    key_books = {}
    for kb in ("平博", "皇冠", "Bet365", "澳门", "威廉希尔", "立博"):
        if kb in books and len(key_books) < 5:
            bk = books[kb]
            lv = "/".join(f"{v:.2f}" for v in bk["live"])
            if bk["open"]:
                op = "/".join(f"{v:.2f}" for v in bk["open"])
                key_books[kb] = f"初{op}→即{lv}"
            else:
                key_books[kb] = f"即{lv}"

    fav_lbl = ("主胜", "平局", "客胜")[fav_idx]
    avg_txt = f"均欧{'/'.join(f'{v:.2f}' for v in live_avg)}"
    if open_avg:
        avg_txt = f"初{'/'.join(f'{v:.2f}' for v in open_avg)}→即{'/'.join(f'{v:.2f}' for v in live_avg)}"
    move_txt = f"{fav_lbl}降{fav_drop_cnt}/升{fav_rise_cnt}" if open_b else "无初盘"
    k_txt = f" · 凯利均{kelly_avg[fav_idx]:.2f}/高{kelly_max[fav_idx]:.2f}" + ("(偏高警惕)" if kelly_warn else "") if kelly_avg else ""
    summary = f"百家欧指{n_books}家 {avg_txt} [{move_txt}] · 概率离散{max(prob_std):.3f}{k_txt}"
    return {
        "n_books": n_books,
        "open_avg": open_avg,
        "live_avg": live_avg,
        "delta": delta,
        "pin_live": books["平博"]["live"] if "平博" in books else None,
        "fav_idx": fav_idx,
        "fav_drop_cnt": fav_drop_cnt,
        "fav_rise_cnt": fav_rise_cnt,
        "prob_std": prob_std,
        "kelly_avg": kelly_avg,
        "kelly_max": kelly_max,
        "kelly_warn": kelly_warn,
        "key_books": key_books,
        "summary": summary,
    }


def diagnose_500_euro_asian(jc: dict) -> dict | None:
    """Cross-check 1X2 fair win probability against Asian Handicap line and water."""
    oz = jc.get("ouzhi_500") if isinstance(jc.get("ouzhi_500"), dict) else {}
    euro_ref = (
        market.triple(jc.get("euro_pin"))
        or market.triple(oz.get("pin_live"))
        or market.triple(jc.get("euro"))
        or market.triple(oz.get("live_avg"))
    )
    if not euro_ref:
        return None
    ah500 = jc.get("ah_500") if isinstance(jc.get("ah_500"), dict) else {}
    cons = ah500.get("consensus") if isinstance(ah500.get("consensus"), dict) else {}
    ah_line = None
    fav_water = None
    if cons.get("modal_live_line") is not None and cons.get("fav_water") is not None:
        ah_line = float(cons["modal_live_line"])
        fav_water = float(cons["fav_water"])
    elif ah500.get("line") is not None and ah500.get("home") and ah500.get("away"):
        ah_line = float(ah500["line"])
        fav_water = float(ah500["home"] - 1.0) if ah_line <= 0 else float(ah500["away"] - 1.0)
    else:
        parsed = parse_asian_line_str(str(jc.get("asian") or jc.get("ns_asian") or ""))
        if parsed and parsed.get("home_handicap") is not None:
            ah_line = float(parsed["home_handicap"])
            h_o, a_o = parsed.get("home_odds"), parsed.get("away_odds")
            if ah_line <= 0 and h_o:
                fav_water = float(h_o) - 1.0
            elif ah_line > 0 and a_o:
                fav_water = float(a_o) - 1.0
    if ah_line is None or fav_water is None:
        return None

    from modeling.devig import devig_1x2
    dv = devig_1x2(*euro_ref, method="shin")
    p_home, p_away = float(dv["home"]), float(dv["away"])
    if ah_line < 0:
        fav_side = "HOME"
    elif ah_line > 0:
        fav_side = "AWAY"
    else:
        fav_side = "HOME" if p_home >= p_away else "AWAY"
    actual_mag = abs(ah_line)
    p_fav = p_home if fav_side == "HOME" else p_away
    raw_fav_odds = float(euro_ref[0 if fav_side == "HOME" else 2])
    if p_fav < 0.39:
        expected_mag = 0.0
    elif p_fav < 0.45:
        expected_mag = 0.25
    elif p_fav < 0.525:
        expected_mag = 0.50
    elif p_fav < 0.595:
        expected_mag = 0.75
    elif p_fav < 0.655:
        expected_mag = 1.00
    elif p_fav < 0.710:
        expected_mag = 1.25
    elif p_fav < 0.760:
        expected_mag = 1.50
    elif p_fav < 0.805:
        expected_mag = 1.75
    else:
        expected_mag = 2.00
    line_gap = round(actual_mag - expected_mag, 2)
    fav_lbl = "主" if fav_side == "HOME" else "客"
    if (line_gap >= 0.25 and fav_water >= 0.94) or line_gap >= 0.50:
        status = "盘硬水虚(欧亚倒挂)"
        summary = (
            f"欧亚倒挂预警：{fav_lbl}欧赔{raw_fav_odds:.2f}(去水{p_fav*100:.1f}%)理论仅支撑让{expected_mag:g}球，"
            f"亚盘却硬开让{actual_mag:g}球配高水{fav_water:.2f}，防诱上/赢球输盘或冷平"
        )
    elif (line_gap <= -0.25 and fav_water >= 0.90) or line_gap <= -0.50:
        status = "亚盘开浅(开软防冷)"
        summary = (
            f"亚盘开软预警：{fav_lbl}欧赔{raw_fav_odds:.2f}(去水{p_fav*100:.1f}%)理论支撑让{expected_mag:g}球，"
            f"亚盘仅开让{actual_mag:g}球配水{fav_water:.2f}，机构信心不足防冷"
        )
    else:
        status = "欧亚吻合"
        summary = f"欧亚盘口折算吻合({fav_lbl}让{actual_mag:g}球 vs 理论{expected_mag:g}球，水{fav_water:.2f})"
    return {
        "status": status, "fav_side": fav_side, "p_fav": round(p_fav, 4),
        "raw_fav_odds": round(raw_fav_odds, 2), "expected_mag": expected_mag,
        "actual_mag": actual_mag, "line_gap": line_gap, "fav_water": round(fav_water, 3),
        "summary": summary,
    }


def compute_500_changes(jc: dict, prev_d: dict | None, init_d: dict | None) -> dict | None:
    """Compute cross-round deltas for 500.com ah_500, ou_500, and ouzhi_500 vs prev and init."""
    def _diff_against(ref: dict | None, label: str) -> tuple[dict | None, list[str], str]:
        if not isinstance(ref, dict):
            return None, [], ""
        out: dict = {}
        alerts: list[str] = []
        parts: list[str] = []

        cur_ah = jc.get("ah_500") if isinstance(jc.get("ah_500"), dict) else None
        ref_ah = ref.get("ah_500") if isinstance(ref.get("ah_500"), dict) else None
        if cur_ah and ref_ah:
            c_cons = cur_ah.get("consensus") if isinstance(cur_ah.get("consensus"), dict) else {}
            r_cons = ref_ah.get("consensus") if isinstance(ref_ah.get("consensus"), dict) else {}
            c_line = c_cons.get("modal_live_line") if c_cons.get("modal_live_line") is not None else cur_ah.get("line")
            r_line = r_cons.get("modal_live_line") if r_cons.get("modal_live_line") is not None else ref_ah.get("line")
            c_fw = c_cons.get("fav_water")
            r_fw = r_cons.get("fav_water")
            ah_d: dict = {}
            if c_line is not None and r_line is not None:
                ld = round(float(c_line) - float(r_line), 2)
                if abs(ld) >= 0.01:
                    ah_d["line_delta"] = ld
                    parts.append(f"500亚盘变盘{ld:+g}")
                    if abs(ld) >= 0.25:
                        alerts.append(f"500亚盘{label}变盘{ld:+g}")
            if c_fw is not None and r_fw is not None:
                fwd = round(float(c_fw) - float(r_fw), 3)
                if abs(fwd) >= 0.02:
                    ah_d["fav_water_delta"] = fwd
                    parts.append(f"500亚盘让方水{fwd:+.2f}")
                    if abs(fwd) >= 0.06:
                        alerts.append(f"500亚盘{label}让方水{fwd:+.2f}")
            if ah_d:
                out["ah"] = ah_d

        cur_ou = jc.get("ou_500") if isinstance(jc.get("ou_500"), dict) else None
        ref_ou = ref.get("ou_500") if isinstance(ref.get("ou_500"), dict) else None
        if cur_ou and ref_ou:
            c_cons = cur_ou.get("consensus") if isinstance(cur_ou.get("consensus"), dict) else {}
            r_cons = ref_ou.get("consensus") if isinstance(ref_ou.get("consensus"), dict) else {}
            c_line = c_cons.get("modal_live_line") if c_cons.get("modal_live_line") is not None else cur_ou.get("line")
            r_line = r_cons.get("modal_live_line") if r_cons.get("modal_live_line") is not None else ref_ou.get("line")
            c_ow = c_cons.get("over_water")
            r_ow = r_cons.get("over_water")
            ou_d: dict = {}
            if c_line is not None and r_line is not None:
                ld = round(float(c_line) - float(r_line), 2)
                if abs(ld) >= 0.01:
                    ou_d["line_delta"] = ld
                    parts.append(f"500大小变盘{ld:+g}")
                    if abs(ld) >= 0.25:
                        alerts.append(f"500大小{label}变盘{ld:+g}")
            if c_ow is not None and r_ow is not None:
                owd = round(float(c_ow) - float(r_ow), 3)
                if abs(owd) >= 0.02:
                    ou_d["over_water_delta"] = owd
                    parts.append(f"500大球水{owd:+.2f}")
                    if abs(owd) >= 0.06:
                        alerts.append(f"500大球{label}水{owd:+.2f}")
            if ou_d:
                out["ou"] = ou_d

        cur_oz = jc.get("ouzhi_500") if isinstance(jc.get("ouzhi_500"), dict) else None
        ref_oz = ref.get("ouzhi_500") if isinstance(ref.get("ouzhi_500"), dict) else None
        if cur_oz and ref_oz and cur_oz.get("live_avg") and ref_oz.get("live_avg"):
            c_avg = cur_oz["live_avg"]
            r_avg = ref_oz["live_avg"]
            avg_d = [round(float(c_avg[i]) - float(r_avg[i]), 2) for i in range(3)]
            if any(abs(x) >= 0.02 for x in avg_d):
                oz_d: dict = {"live_avg_delta": avg_d}
                fav_i = cur_oz.get("fav_idx")
                if fav_i in (0, 1, 2) and abs(avg_d[fav_i]) >= 0.06:
                    fav_lbl = ("主胜", "平局", "客胜")[fav_i]
                    alerts.append(f"500欧指{label}{fav_lbl}{avg_d[fav_i]:+.2f}")
                parts.append(f"500均欧{avg_d[0]:+.2f}/{avg_d[1]:+.2f}/{avg_d[2]:+.2f}")
                out["ouzhi"] = oz_d

        txt = f"{label}: " + " · ".join(parts) if parts else ""
        return (out or None), alerts, txt

    vs_prev, prev_alerts, prev_txt = _diff_against(prev_d, "较上轮")
    same_init = (init_d is prev_d) or (
        isinstance(init_d, dict) and isinstance(prev_d, dict)
        and init_d.get("ah_500") == prev_d.get("ah_500")
        and init_d.get("ouzhi_500") == prev_d.get("ouzhi_500")
        and init_d.get("ou_500") == prev_d.get("ou_500")
    )
    vs_init, init_alerts, init_txt = (None, [], "") if same_init else _diff_against(init_d, "较初录")
    if not vs_prev and not vs_init:
        return None
    alerts = list(dict.fromkeys(prev_alerts + init_alerts))
    summary = " | ".join(t for t in (prev_txt, init_txt) if t)
    return {"vs_prev": vs_prev, "vs_init": vs_init, "alerts": alerts, "summary": summary}


def parse_500_shuju_html(html: str, home: str = "", away: str = "", kickoff_ts: float | None = None) -> dict | None:
    """Extract standings, H2H, recent form/handicap rate, and 4-day congestion from shuju-{fid}.shtml."""
    raw = html or ""
    if not raw:
        return None
    cleaned = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    cleaned = re.sub(r"</?(?:br|p|tr|div|li|h[1-6]|table|tbody|thead)\b[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"</?(?:td|th)\b[^>]*>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = html_lib.unescape(cleaned).replace("\xa0", " ")
    lines = [" ".join(ln.split()) for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if ln]
    full_text = "\n".join(lines)

    standings_parts = []
    for team, lbl in ((home, "主"), (away, "客")):
        if not team:
            continue
        pat = re.compile(rf"(?:{re.escape(team)}\s*[\[【(（]?\s*(?:联赛|排名)?\s*(\d{{1,2}})\s*[\]】)）]?|总成绩[^\n]{{0,30}})")
        found = None
        for idx, ln in enumerate(lines):
            if team in ln and any(k in ln for k in ("排名", "第", "[")):
                m_rank = re.search(r"[\[【(（]?\s*(?:排名|第)?\s*(\d{1,2})\s*(?:名)?[\]】)）]?", ln[ln.find(team) + len(team):])
                if m_rank:
                    snippet = ln[:60]
                    for j in range(idx + 1, min(idx + 5, len(lines))):
                        if re.match(r"^(?:总成绩|总)\b", lines[j]):
                            snippet = f"{lbl}排名{m_rank.group(1)}({lines[j][:40]})"
                            break
                    else:
                        snippet = f"{lbl}排名{m_rank.group(1)}"
                    found = snippet
                    break
            elif re.match(r"^(?:总成绩|总)\b", ln) and pat.search(ln):
                found = f"{lbl}{ln[:40]}"
        if found:
            standings_parts.append(found)
    standings = " | ".join(standings_parts)

    m_h2h = re.search(r"双方近\s*\d+\s*(?:次|场)(?:交战|交锋)[^\n。；]{4,90}", full_text)
    h2h = " ".join(m_h2h.group(0).split())[:80] if m_h2h else ""

    recent_list = []
    for m_rec in re.finditer(r"近\s*\d+\s*场(?:战绩)?[^\n。；]{4,90}", full_text):
        seg = " ".join(m_rec.group(0).split())[:90]
        if seg.startswith("双方近") or "交战" in seg or "交锋" in seg:
            continue
        if seg not in recent_list:
            recent_list.append(seg)
        if len(recent_list) >= 2:
            break
    recent = "；".join(recent_list)

    future_warns = []
    if kickoff_ts:
        ko_date = datetime.fromtimestamp(float(kickoff_ts), BJ_TZ).date()
        for m_fut in re.finditer(r"未来(?:赛事|三场|赛程)", full_text):
            chunk = full_text[m_fut.end():m_fut.end() + 600]
            for f_ln in chunk.splitlines():
                m_dt = re.search(r"(?:(\d{4})-)?(\d{2})-(\d{2})", f_ln)
                if not m_dt:
                    continue
                yr = int(m_dt.group(1)) if m_dt.group(1) else ko_date.year
                mo, dy = int(m_dt.group(2)), int(m_dt.group(3))
                if not m_dt.group(1):
                    if ko_date.month == 12 and mo == 1:
                        yr += 1
                    elif ko_date.month == 1 and mo == 12:
                        yr -= 1
                try:
                    f_date = datetime(yr, mo, dy).date()
                except ValueError:
                    continue
                gap_days = (f_date - ko_date).days
                if 1 <= gap_days <= 4:
                    warn = f"密集赛程预警: {gap_days}天后有下一场赛事({f_ln[:36]})"
                    if warn not in future_warns:
                        future_warns.append(warn)
                    break
            if len(future_warns) >= 2:
                break
    future = "；".join(future_warns)

    parts = [p for p in (standings, h2h, recent, future) if p]
    if not parts:
        return None
    summary = " | ".join(parts)[:200]
    return {"standings": standings, "h2h": h2h, "recent": recent, "future": future, "summary": summary}


def _get_500_html(session: requests.Session, url: str, cb_state: dict | None) -> str | None:
    if not PROXY_500_URL or (cb_state and cb_state.get("tripped")):
        return None
    sep = "&" if "?" in PROXY_500_URL else "?"
    try:
        resp = session.get(f"{PROXY_500_URL}{sep}url={quote(url, safe='')}", timeout=(6, 12))
    except Exception:
        return None
    html = ""
    if resp.status_code == 200:
        resp.encoding = "gb18030"
        html = resp.text or ""
    if resp.status_code in (401, 403, 429, 567) or "Security Verification" in html or ("EO_Bot_Ssid" in html and len(html) < 5000):
        reason = f"HTTP {resp.status_code}" if resp.status_code in (401, 403, 429, 567) else "人机验证"
        trip_500(cb_state, reason, 1800)
        return None
    return html or None


def fetch_500_lines(
    session: requests.Session,
    fid: str,
    cb_state: dict | None = None,
    include_ouzhi: bool = True,
    include_shuju: bool = False,
    home: str = "",
    away: str = "",
    kickoff_ts: float | None = None,
) -> dict:
    """赛前亚盘、大小球、百家欧指与数据分析抓取。带防反爬熔断与间隔节流。"""
    out = {}
    if not fid or not PROXY_500_URL or (cb_state and cb_state.get("tripped")):
        return out
    pages = [
        ("ah", "yazhi", parse_500_asian_html),
        ("ou", "daxiao", parse_500_total_html),
    ]
    if include_ouzhi:
        pages.append(("ouzhi", "ouzhi", parse_500_ouzhi_html))
    if include_shuju:
        pages.append(("shuju", "shuju", lambda h: parse_500_shuju_html(h, home=home, away=away, kickoff_ts=kickoff_ts)))
    for key, slug, parser in pages:
        html = _get_500_html(session, f"https://odds.500.com/fenxi/{slug}-{fid}.shtml", cb_state)
        parsed = parser(html) if html else None
        if parsed:
            out[key] = parsed
        if cb_state and cb_state.get("tripped"):
            break
        time.sleep(0.25)
    return out


def build_betfair_500_html(bf500: dict | None) -> str:
    if not bf500 or not bf500.get("sides") or (bf500["total_vol"] <= 0 and not bf500["big_trades"]):
        return ""
    rows = []
    for s in bf500["sides"]:
        k = s["key"]
        b_vol, s_vol = bf500["big_summary"].get(k, [0, 0])
        hot_c = "#dc2626" if s["hot_num"] >= 40 else ("#16a34a" if s["hot_num"] <= -30 else "#334155")
        pnl_c = "#dc2626" if s["pnl"].startswith("-") else "#16a34a"
        bs_txt = f"<span style='color:#16a34a;'>买{b_vol:,}</span> / <span style='color:#dc2626;'>卖{s_vol:,}</span>" if (b_vol or s_vol) else "-"
        rows.append(f"""
        <tr>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;font-weight:600;">{s['name']}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:center;font-weight:600;">{s['prop']}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:center;">{s['price']}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;">{s['vol']:,}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;color:{pnl_c};">{s['pnl']}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:center;color:{hot_c};font-weight:700;">{s['hot']}</td>
          <td style="padding:4px 6px;border-bottom:1px solid #e2e8f0;text-align:right;font-size:11.5px;">{bs_txt}</td>
        </tr>""")
    top_trades_html = ""
    if bf500["big_trades"]:
        t_items = [
            f"<span style='background:{'#dcfce7' if t['side']=='买' else '#fee2e2'};color:{'#15803d' if t['side']=='买' else '#b91c1c'};font-weight:700;padding:1px 5px;border-radius:3px;'>{t['dir']}{t['side']} {t['vol']:,}</span><span style='color:#64748b;font-size:11px;'>({t['time']})</span>"
            for t in bf500["big_trades"][:4]
        ]
        top_trades_html = f"<div style='padding:5px 8px;background:#fff7ed;border-top:1px solid #fed7aa;font-size:11.5px;color:#7c2d12;line-height:1.7;'><strong>🔥 最大单笔：</strong>{' &nbsp;|&nbsp; '.join(t_items)}</div>"
    return f"""
    <div style="border:1px solid #fed7aa;border-radius:8px;overflow:hidden;margin:8px 0;font-size:12px;">
      <div style="background:#fff7ed;padding:5px 10px;font-weight:700;color:#9a3412;border-bottom:1px solid #fed7aa;">
        🏦 500必发成交与大单分布 <span style="font-weight:400;color:#c2410c;">(总成交：{bf500['total_vol']:,} 港币)</span>
      </div>
      <table style="width:100%;border-collapse:collapse;font-size:12px;background:#ffffff;">
        <tr style="background:#fffbeb;color:#78350f;font-size:11.5px;">
          <th style="padding:4px 6px;text-align:left;border-bottom:1px solid #fde68a;">方向</th>
          <th style="padding:4px 6px;text-align:center;border-bottom:1px solid #fde68a;">必发比例</th>
          <th style="padding:4px 6px;text-align:center;border-bottom:1px solid #fde68a;">成交价</th>
          <th style="padding:4px 6px;text-align:right;border-bottom:1px solid #fde68a;">成交量</th>
          <th style="padding:4px 6px;text-align:right;border-bottom:1px solid #fde68a;">庄家盈亏</th>
          <th style="padding:4px 6px;text-align:center;border-bottom:1px solid #fde68a;">冷热</th>
          <th style="padding:4px 6px;text-align:right;border-bottom:1px solid #fde68a;">大单买/卖</th>
        </tr>
        {''.join(rows)}
      </table>
      {top_trades_html}
    </div>"""


# ================= 三方印证分析（竞彩 × 欧亚 × PM，纯数字展示） =================
def extract_pm_hda(jc: dict, pm: dict | None) -> list[dict | None]:
    if not pm or not pm.get("1x2"):
        return [None, None, None]
    h_en, a_en = _get_en_pair(jc)
    res = [None, None, None]
    for k, v in pm["1x2"].items():
        if k.lower() in ("平局", "draw"):
            res[1] = v
        else:
            home_ok = k.lower() == "home" or _en_team_match(h_en, k)
            away_ok = k.lower() == "away" or _en_team_match(a_en, k)
            if home_ok and not away_ok and res[0] is None:
                res[0] = v
            elif away_ok and not home_ok and res[2] is None:
                res[2] = v
    return res


def build_cross_validation(jc: dict, pm: dict | None) -> tuple[str, dict]:
    jc_p = norm_probs(jc.get("had"))
    eu_p = norm_probs(jc.get("euro_pin") or jc.get("euro"))
    observed = extract_pm_hda(jc, pm)
    pm_hda = [x if market.pm_effective(x) else None for x in observed]
    pm_p = [x["prob"] if x else None for x in pm_hda]
    has_eu, has_pm = eu_p is not None, any(observed)

    if not any([jc_p, has_eu, has_pm]):
        return "", {}
    if jc_p and not has_eu and not has_pm:
        compact_html = f"""
        <div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:9px 12px;margin:10px 0;font-size:13px;color:#334155;">
          <strong>📊 竞彩隐含概率：</strong>
          主胜({jc['home']}) <strong>{jc_p[0]:.1f}%</strong> &nbsp;|&nbsp;
          平局 <strong>{jc_p[1]:.1f}%</strong> &nbsp;|&nbsp;
          客胜({jc['away']}) <strong>{jc_p[2]:.1f}%</strong>
          <span style="color:#94a3b8;font-size:12px;margin-left:6px;">(暂缺欧赔与PM盘口)</span>
        </div>"""
        return compact_html, {"jc_only_probs": jc_p, "verdict": "仅竞彩数据，暂缺欧赔与PM交叉印证"}

    labels = [f"主胜 ({jc['home']})", "平局", f"客胜 ({jc['away']})"]
    rows_html, summary_rows = [], []
    for i in range(3):
        row_bg = "#ffffff" if i % 2 == 0 else "#f8fafc"
        jp = f"<strong>{jc_p[i]:.1f}%</strong>" if jc_p else "-"
        ep = f"<strong>{eu_p[i]:.1f}%</strong>" if eu_p else "-"
        if pm_hda[i]:
            obi = pm_hda[i]["obi"]
            obi_c = "#15803d" if (obi or 0) >= 0.1 else ("#dc2626" if (obi or 0) <= -0.1 else "#64748b")
            pp = f"<strong>{pm_p[i]:.1f}%</strong> <span style='color:{obi_c};font-size:12px;font-weight:600;'>(OBI {format(obi, '+.2f') if obi is not None else '缺失'})</span>"
        elif observed[i] and market.number(observed[i].get("prob")) is not None:
            pp = f"<span style='color:#94a3b8;'>{market.number(observed[i]['prob']):.1f}% · 仅观察（未达有效门槛）</span>"
        else:
            pp = "-"
        rows_html.append(f"""
        <tr style="background:{row_bg};">
          <td style="padding:7px 10px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#0f172a;">{labels[i]}</td>
          <td style="padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:center;color:#0f172a;">{jp}</td>
          <td style="padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:center;color:#0369a1;">{ep}</td>
          <td style="padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:center;color:#0f172a;">{pp}</td>
        </tr>""")
        summary_rows.append({"方向": labels[i], "竞彩概率": jc_p[i] if jc_p else None, "欧赔概率": eu_p[i] if eu_p else None, "PM概率": pm_p[i], "PM_OBI": pm_hda[i]["obi"] if pm_hda[i] else None})

    verdict = ""
    kv = jc.get("kelly_var")
    if jc_p and market.favorite(jc) and market.benchmark(jc)[0] != "Betfair":
        fav_i = market.SIDES.index(market.favorite(jc))
        fav_name = ["主胜", "平局", "客胜"][fav_i]
        d_eu = (jc_p[fav_i] - eu_p[fav_i]) if eu_p else 0.0
        d_pm = (jc_p[fav_i] - pm_p[fav_i]) if pm_p[fav_i] is not None else 0.0
        fav_obi_raw = pm_hda[fav_i]["obi"] if pm_hda[fav_i] else None
        fav_obi = market.pm_adjusted_obi(pm_hda[fav_i], pm_hda) if pm_hda[fav_i] else None
        fav_kv = kv[fav_i] if kv else None

        if d_eu >= 2.0 and (d_pm >= 2.0 or (fav_obi is not None and fav_obi <= -0.20)):
            verdict = f"⚠️ <strong style='color:#b91c1c;'>三方背离预警</strong>：竞彩单边压低{fav_name}（比欧赔高+{d_eu:.1f}%），但欧赔与PM未跟进且卖压明显，谨防大热不胜！"
        elif fav_kv is not None and fav_kv >= 0.15:
            verdict = f"⚠️ <strong style='color:#b91c1c;'>庄家分歧预警</strong>：热门{fav_name}凯利方差偏高({fav_kv:.2f})，欧洲庄家意见不统一，建议结合必发/PM防冷。"
        elif eu_p and pm_p[fav_i] is not None and abs(d_eu) <= 1.5 and abs(d_pm) <= 2.5 and (fav_obi is None or fav_obi >= 0):
            verdict = f"✅ <strong style='color:#15803d;'>三方共振</strong>：竞彩({jc_p[fav_i]}%)、欧赔({eu_p[fav_i]}%)、PM({pm_p[fav_i]}%)对{fav_name}高度一致，盘口无明显卖压。"
        elif fav_obi is not None and fav_obi <= -0.30:
            obi_lbl = f"相对OBI {fav_obi:+.2f}/原始 {fav_obi_raw:+.2f}" if (fav_obi_raw is not None and abs(fav_obi - fav_obi_raw) > 1e-4) else f"OBI {fav_obi:+.2f}"
            verdict = f"⚠️ <strong style='color:#b45309;'>资金面警示</strong>：热门{fav_name}在PM端卖盘压制（{obi_lbl}），建议结合亚指与必发盘口防冷。"
        else:
            verdict = f"ℹ️ <strong>常规格局</strong>：热门方向为{fav_name}，概率差处于常规区间，结合亚指与临场水位判断。"

    html = f"""
    <div style="background:#ffffff;border:1px solid #c7d2fe;border-radius:10px;overflow:hidden;margin:12px 0;font-size:13px;">
      <div style="background:#e0e7ff;padding:8px 12px;font-weight:700;color:#312e81;border-bottom:1px solid #c7d2fe;">
        ⚖️ 三方概率与资金印证（竞彩 × 欧赔 × Polymarket）
      </div>
      <table style="width:100%;border-collapse:collapse;font-size:13px;background:#ffffff;">
        <tr style="background:#eef2ff;color:#3730a3;font-size:12px;">
          <th style="padding:7px 10px;text-align:left;border-bottom:1px solid #c7d2fe;">方向</th>
          <th style="padding:7px 10px;text-align:center;border-bottom:1px solid #c7d2fe;">竞彩隐含概率</th>
          <th style="padding:7px 10px;text-align:center;border-bottom:1px solid #c7d2fe;">欧赔隐含概率</th>
          <th style="padding:7px 10px;text-align:center;border-bottom:1px solid #c7d2fe;">PM 支持率 / OBI</th>
        </tr>
        {''.join(rows_html)}
      </table>
      {f"<div style='padding:8px 12px;background:#f8fafc;color:#334155;line-height:1.65;font-size:12.5px;border-top:1px solid #e2e8f0;'>{verdict}</div>" if verdict else ""}
    </div>"""
    return html, {"table": summary_rows, "verdict": re.sub(r"<[^>]+>", "", verdict)}


# ================= 自动打标 & 写入 records.csv =================
def evaluate_signal_tags(
    jc: dict,
    init_d: dict,
    pm: dict | None,
    euro_flag: bool,
    quant: dict | None = None,
) -> list[str]:
    cold_tags, steady_tags = [], []
    has_valid_had = bool(jc["had"] and len(jc["had"]) >= 3 and all(x is not None for x in jc["had"][:3]))
    favorite = market.favorite(jc)
    fav_idx = market.SIDES.index(favorite) if favorite else None

    kv = jc.get("kelly_var")
    if fav_idx is not None and has_valid_had and kv and len(kv) >= 3:
        fav_kv = kv[fav_idx]
        max_kv = max(kv)
        spread_kv = max_kv - min(kv)
        fav_odd = float(jc["had"][fav_idx])
        if fav_kv >= 0.15 or max_kv >= 0.22 or (spread_kv >= 0.12 and fav_odd <= 1.85):
            cold_tags.append("[冷-凯利分歧]")

    bf500 = jc.get("bf500")
    hot = market.heat(jc).get(favorite)
    if hot is not None and (bf500.get("total_vol") or 0) >= 30000 and hot >= 70:
        cold_tags.append("[冷-必发过热]")

    pm_top_obi = None
    if pm and fav_idx is not None:
        hda_quotes = extract_pm_hda(jc, pm)
        quote = hda_quotes[fav_idx]
        if market.pm_effective(quote):
            pm_top_obi = market.pm_adjusted_obi(quote, hda_quotes)
            ref = norm_probs(jc.get("euro_pin") or jc.get("euro"))
            if (ref and pm_top_obi is not None and quote["prob"] >= 50
                    and pm_top_obi <= -0.30 and ref[fav_idx] - quote["prob"] >= 2.5):
                cold_tags.append("[冷-PM卖压]")

    # Score-contract turnover alone has no directional interpretation.
    if not cold_tags and fav_idx is not None and has_valid_had:
        alert = (quant or {}).get("upset_alert") or {}
        if not alert or ("favorite" in alert and not alert["favorite"]):
            return []
        u_score = int(alert.get("score") or 0)
        pin = jc.get("pin_factor") or {}
        pin_evs = pin.get("jc_evs") or pin.get("evs") or []
        fav_ev = pin_evs[fav_idx] if len(pin_evs) == 3 and pin_evs[fav_idx] is not None else None
        fav_kv = jc["kelly_var"][fav_idx] if (jc.get("kelly_var") and len(jc["kelly_var"]) == 3) else None

        # 检查欧赔/平博热门是否同步下调（机构真看好，而非竞彩单边压低）
        eu_field = "euro_pin" if jc.get("euro_pin") else "euro"
        feed = "pin_feed" if eu_field=="euro_pin" else "euro_feed"
        cur_eu = jc.get(eu_field)
        init_eu = init_d.get(eu_field) if jc.get(feed) and jc[feed]==init_d.get(feed) else None
        eu_drop = None
        if (
            cur_eu and init_eu and len(cur_eu) >= 3 and len(init_eu) >= 3
            and cur_eu[fav_idx] is not None and init_eu[fav_idx] is not None
        ):
            eu_drop = float(cur_eu[fav_idx]) - float(init_eu[fav_idx])

        jc_drop = None
        if init_d.get("had") and len(init_d["had"]) >= 3 and init_d["had"][fav_idx] is not None:
            jc_drop = float(jc["had"][fav_idx]) - float(init_d["had"][fav_idx])

        parity = ((quant or {}).get("microstructure") or {}).get("commission_parity") or {}
        fav_side_key = ("home", "draw", "away")[fav_idx]
        is_bf_true_hot = fav_side_key in (parity.get("true_hot_sides") or [])
        is_bf_lay_pressure = fav_side_key in (parity.get("lay_pressure_sides") or [])

        # 基础安全闸门：冷门分 < 30、热门相对同场另两项无明显负EV偏移(考虑竞彩天然12~15%抽水)、无PM明显卖压、无必发高水抛压
        other_evs = [float(pin_evs[i]) for i in range(3) if i != fav_idx and len(pin_evs) == 3 and pin_evs[i] is not None]
        ev_healthy = True
        if fav_ev is not None:
            if other_evs:
                ev_healthy = float(fav_ev) >= (sum(other_evs) / len(other_evs) - 6.0)
            else:
                ev_healthy = float(fav_ev) >= -16.0
        safe_gate = (
            u_score < 30
            and ev_healthy
            and (pm_top_obi is None or pm_top_obi >= -0.05)
            and not is_bf_lay_pressure
        )
        if safe_gate:
            # [稳-低赔防范]：机构欧赔收敛(<=0.06)且未背离，配合欧赔下降或必发扣佣倒挂真热
            kv_tight = fav_kv is not None and fav_kv <= 0.06
            if kv_tight and ((eu_drop is not None and eu_drop <= -0.02) or is_bf_true_hot):
                steady_tags.append("[稳-低赔防范]")
            # [稳-多维共振]：竞彩与欧赔同步下调(<= -0.02)，且PM买盘正向(>=0.05)或必发扣佣倒挂真热
            if (
                jc_drop is not None and jc_drop <= -0.02
                and eu_drop is not None and eu_drop <= -0.02
                and ((pm_top_obi is not None and pm_top_obi >= 0.05) or is_bf_true_hot)
            ):
                steady_tags.append("[稳-多维共振]")

    return cold_tags if cold_tags else steady_tags


def upsert_records_csv(items: list, biz_date: str, ai_map: dict | None = None):
    rows = audit.read_rows(RECORDS_FILE)
    index = {audit.event_key(r): i for i, r in enumerate(rows)}
    for it in items:
        jc, pm = it["jc"], it["pm"]
        now = time.time()
        if not audit.open_for_prediction(jc, now):
            continue
        rk = audit.event_key(dict(jc, biz_date=biz_date))
        pos = index.get(rk)
        if pos is None:
            legacy = audit.event_key(dict(jc, fid="", event_id="", biz_date=biz_date))
            pos = index.get(legacy)
        old = rows[pos] if pos is not None else {}
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        if old.get("status") == "settled":
            continue
        pm_top_dir, pm_top_prob, pm_top_obi = "", "", ""
        effective_pm = {k:v for k,v in ((pm or {}).get("1x2") or {}).items() if market.pm_effective(v)}
        if effective_pm:
            tk = max(effective_pm, key=lambda k: pm["1x2"][k]["prob"])
            pm_top_dir, pm_top_prob, pm_top_obi = tk, str(pm["1x2"][tk]["prob"]), pm["1x2"][tk].get("obi")
        had = jc["had"] or ["", "", ""]
        euro = jc.get("euro_pin") or jc.get("euro") or ["", "", ""]
        verdict = (ai_map or {}).get(jc["key"], "")
        decision = it.get("decision", {})

        quant = it.get("quant") or {}
        blended = ((quant.get("probs") or {}).get("blended_1x2")) or {}
        model_h, model_d, model_a = [blended.get(s, "") for s in ("home", "draw", "away")]
        goals_q = quant.get("goals") or {}
        ta_q = goals_q.get("totals_analysis") or {}
        ou25_curve = ((ta_q.get("model_distribution") or {}).get("ou_curve") or {}).get("2.5") or {}
        model_exp_total = goals_q.get("expected_total", "")
        model_over_25 = ou25_curve.get("over_prob", "")
        if model_over_25 == "" and isinstance(goals_q.get("recommended_scores"), dict):
            model_over_25 = goals_q["recommended_scores"].get("over_25_prob", "")
        alert = quant.get("upset_alert") or {}
        upset_score_val = alert.get("score", "") if alert.get("favorite") else ""
        pick = decision.get("primary_1x2")
        sig_side, sig_entry = "", ""
        if pick in ("HOME", "DRAW", "AWAY"):
            price = had[("HOME", "DRAW", "AWAY").index(pick)]
            if price and float(price) > 1:
                sig_side, sig_entry = audit.SIDES[pick], price
        hh = jc.get("hhad") or ["", "", ""]
        asian = jc["asian"] or jc.get("ns_asian") or format_bf_bm_asian(jc.get("bf_bookmakers"))
        parsed_line = parse_asian_line_str(asian) or {}
        source, _ = market.benchmark(jc)
        favorite = (market.favorite(jc) or "").upper()
        sharp = (quant.get("probs") or {}).get("sharp_1x2") or {}
        picks = ((quant.get("goals") or {}).get("recommended_scores") or {}).get("raw_top") or []
        row_decision = dict(decision)
        if row_decision.get("risk_class") == "B" and row_decision.get("asian_side") == favorite:
            row_decision["risk_class"] = ""
        row = {
            "risk_favorite": favorite, "risk_line": parsed_line.get("home_handicap", ""),
            **row_decision, "event_id": rk, "predicted_at": stamp, "kickoff_ts": jc["kickoff_ts"],
            "espn_event_id": jc.get("espn_event_id", ""), "phase": jc.get("phase", ""),
            "anchor_source": source, "model_mode": quant.get("model_mode", "none"),
            "favorite_prob": sharp.get(favorite.lower(), ""),
            "risk_components": json.dumps(alert.get("components", {}), sort_keys=True),
            "score_top3": "|".join(str(x["score"]) for x in picks[:3]),
            "coverage": "|".join(k for k, v in {
                "JC": jc.get("had"), "Pinnacle": jc.get("euro_pin"), "consensus": jc.get("euro"),
                "BFindex": jc.get("bfindex"), "500": jc.get("bf500"), "Arbworld": jc.get("bf_arb"),
                "PM": (pm or {}).get("1x2"), "NowScore": jc.get("ns_euro") or jc.get("ns_asian"),
            }.items() if v),
            "model_version": "v6.7", "engine_status": it.get("engine_status", ""), "pin_feed": jc.get("pin_feed", ""), "pin_updated": jc.get("pin_updated", ""), "alert_level": it.get("alert_level", ""), "goal_line": jc.get("goal_line", ""),
            "hhad_h": hh[0], "hhad_d": hh[1], "hhad_a": hh[2],
            "euro_source": "Pinnacle" if jc.get("euro_pin") else jc.get("euro_feed",""),
            "entry_source": "JC" if sig_side else "", "entry_at": stamp if sig_side else "",
            "biz_date": old.get("biz_date") or biz_date, "match_num": jc["match_num"], "league": jc["league"],
            "home": jc["home"], "away": jc["away"], "kickoff": jc["kickoff_str"],
            "had_h": had[0], "had_d": had[1], "had_a": had[2],
            "euro_h": euro[0], "euro_d": euro[1], "euro_a": euro[2],
            "asian": asian,
            "pm_vol": pm["1x2"][tk].get("vol", "") if effective_pm else "",
            "pm_top_dir": pm_top_dir, "pm_top_prob": pm_top_prob, "pm_top_obi": pm_top_obi,
            "tags": "|".join(it["signal_tags"]),
            "ai_verdict": str(verdict).replace("\n", " "),
            "score": old.get("score", ""), "result": old.get("result", ""),
            "favorite_hit": old.get("favorite_hit", ""), "upset_hit": old.get("upset_hit", ""),
            "status": "pending",
            "model_h": model_h, "model_d": model_d, "model_a": model_a,
            "model_exp_total": model_exp_total, "model_over_25": model_over_25,
            "upset_score": upset_score_val, "signal_side": sig_side, "signal_entry_odds": sig_entry,
        }
        if not audit.open_for_prediction(jc):
            continue
        audit.archive(RECORDS_FILE, row, it)
        if pos is None:
            index[rk] = len(rows)
            rows.append(row)
        else:
            rows[pos] = row
            index[rk] = pos
    audit.write_rows(RECORDS_FILE, rows, CSV_FIELDS)


# ================= The Odds API：欧赔 + 凯利方差 + 必发买卖盘 + 国际亚指 =================
def probe_odds_quota():
    """The sports catalog does not consume odds credits."""
    try:
        r = requests.get("https://api.the-odds-api.com/v4/sports/",
                         params={"apiKey":ODDS_API_KEY},allow_redirects=False,timeout=(4,6))
        if r.status_code == 200 and isinstance(r.json(),list):
            value = str(r.headers.get("x-requests-remaining",""))
            if re.fullmatch(r"[0-9]{1,12}",value):
                return str(int(value))
    except (requests.RequestException,ValueError,AttributeError):
        pass
    return None


WEEKEND_ODDS_DAILY_CAP = 80


def daily_odds_budget(now,remaining,prior):
    utc = datetime.fromtimestamp(now,timezone.utc)
    bj = datetime.fromtimestamp(now,BJ_TZ)
    day = utc.date().isoformat()
    days = calendar.monthrange(utc.year,utc.month)[1]-utc.day+1
    left = int(remaining) if str(remaining).isdigit() else None
    used = prior.get("used",0) if prior.get("day")==day else 0
    # Recalculate from actual remaining credits, including today's local spend.
    cap = (left+used+days-1)//days if left else used+1
    if left and bj.weekday() in (5, 6):
        cap = max(cap, min(left + used, WEEKEND_ODDS_DAILY_CAP))
    return {"day":day,"used":used,"cap":cap}


def refresh_plan(games, league_cache, now, meter):
    """Budget against the listed fixtures, not every event returned for a league."""
    missing, late, unmapped = set(), set(), set()
    total = good = 0
    for game in games:
        left = (game.get("kickoff_ts") or 0)-now
        if not 600 < left <= 23400:
            continue
        total += 1
        league = game.get("league")
        key = LEAGUE_TO_ODDS_API.get(league)
        if not key:
            unmapped.add(league or "未知联赛")
            continue
        if left>7200:
            late.add(key)
        cached = league_cache.get(key,{})
        event = match_odds_api_event(game,cached.get("events",[]))
        pair = eligible_primary(event,now)
        if (cached.get("separate_books") and 0<=now-cached.get("ts",0)<=10800
                and pair.get("euro_pin") and pair.get("euro")):
            good += 1
        else:
            missing.add(key)
    emergency = good*2 < total and bool(league_cache or meter["used"])
    # Reserve one future 1X2 call per later league, up to the original 25% cap.
    reserve = min(meter["cap"]//4,len(late))
    return missing, emergency, reserve, sorted(unmapped)


def fetch_odds_api_smart(jc_matches: list, prev_cache: dict, line_markets: bool = False) -> tuple[list, dict, str]:
    if not ODDS_API_KEY:
        return [], prev_cache, "未配置 ODDS_API_KEY"
    now_ts, window_hours = time.time(), 7.5
    due_sports = {LEAGUE_TO_ODDS_API[m["league"]] for m in jc_matches if m["league"] in LEAGUE_TO_ODDS_API and m.get("kickoff_ts") and 600 < (m["kickoff_ts"] - now_ts) <= window_hours * 3600}
    league_cache = {sk: v for sk, v in dict(prev_cache.get("leagues", {})).items() if (now_ts - v.get("ts", 0)) < 18 * 3600}
    remaining = prev_cache.get("remaining", "未知")
    if not str(remaining).isascii() or not str(remaining).isdigit():
        remaining = "未知"
    problem = ""
    # Pinnacle prices expire at three hours, even if the consensus remains valid.
    cache_ttl_sec = min(ODDS_CACHE_HOURS, 3) * 3600
    manual = os.getenv("BF45_TRIGGER") == "workflow_dispatch"
    checked = probe_odds_quota() if manual and str(remaining) in ("0","未知") else None
    if checked is not None:
        remaining = checked
    meter = daily_odds_budget(now_ts,remaining,prev_cache.get("daily") or {})
    missing, emergency, protected, unmapped = refresh_plan(jc_matches,league_cache,now_ts,meter)
    probes = {k:v for k,v in (prev_cache.get("probes") or {}).items()
              if isinstance(v,(int,float)) and 0<=now_ts-v<900}
    waiting = accelerated = attempts = empty_leagues = 0
    borrowed = prev_cache.get("manual_day")==meter["day"]
    # 7.5 小时内的联赛照旧全拉。更早的场次不再每轮只探 1 个联赛：
    # 额度 >10 时，把 24 小时内未开赛、缓存已过期的联赛都列入胜平负。
    # 仍按开赛先后花钱，并受每日上限和远场 25% 预留约束。亚盘/大小只在临场窗加拉。
    early_key = None
    far_added = 0
    def migration_due(key):
        cache = league_cache.get(key,{})
        return legacy_prices(cache) and now_ts-cache.get("migration_attempt",-900)>=900

    if str(remaining).isdigit() and int(remaining) > 10:
        horizon = 24 * 3600
        seen = set()
        staged = []
        for m in jc_matches:
            key = LEAGUE_TO_ODDS_API.get(m.get("league"))
            kick = m.get("kickoff_ts") or 0
            left = kick - now_ts
            if not key or key in due_sports or key in seen or not (window_hours * 3600 < left <= horizon):
                continue
            cached = league_cache.get(key) or {}
            age = now_ts - cached.get("ts", 0)
            if (cached.get("events") and cached.get("separate_books") and age < cache_ttl_sec
                    and not migration_due(key)):
                continue
            seen.add(key)
            staged.append((kick, key))
        for _, key in sorted(staged):
            due_sports.add(key)
            far_added += 1
    fetched_now = []
    line_fetches = 0
    retry = prev_cache.get("quota_retry",0)
    if not isinstance(retry,(int,float)) or not now_ts < retry <= now_ts+1800:
        retry = 0
    if checked is not None:
        retry = now_ts+1800 if checked=="0" else 0
    if retry:
        problem = "本次核实额度已用尽" if checked=="0" else "上次额度已用尽，30分钟内暂停探测"
    earliest = {}
    for game in jc_matches:
        sport = LEAGUE_TO_ODDS_API.get(game.get("league"))
        kickoff = game.get("kickoff_ts") or 0
        if kickoff>now_ts+600:
            earliest[sport] = min(earliest.get(sport,kickoff),kickoff)
    def priority(key):
        left = earliest.get(key,float("inf"))-now_ts
        return (key==early_key, left>7200, left>23400, key not in missing, not migration_due(key), left, key)

    for sk in sorted(due_sports,key=priority):
        if retry:
            break
        left = earliest.get(sk,float("inf")) - now_ts
        ttl = min(cache_ttl_sec, 1800 if left<=7200 else 3600) if left<=23400 else cache_ttl_sec
        if left <= 23400:
            # Only schedule proactive probes for a listed fixture, respecting the reserve.
            kickoffs = [j["kickoff_ts"] for j in jc_matches
                        if LEAGUE_TO_ODDS_API.get(j.get("league"))==sk and j.get("kickoff_ts")
                        and 600<j["kickoff_ts"]-now_ts<=23400]
            for ev in league_cache.get(sk, {}).get("events", []):
                if ev.get("commence_ts") and not any(abs(ev["commence_ts"]-t)<=900 for t in kickoffs):
                    continue
                if any(not ev.get(k) or (not backup_odds.current_quote(ev.get(stamp),now_ts)
                                      or backup_odds.refresh_due(ev.get(stamp),now_ts))
                       for k,stamp in (("euro","euro_updated"),("euro_pin","pin_updated"))):
                    ttl = min(ttl, 900 if left <= 7200 else 1800)
                    break
        if legacy_prices(league_cache.get(sk,{})):
            if not migration_due(sk):
                continue
            ttl = 0
        urgent = sk in missing and (manual or emergency)
        if urgent:
            if accelerated>=5:
                waiting += 1
                continue
            ttl = min(ttl,600 if manual else 900)
        if str(remaining)!="0" and sk in probes and now_ts-probes[sk] < (600 if manual else 900):
            continue
        want_lines = bool(line_markets) and left <= STRATEGY_WINDOW_HOURS * 3600
        cached = league_cache.get(sk) or {}
        if cached and (now_ts - cached.get("ts", 0)) < ttl:
            # 缓存只有胜平负时，临场且额度够再补拉亚盘/大小；否则保持原缓存。
            if not (want_lines and not cached.get("line_markets")):
                continue
            near_now = left <= 7200
            reserve_now = 0 if near_now else (protected if left <= 23400 else meter["cap"] // 4)
            if meter["cap"] - meter["used"] - reserve_now < 3:
                continue
        allowance = meter["cap"]-meter["used"]
        near = earliest.get(sk,float("inf"))-now_ts<=7200
        reserve = 0 if near else meter["cap"]//4
        borrow = False
        if left<=23400 and not near:
            # Keep later slots for the final two hours, even during repeated manual runs.
            reserve = protected
            if manual and urgent and not borrowed and protected and accelerated==0 and allowance==protected:
                borrow = True
                reserve -= 1
        if allowance<=reserve:
            waiting += 1
            continue
        url = f"https://api.the-odds-api.com/v4/sports/{sk}/odds"
        resp = None
        # A cached zero may be from the previous quota period. Allow one refresh probe.
        if str(remaining) == "0" and attempts:
            break
        # 有 BFindex 时只拉 h2h（1 点）。无 BFindex 的临场窗内，额度够则加拉 spreads,totals（3 点）。
        markets = ("h2h",)
        if want_lines and (allowance - reserve) >= 3:
            markets = ("h2h,spreads,totals", "h2h")
        if migration_due(sk):
            league_cache[sk]["migration_attempt"] = now_ts
        attempts += 1
        if urgent:
            accelerated += 1
            probes[sk] = now_ts
        for mk_try in markets:
            try:
                resp = requests.get(url, params={"apiKey": ODDS_API_KEY, "regions": "eu", "markets": mk_try, "oddsFormat": "decimal"}, timeout=(6, 15), allow_redirects=False)
                if re.fullmatch(r"[0-9]{1,12}",str(resp.headers.get("x-requests-remaining",""))):
                    remaining = resp.headers["x-requests-remaining"]
                if resp.status_code==200:
                    if borrow:
                        borrowed = True
                    cost = str(resp.headers.get("x-requests-last",""))
                    meter["used"] += int(cost) if re.fullmatch(r"[0-9]{1,6}",cost) else len(mk_try.split(","))
                if resp.status_code != 422:
                    break
            except Exception as e:
                problem, resp = f"异常 {type(e).__name__}", None
                break
        if not resp or resp.status_code != 200:
            if resp is not None:
                problem = f"HTTP {resp.status_code}"
                try:
                    code = str(resp.json().get("error_code"))
                except (ValueError, AttributeError):
                    code = ""
                reason = {"MISSING_KEY":"未收到密钥","INVALID_KEY":"密钥无效或未订阅",
                          "DEACTIVATED_KEY":"密钥已停用","OUT_OF_USAGE_CREDITS":"额度已用尽"}.get(code)
                if reason:
                    problem += " " + reason
                    if code=="OUT_OF_USAGE_CREDITS":
                        retry = now_ts+1800
                    remaining = "0" if code=="OUT_OF_USAGE_CREDITS" else "未知"
                    break
                if resp.status_code in (401,403):
                    problem += " 访问被拒，需核对 ODDS_API_KEY 和订阅"
                    remaining = "未知"
                if resp.status_code in (401, 402, 403, 429):
                    break
            continue
        try:
            raw_events = resp.json()
        except Exception as e:
            problem = f"JSON异常 {type(e).__name__}"
            continue
        if not isinstance(raw_events, list):
            continue
        ev_list = []
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            home_name, away_name, bookmakers = ev.get("home_team") or "", ev.get("away_team") or "", ev.get("bookmakers") or []
            if not bookmakers:
                continue
            consensus_books = set()
            book_times, book_keys = [], []
            pin_updated = None
            h_list, d_list, a_list, pin_euro, bf_back, bf_lay = [], [], [], None, None, None
            soft_h_list, soft_d_list, soft_a_list = [], [], []
            soft_bks = {"bet365", "williamhill", "ladbrokes_uk", "unibet_eu", "unibet", "bwin", "coral", "skybet", "betway", "onexbet", "1xbet"}
            pin_ah_tuple = None
            pin_ou = None
            soft_ah_by_pt: dict[float, list[float]] = {}
            for bk in bookmakers:
                if not isinstance(bk, dict):
                    continue
                bk_key = bk.get("key") or ""
                for mk in bk.get("markets") or []:
                    if not isinstance(mk, dict):
                        continue
                    mk_key = mk.get("key")
                    outs = {}
                    for o in mk.get("outcomes") or []:
                        if not isinstance(o, dict) or not o.get("name"):
                            continue
                        try:
                            p_val = float(o.get("price"))
                        except (ValueError, TypeError):
                            continue
                        if p_val > 1.0:
                            outs[o["name"]] = p_val
                    if mk_key == "h2h" and home_name in outs and away_name in outs and "Draw" in outs:
                        if bk_key and bk_key not in ("pinnacle","betfair_ex_eu") and bk_key not in consensus_books:
                            consensus_books.add(bk_key)
                            book_keys.append(bk_key)
                            book_times.append(mk.get("last_update") or bk.get("last_update"))
                            h_list.append(outs[home_name]); d_list.append(outs["Draw"]); a_list.append(outs[away_name])
                        if bk_key == "pinnacle":
                            pin_updated = mk.get("last_update") or bk.get("last_update")
                            pin_euro = [round(outs[home_name], 2), round(outs["Draw"], 2), round(outs[away_name], 2)]
                        elif bk_key == "betfair_ex_eu":
                            bf_back = [round(outs[home_name], 2), round(outs["Draw"], 2), round(outs[away_name], 2)]
                        if bk_key in soft_bks:
                            soft_h_list.append(outs[home_name]); soft_d_list.append(outs["Draw"]); soft_a_list.append(outs[away_name])
                    elif mk_key == "h2h_lay" and bk_key == "betfair_ex_eu" and home_name in outs and away_name in outs and "Draw" in outs:
                        bf_lay = [round(outs[home_name], 2), round(outs["Draw"], 2), round(outs[away_name], 2)]
                    elif mk_key == "spreads":
                        mk_outs = [o for o in (mk.get("outcomes") or []) if isinstance(o, dict)]
                        if len(mk_outs) >= 2:
                            oh = next((o for o in mk_outs if o.get("name") == home_name), mk_outs[0])
                            try:
                                raw_pt = oh.get("point")
                                s_pt = round(float(raw_pt) if raw_pt is not None else 0.0, 2)
                                s_hp = float(oh.get("price"))
                                if s_hp > 1.0:
                                    if bk_key == "pinnacle" and pin_ah_tuple is None:
                                        pin_ah_tuple = (s_pt, s_hp)
                                    elif bk_key in soft_bks:
                                        soft_ah_by_pt.setdefault(s_pt, []).append(s_hp)
                            except (ValueError, TypeError):
                                pass
                    elif mk_key == "totals" and bk_key == "pinnacle" and pin_ou is None:
                        over = next((o for o in (mk.get("outcomes") or []) if isinstance(o, dict) and str(o.get("name") or "").lower() == "over"), None)
                        under = next((o for o in (mk.get("outcomes") or []) if isinstance(o, dict) and str(o.get("name") or "").lower() == "under"), None)
                        if over and under:
                            try:
                                line = round(float(over.get("point")), 2)
                                ov, un = float(over.get("price")), float(under.get("price"))
                                if 0.5 <= line <= 8.0 and ov > 1.0 and un > 1.0:
                                    pin_ou = {"line": line, "over": round(ov, 2), "under": round(un, 2)}
                            except (ValueError, TypeError):
                                pass
            # Do not let a single stale constituent invalidate a fresh independent trio.
            fresh = [i for i,t in enumerate(book_times) if backup_odds.current_quote(t,now_ts)]
            if len(fresh)>=3:
                h_list,d_list,a_list,book_times,book_keys = (
                    [column[i] for i in fresh] for column in (h_list,d_list,a_list,book_times,book_keys))
                soft_h_list,soft_d_list,soft_a_list = (
                    [v for v,k in zip(column,book_keys) if k in soft_bks] for column in (h_list,d_list,a_list))
            euro_avg = [round(sum(h_list) / len(h_list), 2), round(sum(d_list) / len(d_list), 2), round(sum(a_list) / len(a_list), 2)] if len(h_list)>=3 else None
            euro_soft = [round(sum(soft_h_list) / len(soft_h_list), 2), round(sum(soft_d_list) / len(soft_d_list), 2), round(sum(soft_a_list) / len(soft_a_list), 2)] if soft_h_list else None
            ah_water_split = None
            if pin_ah_tuple and pin_ah_tuple[0] in soft_ah_by_pt and soft_ah_by_pt[pin_ah_tuple[0]]:
                soft_ah_avg = sum(soft_ah_by_pt[pin_ah_tuple[0]]) / len(soft_ah_by_pt[pin_ah_tuple[0]])
                ah_water_split = round(pin_ah_tuple[1] - soft_ah_avg, 3)
            kelly_var = calc_kelly_variance(h_list, d_list, a_list)
            preferred_bks = ["pinnacle", "betfair_ex_eu", "1xbet", "unibet_eu", "marathonbet"]
            bk_sorted = sorted(
                [b for b in bookmakers if isinstance(b, dict)],
                key=lambda b: preferred_bks.index(b.get("key", "")) if b.get("key", "") in preferred_bks else 99,
            )
            asian_info = ""
            for bk in bk_sorted:
                bk_key = bk.get("key") or ""
                for mk in bk.get("markets") or []:
                    if not isinstance(mk, dict) or mk.get("key") != "spreads":
                        continue
                    outs = [o for o in (mk.get("outcomes") or []) if isinstance(o, dict)]
                    if len(outs) >= 2:
                        o_home = next((o for o in outs if o.get("name") == home_name), outs[0])
                        o_away = next((o for o in outs if o.get("name") == away_name), outs[1])
                        try:
                            raw_pt = o_home.get("point")
                            pt = float(raw_pt) if raw_pt is not None else 0.0
                            h_price = float(o_home.get("price"))
                            a_price = float(o_away.get("price"))
                        except (ValueError, TypeError):
                            continue
                        if abs(pt) <= MAX_SPREAD_LINE:
                            pt_str = f"{pt:+g}" if pt != 0 else "0"
                            bk_title = "平博" if bk_key == "pinnacle" else bk.get("title", bk_key)
                            asian_info = f"{bk_title}：主({pt_str}) {h_price:.2f} | 客 {a_price:.2f}"
                            break
                if asian_info:
                    break
            commence_ts = None
            ct_raw = ev.get("commence_time")
            if isinstance(ct_raw, str) and ct_raw:
                try:
                    commence_ts = datetime.fromisoformat(ct_raw.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    commence_ts = None
            # Use the oldest constituent. Do not substitute collection time.
            ages = [backup_odds.quote_age(t,now_ts) for t in book_times]
            euro_updated = None
            if euro_avg and ages and all(age is not None and age>=0 for age in ages):
                euro_updated = book_times[ages.index(max(ages))]
            ev_list.append({"euro_updated":euro_updated, "home": home_name, "away": away_name, "sport_key": sk, "commence_ts": commence_ts, "euro": euro_avg, "euro_pin": pin_euro, "pin_updated": pin_updated, "euro_soft": euro_soft, "ah_water_split": ah_water_split, "kelly_var": kelly_var, "bf_back": bf_back, "bf_lay": bf_lay, "asian": asian_info, "pin_ou": pin_ou})
        if not ev_list:
            empty_leagues += 1
            if sk not in league_cache:
                league_cache[sk] = {"ts":now_ts,"events":[],"separate_books":True,"line_markets": mk_try != "h2h"}
            continue
        league_cache[sk] = {"ts": now_ts, "events": ev_list, "separate_books":True, "line_markets": mk_try != "h2h"}
        fetched_now.append(sk)
        if mk_try != "h2h":
            line_fetches += 1
    all_events = [dict(ev, euro=ev.get("euro") if v.get("separate_books") and 0<=now_ts-v["ts"]<=10800 else None,
                       euro_pin=ev.get("euro_pin") if 0 <= now_ts-v["ts"] <= 10800 else None)
                  for v in league_cache.values() for ev in v.get("events", [])]
    for event in all_events:
        age = backup_odds.quote_age(event.get("pin_updated"),now_ts)
        if event.get("pin_updated") and (age is None or not 0 <= age < 10800):
            event["euro_pin"] = None
    note = ("主源本轮未请求（早盘省流或联赛未映射）" if not due_sports else
            f"更新{len(fetched_now)}个联赛" if fetched_now else
            "使用缓存" if all(league_cache.get(k,{}).get("events") for k in due_sports) else "未获取全部联赛")
    if str(remaining)=="0" and not problem:
        problem = "额度已用尽"
    note += f" · The Odds API 额度状态 {remaining}"
    if problem:
        note += "（" + problem + "）"
    if str(remaining).isdigit() and int(remaining)>0:
        note += f" · 今日已计{meter['used']}/{meter['cap']}点"
    if empty_leagues:
        note += f" · 主源未返回赛事{empty_leagues}个联赛"
    if accelerated:
        mode = "低覆盖优先" if emergency else "手动补缺"
        note += f" · {mode}胜平负请求{accelerated}个联赛"
    if line_fetches:
        note += f" · 临场补拉亚盘与大小球{line_fetches}个联赛"
    if far_added:
        note += f" · 24小时内早盘平博{far_added}个联赛"
    if borrowed:
        note += " · 今日已手动调用预留额度"
    if unmapped:
        note += " · 主源未映射，转备用源 "+html_lib.escape("、".join(unmapped))
    if waiting:
        note += f" · 预算或轮次限额轮候{waiting}个联赛"
    return all_events, {"daily":meter,"leagues": league_cache, "remaining": remaining, "quota_retry": retry, "probes":probes,
                        "manual_day":meter["day"] if borrowed else None}, note


def match_odds_api_event(jc: dict, odds_events: list) -> dict:
    h_en, a_en = _get_en_pair(jc)
    target_sk = LEAGUE_TO_ODDS_API.get(jc.get("league", ""))
    ko_ts = jc.get("kickoff_ts")

    # Prefer exact team aliases and aligned kickoff before the legacy name matcher.
    if ko_ts:
        odds_events = [ev for ev in odds_events if ev.get("commence_ts")
                       and abs(ev["commence_ts"]-ko_ts)<=900
                       and (not target_sk or not ev.get("sport_key") or ev["sport_key"]==target_sk)]
        home = backup_odds.team_keys(jc.get("home"),h_en,_norm_en_text)
        away = backup_odds.team_keys(jc.get("away"),a_en,_norm_en_text)
        exact = [ev for ev in odds_events if _norm_en_text(ev.get("home","")) in home
                 and _norm_en_text(ev.get("away","")) in away]
        if exact:
            return exact[0] if len(exact)==1 else {}
    # 1. 双侧精确匹配（若同名多场，优先同联赛且开赛时间最接近）
    if h_en and a_en:
        cands = [ev for ev in odds_events if _en_team_match(h_en, ev.get("home", "")) and _en_team_match(a_en, ev.get("away", ""))]
        if cands:
            cands.sort(key=lambda ev: (
                0 if (not target_sk or not ev.get("sport_key") or ev.get("sport_key") == target_sk) else 1,
                0 if ev.get("euro_pin") else 1,
                abs((ev.get("commence_ts") or 0) - ko_ts) if (ko_ts and ev.get("commence_ts")) else 0,
            ))
            return cands[0]

    # 2. 单侧自动反推兜底（当另一方冷门队名尚未录入 TEAM_NAME_MAP 时，用同侧队名 + 联赛/开赛时间唯一锁定）
    if h_en or a_en:
        single_cands = []
        for ev in odds_events:
            if target_sk and ev.get("sport_key") and ev.get("sport_key") != target_sk:
                continue
            if ko_ts and ev.get("commence_ts") and abs(ev["commence_ts"] - ko_ts) > 4 * 3600:
                continue
            if h_en and not a_en and _en_team_match(h_en, ev.get("home", "")):
                single_cands.append(ev)
            elif a_en and not h_en and _en_team_match(a_en, ev.get("away", "")):
                single_cands.append(ev)
        # 优先过滤已有平博或唯一命中，避免误匹配
        if len(single_cands) == 1:
            return single_cands[0]
        pin_cands = [ev for ev in single_cands if ev.get("euro_pin")]
        if len(pin_cands) == 1:
            return pin_cands[0]
    return {}


# ================= 500彩票网抓取 =================
def fetch_html(session: requests.Session, url: str, retries: int = 3) -> tuple[str, str | None]:
    last_err = None
    for i in range(retries):
        try:
            resp = session.get(url, headers=HEADERS_500, timeout=(6, 15))
            resp.raise_for_status()
            resp.encoding = "gb18030"
            return resp.text, None
        except Exception as e:
            last_err = str(e)
            time.sleep(1.5 * (i + 1))
    return "", last_err


def extract_row_odds(row_html: str) -> list | None:
    if "未开售" in row_html:
        return None
    sp = re.findall(r'data-sp="(\d+(?:\.\d+)?)"', row_html)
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
        home, away = re.search(r'data-homesxname="([^"]*)"', tr_tag), re.search(r'data-awaysxname="([^"]*)"', tr_tag)
        if not home or not away:
            continue
        key = f"{home.group(1).strip()}_{away.group(1).strip()}"
        sp = re.findall(r'data-sp="(\d+(?:\.\d+)?)"', tr_body)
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
        chunk = html[st:starts[i + 1] if i + 1 < len(starts) else min(st + 25000, len(html))]
        home, away = re.search(r'data-homesxname="([^"]*)"', chunk), re.search(r'data-awaysxname="([^"]*)"', chunk)
        if not home or not away:
            continue
        key, scores = f"{home.group(1).strip()}_{away.group(1).strip()}", {}
        for tag in re.findall(r'<[^>]+data-sp="\d+(?:\.\d+)?"[^>]*>', chunk):
            v_m, sp_m = re.search(r'data-value="(\d{2})"', tag), re.search(r'data-sp="(\d+(?:\.\d+)?)"', tag)
            if v_m and sp_m and v_m.group(1) in BF_CODE_MAP:
                scores[BF_CODE_MAP[v_m.group(1)]] = float(sp_m.group(1))
        if not scores:
            for sm in re.finditer(r'(\d:\d|胜其它|平其它|负其它)(?:<[^>]+>|\s){1,40}?(\d{1,3}\.\d{2})', chunk):
                scores[sm.group(1)] = float(sm.group(2))
        if scores:
            result[key] = scores
    return result


def automatic_monitor():
    return os.getenv("BF45_TRIGGER") in ("push", "schedule")


def outside_window():
    if automatic_monitor() and not window.is_open(datetime.now(BJ_TZ)):
        print("北京时间11:00至23:00以外，跳过自动赛前任务")
        return True
    return False


def _auto_run_cooldown_skip(prev_snap: dict, now_ts: float | None = None) -> tuple[bool, str]:
    """Throttle automatic push/schedule runs to avoid burning AI quota every 10-15 min."""
    if not automatic_monitor():
        return False, ""
    try:
        min_minutes = max(0, min(360, int(os.getenv("AUTO_RUN_MIN_INTERVAL_MIN", "45").strip() or "45")))
    except ValueError:
        min_minutes = 45
    if min_minutes <= 0:
        return False, ""
    last_ts = (prev_snap or {}).get("_last_auto_run_ts")
    if not isinstance(last_ts, (int, float)):
        return False, ""
    now = time.time() if now_ts is None else now_ts
    elapsed = now - last_ts
    if 0 <= elapsed < min_minutes * 60:
        return True, f"距上次自动研判仅 {elapsed / 60:.1f} 分钟（冷却阈值 {min_minutes} 分钟），本轮跳过AI研判与发邮件"
    return False, ""


def fetch_jc_today() -> tuple[list, str, str, str | None, requests.Session]:
    now_bj = datetime.now(BJ_TZ)
    biz_dt = now_bj - timedelta(hours=10)
    target_wk, biz_date = WEEKDAY_CN[biz_dt.weekday()], biz_dt.strftime("%Y-%m-%d")

    session = requests.Session()
    html, err = fetch_html(session, JC_URLS["main"], retries=3)
    if not html:
        return [], target_wk, biz_date, f"500彩票网主页面请求失败：{err}", session

    jqs_map, bf_map = {}, {}

    raw_matches = list(re.finditer(r'<tr[^>]*data-homesxname="([^"]+)"[^>]*>(.*?)</tr>', html, re.S))
    if not raw_matches and not any(k in html for k in ("暂无赛事", "暂无竞彩", "当前无在售")):
        return [], target_wk, biz_date, "500彩票网页面未解析到任何赛事行（可能遭遇临时拦截或页面异常）", session

    today_matches = []
    for m in raw_matches:
        tr_tag, tr_body = m.group(0), m.group(2)
        tr_head = tr_tag[:tr_tag.find(">") + 1] if ">" in tr_tag else tr_tag[:300]

        def get_attr(name: str) -> str:
            r = re.search(rf'{name}="([^"]*)"', tr_head)
            return r.group(1).strip() if r else ""

        home, away = get_attr("data-homesxname"), get_attr("data-awaysxname")
        league = get_attr("data-simpleleague")
        match_num = get_attr("data-matchnum") or get_attr("data-processname")
        match_time = get_attr("data-matchtime") or get_attr("data-pendtime")
        if not home or not away:
            continue

        fid = get_attr("data-fixtureid") or get_attr("data-fid") or get_attr("fid")
        if not fid:
            fm = re.search(r'(?:shuju|ouzhi|yazhi|touzhu|fenxi/[a-z]+)-(\d{6,8})\.shtml', tr_tag)
            fid = fm.group(1) if fm else ""

        kickoff_ts = None
        if match_time:
            kickoff = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    kickoff = datetime.strptime(match_time, fmt).replace(tzinfo=BJ_TZ)
                    break
                except ValueError:
                    pass
            if kickoff is None and re.fullmatch(r"\d{1,2}:\d{2}", match_time):
                hh, mm = map(int, match_time.split(":"))
                wk_prefix = match_num[:2]
                if wk_prefix in WEEKDAY_CN:
                    delta = (WEEKDAY_CN.index(wk_prefix) - now_bj.weekday()) % 7
                    if delta == 6:
                        delta = -1
                    base_date = now_bj.date() + timedelta(days=delta + (1 if hh < 10 else 0))
                else:
                    base_date = now_bj.date() + timedelta(days=1 if hh < 10 else 0)
                kickoff = datetime(base_date.year, base_date.month, base_date.day, hh, mm, tzinfo=BJ_TZ)
            if kickoff:
                if kickoff <= now_bj:
                    continue
                kickoff_ts, kickoff_str = kickoff.timestamp(), kickoff.strftime("%m-%d %H:%M")
            else:
                kickoff_str = match_time
        else:
            kickoff_str = "待定"

        rq_list = re.findall(r'class="[^"]*itm-rang[^"]*"[^>]*>\s*([+-]?\d+)\s*<', tr_body)
        goal_line = next((x for x in rq_list if x not in ("0", "")), "")

        had_odds, hhad_odds = None, None
        bet_rows = re.findall(r'<p[^>]*class="[^"]*betbtn-row[^"]*"[^>]*>(.*?)</p>', tr_body, re.S)
        if len(bet_rows) >= 2:
            had_odds, hhad_odds = extract_row_odds(bet_rows[0]), extract_row_odds(bet_rows[1])
        else:
            all_sp = [float(x) for x in re.findall(r'data-sp="(\d+(?:\.\d+)?)"', tr_body)]
            if len(all_sp) >= 6:
                had_odds, hhad_odds = all_sp[:3], all_sp[3:6]
            elif len(all_sp) >= 3:
                hhad_odds = all_sp[:3]

        key = f"{home}_{away}"
        today_matches.append({
            "key": key, "fid": fid, "match_num": match_num, "league": league,
            "home": home, "away": away, "kickoff_str": kickoff_str, "kickoff_ts": kickoff_ts,
            "had": had_odds, "goal_line": goal_line, "hhad": hhad_odds, "jc_official": None,
            "euro": None, "euro_pin": None, "kelly_var": None,
            "bf_back": None, "bf_lay": None, "bf500": None, "bf_arb": None, "asian": "",
            "ns_euro": "", "ns_asian": "", "asian_lean": {},
            "jqs": jqs_map.get(key, {}), "bf": bf_map.get(key, {}),
        })

    wk_matches = [x for x in today_matches if x["match_num"].startswith(target_wk)]
    if automatic_monitor():
        # Match the issue, not the calendar date of kickoff (overnight games).
        return wk_matches, target_wk, biz_date, None, session
    if not wk_matches and today_matches:
        cur_wk = WEEKDAY_CN[now_bj.weekday()]
        cur_matches = [x for x in today_matches if x["match_num"].startswith(cur_wk)]
        if cur_matches:
            return cur_matches, cur_wk, now_bj.strftime("%Y-%m-%d"), None, session
        # Future issues must never inherit today's business date.
        for offset in range(1, 7):
            issue = now_bj + timedelta(days=offset)
            week = WEEKDAY_CN[issue.weekday()]
            matches = [m for m in today_matches if m["match_num"].startswith(week)]
            if matches:
                return matches, week, issue.strftime("%Y-%m-%d"), None, session
        return [], target_wk, biz_date, "无法识别期号", session
    return wk_matches, target_wk, biz_date, None, session


# ================= Polymarket 全玩法拉取 =================
_PM_SESSION = requests.Session()


def _safe_json_list(val) -> list:
    if isinstance(val, list):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


def fetch_polymarket_all_events(hours: int = 168) -> list:
    now_utc = datetime.now(timezone.utc)
    end_min, end_max = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), (now_utc + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_events = []
    for offset in (0, 200, 400, 600, 800):
        try:
            resp = _PM_SESSION.get(GAMMA_EVENTS_URL, params={"closed": "false", "tag_slug": "soccer", "end_date_min": end_min, "end_date_max": end_max, "limit": 200, "offset": offset, "order": "volume", "ascending": "false"}, timeout=(6, 15))
            resp.raise_for_status()
            batch = resp.json()
            if not isinstance(batch, list):
                break
            all_events.extend(ev for ev in batch if isinstance(ev, dict))
            if len(batch) < 200:
                break
        except Exception as e:
            print(f"[PM] offset={offset} 拉取异常: {e}")
            break
    valid = [ev for ev in all_events if "vs" in (ev.get("title") or "").lower() and ev.get("markets")]
    print(f"[PM] 拉取到足球事件 {len(valid)} 个")
    return valid


def _is_pm_category_mismatch(jc: dict, title: str) -> bool:
    """过滤男足一线队误匹配到女足/青年队/预备队事件"""
    tl = (title or "").lower()
    cn_all = f"{jc.get('league', '')} {jc.get('home', '')} {jc.get('away', '')}"
    if ("女" not in cn_all) and any(k in tl for k in ("women", "woman", "(w)", " wfc", "ladies", "feminin", "femenino")):
        return True
    if not re.search(r"U\d{2}|青年|预备", cn_all, re.I):
        if re.search(r"\b(u19|u20|u21|u23|reserves|youth)\b", tl):
            return True
    return False


def _pm_short_query_word(en_name: str) -> str:
    norm = _norm_en_text(en_name)
    cands = ARB_EN_ALIASES.get(en_name) or ARB_EN_ALIASES.get(norm) or [norm]
    normed = [_norm_en_text(c) for c in cands if _norm_en_text(c)]
    if not normed:
        return ""
    shortest = min(normed, key=len)
    return shortest if len(shortest) >= 3 else normed[0]


def search_pm_fallback(h_en: str, a_en: str, jc: dict | None = None) -> list:
    queries = []
    q_full = f"{_norm_en_text(h_en)} {_norm_en_text(a_en)}".strip()
    if q_full:
        queries.append(q_full)
    q_short = f"{_pm_short_query_word(h_en)} {_pm_short_query_word(a_en)}".strip()
    if q_short and q_short != q_full:
        queries.append(q_short)

    for q in queries:
        try:
            resp = _PM_SESSION.get(GAMMA_SEARCH_URL, params={"q": q, "limit_per_type": 20}, timeout=(5, 8))
            if resp.status_code != 200:
                continue
            payload = resp.json()
            events = (payload.get("events") or []) if isinstance(payload, dict) else []
            hits = [
                ev for ev in events
                if isinstance(ev, dict) and not ev.get("closed")
                and not (jc and _is_pm_category_mismatch(jc, ev.get("title") or ""))
                and _en_team_match(h_en, ev.get("title") or "")
                and _en_team_match(a_en, ev.get("title") or "")
            ]
            if hits:
                return hits
        except Exception:
            continue
    return []


PM_WINNER_TYPES = {"moneyline", "match_winner", "1x2", "moneyline_3_way"}


def pm_same_fixture(jc, event):
    title = event.get("title") or ""
    home, away = _get_en_pair(jc)
    if not (home and away and _en_team_match(home,title) and _en_team_match(away,title)):
        return False
    if event.get("closed") or _is_pm_category_mismatch(jc,title):
        return False
    kickoff = jc.get("kickoff_ts")
    if not kickoff:
        return False
    times = [m["gameStartTime"] for m in event.get("markets") or [] if isinstance(m,dict) and m.get("gameStartTime")]
    if not times and event.get("startTime"):
        times.append(event["startTime"])
    if times:
        offsets = [backup_odds.quote_age(t,kickoff) for t in times]
        return all(offset is not None and abs(offset)<=900 for offset in offsets)
    day = datetime.fromtimestamp(kickoff,timezone.utc).date().isoformat()
    slug = re.sub(r"-(more-markets|exact-score|halftime)$", "", event.get("slug") or "")
    return slug.endswith("-"+day)


def fetch_pm_sub_events_by_slug(existing_events: list, jc=None) -> list:
    existing_slugs = {ev.get("slug", "") for ev in existing_events if isinstance(ev, dict) and ev.get("slug")}
    base_slugs = {re.sub(r"-(more-markets|exact-score|halftime)$", "", s) for s in existing_slugs}
    extra = []
    for base in sorted(base_slugs):
        for target in (base, f"{base}-more-markets", f"{base}-exact-score"):
            if target == base and not jc:
                continue
            if target in existing_slugs:
                continue
            try:
                resp = _PM_SESSION.get(GAMMA_EVENTS_URL, params={"slug": target}, timeout=(5, 8))
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, list):
                        extra.extend(ev for ev in data if isinstance(ev, dict) and ev.get("slug")==target
                                     and not ev.get("closed") and ev.get("markets")
                                     and (target!=base or pm_same_fixture(jc,ev)))
            except Exception:
                pass
    return extra


def get_orderbook_strength(token_id: str, depth_band: float = 0.05) -> dict:
    empty = {"bid_usd": 0.0, "obi": None, "best_bid": None, "best_ask": None}
    try:
        resp = _PM_SESSION.get(CLOB_BOOK_URL, params={"token_id": token_id}, timeout=(4, 6))
        if resp.status_code != 200:
            return empty
        book = resp.json()
        if not isinstance(book, dict):
            return empty
        bids, asks = [], []
        for b in book.get("bids") or []:
            if isinstance(b, dict) and b.get("price") is not None and b.get("size") is not None:
                p, s = float(b["price"]), float(b["size"])
                if s > 0:
                    bids.append((p, s))
        for a in book.get("asks") or []:
            if isinstance(a, dict) and a.get("price") is not None and a.get("size") is not None:
                p, s = float(a["price"]), float(a["size"])
                if s > 0:
                    asks.append((p, s))
    except Exception:
        return empty
    best_bid, best_ask = max((p for p, _ in bids), default=None), min((p for p, _ in asks), default=None)
    bid_usd = sum(p * s for p, s in bids if best_bid and p >= best_bid - depth_band)
    ask_usd = sum(p * s for p, s in asks if best_ask and p <= best_ask + depth_band)
    total = bid_usd + ask_usd
    return {
        "bid_usd": round(bid_usd, 0),
        "obi": round((bid_usd - ask_usd) / total, 2) if total else None,
        "best_bid": round(best_bid, 3) if best_bid is not None else None,
        "best_ask": best_ask,
        "ask_size": sum(q for p, q in asks if p == best_ask),
    }


def match_all_pm_events(jc: dict, pm_events: list) -> dict | None:
    h_en, a_en = _get_en_pair(jc)
    if not h_en or not a_en:
        return None
    matched_raw = [
        ev for ev in pm_events
        if not ev.get("closed")
        and not _is_pm_category_mismatch(jc, ev.get("title") or "")
        and _en_team_match(h_en, ev.get("title") or "")
        and _en_team_match(a_en, ev.get("title") or "")
        and (not jc.get("kickoff_ts") or pm_same_fixture(jc,ev))
    ]
    searched = not matched_raw
    if searched:
        matched_raw.extend(ev for ev in search_pm_fallback(h_en, a_en, jc=jc) if pm_same_fixture(jc,ev))
    if matched_raw:
        sub_evs = fetch_pm_sub_events_by_slug(matched_raw, jc)
        matched_raw.extend(sub_evs)
        # A totals or scores child can coexist with an incomplete primary event.
        if not searched and not any(
                sum(isinstance(m,dict) and not m.get("closed") and bool(m.get("clobTokenIds"))
                    and (m.get("sportsMarketType") or "").lower() in PM_WINNER_TYPES
                    for m in ev.get("markets") or []) >= 3 for ev in matched_raw):
            matched_raw.extend(ev for ev in search_pm_fallback(h_en, a_en, jc=jc) if pm_same_fixture(jc,ev))
    dedup = {}
    for ev in matched_raw:
        if not isinstance(ev, dict):
            continue
        uid = str(ev.get("id") or ev.get("slug") or ev.get("title"))
        if uid not in dedup or len(ev.get("markets") or []) > len(dedup[uid].get("markets") or []):
            dedup[uid] = ev
    matched = list(dedup.values())
    if not matched:
        return None

    result = {"total_vol": 0.0, "1x2": {}, "totals": {}, "spreads": {}, "scores": {}, "btts": None}
    for ev in matched:
        ev_title_l = (ev.get("title") or "").lower()
        markets = [m for m in (ev.get("markets") or []) if isinstance(m, dict)]
        result["total_vol"] += sum(parse_num(m.get("volume", 0) or 0) for m in markets)
        for m in markets:
            if m.get("closed") or m.get("active") is False:
                continue
            prices = _safe_json_list(m.get("outcomePrices"))
            tokens = _safe_json_list(m.get("clobTokenIds"))
            if not prices:
                continue
            try:
                raw_price = float(prices[0])
                raw_prob = round(raw_price * 100, 1)
            except (ValueError, TypeError):
                continue
            opp_prob = round(100.0 - raw_prob, 1)
            if len(prices) >= 2:
                try:
                    opp_prob = round(float(prices[1]) * 100, 1)
                except (ValueError, TypeError):
                    pass
            vol = round(parse_num(m.get("volume", 0) or 0), 0)
            label, q_text, smt = (m.get("groupItemTitle") or m.get("question") or "").strip(), (m.get("question") or "").strip(), (m.get("sportsMarketType") or "").lower()
            combined_l = f"{ev_title_l} {label.lower()} {q_text.lower()}"

            sc_m = re.search(r"\b(\d+)\s*-\s*(\d+)\b", label) if smt not in PM_WINNER_TYPES else None
            if smt == "exact_score" or "exact score" in ev_title_l or "correct score" in ev_title_l or sc_m or "any other score" in label.lower():
                if vol > 0 or (0.5 <= raw_prob <= 99.5):
                    sc_name = f"{sc_m.group(1)}:{sc_m.group(2)}" if sc_m else ("其它比分" if "other" in label.lower() else label)
                    if sc_name not in result["scores"] or vol > result["scores"][sc_name]["vol"]:
                        result["scores"][sc_name] = {"prob": raw_prob, "price": round(raw_price, 3), "vol": vol}
                continue
            if smt == "spreads" or any(k in combined_l for k in ["spread", "handicap"]) or re.search(r"\([+-]?\d+(?:\.\d+)?\)", label):
                if vol > 0 or (0.5 <= raw_prob <= 99.5):
                    line_m = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", label)
                    line_val = float(line_m.group(1)) if line_m else None
                    if line_val is None or abs(line_val) <= MAX_SPREAD_LINE:
                        short = re.sub(r"(?i)^spread:\s*", "", label).strip()
                        if short not in result["spreads"] or vol > result["spreads"][short]["vol"]:
                            result["spreads"][short] = {
                                "prob": raw_prob,
                                "opp_prob": opp_prob,
                                "price": round(raw_price, 3),
                                "line": line_val,
                                "vol": vol,
                            }
                continue
            if (smt == "totals" or any(k in combined_l for k in ["o/u", "over/under", "total goals", "over ", "under "])) and not any(k in combined_l for k in ["corner", "card"]):
                if vol > 0 or (1.0 <= raw_prob <= 99.0):
                    is_under = bool(re.search(r"\bunder\b", label.lower()))
                    over_prob = round(100.0 - raw_prob, 1) if is_under else raw_prob
                    under_prob = round(100.0 - over_prob, 1)
                    is_half = "半场 " if re.search(r"\b(1st|2nd|first|second)\s*half\b|halftime|half-time", label, re.I) else ""
                    clean_lbl = re.sub(r"(?i)\b(1st|2nd|first|second)\s*half\b|halftime|half-time", "", label).strip()
                    line_m = re.search(r"(\d+(?:\.\d+)?)", clean_lbl)
                    line_val = line_m.group(1) if line_m else clean_lbl
                    team_prefix = re.sub(r"[\d.\s+\-()]+", "", re.sub(r"(?i)will there be |goals scored.*|\?|over|under|o/u|total goals?", "", clean_lbl).strip()).strip()
                    tot_key = f"{is_half}{team_prefix + ' ' if team_prefix and len(team_prefix) <= 20 else ''}{line_val}球"
                    if tot_key not in result["totals"] or vol > result["totals"][tot_key]["vol"]:
                        result["totals"][tot_key] = {"over_prob": over_prob, "under_prob": under_prob, "prob": max(over_prob, under_prob), "vol": vol}
                continue
            if (smt in ("both_teams_to_score", "btts") or "both teams to score" in combined_l or re.search(r"\bbtts\b", combined_l)) and not any(k in combined_l for k in ["halftime", "half-time", "1st half", "2nd half", "first half", "second half"]):
                if vol > 0 or (1.0 <= raw_prob <= 99.0):
                    outcomes = _safe_json_list(m.get("outcomes"))
                    is_no_first = bool(outcomes and str(outcomes[0]).strip().lower() == "no")
                    yes_prob = opp_prob if is_no_first else raw_prob
                    no_prob = raw_prob if is_no_first else opp_prob
                    if not result["btts"] or vol > result["btts"]["vol"]:
                        result["btts"] = {"yes_prob": yes_prob, "no_prob": no_prob, "vol": vol}
                continue
            if any(k in combined_l for k in ["halftime", "half-time", "1st half", "corner", "card", "both teams", "btts", "clean sheet", "more markets"]):
                continue
            if smt and smt not in PM_WINNER_TYPES:
                continue
            if len(result["1x2"]) < 3 and tokens and 0 <= raw_price <= 1:
                name = "平局" if re.search(r"\b(draw|tie)\b",label,re.I) else label
                if name != "平局" and name.lower() not in ("home","away") and (
                        _en_team_match(h_en,name) == _en_team_match(a_en,name)):
                    continue
                if name not in result["1x2"]:
                    ob = get_orderbook_strength(str(tokens[0]))
                    result["1x2"][name] = {
                        "prob": raw_prob,
                        "price": round(raw_price, 3),
                        "best_bid": ob["best_bid"],
                        "best_ask": ob["best_ask"],
                        "ask_size": ob.get("ask_size", 0),
                        "vol": vol,
                        "bid": ob["bid_usd"],
                        "obi": ob["obi"],
                    }
    result["total_vol"] = round(result["total_vol"], 0)
    return result


# ================= 格式化与分析 =================
def parse_total_sort_key(item: tuple) -> tuple:
    label, val = item
    m = re.search(r"(\d+(?:\.\d+)?)", label)
    return (1 if "半场" in label else 0, float(m.group(1)) if m else 99.0, -val.get("over_prob", val.get("prob", 0)))


def fmt_dual_odds(cur: float, prev: float | None, init: float | None) -> str:
    tags = []
    d_prev, d_init = (cur - prev) if prev is not None else 0.0, (cur - init) if init is not None else 0.0
    if prev is not None and abs(d_prev) >= 0.005:
        tags.append(f'<span style="color:{"#16a34a" if d_prev < 0 else "#dc2626"};">上期{"↓" if d_prev < 0 else "↑"}{abs(d_prev):.2f}</span>')
    if init is not None and abs(d_init) >= 0.005 and (not tags or abs(d_init - d_prev) >= 0.005):
        tags.append(f'<span style="color:{"#15803d" if d_init < 0 else "#b91c1c"};font-weight:600;">初{"↓" if d_init < 0 else "↑"}{abs(d_init):.2f}</span>')
    return f"<strong>{cur:.2f}</strong>" if not tags else f'<strong>{cur:.2f}</strong><span style="font-size:11px;margin-left:1px;">({"|".join(tags)})</span>'


def fmt_num_diff(cur: float, prev: float | None, unit: str = "", precision: int = 1) -> str:
    if cur is None:
        return "缺失"
    base = f"{cur:,.{precision}f}{unit}" if precision > 0 else f"{cur:,.0f}{unit}"
    if prev is None or abs(cur - prev) < (0.01 if precision > 0 else 1):
        return base
    diff = cur - prev
    d_str = f"{'+' if diff > 0 else ''}{diff:,.{precision}f}{unit}" if precision > 0 else f"{'+' if diff > 0 else ''}{diff:,.0f}{unit}"
    return f'{base} <span style="color:{"#16a34a" if diff > 0 else "#dc2626"};font-size:11px;">({d_str})</span>'


def fmt_kelly_var_html(kv: list | None) -> str:
    if not kv:
        return ""
    parts = [f"{lbl} <span style='color:{'#16a34a' if v <= 0.04 else ('#dc2626' if v >= 0.15 else '#334155')};font-weight:700;'>{v:.2f}</span>" for lbl, v in zip(("胜", "平", "负"), kv)]
    return " &nbsp;|&nbsp; ".join(parts) + "<br/><span style='color:#94a3b8;font-size:11px;'>(≤0.04统一 / ≥0.15分歧)</span>"


def fmt_betfair_html(bf_back: list | None, bf_lay: list | None) -> str:
    if not bf_back and not bf_lay:
        return ""
    parts = [f"{lbl} <strong style='color:#0369a1;'>{f'{bf_back[i]:.2f}' if bf_back else '-'}</strong>/<span style='color:#dc2626;'>{f'{bf_lay[i]:.2f}' if bf_lay else '-'}</span>" for i, lbl in enumerate(("主", "平", "客"))]
    return " &nbsp;|&nbsp; ".join(parts) + "<br/><span style='color:#94a3b8;font-size:11px;'>(买Back / 卖Lay)</span>"


def extra_consensus_targets(matches,events,bfindex_map):
    if not bfindex_map:
        return set()
    candidates=[]
    for game in matches:
        if not game.get("fid") or not audit.open_for_prediction(game):
            continue
        if not any(_cn_team_match(game["home"],b.get("home","")) and
                   _cn_team_match(game["away"],b.get("away","")) for b in bfindex_map.values()):
            continue
        primary = match_odds_api_event(game,events)
        if not market.triple(primary.get("euro")) and not market.triple(game.get("backup_euro")):
            candidates.append(game)
    return {j["fid"] for j in sorted(candidates,key=lambda j:j["kickoff_ts"])[:7]}


def apply_500_euro(jc, bf500):
    odds = market.triple((bf500 or {}).get("euro_500"))
    if odds and not market.triple(jc.get("euro")):
        jc["euro"] = list(odds)
        jc["euro_feed"] = "500网欧赔参考"


def calc_jc_euro_html(had: list | None, euro: list | None, euro_pin: list | None, prev_euro: list | None, init_euro: list | None) -> tuple[str, bool]:
    if not market.triple(euro) and market.triple(euro_pin):
        return "平博 " + " / ".join(f"{v:.2f}" for v in market.triple(euro_pin)), False
    if not euro or len(euro) < 3 or any(x is None for x in euro[:3]):
        return "", False
    pe = prev_euro if (prev_euro and len(prev_euro) >= 3) else [None, None, None]
    ie = init_euro if (init_euro and len(init_euro) >= 3) else [None, None, None]
    euro_str = f"胜 {fmt_dual_odds(euro[0], pe[0], ie[0])} &nbsp;|&nbsp; 平 {fmt_dual_odds(euro[1], pe[1], ie[1])} &nbsp;|&nbsp; 负 {fmt_dual_odds(euro[2], pe[2], ie[2])}"
    if euro_pin and len(euro_pin) >= 3 and all(x is not None for x in euro_pin[:3]):
        euro_str += f"<br/><span style='color:#64748b;font-size:11px;'>(平博 {euro_pin[0]:.2f}/{euro_pin[1]:.2f}/{euro_pin[2]:.2f})</span>"
    if not had:
        return euro_str, False
    jc_p, eu_p = norm_probs(had), norm_probs(euro)
    if not jc_p or not eu_p:
        return euro_str, False
    diffs = [jc_p[i] - eu_p[i] for i in range(3)]
    max_i = max(range(3), key=lambda i: diffs[i])
    if diffs[max_i] >= 2.0:
        return euro_str + f" <span style='background:#fef08a;color:#854d0e;font-weight:700;font-size:11px;padding:1px 5px;border-radius:3px;'>⚡ 低赔防范{['主胜','平局','客胜'][max_i]}(+{diffs[max_i]:.1f}%)</span>", True
    return euro_str, False


def detect_anomalies(jc: dict, init: dict, prev: dict, pm: dict | None, euro_flag: bool) -> list[str]:
    reasons = []
    if euro_flag:
        reasons.append("竞彩/欧赔明显背离")
    kv_an = jc.get("kelly_var")
    if kv_an and len(kv_an) >= 3:
        fav_an = market.favorite(jc)
        fav_idx_an = market.SIDES.index(fav_an) if fav_an else None
        if (fav_idx_an is not None and kv_an[fav_idx_an] >= 0.15) or max(kv_an) >= 0.22 or (fav_idx_an is None and max(kv_an) >= 0.18):
            reasons.append("欧赔凯利分歧偏高")
    # Global sharp signals take top priority: BF 13-bookmaker line moves & BFindex sharp index jumps
    bf_bm = jc.get("bf_bookmakers") if isinstance(jc.get("bf_bookmakers"), dict) else None
    bm_traj = (bf_bm.get("ou_trajectory") if bf_bm else None) or {}
    if abs(float(bm_traj.get("line_delta") or 0.0)) >= 0.25:
        reasons.append(f"机构大小{'升盘' if bm_traj['line_delta'] > 0 else '降盘'}{bm_traj.get('init_line','')}→{bm_traj.get('line','')}")
    bm_ah_traj = (bf_bm.get("ah_trajectory") if bf_bm else None) or {}
    ah_fav_d = bm_ah_traj.get("fav_depth_delta")
    if ah_fav_d is None:
        ah_fav_d = bm_ah_traj.get("line_delta")
    if abs(float(ah_fav_d or 0.0)) >= 0.25:
        reasons.append(f"机构亚盘{'升盘' if float(ah_fav_d) > 0 else '退盘'}{bm_ah_traj.get('init_line','')}→{bm_ah_traj.get('live_line','')}")
    if bf_bm and bf_bm.get("shin_z_alert"):
        reasons.append(f"机构Shin防内幕偏高(z={float(bf_bm['shin_z_median']):.3f})")
    bf_ch = jc.get("bf_changes") if isinstance(jc.get("bf_changes"), dict) else None
    std_ch = ((bf_ch.get("vs_prev") or {}).get("std") if bf_ch else None) or {}
    for k, cn in (("主", "主胜"), ("平", "平局"), ("客", "客胜")):
        di = (std_ch.get(k) or {}).get("d_index")
        if di is not None and abs(di) >= 8:
            reasons.append(f"必发{cn}指数{di:+d}")
    c500 = jc.get("changes_500") if isinstance(jc.get("changes_500"), dict) else None
    if c500 and c500.get("alerts"):
        reasons.extend(c500["alerts"])
    ea500 = jc.get("euro_ah_500") if isinstance(jc.get("euro_ah_500"), dict) else None
    if ea500 and ea500.get("status") in ("盘硬水虚(欧亚倒挂)", "亚盘开浅(开软防冷)"):
        reasons.append(ea500["status"])
    # Jingcai is a high-vig retail market: only surface large execution-price shifts, filter minor ripples
    base_had = init.get("had") or prev.get("had")
    prev_had = prev.get("had") if isinstance(prev, dict) else None
    if jc["had"] and len(jc["had"]) >= 3 and base_had and len(base_had) >= 3:
        for i, lbl in enumerate(("主胜", "平局", "客胜")):
            if jc["had"][i] is None or base_had[i] is None:
                continue
            diff = jc["had"][i] - base_had[i]
            if diff <= -0.08:
                reasons.append(f"竞彩{lbl}大幅降水{abs(diff):.2f}")
            elif diff >= 0.15:
                reasons.append(f"竞彩{lbl}大幅升水+{diff:.2f}")
            if prev_had and len(prev_had) >= 3 and prev_had != base_had and prev_had[i] is not None:
                d_prev = jc["had"][i] - prev_had[i]
                if d_prev >= 0.10 and diff < 0.15:
                    reasons.append(f"竞彩{lbl}较上轮急升+{d_prev:.2f}")
                elif d_prev <= -0.10 and (diff > -0.08 or abs(d_prev) >= abs(diff) + 0.08):
                    reasons.append(f"竞彩{lbl}较上轮急降{abs(d_prev):.2f}")
    base_hhad = next((q.get("hhad") for q in (init, prev) if q.get("hhad") and
                      q.get("goal_line") == jc.get("goal_line")), None)
    prev_hhad = prev.get("hhad") if (isinstance(prev, dict) and prev.get("goal_line") == jc.get("goal_line")) else None
    if jc["hhad"] and len(jc["hhad"]) >= 3 and base_hhad and len(base_hhad) >= 3:
        for i, lbl in enumerate(("让胜", "让平", "让负")):
            if jc["hhad"][i] is None or base_hhad[i] is None:
                continue
            diff_h = jc["hhad"][i] - base_hhad[i]
            if diff_h <= -0.12:
                reasons.append(f"竞彩{lbl}大幅降水{abs(diff_h):.2f}")
            if prev_hhad and len(prev_hhad) >= 3 and prev_hhad != base_hhad and prev_hhad[i] is not None:
                d_prev_h = jc["hhad"][i] - prev_hhad[i]
                if d_prev_h <= -0.10 and (diff_h > -0.12 or abs(d_prev_h) >= abs(diff_h) + 0.08):
                    reasons.append(f"竞彩{lbl}较上轮急降{abs(d_prev_h):.2f}")
    if pm and (vol_jump := pm["total_vol"] - ((prev.get("pm") or {}).get("total_vol") or pm["total_vol"])) >= 1500:
        reasons.append(f"PM成交激增+${vol_jump:,.0f}")
    pf = jc.get("pin_factor")
    if pf:
        if pf.get("steam_dir"):
            reasons.append(f"{pf.get('source') or '参考'}概率上调→{pf['steam_dir']}+{pf['steam_delta']:.1f}%")
        if pf.get("jc_evs") and any(ev > 0 for ev in pf["jc_evs"]):
            best_i = max(range(3), key=lambda i: pf["jc_evs"][i])
            lbl = ["主胜", "平局", "客胜"][best_i]
            reasons.append(f"{pf.get('source') or '参考'}锚定{lbl}+EV({pf['jc_evs'][best_i]:+.1f}%)")
    return reasons


def alert_level(jc, init, prev, reasons):
    """Provisional thresholds on de-vigged probability changes, not outcome probabilities."""
    if not reasons:
        return ""
    pf = jc.get("pin_factor") or {}
    label = pf.get("steam_dir")
    notable = bool(
        label
        or any(x.startswith(("PM成交激增", "竞彩/欧赔", "欧赔凯利", "机构大小", "必发")) or "较上轮急" in x for x in reasons)
    )
    for field in ("had", "hhad"):
        for cand in (init, prev):
            base = cand.get(field) if (isinstance(cand, dict) and market.triple(cand.get(field))
                                       and (field == "had" or jc.get("goal_line") == cand.get("goal_line"))) else None
            cur = market.triple(jc.get(field))
            if not base or not cur:
                continue
            moves = [round(a-b, 1) for a, b in zip(norm_probs(cur), norm_probs(market.triple(base)))]
            if max(map(abs, moves)) >= 2:
                notable = True
            if field == "had" and label in ("主胜", "平局", "客胜") and (pf.get("steam_delta") or 0) >= 3:
                if moves[("主胜", "平局", "客胜").index(label)] >= 2:
                    return "重大异动"
    return "值得关注" if notable else "普通波动"


def build_clear_rule_analysis(item: dict) -> str:
    jc, parts = item["jc"], []
    probs = norm_probs(jc["had"]) if jc["had"] else None
    if probs:
        labels = [f"主胜({jc['home']})", "平局", f"客胜({jc['away']})"]
        top_i, sec_i = sorted(range(3), key=lambda i: probs[i], reverse=True)[:2]
        parts.append(f"【倾向】{labels[top_i]}（{probs[top_i]:.0f}%），防{labels[sec_i]}（{probs[sec_i]:.0f}%）")
    elif jc["hhad"]:
        parts.append(f"【倾向】深盘让({jc['goal_line']})重点看强队方向")
    if item["cross_data"].get("verdict"):
        parts.append(f"【多维印证】{item['cross_data']['verdict']}")
    elif item["anomalies"]:
        parts.append(f"【多维印证】{'、'.join(item['anomalies'][:3])}")
    if item["bf_top"]:
        parts.append(f"【防冷/比分】{' / '.join(x[0] for x in item['bf_top'][:2])}")
    return "；".join(parts)


def _extract_verdict_meta(verdict: str, home: str = "", away: str = "") -> tuple[str, str]:
    """从 AI 研判文本首行提取 (信心星级, 核心方向)，避免把正文数据描述（如“新增客胜卖$8万”）误判为推荐方向"""
    text = str(verdict or "").strip()
    if not text:
        return "", ""
    # 只解析第一行结论（兼容 DeepSeek 省略【筹码与资金博弈】前缀的格式）
    head = text.splitlines()[0].split("【筹码")[0].split("【实战")[0]
    star_m = re.search(r"(★{1,5})", head)
    stars = star_m.group(1) if star_m else ""
    return stars, audit.legacy_pick(head, home, away)


def _fmt_vol_cn(v: float | int | None) -> str:
    if not v or v <= 0:
        return "$0"
    if v >= 10000:
        return f"${v / 10000:.1f}万"
    return f"${v:,.0f}"


def _build_ai_evolution_html(ai_history: list[dict], jc: dict, pm: dict | None, parallel="") -> str:
    """渲染观点演变轨迹 + 关键数据前后对比（让早盘->临场观点变化与依据一目了然）"""
    def _fmt_parallel(text: str) -> str:
        styled = []
        for ln in str(text).split("\n"):
            esc_ln = html_lib.escape(ln)
            if ln.startswith("价格锚观点倾向："):
                styled.append(f"<strong style='color:#0369a1;'>{esc_ln}</strong>")
            else:
                styled.append(esc_ln)
        return "<br/>".join(styled)

    if not ai_history or len(ai_history) < 2:
        return _fmt_parallel(parallel) if parallel else ""
    pts = []
    for h in ai_history[-4:]:
        tag = f"{h.get('t', '')}[{h.get('phase', '')}]"
        lbl = f"{h.get('stars', '')}{h.get('dir') or '观察'}"
        pts.append(f"<span style='white-space:nowrap;'>{tag} <strong>{lbl}</strong></span>")

    first, last = ai_history[0], ai_history[-1]
    prev_h = ai_history[-2]
    d0, d1 = first.get("dir") or "", last.get("dir") or ""
    dp = prev_h.get("dir") or ""
    if last.get("change"):
        status_badge = " · "+html_lib.escape(last["change"])
    elif d1 and dp and d1 != dp:
        status_badge = "<span style='background:#fef2f2;color:#dc2626;border:1px solid #fca5a5;padding:0 5px;border-radius:4px;font-weight:700;font-size:11px;margin-left:6px;'>🔄 方向已变</span>"
    elif prev_h.get("stars") and last.get("stars") and prev_h.get("stars") != last.get("stars"):
        status_badge = "<span style='background:#fef9c3;color:#a16207;border:1px solid #fde047;padding:0 5px;border-radius:4px;font-weight:700;font-size:11px;margin-left:6px;'>⚖️ 信心微调</span>"
    else:
        status_badge = "<span style='background:#dcfce7;color:#15803d;border:1px solid #86efac;padding:0 5px;border-radius:4px;font-weight:700;font-size:11px;margin-left:6px;'>✅ 观点延续</span>"

    diffs = []
    # 对比最早一次记录与当前的关键数据变化
    anchor_line = ""
    p0, p1 = prev_h.get("pin_probs"), last.get("pin_probs")
    if p0 and p1:
        if not same_anchor(prev_h,last):
            anchor_line = "<br/>价格锚不可比 · " + html_lib.escape(anchor_label(prev_h)+" → "+anchor_label(last))
        elif all(isinstance(p,list) and len(p)==3 and all(isinstance(x,(int,float)) for x in p) for p in (p0,p1)):
            changes = [b-a for a,b in zip(p0,p1)]
            if max(map(abs, changes)) >= 1.5:
                anchor_line = "<br/>"+html_lib.escape(anchor_label(last))+" 去水概率较上轮 " + " / ".join(
                    f"{side}{v:+.1f}个百分点" for side,v in zip("主平客",changes))
    if parallel:
        if p0 and p1 and not same_anchor(prev_h, last):
            anchor_line = "<br/>主锚切换 · " + html_lib.escape(anchor_label(prev_h)+" → "+anchor_label(last))
        elif anchor_label(last) + " 较" in parallel:
            anchor_line = ""
        anchor_line += "<br/>" + _fmt_parallel(parallel)
    h0, h1 = first.get("had"), last.get("had")
    if isinstance(h0, list) and isinstance(h1, list) and len(h0) >= 3 and len(h1) >= 3:
        if any(abs((h1[i] or 0) - (h0[i] or 0)) >= 0.03 for i in range(3)):
            diffs.append(f"竞彩赔率 {h0[0]:.2f}/{h0[2]:.2f}→{h1[0]:.2f}/{h1[2]:.2f}")
    bv0, bv1 = first.get("bf_vol") or 0, last.get("bf_vol") or 0
    if bv1 > 0 and bv0 > 0 and abs(bv1 - bv0) >= 10000:
        diffs.append(f"必发总成交 {_fmt_vol_cn(bv0)}→{_fmt_vol_cn(bv1)}")
    pv0, pv1 = first.get("pm_vol") or 0, last.get("pm_vol") or 0
    if first.get("pm_direction") and first["pm_direction"] == last.get("pm_direction") and pv1 > 0 and pv0 > 0 and abs(pv1 - pv0) >= 2000:
        diffs.append(f"PM成交 {_fmt_vol_cn(pv0)}→{_fmt_vol_cn(pv1)}")
    obi0, obi1 = first.get("pm_obi"), last.get("pm_obi")
    if first.get("pm_direction") and first["pm_direction"] == last.get("pm_direction") and obi0 is not None and obi1 is not None and abs(obi1 - obi0) >= 0.08:
        diffs.append(f"PM OBI {obi0:+.2f}→{obi1:+.2f}")
    as0, as1 = (first.get("asian") or "").strip(), (last.get("asian") or "").strip()
    if as0 and as1 and as0 != as1:
        diffs.append(f"亚指变动：{as1}")

    diff_line = (
        f"<div style='margin-top:3px;color:#475569;font-size:11px;'>📊 关键数据变化({first.get('t','')}→{last.get('t','')})：{' &nbsp;|&nbsp; '.join(diffs)}</div>"
        if diffs
        else ""
    )
    return (
        f"<div style='background:#f8fafc;border:1px solid #e2e8f0;border-radius:5px;padding:5px 8px;margin-bottom:6px;font-size:11.5px;color:#334155;line-height:1.55;'>"
        f"📜 <strong>观点演变：</strong>{' → '.join(pts)}{status_badge}{diff_line}{anchor_line}</div>"
    )


def _parse_review(raw):
    # Allow literal line breaks inside text, but never complete partial JSON.
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip().lstrip(chr(65279)).strip(), flags=re.I)
    # Repair trailing separators only outside strings and after a complete token.
    text = re.sub(r'"(?:[^"\\]|\\.)*"|,(?=\s*[}\]])',
                  lambda m: "" if m[0]=="," and m.string[:m.start()].rstrip()[-1:] not in "[{,:" else m[0],
                  text)
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate review key")
        return dict(pairs)
    def invalid_number(_):
        raise ValueError("invalid number")
    try:
        value = json.loads(text, strict=False, object_pairs_hook=unique, parse_constant=invalid_number)
        if isinstance(value, str):
            value = json.loads(value, strict=False, object_pairs_hook=unique, parse_constant=invalid_number)
    except (ValueError, RecursionError):
        return None
    if isinstance(value, dict) and set(value) in ({"data"}, {"result"}):
        value = next(iter(value.values()))
    if isinstance(value,list) and len(value)==1:
        value = value[0]
    if not isinstance(value, dict):
        return None
    # Models may encode an empty change set as [] instead of {}.
    for field in ("revised_verdicts", "revised_strategies"):
        if value.get(field) == []:
            value[field] = {}
    return value


def _parse_ai_json_dict(raw_txt: str) -> dict | None:
    """兼容 AI 返回纯对象、嵌套对象或 JSON 数组（如 [{key, analysis}] / [{match_key: text}]），统一归一化为 dict"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw_txt or "").strip())
    if not text:
        return None
    parsed = None
    try:
        parsed = json.loads(text)
    except Exception:
        m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
        if m:
            try:
                parsed = json.loads(m.group(1))
            except Exception:
                return None
    if isinstance(parsed, dict):
        # 若模型把结果包了一层 {"matches": {...}} / {"results": {...}}，自动展开
        for wrap_k in ("matches", "results", "data", "analyses"):
            inner = parsed.get(wrap_k)
            if isinstance(inner, dict) and len(parsed) <= 2:
                out = {k: v for k, v in inner.items()}
                if "_strategies" in parsed:
                    out["_strategies"] = parsed["_strategies"]
                return out
        return parsed
    if isinstance(parsed, list):
        out: dict = {}
        for item in parsed:
            if not isinstance(item, dict):
                continue
            if "key" in item:
                k = str(item["key"]).strip()
                val = next(
                    (item[fk] for fk in ("analysis", "verdict", "content", "text", "分析", "研判", "分析内容") if fk in item and item[fk]),
                    None,
                )
                if k and val:
                    out[k] = item if "text" in item else val
            else:
                for k, v in item.items():
                    if k and v is not None:
                        out[str(k).strip()] = v
        return out or None
    return None


def _parse_signed_ah_line(raw) -> float | None:
    """Parse home-perspective AH line float from strings like '-0.75', '1xBet：主(-0.25) 1.90 | 客 1.95', '即(1/1.5 | 0.90/0.95)', '主让0.75', '受让0.5', '平手'."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if -6.0 <= val <= 6.0 else None
    s = str(raw).strip()
    if not s or s == "无":
        return None
    parsed = parse_asian_line_str(s)
    if parsed is not None:
        val = float(parsed["home_handicap"])
        return val if -6.0 <= val <= 6.0 else None
    m_home = re.search(r"主\(\s*([+-]?\d+(?:\.\d+)?)\s*\)", s)
    if m_home:
        val = float(m_home.group(1))
        return val if -6.0 <= val <= 6.0 else None
    # Strip bookmaker prefix before ':' / '：' so digits in names like '1xBet' or '365' are never parsed as lines
    if "：" in s or ":" in s:
        s = re.split(r"[：:]", s, maxsplit=1)[-1].strip()
    if "平手" in s and not re.search(r"\d", s):
        return 0.0
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", s)
    if not m:
        return None
    val = float(m.group(1))
    if "受让" in s and val > 0:
        val = val
    elif "让" in s and "受让" not in s and not m.group(1).startswith(("+", "-")) and val > 0:
        val = -val
    return val if -6.0 <= val <= 6.0 else None


def build_ah_ou_cross_signal(jc: dict, quant: dict | None = None, pm: dict | None = None) -> dict | None:
    """AH x O/U cross-quadrant & divergence signal (Handbook Ch.4/5/6)."""
    if not isinstance(jc, dict):
        return None
    ah_line = None
    bfi = jc.get("bfindex") if isinstance(jc.get("bfindex"), dict) else {}
    bf_bm = jc.get("bf_bookmakers") if isinstance(jc.get("bf_bookmakers"), dict) else {}
    goals = (quant or {}).get("goals") if isinstance(quant, dict) else None

    for candidate in (
        jc.get("asian"),
        (bf_bm.get("ah") or {}).get("home_line") if isinstance(bf_bm.get("ah"), dict) else None,
        jc.get("ns_asian"),
        (jc.get("ah_500") or {}).get("text") if isinstance(jc.get("ah_500"), dict) else None,
        (bfi["ah_top"][0].get("line") if isinstance(bfi.get("ah_top"), list) and bfi["ah_top"] and isinstance(bfi["ah_top"][0], dict) else None),
        (bfi["ah"].get("line") if isinstance(bfi.get("ah"), dict) else None),
        (goals["asian_handicap"].get("home_handicap") if isinstance(goals, dict) and isinstance(goals.get("asian_handicap"), dict) else None),
    ):
        ah_line = _parse_signed_ah_line(candidate)
        if ah_line is not None:
            break

    expected_total = goals.get("expected_total") if isinstance(goals, dict) else None
    ou_line = None
    if isinstance(goals, dict) and isinstance(goals.get("over_under"), dict):
        ou_line = goals["over_under"].get("total_line")
    if ou_line is None and isinstance(bf_bm.get("ou"), dict):
        ou_line = bf_bm["ou"].get("line")
    if ou_line is None and isinstance(bfi.get("ou"), dict):
        m = re.search(r"(\d+(?:\.\d+)?)", str(bfi["ou"].get("line") or ""))
        if m:
            ou_line = float(m.group(1))
    if ou_line is None and isinstance(jc.get("pin_ou"), dict):
        try:
            ou_line = float(jc["pin_ou"].get("line"))
        except (TypeError, ValueError):
            ou_line = None
    if ou_line is None and isinstance(jc.get("ou_500"), dict):
        try:
            ou_line = float(jc["ou_500"].get("line"))
        except (TypeError, ValueError):
            ou_line = None
    if ou_line is None and isinstance(pm, dict) and isinstance(pm.get("totals"), dict):
        for k in pm["totals"]:
            m = re.fullmatch(r"(\d+(?:\.\d+)?)球", str(k))
            if m:
                ou_line = float(m.group(1))
                break

    if ah_line is None and expected_total is None and ou_line is None:
        return None

    tot_ref = float(expected_total) if isinstance(expected_total, (int, float)) else (float(ou_line) if isinstance(ou_line, (int, float)) else None)
    deep_ah = ah_line is not None and abs(ah_line) >= 1.0
    shallow_ah = ah_line is not None and abs(ah_line) <= 0.25
    low_ou = tot_ref is not None and tot_ref <= 2.35
    high_ou = tot_ref is not None and tot_ref >= 2.80

    if deep_ah and low_ou:
        quadrant = "强队深让×低总进球"
        hint = "强队占优但可能以1-0/2-0有限比分赢球，深盘穿盘难度高，严防赢球输盘"
    elif deep_ah and high_ou:
        quadrant = "强队深让×高总进球"
        hint = "强队占优且总进球空间大，需区分单边大胜与双方对攻，勿把大球直接等同强队穿盘"
    elif shallow_ah and high_ou:
        quadrant = "平手浅让×高总进球"
        hint = "双方实力接近且比赛开放，高比分平局与双方进球(BTTS)占比偏高"
    elif shallow_ah and low_ou:
        quadrant = "平手浅让×低总进球"
        hint = "均势低比分环境，0-0/1-0/1-1占比偏高，小球与平局权重上调"
    else:
        quadrant = "常规盘口结构"
        hint = "AH强弱差与总进球期望处于常规匹配区间"

    divergence = []
    lean_text = str(jc.get("asian_lean") or "")
    if deep_ah and low_ou:
        divergence.append("深让低总进球背离（更像净胜球差定价，非大球信号）")
    elif ("升盘" in lean_text or "加深" in lean_text) and low_ou:
        divergence.append("AH加深但总进球偏低（仅调净胜球差，勿外推大球）")
    if shallow_ah and high_ou:
        divergence.append("高总进球但AH浅让（开放对攻格局，非单边大胜）")

    out = {"quadrant": quadrant, "hint": hint}
    if ah_line is not None:
        out["ah_line"] = round(ah_line, 2)
    if ou_line is not None:
        out["ou_line"] = round(float(ou_line), 2)
    if isinstance(expected_total, (int, float)):
        out["expected_total"] = round(float(expected_total), 2)
    if isinstance(goals, dict) and goals.get("lambda_home") is not None and goals.get("lambda_away") is not None:
        out["lambda_home"] = round(float(goals["lambda_home"]), 2)
        out["lambda_away"] = round(float(goals["lambda_away"]), 2)
    if isinstance(goals, dict) and goals.get("btts_prob") is not None:
        out["btts_pct"] = round(float(goals["btts_prob"]) * 100, 1)
    if divergence:
        out["divergence"] = divergence
    return out


def _build_match_brief(it: dict) -> dict:
    jc, pm = it["jc"], it["pm"]
    pm_1x2 = (
        {
            k: {
                "支持率": f"{v['prob']}%",
                "价格": f"${v.get('price', round(v['prob'] / 100.0, 3)):.3f}",
                "成交": v["vol"],
                "OBI": v["obi"],
            }
            for k, v in pm["1x2"].items() if market.pm_effective(v)
        }
        if (pm and pm.get("1x2"))
        else None
    )
    pm_sc = None
    if pm and pm.get("scores"):
        sc_by_vol = sorted(pm["scores"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:3]
        sc_by_prob = sorted([(k, v) for k, v in pm["scores"].items() if k != "其它比分"], key=lambda x: x[1]["prob"], reverse=True)[:3]
        sc_seen = {}
        for k, v in sc_by_prob + sc_by_vol:
            if k not in sc_seen:
                sc_seen[k] = {"支持率": f"{v['prob']}%", "成交": v["vol"]}
        pm_sc = sc_seen
    pm_sp = (
        [
            {
                "盘口": k,
                "成交": v["vol"],
                "让球支持率": f"{v['prob']}%",
                "受让支持率": f"{v.get('opp_prob', round(100.0 - v['prob'], 1))}%",
            }
            for k, v in sorted(pm["spreads"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:4]
        ]
        if (pm and pm.get("spreads"))
        else None
    )
    pm_tot = (
        [
            {
                "盘口": k,
                "大球支持率": f"{v.get('over_prob', v.get('prob'))}%",
                "小球支持率": f"{v.get('under_prob', round(100 - v.get('prob', 50), 1))}%",
                "成交": v["vol"],
            }
            for k, v in sorted(
                pm["totals"].items(),
                key=lambda x: (
                    0 if ("半场" not in x[0] and " " not in x[0]) else 1,
                    -x[1].get("vol", 0),
                    parse_total_sort_key(x),
                ),
            )[:4]
        ]
        if (pm and pm.get("totals"))
        else None
    )

    bfindex_brief = build_bfindex_ai_brief(jc.get("bfindex"))
    bf500, bf500_brief = jc.get("bf500"), None
    if not bfindex_brief and bf500 and bf500.get("sides") and (bf500["total_vol"] > 0 or bf500["big_trades"]):
        bf500_brief = {"总成交港币": bf500["total_vol"], "分布": [{s["key"]: f"比例{s['prop']}/量{s['vol']}/盈亏{s['pnl']}/冷热{s['hot']}"} for s in bf500["sides"]], "大单买卖": bf500["big_summary"], "最大单笔": bf500["big_trades"][:3]}

    bf_arb, bf_arb_brief = jc.get("bf_arb"), None
    if not bfindex_brief and bf_arb and bf_arb.get("sides"):
        pnls = calc_arb_pnl(bf_arb) or [0, 0, 0]
        bf_arb_brief = {"总成交英镑": bf_arb["total_vol"], "主平客资金占比": {lbl: f"{s['pct']}% (£{s['vol']:,} @ {s['odd']})" for lbl, s in zip(("主", "平", "客"), bf_arb["sides"])}, "模拟盈亏英镑": {"主": pnls[0], "平": pnls[1], "客": pnls[2]}}

    ai_hist = it.get("ai_history") or []
    hist_brief = [
        {"时间": h.get("t"), "阶段": h.get("phase"), "观点": f"{h.get('stars','')}{h.get('dir','')}", "价格锚":anchor_label(h), "同来源概率": h.get("pin_probs") if same_anchor(h,jc) else None, "必发量": h.get("bf_vol"), "PM量": h.get("pm_vol"), "PM_OBI": h.get("pm_obi")}
        for h in ai_hist[-3:]
    ] or None

    nb_gate = dict((it.get("quant") or {}).get("no_bet_gate") or {"triggered": False, "action": "可进入研判", "reasons": []})
    pq_warn = (jc.get("price_quality") or {}).get("warning")
    if pq_warn:
        nb_reasons = list(nb_gate.get("reasons") or [])
        warn_text = f"基准报价陈旧或缺失({pq_warn})"
        if warn_text not in nb_reasons:
            nb_reasons.append(warn_text)
        nb_gate = {"triggered": True, "action": "放弃/仅观察", "reasons": nb_reasons}

    prev_d = it.get("prev") if isinstance(it.get("prev"), dict) else {}
    prev_had = prev_d.get("had") if (prev_d.get("had") and prev_d.get("had") != jc["had"]) else None
    prev_hhad = (
        f"({prev_d.get('goal_line')}){prev_d.get('hhad')}"
        if (prev_d.get("hhad") and (prev_d.get("hhad") != jc["hhad"] or prev_d.get("goal_line") != jc["goal_line"]))
        else None
    )

    return {
        "key": jc["key"], "match": f"[{jc['match_num']}]{jc['league']} {jc['home']} vs {jc['away']}",
        "phase": jc.get("phase", "临场"), "hours_to_kickoff": jc.get("hours_left"),
        "had": jc["had"], "prev_had": prev_had, "init_had": it["init"].get("had"),
        "hhad": f"({jc['goal_line']}){jc['hhad']}", "prev_hhad": prev_hhad,
        "jc_official_dist_pnl": jc.get("jc_official"),
        "jc_official_hhad_dist_pnl": jc.get("jc_official_hhad"),
        "jc_jqs_top5_probs": jc.get("jc_jqs_probs") or None,
        "jc_bf_top5_probs": jc.get("jc_bf_probs") or None,
        "price_quality":jc.get("price_quality"), "euro_avg": jc["euro"], "euro_avg_source": jc.get("euro_feed",""), "euro_pinnacle": jc["euro_pin"], "pin_freshness": pin_freshness(jc), "euro_soft": jc.get("euro_soft"), "ah_water_split": jc.get("ah_water_split"), "kelly_variance": jc["kelly_var"],
        "odds_trajectory": (jc.get("odds_trajectory") or None) if len(jc.get("odds_trajectory") or []) >= 2 else None,
        "pinnacle_price_discovery": jc.get("pin_factor") or None,
        "betfair_back": jc["bf_back"], "betfair_lay": jc["bf_lay"], "bfindex_vip": bfindex_brief, "betfair_moneyway": None if bfindex_brief else bf_arb_brief, "betfair_500_volume": None if bfindex_brief else bf500_brief, "pinnacle_totals": jc.get("pin_ou") or None,
        "asian_spread": jc["asian"] or None, "asian_lean": jc.get("asian_lean") or None,
        "asian_500": (
            " | ".join(p for p in ((jc.get("ah_500") or {}).get("display"), (jc.get("ah_500") or {}).get("consensus_text")) if p) or None
            if isinstance(jc.get("ah_500"), dict) else None
        ),
        "totals_500": (
            " | ".join(p for p in ((jc.get("ou_500") or {}).get("display"), (jc.get("ou_500") or {}).get("consensus_text")) if p) or None
            if isinstance(jc.get("ou_500"), dict) else None
        ),
        "ouzhi_500": (
            {"summary": jc["ouzhi_500"].get("summary"), "key_books": jc["ouzhi_500"].get("key_books") or None}
            if isinstance(jc.get("ouzhi_500"), dict) and jc["ouzhi_500"].get("summary") else None
        ),
        "euro_ah_500": (
            ("欧亚盘口折算吻合" if jc["euro_ah_500"].get("status") == "欧亚吻合" else jc["euro_ah_500"].get("summary"))
            if isinstance(jc.get("euro_ah_500"), dict) else None
        ),
        "fundamentals_500": (jc.get("shuju_500") or {}).get("summary") if isinstance(jc.get("shuju_500"), dict) else None,
        "changes_500": (jc.get("changes_500") or {}).get("summary") if isinstance(jc.get("changes_500"), dict) else None,
        "ou_lean": (jc.get("ou_lean") or {}).get("text") or None,
        "bf_big_trades_ah": (jc.get("bf_big_trades_ah") or {}).get("summary_text") or None,
        "bf_big_trades_ou": (jc.get("bf_big_trades_ou") or {}).get("summary_text") or None,
        "nowscore_euro": jc.get("ns_euro") or None, "nowscore_asian": jc.get("ns_asian") or None,
        "cross_validation": it["cross_data"], "signal_tags": it["signal_tags"], "anomalies": it.get("anomalies") or None,
        "web_injury_note": jc.get("web_injury_note") or None,
        "prev_ai_verdict": it["prev"].get("ai_verdict") or None,
        "ai_history": hist_brief,
        "bf_top3": [x[0] for x in it["bf_top"][:3]], "pm_1x2": pm_1x2, "pm_active_spreads": pm_sp, "pm_totals": pm_tot, "pm_btts": (pm.get("btts") if pm else None), "pm_scores": pm_sc,
        "kalshi": (
            {
                "event_ticker": k_data.get("event_ticker"),
                "1x2": {
                    sk: {
                        "prob": sv.get("prob"),
                        "vol": sv.get("vol"),
                        "oi": sv.get("open_interest"),
                        **(
                            {
                                "net_30m": sv["trade_flow"].get("net_active_contracts"),
                                "ex_max_30m": sv["trade_flow"].get("net_active_ex_max"),
                                "dir_ok": sv["trade_flow"].get("direction_preserved"),
                                "vwap": sv["trade_flow"].get("vwap_yes"),
                            }
                            if isinstance(sv.get("trade_flow"), dict) and sv["trade_flow"].get("trade_count", 0) > 0
                            else {}
                        ),
                    }
                    for sk, sv in (k_data.get("by_side") or {}).items()
                    if isinstance(sv, dict)
                },
                "over_25_prob": ((k_data.get("totals") or {}).get("2.5") or {}).get("prob"),
                "totals": {
                    ln: {"prob": tv.get("prob"), "vol": tv.get("vol"), "oi": tv.get("open_interest")}
                    for ln, tv in (k_data.get("totals") or {}).items()
                    if ln in ("1.5", "2.5", "3.5") and isinstance(tv, dict)
                } or None,
                "btts_prob": (k_data.get("btts") or {}).get("prob"),
                "spreads": [
                    {"side": sp.get("side"), "line": sp.get("line"), "prob": sp.get("prob"), "vol": sp.get("vol")}
                    for sp in (k_data.get("spreads") or [])
                    if (sp.get("vol") or 0) > 0
                ] or None,
            }
            if (k_data := it.get("kalshi"))
            else None
        ),
        "ah_ou_cross": build_ah_ou_cross_signal(jc, it.get("quant"), pm),
        "no_bet_gate": nb_gate if nb_gate.get("triggered") else None,
        "quant_prematch_model": build_quant_ai_brief(it.get("quant")),
    }


def review_reason(before, after):
    old_text, old = audit.unpack(before)
    new_text, new = audit.unpack(after)
    for key in ("primary_1x2", "secondary_1x2", "hhad_pick", "asian_side"):
        if key in old and key in new and old[key] != new[key]:
            return "方向变化"
    for key in ("confidence", "risk_level", "risk_class"):
        if key in old and key in new and old[key] != new[key]:
            return "评级或风险变化"
    if old != new:
        return "盘口或字段变化"
    if old_text != new_text:
        return "仅文字变化" if old.get("primary_1x2") else "文本待核"
    return ""


def fetch_batch_analysis(items: list, strategy_eligible_nums: set[str] | None = None, cost_state=None) -> tuple[dict, str]:
    client = Channels()
    state = cost_state if isinstance(cost_state,dict) else {}
    prior = state.get("cooldown")
    if isinstance(prior,dict):
        client.cooldown.update({k:v for k,v in prior.items()
                                if type(v) in (int,float) and time.time() < v <= time.time()+86400})
    state["cooldown"] = client.cooldown
    if items and os.getenv("BF45_TRIGGER") == "workflow_dispatch":
        client.check_direct_balance()
    models = client.order
    if not models or not items:
        return {}, "V6.7 内置量化规则 · " + (client.status() or "无可用 AI，未联网补查") + " · " + client.meter.summary()
    targets = []
    for it in items:
        jc = it["jc"]
        lu = ((it.get("quant") or {}).get("context") or {}).get("lineup_injury") or {}
        if not (jc.get("web_injury_note") or jc.get("web_injury_status") or lu.get("home_injuries") or lu.get("away_injuries")):
            targets.append(jc)
    targets.sort(key=lambda j: j.get("kickoff_ts") or float("inf"))
    injury, cached_notes = ai_cost.injuries(client, targets, state)
    state["injuries"] = dict(cached_notes)
    if cached_notes:
        injury += f" · 伤停引用缓存{len(cached_notes)}场（未独立核实）"
    for it in items:
        game = it["jc"]
        if game.get("web_injury_note"):
            raw_note = game["web_injury_note"]
            game["web_injury_note"] = quality.citation(raw_note)
            identity = ai_cost.identity(game)
            if game["web_injury_note"].startswith("伤停引文 "):
                # AI brief keeps host-only note; summary/link are display-only.
                game["web_injury_detail"] = quality.citation_detail(raw_note)
                if identity:  # persisted state keeps host only (no model text / full URL)
                    state["injuries"][identity] = dict(at=time.time(),phase=game.get("phase"),note=game["web_injury_note"])
        elif ai_cost.identity(game) in cached_notes:
            game["web_injury_note"] = cached_notes[ai_cost.identity(game)]["note"]
    injury = injury.replace("其余未核实","引用内容未独立核实")
    all_items = items
    def summary(result, tag=""):
        remember(result)
        result.update(hits)
        if hits:
            tag += f" · 早盘复用{len(hits)}场"
        count = sum(bool(result.get(it["jc"]["key"])) for it in all_items)
        modes = "、".join(client.used) or "内置规则"
        note = " · " + client.status() if client.errors else ""
        return result, f"V6.7 {modes}{tag} · AI研判{count}/{len(all_items)}场，其余按规则 · {injury}{note} · {client.meter.summary()}"

    eligible_nums = sorted(strategy_eligible_nums) if strategy_eligible_nums else []
    brief_list = [_build_match_brief(it) for it in items]
    authors = {}
    reversal_keys = set()
    for it,brief in zip(items,brief_list):
        brief["prior_decision"] = verdicts.previous(it)
        brief["evidence_grade"] = ((it.get("quant") or {}).get("evidence") or {}).get("grade")
        brief["independent_hhad"] = verdicts.handicap(it.get("quant") or {},it["jc"].get("goal_line"))

    items, brief_list, hits, remember = ai_cost.split(
        items, brief_list, state, eligible_nums, verdicts.previous, audit.unpack)
    if not items:
        return summary({})

    base_rules = (
        "你是顶级足球盘口、必发交易所与预测市场量化分析师。请严格基于每场提供的真实 JSON 数据做深度研判：\n"
        "【严禁编造约束】如果某场比赛的字段为 null/空，严禁编造或提及不存在的数据，只基于实际存在的数据分析！严谨引用数值（例如凯利方差<=0.04才算极度收敛，0.05~0.14为常规，>=0.15为分歧）。\n"
        "【核心分析框架：精准识别“真热门正路” vs “大热必死冷门”（严禁逢热必反！）】\n"
        "- 禁止由未核实的伤停引用推断球员缺席、首发或调整等级。\n"
        "- 失效报价只作观察，不可跨来源推断异动。有效欧赔0路最高C，1路最高B。\n"
        "- 信息权重铁律（核心）：方向研判与真实概率必须严格以「国外尖庄平博 + BF机构指数共识(皇冠/365/澳门等真初盘变盘) + BFindex必发(指数跨轮变化/挂牌/大单) + Polymarket」为主轴！无 `bfindex_vip` 时，`betfair_500_volume`（港币冷热指数与大单）与 `betfair_moneyway`（Arbworld 英镑真实总成交和模拟盈亏）同时有效，必须并列使用，不得因有 500 而忽略另一路；有 `pinnacle_totals` 或 `asian_spread` 时作为平博大小球与亚盘定价锚。`asian_500` 与 `totals_500` 为 500 公开页核心机构初→即盘与多机构共振均水（香港盘水位，非逐笔大单）；`ouzhi_500` 为百家欧指主流初→即均值、关键机构及离散度/凯利预警；`euro_ah_500` 为欧亚盘口折算核验（若提示「盘硬水虚/欧亚倒挂」或「集体升盘配≥0.95高水」，严禁单挑强队穿盘或给出★★★+盲追热门，须防强拉阻诱/赢球输盘甚至冷平；若提示「亚盘开浅/开软防冷」须降星防冷）；`fundamentals_500` 为500网联赛排名、历史交锋、近10场盘路与密集赛程预警，仅用于交叉印证盘口异动，严禁脱离盘口单凭交锋定方向。竞彩属于高抽水滞后软盘、仅反映国内散户偏好，严禁用竞彩调赔或支持率单独推导赛果方向；竞彩仅用于两件事：① 结合国外真实概率核算竞彩下单赔率 EV（避开被体彩过度杀水的负 EV 项，落到具体竞彩胜平负/让球/总球选项）；② 当竞彩支持率显著过热或赔率大幅透支时作为国内散户过热警示。\n"
        "- 按平博、均欧/主流机构、必发顺序确认热门，无独立锚则降低证据等级。费用差与单边挂单不能单独定性。\n"
        "- 模拟盈亏、比分成交量只观察。交易所撮合量不是净买入。风险分不是概率，同一市场的标签、反演比分和价格不可重复计票。证据不足可放弃。\n"
        "- 按赛果、净胜球和总进球分别判断。核对独立来源与时间，热门走弱不推导为必败。\n"
        "- 冷门高危特征（须满足价格或资金实质背离）：竞彩支持率高于隐含>=+5%且热门EV明显劣于同场另两项>=6% + 欧赔高看但亚盘“开软”(浅盘高水/退盘) + BF核心亚盘反向流向受让方或标盘出现高占比主力卖单/高水抛压 + PM定价低于平博>=3%且伴随卖压；平半盘下「上盘+平局」同步过热警惕出平或下盘。\n"
        "- 临场反水与亚盘反向大单共振降级规则（重点防 1.60~2.15 中浅盘热门平局/爆冷）：若进入临场后同时出现 ① 尖庄平博较盘中低点反水走高或皇冠让球方升至>=0.95高水、竞彩 `had` 较 `prev_had` 热门急升(>=+0.10)且平局/让负急降；② `bf_big_trades_ah` 或 `必发大额交易` 显示亚盘大单显著倾向受让方（大额卖让球方或高占比买受让方）或模型热门EV深负(<=-15%、底模热门胜率<50%)，严禁给出 ★★★ 及以上单挑热门正路，必须降为 ★★防冷 并优先推荐受让下盘或平/让负防冷！\n"
        "- 方向一致约束：竞彩胜平负倾向与让球/亚盘方向必须逻辑自洽，严禁左右互搏（如一边写“主/平”、一边推“客受让”，或一边写“平/客”、一边推“主+0.5”）。\n"
        "【BFindex 深度数据与大额交易判读规则】\n"
        "- 按主平客分别核对盘口和成交。庄家盈亏是来源估计，不能推断真实头寸或热门输赢。\n"
        "- 大单只描述已观察的方向、金额和时点，若缺少前后报价则不能断言价格冲击。双方大单不能推断大球。\n"
        "- 若存在 `伤停与首发`、`尖庄领动 / 散户庄偏热` 或 `odds_trajectory`（分时变盘轨迹），必须核验“谁先动、谁硬扛”以及核心伤停/轮换是否解释了异常退盘（有核心缺阵优先顺盘口走，全主力齐整却见散户庄单边压低但平博未跟则防诱盘）。\n"
        "- 累计成交是双方撮合量，不是净流入。盘口深度不足、数据不同步或时间未知应明确降级。\n"
        "- 若提供 `必发指数较上轮变化 / 较初录累计变化`，应结合价位与同源欧赔交叉判断动量，注意成交增量为双边撮合、挂牌墙为未成交委托、盈亏为来源估计。\n"
        "【赛前量化底模与三市场联合判读规则（AH × O/U × 1X2）】\n"
        "- 区分球队历史、统计摘要和市场反演。仅有市场输入时，不能称为独立基本面或用反演比分重复确认原判断。\n"
        "- 盘口联合画像：深让(-1及以上)+低总球预期(<=2.45)警惕强队1-0/2-0小胜难穿让球盘；浅让(0~±0.25)+高总球预期(>=2.75)警惕开放对攻与双方进球/大平；盘口“线位变化”与“水位变化”必须分开读，升盘同时伴随高水不等同于市场更看好，严禁仅凭单边升盘或降水直接推导大球或稳胜。\n"
        "- 大小球与总进球专项规则：以「二元泊松底模(含节奏 λ3 与离散D) + BF机构指数主流大小盘与皇冠真初盘变盘 + Polymarket 多档大小球」为核心基准判断大小球与总进球；竞彩总进球赔率仅用于核算下单 EV 参考，不作为真实概率基准；BF大小大单仅属近60分钟限量样本，需与盘口和量化均值交叉验证。\n"
        "- 证据分级约束：若 quant_prematch_model 显示证据等级为 C/D 级或存在明显三市场背离，严禁给出 ★★★★ 及以上高信心评级，且不得选入稳胆。\n"
        "- 比分联合推演规则（O/U × BTTS × 平局 × 冷门）：必须参考 `条件推演比分` 并与自身方向一致——若大2.5球>=60%且热门无冷门风险，比分倾向热门大胜/双方进球（如 2:1 / 3:1 / 3:2，零封低BTTS时看 2:0 / 3:0）；若小球概率高(大2.5<=42%)则反推 1:0 / 2:0 / 1:1 / 0:0；若平局概率>=28%必须保留对应平局比分（1:1 / 0:0 / 2:2）；若存在退盘/高冷门风险则必须覆盖防冷比分（如 0:1 / 1:2 / 1:1）。\n"
        "【早盘 vs 临场观点演变规则（核心要求）】\n"
        "- 每场含 phase（早盘/临场）和 ai_history（此前观点及当时数据）。\n"
        "- 若处于早盘（phase=早盘），本场仅做初盘观察与倾向参考，不要给出绝对化断言。\n"
        "- 若 ai_history 或 prev_ai_verdict 存在：\n"
        "  1) 早盘进入临场也需解释反转。证据非A/B最多两星。模型EV非正或无法估算只观察，不建议出手；\n"
        "  2) 反转须同源欧赔去水支持度增加至少2个百分点且同模型支持度增加至少3个百分点，成交量本身不证明方向；\n"
        "  3) 无论是否变观点，必须在【评级与倾向】最前面标出【观点延续】/【观点微调】/【临场反转】，一旦方向或星级变化，必须用具体前后数值说明变观点的依据！\n"
        "【平博价格发现因子规则】\n"
        "- 按 pinnacle_price_discovery.source 标明实际来源。只有平博可称为平博，不能把欧赔汇总、捷报或必发标为平博。价格变化不能证明资金身份或动机。\n"
        "【内外盘定价与交易所去噪规则（防防守偏差与假大单）】\n"
        "- 内外盘背离定性：外盘低水机构（平博/亚指）负责校准真实概率，内盘竞彩降水往往反映国内散户买爆后的防守性降赔。当竞彩单边急降而平博、亚指未同步下调（甚至反升）时，严禁将竞彩降水视为胜率提升；若必发与竞彩方向相反，不得自动站必发，须以「平博基准+外盘守价」二次仲裁，未通过则定性为市场分歧并降级为★★观察。\n"
        "- 交易所三步去噪：必发/PM/Kalshi 大单须依次核验 ① 剔除机制性高本金“买否”（如低概率比分/小众合约）；② 剔除最大单或单一公开地址后，净主动方向须仍为正（否则属单户集中行为）；③ 成交后须能守价不回吐，且末价非极小单拉出。\n"
        "- 跨平台共振与大小球净额：单一交易所异动不触发反转；两家合约平台先行放量且必发随后同向调赔才构成有效外盘边际共振。大小球严禁单看成交占比，须核对大球侧买减卖净额及最大增量方向，并与邻档进球分布交叉印证。\n"
        "- 内盘防守溢价捕捉：当内盘因散户拥挤压低热门赔率、被动抬高平局/受让方赔率，且平博显示非热门方真实胜率未降、竞彩出现正EV时，优先将其作为防冷或双选保护选项。\n"
        "为每场输出一段果断、专业的中文研判（140~190字），严格按以下3行格式输出（用 \\n 换行）：\n"
        "【评级与倾向】若有历史观点先标【观点延续】/【观点微调】/【临场反转】，再给信心星级（★★★★★极稳 / ★★★★较稳 / ★★★常规 / ★★防冷 / ★高危）；明确竞彩胜平负、让球方向；若有亚指，必须写出具体队名和让球/受让盘口；\n"
        "【筹码与资金博弈】明确拆解“散户端是否过热”与“机构端（平博+BFindex标盘/亚盘+PM盘口）是顺势承接还是借势出货”，如观点有变化点明具体突变指标；\n"
        "【实战策略与比分】给出具体操作（正路/防冷/双选）、大小球倾向（结合BFindex大小球与PM大小球），以及 1-2 个参考比分。\n"
    )

    if eligible_nums:
        strat_rules = (
            f"此外，请在 JSON 中增加固定键 \"_strategies\"，**严格只能从以下已进入临场成熟窗（距开赛≤{STRATEGY_WINDOW_HOURS:g}h）的场次中挑选**：{json.dumps(eligible_nums, ensure_ascii=False)}。"
            "严禁把早盘未成熟场次放进策略！只用竞彩真实开售且有模型概率的胜/平/负，另仅在independent_hhad存在时允许让胜/让平/让负，赔率不达标或无把握的档位直接设为空对象 {}：\n"
            "\"_strategies\": {\n"
            "  \"稳胆\": {\"legs\": [{\"match_num\": \"周一004\", \"pick\": \"胜\"}], \"reason\": \"一句话核心理由（真热门正路）\"},\n"
            "  \"二串≥2.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"胜\"}, {\"match_num\": \"...\", \"pick\": \"胜\"}], \"reason\": \"两场真实竞彩赔率相乘必须>=2.0\"},\n"
            "  \"二串≥3.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"让胜\"}, {\"match_num\": \"...\", \"pick\": \"胜\"}], \"reason\": \"两场真实竞彩赔率相乘必须>=3.0\"},\n"
            "  \"博单≥10.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"让胜\"}, ...], \"reason\": \"2~4场真实竞彩赔率相乘必须>=10.0\"},\n"
            "  \"风险避坑\": \"1-2场散户过热或资金背离的高危冷门场次+原因\"\n"
            "}\n"
            "严格返回纯 JSON 对象，包含 _strategies 和每场比赛的key。\n"
        )
    else:
        strat_rules = (
            "当前全部场次均处于早盘观察期（距开赛均 > 6.5 小时），请将 \"_strategies\" 设为 {\"风险避坑\": \"早盘初盘观察中，重点警惕1-2场已有过热/负EV迹象的场次\"}，不要强行输出稳胆或串关。\n"
            "严格返回纯 JSON 对象，包含 _strategies 和每场比赛的key。\n"
        )

    def _run_llm(
        prompt_txt: str,
        models: list[str],
        deadline: float,
        sys_inst: str | None = None,
        review_check=None,
    ) -> tuple[dict | None, str, str]:
        def valid(data):
            if not isinstance(data, dict):
                return False
            if sys_inst:
                return review_check(data)
            if prompt_txt.startswith(base_rules):
                return any(k != "_strategies" for k in _normalize_ai_match_keys(data))
            return any(isinstance(data.get(k), dict) for k in ("_strategies", "稳胆", "二串≥2.0", "二串≥3.0", "博单≥10.0", "风险避坑"))
        return client.ask(prompt_txt, models, deadline, sys_inst, _parse_review if sys_inst else _parse_ai_json_dict, valid)

    def _run_red_team_critic(
        draft_map: dict,
        cand_models: list[str],
        critic_deadline: float,
    ) -> tuple[dict, str]:
        """第二阶段·红队风控官 Critic Agent：对临场重点场次与策略组合进行对抗质询与硬伤改判。"""
        if not draft_map or time.monotonic() >= critic_deadline:
            return draft_map, ""

        brief_by_key = {b["key"]: b for b in brief_list}
        target_keys: list[str] = []
        # 优先审校已进入临场成熟窗的场次；若全为早盘，则审校前6场有深度数据的场次
        if eligible_nums:
            for it in items:
                jc_i = it["jc"]
                if jc_i.get("match_num") in eligible_nums and jc_i["key"] in draft_map:
                    target_keys.append(jc_i["key"])
        if not target_keys:
            for b in brief_list:
                k = b["key"]
                if k in draft_map and (b.get("bfindex_vip") or b.get("asian_500") or b.get("euro_ah_500") or b.get("quant_prematch_model") or b.get("signal_tags")):
                    target_keys.append(k)
        target_keys = target_keys[:8]
        if not target_keys:
            return draft_map, ""

        audit_items = []
        for k in target_keys:
            old = (brief_by_key[k].get("prior_decision") or {}).get("side")
            new = audit.unpack(draft_map[k])[1].get("primary_1x2")
            if old in audit.SIDES and new in audit.SIDES and verdicts.OUTCOMES[old].isdisjoint(verdicts.OUTCOMES[new]):
                reversal_keys.add(k)
        for k in target_keys:
            b = brief_by_key.get(k) or {}
            audit_items.append({
                "key": k,
                "match": b.get("match"),
                "phase": b.get("phase"),
                "had": b.get("had"),
                "prev_had": b.get("prev_had"),
                "hhad": b.get("hhad"),
                "prev_hhad": b.get("prev_hhad"),
                "asian_spread": b.get("asian_spread"),
                "pinnacle_price_discovery": b.get("pinnacle_price_discovery"),
                "odds_trajectory": b.get("odds_trajectory"),
                "bfindex_vip": b.get("bfindex_vip"),
                "betfair_500_volume": b.get("betfair_500_volume"),
                "asian_500": b.get("asian_500"),
                "totals_500": b.get("totals_500"),
                "ouzhi_500": b.get("ouzhi_500"),
                "euro_ah_500": b.get("euro_ah_500"),
                "fundamentals_500": b.get("fundamentals_500"),
                "bf_big_trades_ah": b.get("bf_big_trades_ah"),
                "pm_1x2": b.get("pm_1x2"),
                "signal_tags": b.get("signal_tags"),
                "anomalies": b.get("anomalies"),
                "web_injury_note": b.get("web_injury_note"),
                "ah_ou_cross": b.get("ah_ou_cross"),
                "no_bet_gate": b.get("no_bet_gate"),
                "quant_prematch_model": b.get("quant_prematch_model"),
                "prior_decision": b.get("prior_decision"),
                "evidence_grade": b.get("evidence_grade"),
                "independent_hhad": b.get("independent_hhad"),
                "draft_verdict": draft_map.get(k),
            })

        critic_sys = (
            TRADE_RULE + "你是顶级体育对冲基金的【红队风控审校官 Critic Agent】。"
            "你的唯一职责是对主分析师的初版研判进行严苛对抗质询、挑刺排雷并修正硬伤。"
            "若某场初版结论无实质逻辑错误则不要改动；只要发现硬伤必须直接输出修正后的完整3行研判。"
        )
        critic_rules = (
            "请对以下主分析师的初版研判（draft_verdict）及策略组合（draft_strategies）逐场执行 5 项红队硬核审计：\n"
            "1. 检查方向与来源，分清主平客。禁止将盈亏模拟、成交额或单一挂单当成反向证据。\n"
            "2. 同源反演、交易所多项因子不能重复加权，不按标签数量强制改判。\n"
            "3. 【方向自洽审计】分开核对胜平负、竞彩让球、亚盘及盘口符号。赢球未赢盘可以共存。\n"
            "4. 【临场反水、欧亚倒挂、亚盘大单、伤停与AH×大小球审计】1.60~2.15中浅盘热门若临场见平博反水/皇冠高水+竞彩较prev_had急升热门且猛降平局或让负+bf_big_trades_ah显著流向受让方(卖让球方/买受让方)，初判若仍给★★★及以上单挑热门正路必须降星防冷；若 `euro_ah_500` 提示「盘硬水虚/欧亚倒挂」或「亚盘开浅/开软」，或 `asian_500` 提示多机构集体升盘配≥0.95高水，严禁给★★★及以上盲追热门穿盘，必须降星防冷/赢球输盘；同时核查核心伤停/轮换、`fundamentals_500` 密集赛程留力预警、ah_ou_cross深让×低总进球及无实证编造诱盘/内幕。\n"
            "5. 【策略组合审计】若 draft_strategies 存在，检查稳胆/二串是否混入证据C/D级、no_bet_gate触发、冷门分>=30或被你改判降星的场次，若有则修正。\n"
            "严格返回纯 JSON 对象（不要 markdown 代码块）：\n"
            '{"revised_verdicts": {}, "revised_strategies": {}}\n'
            "两个字段都必须是对象。只在 revised_verdicts 内以原始 key 填写改判，保留【评级与倾向】。"
            "策略无修改时 revised_strategies 为空对象。以下格式仅适用于 revised_verdicts 的每个值。"
            + audit.SCHEMA
            + "不复述输入。字符串内换行必须转义。每场text最多120字，每个策略说明最多60字。未改判不输出该场。"
        )
        def review_check(data):
            if not isinstance(data, dict):
                return False
            for extra_key in ("summary", "notes", "note", "comment", "reason", "status", "review_summary"):
                data.pop(extra_key, None)
            confirmed = data.pop("confirmed_directions", {})
            if confirmed is None:
                confirmed = {}
            if not isinstance(confirmed, dict):
                print("[复核校验拒绝] confirmed_directions 非对象")
                return False
            confirmed = _normalize_ai_match_keys(confirmed)
            if any(
                    key not in allowed_keys or
                    side != audit.unpack(draft_map[key])[1].get("primary_1x2")
                    for key, side in confirmed.items()):
                print(f"[复核校验拒绝] confirmed_directions 含越界键或方向不一致: {list(confirmed.keys())}")
                return False
            confirmed = {k: v for k, v in confirmed.items() if k in reversal_keys}
            if data.get("revised_verdicts") is None and "revised_verdicts" in data:
                data["revised_verdicts"] = {}
            if data.get("revised_strategies") is None and "revised_strategies" in data:
                data["revised_strategies"] = {}
            if not allowed_keys and "revised_strategies" in data:
                # Strategy-only batch: ignore any stray match verdicts instead of failing the whole batch.
                data["revised_verdicts"] = {}
            verdicts = data.get("revised_verdicts")
            if not isinstance(verdicts, dict):
                print("[复核校验拒绝] revised_verdicts 缺失或非对象")
                return False
            if not allow_strategy:
                # Match-only batch: ignore any stray strategy draft instead of failing match review.
                data["revised_strategies"] = {}
            strategies = data.get("revised_strategies")
            if not isinstance(strategies, dict) or set(data) != {"revised_verdicts", "revised_strategies"}:
                print(f"[复核校验拒绝] 顶层字段异常: {sorted(data.keys())}")
                return False
            if strategies and not any(k in strategies for k in ("稳胆", "二串≥2.0", "二串≥3.0", "博单≥10.0", "风险避坑")):
                print(f"[复核校验拒绝] revised_strategies 键无效: {sorted(strategies.keys())}")
                return False
            # A revision cannot silently drop a direction already present in the draft.
            normalized = _normalize_ai_match_keys(verdicts)
            if len(normalized) != len(verdicts):
                print(f"[复核校验拒绝] 比赛键无法归一化或文本为空: raw={list(verdicts.keys())} allowed={sorted(allowed_keys)}")
                return False
            bad_keys = [k for k in normalized if k not in allowed_keys]
            if bad_keys:
                print(f"[复核校验拒绝] 比赛键越界: bad={bad_keys} allowed={sorted(allowed_keys)}")
                return False
            fixed_normalized = {}
            for k, v in normalized.items():
                text = audit.unpack(v)[0]
                if not text:
                    print(f"[复核校验拒绝] {k} 改判文本为空")
                    return False
                if "【评级与倾向】" not in text:
                    fixed = "【评级与倾向】" + text
                    v = dict(v, text=fixed) if isinstance(v, dict) else fixed
                fixed_normalized[k] = v
            normalized = fixed_normalized
            for key,value in normalized.items():
                old_side = audit.unpack(draft_map.get(key))[1].get("primary_1x2")
                new_side = audit.unpack(value)[1].get("primary_1x2")
                if (old_side and not new_side) or (key in confirmed and new_side!=confirmed[key]):
                    print(f"[复核校验拒绝] {key} 丢失或冲突 primary_1x2: old={old_side} new={new_side}")
                    return False
            if confirmed:
                data["confirmed_directions"] = confirmed
            data["revised_verdicts"] = normalized
            return True

        try:
            # Bound output per batch. Only review combinations with all revised games available.
            size = 2 if client.tokens < 4000 else 3
            budget = client.remaining - int(bool(draft_map.get("_strategies")))
            if (len(audit_items)>5 or not draft_map.get("_strategies")) and budget >= (len(audit_items)+1)//2 + 1:
                size = 2
            elif client.tokens >= 4000 and len(audit_items) > 3 * budget:
                size = 4
            # Smaller review payloads when the existing call budget allows it.
            if len(audit_items)>5 and ("QWEN" in cand_models or "MINIMAX" in cand_models) and budget >= (len(audit_items)+1)//2:
                size = 2
            groups = [audit_items[i:i+size] for i in range(0,len(audit_items),size)]
            separate = len(groups)>1 and bool(draft_map.get("_strategies"))
            if separate:
                groups.append([])
            res_c = {"revised_verdicts": {}, "revised_strategies": {}}
            reviewers = []
            review_models = {}
            reviewed_by = {}
            confirmations = set()
            split_count = 0
            while groups:
                group = groups.pop(0)
                allowed_keys = {row["key"] for row in group}
                allow_strategy = bool(draft_map.get("_strategies")) and (not group or not separate)
                payload = group or [dict(row, draft_verdict=res_c["revised_verdicts"].get(
                    row["key"],row["draft_verdict"])) for row in audit_items]
                scope = ("只审策略，revised_verdicts必须为空对象。" if not group else
                         "" if allow_strategy else "只审本批比赛，revised_strategies必须为空对象。")
                keys = json.dumps(sorted(allowed_keys), ensure_ascii=False)
                scope += ("本批只允许这些比赛键 " + keys +
                          "。只输出改动项，禁止复述审计过程。无改动直接返回"
                          '{"revised_verdicts":{},"revised_strategies":{}}。')
                scope += "只用输入中的原始key，不用队名缩写或序号。输出单行JSON，禁止嵌套分析说明。"
                scope += "凡原判有方向，改判必须给出合法primary_1x2，不能确定时保留原判并标明风险。"
                flips = sorted(allowed_keys & reversal_keys)
                if flips:
                    scope += ("以下反转场次必须逐一核对。确认支持初判反转时，额外返回顶层字段"
                              ' "confirmed_directions":{"比赛原始key":"初判方向代码"}。'
                              "未确认保持为空对象。反转键 "+json.dumps(flips,ensure_ascii=False))
                if group and not allow_strategy:
                    scope += "只返回改动的比赛对象。text不超过90字，用中文标点，禁止字符串内换行或双引号。"
                prompt = critic_rules + scope + json.dumps({"matches":payload,
                    "draft_strategies":draft_map.get("_strategies") if allow_strategy else None},
                    ensure_ascii=False,separators=(",",":"))
                order = client.review_order(cand_models)
                origins = {authors.get(k) for k in allowed_keys}
                order.sort(key=lambda name:name in origins)
                part, reviewer, err_c = _run_llm(prompt, order,
                    critic_deadline, sys_inst=critic_sys, review_check=review_check)
                if not isinstance(part,dict) or not review_check(part):
                    # Retry only malformed batches. Never accept partial reviews as complete.
                    malformed = any(reason in str(err_c) for reason in
                                    ("JSON解析失败","输出截断","字段或比赛标识不合格","响应结构异常"))
                    needs_strategy = bool(group and allow_strategy)
                    required = len(groups)+len(group)+int(needs_strategy)
                    if (malformed and len(group)>1 and client.remaining>=required
                            and min(client.deadline,critic_deadline)-time.monotonic()>=2*required):
                        groups[:0] = [[row] for row in group]
                        if needs_strategy:
                            separate = True
                            groups.append([])
                        split_count += len(group)
                        continue
                    if not group:
                        # Strategy-only review failure must not discard already-validated match reviews.
                        print(f"[红队策略复核跳过] {err_c}")
                        continue
                    print(f"[红队审校跳过] {err_c}")
                    return draft_map, " · 复核失败，保留初判"
                reviewers.append(reviewer.split("/")[0])
                confirmations.update(part.get("confirmed_directions",{}))
                reviewed_by.update(dict.fromkeys(allowed_keys,reviewers[-1]))
                review_models.update(dict.fromkeys(allowed_keys,reviewer))
                res_c["revised_verdicts"].update(part["revised_verdicts"])
                res_c["revised_strategies"].update(part["revised_strategies"])
            reviewer = "+".join(dict.fromkeys(reviewers))
            out_map = dict(draft_map)
            rev_v = res_c.get("revised_verdicts")
            changes = {}
            if isinstance(rev_v, dict):
                for rk, rv in rev_v.items():
                    if rk in target_keys and "【评级与倾向】" in audit.unpack(rv)[0]:
                        out_map[rk] = rv
                        reason = review_reason(draft_map.get(rk), rv)
                        if reason:
                            changes[reason] = changes.get(reason, 0) + 1
            rev_s = res_c.get("revised_strategies")
            if isinstance(rev_s, dict) and rev_s:
                if any(k in rev_s for k in ("稳胆", "二串≥2.0", "二串≥3.0", "博单≥10.0", "风险避坑")):
                    out_map["_strategies"] = rev_s
            for it in items:
                key = it["jc"]["key"]
                before = audit.unpack(draft_map.get(key))[1].get("primary_1x2")
                after = audit.unpack(out_map.get(key))[1].get("primary_1x2")
                if key in reviewed_by:
                    risks = [audit.unpack(mapping.get(key))[1].get("risk_level") for mapping in (draft_map,out_map)]
                    it["review_trace"] = dict(author=authors.get(key) or "未知",reviewer=review_models[key],
                        draft=before,final=after,risks=risks,confirmed=key in confirmations,edited=key in res_c["revised_verdicts"],
                        reason=review_reason(draft_map.get(key),out_map.get(key)) or "无实质改动")
                it["cross_review"] = bool(before and before==after and authors.get(key)
                                          and reviewed_by.get(key) and authors[key]!=reviewed_by[key]
                                          and (key not in reversal_keys or key in confirmations))
            details = "，".join(f"{k}{n}场" for k,n in changes.items())
            tag = f" + 红队风控复核通过（跨通道复核方向一致{sum(bool(i.get('cross_review')) for i in items)}/{len(target_keys)}场）" + ("，" + details if details else "")
            if split_count:
                tag += f"，拆分单场复核恢复{split_count}场"
            if rev_s and rev_s != draft_map.get("_strategies"):
                tag += "，策略调整"
            print(f"[红队审校完成] 审校 {len(target_keys)} 场{tag}")
            return out_map, " · " + reviewer.split("/")[0] + tag
        except Exception as e:
            print(f"[红队审校异常] {type(e).__name__}: {e}")
            return draft_map, ""

    def _normalize_ai_match_keys(raw_map: dict) -> dict:
        """将模型可能返回的各种变体键名（如 '[周二001]澳超 主 vs 客' / '周二001'）归一化回精确 jc['key']。"""
        if not isinstance(raw_map, dict):
            return {}
        out: dict = {}
        if isinstance(raw_map.get("_strategies"), dict):
            out["_strategies"] = raw_map["_strategies"]
        valid_keys = {it["jc"]["key"] for it in items}
        for k, v in raw_map.items():
            if k == "_strategies" or not audit.unpack(v)[0]:
                continue
            ks = str(k).strip()
            if ks in valid_keys:
                out[ks] = v
                continue
            matches = [it["jc"]["key"] for it in items if it["jc"]["match_num"] == ks]
            if len(matches) == 1:
                out.setdefault(matches[0], v)
        return out

    deadline = client.deadline

    base_rules += TRADE_RULE + "BFindex大单只纳入近60分钟的会籍限量样本，缺失不等于没有交易，按记录时间区分历史和新见数据；不能当作全市场实时资金流。" + audit.SCHEMA
    batch_prompt_tail = "返回纯JSON对象，按比赛key逐场输出。"+audit.SCHEMA

    # 场次 <= 7 时单次深度推理完成；场次 > 7 时自动按 6 场拆批精析，避免单次上下文过载导致 Pro 超时降级
    if len(brief_list) <= 7:
        prompt = base_rules + strat_rules + f"数据：{json.dumps(brief_list, ensure_ascii=False)}"
        parsed, mode, last_err = _run_llm(prompt, models, deadline)
        if parsed is not None:
            parsed = _normalize_ai_match_keys(parsed)
            has_any_match = any(k != "_strategies" for k in parsed)
            if not has_any_match:
                # 若模型只吐了 _strategies 而漏了单场研判，立即用纯单场格式补拉一次
                p_only = base_rules + batch_prompt_tail + f"数据：{json.dumps(brief_list, ensure_ascii=False)}"
                res_m, mode_m, _ = _run_llm(p_only, models, max(deadline, time.monotonic() + 90.0))
                if isinstance(res_m, dict):
                    norm_m = _normalize_ai_match_keys(res_m)
                    for mk, mv in norm_m.items():
                        if mk != "_strategies":
                            parsed[mk] = mv
                    mode = mode_m or mode
            critic_deadline = max(deadline, time.monotonic() + 120.0)
            hit_m = mode.split("/")[0]
            authors.update(dict.fromkeys(parsed,hit_m))
            c_models = ([hit_m] + [x for x in models if x != hit_m]) if hit_m in models else list(models)
            parsed, critic_tag = _run_red_team_critic(parsed, c_models, critic_deadline)
            return summary(parsed, critic_tag)
        return summary({})

    merged: dict = {}
    used_mode = ""
    last_err = ""
    cur_models = list(models)
    for i in range(0, len(brief_list), 6):
        chunk = brief_list[i:i + 6]
        p_chunk = base_rules + batch_prompt_tail + f"数据：{json.dumps(chunk, ensure_ascii=False)}"
        res, mode, err = _run_llm(p_chunk, cur_models, deadline)
        if res:
            merged.update({k: v for k, v in _normalize_ai_match_keys(res).items() if k in {b["key"] for b in chunk}})
            used_mode = used_mode or mode
            # 复用已成功的模型置顶，避免下一批重复撞限流模型
            hit_m = mode.split("/")[0]
            authors.update(dict.fromkeys([b["key"] for b in chunk if b["key"] in merged],hit_m))
            if hit_m in cur_models:
                cur_models = [hit_m] + [x for x in cur_models if x != hit_m]
        else:
            last_err = err

    if not merged:
        return summary({})

    if eligible_nums:
        elig_compact = []
        for it in items:
            jc_i = it["jc"]
            mn = jc_i.get("match_num")
            if mn not in eligible_nums:
                continue
            elig_compact.append({
                "match_num": mn,
                "match": f"{jc_i['home']} vs {jc_i['away']}",
                "jc_had": jc_i.get("had"),
                "independent_hhad": verdicts.handicap(it.get("quant") or {},jc_i.get("goal_line")),
                "jc_hhad": {"goal_line": jc_i.get("goal_line"), "odds": jc_i.get("hhad")} if jc_i.get("hhad") else None,
                "signal_tags": it.get("signal_tags") or [],
                "verdict": merged.get(jc_i["key"], ""),
            })
        strat_only_rules = TRADE_RULE + (
            f"请**严格只从以下已进入临场成熟窗的场次中挑选**：{json.dumps(eligible_nums, ensure_ascii=False)}。\n"
            "只用真实开售的胜/平/负，仅在independent_hhad存在时允许让胜/让平/让负，真实赔率不达标或无把握的档位直接设为空对象 {}。\n"
            "每一档必须给出清晰的一句话 reason 解释（说明真实赔率乘积及核心资金/盘口依据）。\n"
            "严格只返回如下纯 JSON 对象（**严禁重复输出单场分析**，不要包含 markdown 代码块）：\n"
            "{\n"
            "  \"_strategies\": {\n"
            "    \"稳胆\": {\"legs\": [{\"match_num\": \"周一004\", \"pick\": \"胜\"}], \"reason\": \"一句话核心理由（真热门正路）\"},\n"
            "    \"二串≥2.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"胜\"}, {\"match_num\": \"...\", \"pick\": \"胜\"}], \"reason\": \"两场真实竞彩赔率相乘必须>=2.0及理由\"},\n"
            "    \"二串≥3.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"让胜\"}, {\"match_num\": \"...\", \"pick\": \"胜\"}], \"reason\": \"两场真实竞彩赔率相乘必须>=3.0及理由\"},\n"
            "    \"博单≥10.0\": {\"legs\": [{\"match_num\": \"...\", \"pick\": \"让胜\"}, ...], \"reason\": \"2~4场真实竞彩赔率相乘必须>=10.0及理由\"},\n"
            "    \"风险避坑\": \"1-2场散户过热或资金背离的高危冷门场次+原因\"\n"
            "  }\n"
            "}\n"
        )
        p_strat = (
            "你是足球量化策略终审总监。基于以下已进入临场成熟窗的比赛竞彩赔率与单场深度研判，严格筛选正路稳胆、高胜率二串与高价值博单：\n"
            + strat_only_rules
            + f"临场候选场次与研判：{json.dumps(elig_compact, ensure_ascii=False)}"
        )
        strat_deadline = max(deadline, time.monotonic() + 90.0)
        res_s, mode_s, err_s = _run_llm(p_strat, cur_models, strat_deadline)
        if isinstance(res_s, dict):
            if isinstance(res_s.get("_strategies"), dict):
                merged["_strategies"] = res_s["_strategies"]
                used_mode = mode_s or used_mode
            elif any(k in res_s for k in ("稳胆", "二串≥2.0", "二串≥3.0", "博单≥10.0", "风险避坑")):
                merged["_strategies"] = res_s
                used_mode = mode_s or used_mode
            else:
                print(f"[策略终审异常] 未识别到 _strategies 键，实际键={list(res_s.keys())[:8]}")
        elif err_s:
            print(f"[策略终审失败] {err_s}")
    critic_deadline = max(deadline, time.monotonic() + 120.0)
    merged, critic_tag = _run_red_team_critic(merged, cur_models, critic_deadline)
    return summary(merged, critic_tag)


# ================= 主流程 =================

# Source-specific tables arrive as inline HTML. Keep their text, URLs, chart
# geometry and data intact even in clients that strip <head> styles.
_TRADE_WORD = re.compile(r"大[买卖買賣]单|大单|大额交易|大额[买卖]|[买卖]单|[买卖]盘大额|单笔|巨单")
_CASH = re.compile(r"(?:[$＄]|USD\s*)\s*(\d[\d,]*(?:\.\d+)?)([kK万]?)|(\d[\d,]*(?:\.\d+)?)([kK万]?)\s*(?:美元|美金)",re.I)
_MATCH_NO = re.compile(r"周[一二三四五六日天]\d{3}")
TRADE_RULE = ("不同市场、选项和让球档位必须分开。大单单独成句，附竞彩编号、原始选项、"
              "精确整数美元金额（如 $11,175，严禁改写为万/k或省略具体金额，无单笔精确金额时勿泛称“大单”）、属性及时间。"
              "禁止用其他盘口成交占比解释该笔交易，禁止凭单笔推断反转。"
              "盘口线位或水位变化仅表述为价格重定价；无独立伤停、首发或真实成交量证据时，禁止归因于庄家内幕或诱盘。"
              "AH与大小球需结合ah_ou_cross交叉核对，深让低总进球严防赢球输盘。")


def checked_trade_text(text, games, now):
    """Replace trade claims with source rows. Never infer a line from an amount alone."""
    if not isinstance(text,str):
        return text
    def rewrite(match):
        part=match.group()
        cash=list(_CASH.finditer(part))
        if not _TRADE_WORD.search(part) and not (cash and re.search(r"必发|BF|亚盘|标盘|盘口|买入|卖出",part,re.I)):
            return part
        if re.search(r"Polymarket|\bPM",part,re.I) and not re.search(r"必发|BF|亚盘|标盘|大小球",part,re.I):
            return part
        nums=set(_MATCH_NO.findall(part))
        candidates=[j for j in games if j.get("match_num") in nums] if nums else games
        if len(candidates)!=1 or len(nums)>1:
            return "大单所属场次待核实，未引用"
        game=candidates[0]
        prefix=game["match_num"]+" "
        fallback=prefix+"大单未能唯一核对，请查看分盘口明细"
        if not cash:
            return fallback
        facts=[]
        for m in cash:
            value=m[1] or m[3]
            unit=m[2] or m[4]
            if unit or not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.00)?",value) or len(value)>20:
                return fallback
            amount=int(value.split(".")[0].replace(",",""))
            rows=[t for t in game.get("bf_big_trades") or [] if t.get("amount")==amount
                  and 0 <= now-(t.get("record_ts") or 0)<=3600 and (t.get("kickoff_ts") or 0)>now
                  and t.get("market") in ("亚盘","标盘","大小") and t.get("option")
                  and not re.search(r"[<>\\\r\n]",t["option"]) and t.get("side") in ("买","卖","中","平")]
            if len(rows)!=1:
                return fallback
            t=rows[0]
            stamp=datetime.fromtimestamp(t["record_ts"],timezone(timedelta(hours=8))).strftime("%H:%M")
            fact=f"{stamp} {t['market']} {t['option']} {t['side']} ${amount:,}"
            if fact not in facts:
                facts.append(fact)
        return prefix+"；".join(facts)+"（限量样本，仅列成交）"
    segments=re.split(r"(，(?=\s*(?:PM|Polymarket|欧赔|竞彩|伤停|阵容)))",text,flags=re.I)
    return "".join(re.sub(r"[^。！？；;\n]+",rewrite,s) for s in segments)


def check_trade_claims(results,items,now):
    games=[it["jc"] for it in items]
    for game in games:
        key=game["key"]
        value=results.get(key)
        if isinstance(value,dict) and "text" in value:
            value["text"]=checked_trade_text(value["text"],[game],now)
        elif isinstance(value,str):
            results[key]=checked_trade_text(value,[game],now)
    strategies=results.get("_strategies")
    if isinstance(strategies,dict):
        for key,value in strategies.items():
            if isinstance(value,str):
                strategies[key]=checked_trade_text(value,games,now)
            elif isinstance(value,dict) and "reason" in value:
                value["reason"]=checked_trade_text(value["reason"],games,now)


def pm_missing(item):
    sides = (item.get("pm") or {}).get("by_side") or {}
    missing = []
    for key, label in zip(market.SIDES, ("主胜", "平", "客胜")):
        price = market.number((sides.get(key) or {}).get("prob"))
        if price is None or not 0 <= price <= 100:
            missing.append(label)
    return missing


def legacy_prices(cache):
    return any(ev.get(field) and stamp not in ev for ev in cache.get("events", [])
               for field,stamp in (("euro","euro_updated"),("euro_pin","pin_updated")))


def eligible_primary(event, now):
    copy = dict(event or {})
    apply_price_quality(copy, now)
    return copy


def select_quotes(jc, event, now):
    eligible = eligible_primary(event, now)
    for field, alt, stamp, alt_stamp in (
            ("euro", "backup_euro", "euro_updated", "backup_euro_updated"),
            ("euro_pin", "backup_pin", "pin_updated", "pin_updated")):
        primary = market.triple(event.get(field))
        primary_age = backup_odds.quote_age(event.get(stamp),now)
        alt_age = backup_odds.quote_age(jc.get(alt_stamp),now)
        newer = alt_age is not None and 0<=alt_age<10800 and (
            primary_age is None or primary_age<0 or alt_age<primary_age)
        if market.triple(jc.get(alt)) and (not primary or (
                not market.triple(eligible.get(field)) and newer)):
            jc[field] = jc[alt]
            jc[stamp] = jc.get(alt_stamp)
        else:
            jc.pop(alt, None)
            jc[field] = event.get(field) if primary else None
            jc[stamp] = event.get(stamp)
    jc["kelly_var"] = None if jc.get("backup_euro") else event.get("kelly_var")


def compatible_extra(jc,quote,now):
    # A substitute must not invalidate an already usable Pinnacle quote.
    probe = eligible_primary(dict(jc,euro=quote[0],euro_updated=quote[1]),now)
    return bool(probe.get("euro") and (probe.get("euro_pin") or not eligible_primary(jc,now).get("euro_pin")))


def needs_extra_consensus(game,event,now):
    # Assess the assembled pair, including source timestamp skew.
    probe = dict(game)
    select_quotes(probe,event,now)
    return not eligible_primary(probe,now).get("euro")


def anchor_feed(jc, source):
    if source == "Betfair":
        rows = market.ordered((jc.get("bfindex") or {}).get("sides"))
        if market.triple([r.get("price") or r.get("bid_price") for r in rows]):
            return "BFindex"
        return jc.get("bf_back_feed","The Odds API")
    return {"Pinnacle":jc.get("pin_feed"), "consensus":jc.get("euro_feed")}.get(source)


def same_anchor(a,b):
    return all(a.get(k) and a.get(k)==b.get(k) for k in ("anchor_source","anchor_feed"))


def anchor_label(row):
    label = {"Betfair":"必发","Pinnacle":"平博","consensus":"综合欧赔","NS":"捷报"}.get(row.get("anchor_source"))
    return f"{label}（{row['anchor_feed']}）" if label and row.get("anchor_feed") else "来源未记录"


def quality_line(item):
    jc = item["jc"]
    grade = ((item.get("quant") or {}).get("evidence") or {}).get("grade","未评级")
    sides = (item.get("pm") or {}).get("by_side") or {}
    pm = sum(bool(market.pm_effective(sides.get(k))) for k in market.SIDES)
    label = anchor_label(jc) if jc.get("anchor_feed") else "暂无价格锚"
    return html_lib.escape(f"{label} · 有效欧赔 {jc['price_quality']['valid_count']}/2 · PM有效 {pm}/3 · 证据 {grade}")


def apply_price_quality(jc, now):
    """Preserve observed prices separately from 1X2 inputs allowed into the model."""
    jc["raw_pin"], jc["raw_consensus"] = jc.get("euro_pin"), jc.get("euro")
    ages, reasons = {}, []
    for field, stamp, label in (("euro_pin","pin_updated","平博"), ("euro","euro_updated","综合欧赔")):
        if not market.triple(jc.get(field)):
            continue
        age = backup_odds.quote_age(jc.get(stamp),now)
        known = age is not None and age >= 0
        ages[field] = age if known else None
        if not known or age >= 3600:
            reasons.append(label + (f"偏旧{int(age//60)}分钟" if known else "时间未知"))
            jc[field] = None
    if len(ages)==2 and None not in ages.values():
        gap = abs(ages["euro_pin"]-ages["euro"])
        if gap > 1800:
            reasons.append(f"两源相差{gap/60:.1f}分钟")
            jc[max(ages,key=ages.get)] = None
    if "euro" in ages and not jc["euro"]:
        jc["kelly_var"] = jc["euro_soft"] = None
    jc["price_quality"] = {"valid_count":sum(bool(market.triple(jc.get(k))) for k in ("euro_pin","euro")),
                           "age_seconds":ages, "warning":"，".join(reasons)}


def pin_freshness(jc):
    age = backup_odds.quote_age(jc.get("pin_updated"), time.time())
    if age is None or age < 0:
        return "报价时间未知"
    if age >= 10800:
        return "已过期"
    grade = "较新" if age < 1800 else "留意" if age < 3600 else "偏旧"
    return f"{grade}·{int(age//60)}分钟"


def coverage_details(items):
    pin, pm = [], []
    for item in items:
        jc = item["jc"]
        num = str(jc.get("match_num", ""))
        stamp = ""
        if jc.get("pin_updated"):
            try:
                dt = datetime.fromisoformat(jc["pin_updated"].replace("Z", "+00:00"))
                stamp = dt.astimezone(BJ_TZ).strftime("，报价%m/%d %H:%M")
            except (ValueError, AttributeError):
                pass
        if jc.get("pin_updated") or market.triple(jc.get("raw_pin",jc.get("euro_pin"))):
            stamp += "，"+pin_freshness(jc)
        if "pin_cache_minutes" in jc:
            pin.append(f"{num}缓存（{jc['pin_cache_minutes']}分钟前采集{stamp}）")
        elif "pin_retry_minutes" in jc:
            pin.append(f"{num}最早{jc['pin_retry_minutes']}分钟后重试")
        elif jc.get("backup_pin"):
            label = "本轮补采" if jc.get("euro_pin") else "补采未达有效门槛"
            pin.append(num+label+stamp)
        elif market.triple(jc.get("raw_pin",jc.get("euro_pin"))):
            pin.append(num+"主源"+stamp)
        else:
            pin.append(num+"缺平博")
        missing = pm_missing(item)
        if not missing:
            thin = [label for k,label in zip(market.SIDES,("主胜","平","客胜"))
                    if not market.pm_effective(item["pm"]["by_side"].get(k))]
            if thin:
                rows = [item["pm"]["by_side"].get(k) or {} for k in market.SIDES]
                reasons = []
                if any((market.number(r.get("vol")) or 0)<2000 for r in rows):
                    reasons.append("成交不足")
                if any(not 0<(market.number(r.get("prob")) or 0)<100 for r in rows):
                    reasons.append("价格无效")
                pm.append(num+"/".join(thin)+"仅观察（"+"、".join(reasons)+"）")
        if missing:
            pm.append(num+("缺"+"/".join(missing) if item.get("pm") else "未匹配"))
    return tuple(html_lib.escape(" · "+"、".join(rows)) if rows else "" for rows in (pin, pm))


def source_badges(items,odds,engine,pm_full):
    n=len(items)
    if not n:
        return ""
    def badge(label,color):
        return f"<span style='display:inline-block;margin:2px 9px 2px 0;color:#{color};'>● {label}</span>"
    def coverage(label,k):
        return badge(f"{label} {k}/{n}","34d399" if k==n else "fbbf24" if k else "fb7185")
    rows=[coverage("平博",sum(bool(market.triple(i["jc"].get("raw_pin", i["jc"].get("euro_pin")))) for i in items)),
          coverage("平博有效",sum(bool(market.triple(i["jc"].get("euro_pin"))) for i in items)),
          coverage("综合欧赔",sum(bool(market.triple(i["jc"].get("raw_consensus", i["jc"].get("euro")))) for i in items)),
          coverage("综合欧赔有效",sum(bool(market.triple(i["jc"].get("euro"))) for i in items)),
          coverage("PM三项",pm_full),
          coverage("PM三项有效",sum(all(market.pm_effective(((i.get("pm") or {}).get("by_side") or {}).get(k))
                                    for k in market.SIDES) for i in items))]
    if "额度已用尽" in odds.split("API-Football")[0]:
        rows.append(badge("The Odds API 额度用尽","fb7185"))
    if "补采异常" in odds or "暂停补采" in odds:
        rows.append(badge("API-Football 补采受限","fb7185"))
    if "DeepSeek 直连余额不足" in engine or "DEEPSEEK HTTP 402（直连" in engine:
        rows.append(badge("DeepSeek 直连余额不足","fb7185"))
    elif "DEEPSEEK HTTP 402" in engine:
        rows.append(badge("DeepSeek 计费异常","fb7185"))
    return "<div style='font-size:12px;margin-bottom:5px;'>"+"".join(rows)+"</div>"


def _compact_match_nums(nums: list[str]) -> str:
    """Compact repeated weekday prefixes: ['周六006','周六007'] -> '周六006、007'."""
    out, prev_prefix = [], ""
    for raw in nums:
        s = str(raw or "").strip()
        if not s:
            continue
        m_num = re.match(r"^(周[一二三四五六日])(\d+.*)$", s)
        if m_num:
            prefix, rest = m_num.groups()
            out.append(rest if prefix == prev_prefix else s)
            prev_prefix = prefix
        else:
            out.append(s)
            prev_prefix = ""
    return "、".join(out)


def _format_big_trade_brief(bf_status: str) -> str:
    """Turn verbose BFindex big-trade parentheticals into a clean one-line summary."""
    m_bt = re.search(r"BF大单限量样本（([^）]+)）", bf_status)
    if not m_bt:
        return ""
    segs = []
    for raw in m_bt.group(1).split("/"):
        seg = raw.strip()
        m_head = re.match(r"^(标盘|大小|亚盘)(.+)$", seg)
        if not m_head:
            segs.append(seg)
            continue
        mk, body = m_head.groups()
        if "无有效记录" in body:
            segs.append(f"{mk} 无记录")
            continue
        m_cnt = re.search(r"本轮(\d+笔)", body)
        m_age = re.search(r"距今(\d+)分", body)
        m_dedup = re.search(r"近1小时去重(\d+)笔", body)
        bits = []
        if m_age:
            bits.append(f"{m_age.group(1)}m前")
        if m_dedup:
            bits.append(f"1h去重{m_dedup.group(1)}")
        cnt = m_cnt.group(1) if m_cnt else ""
        segs.append(f"{mk} {cnt}" + (f"({' · '.join(bits)})" if bits else ""))
    return " ｜ ".join(segs)


def build_source_panel_html(
    items, odds_note, ns_note, ns_matched_cnt, jc_rate_note, jc_off_cnt,
    had_count, hhad_count, bf_status, bf_any_cnt, bfindex_cnt,
    arb_matched_cnt, bf500_cnt, matched_cnt, pm_full, ai_mode,
):
    """Build a unified, cleanly aligned top card containing all source & engine diagnostics."""
    n = len(items)
    odds_s = str(odds_note or "")
    ns_s = str(ns_note or "")
    jc_s = str(jc_rate_note or "")
    bf_s = str(bf_status or "")
    ai_s = str(ai_mode or "")

    # 1) Active alerts banner (only shown when something genuinely needs attention)
    alerts = []
    odds_head = odds_s.split("API-Football")[0]
    m_pts = re.search(r"今日已计(\d+)/(\d+)点", odds_head)
    pts_txt = f"{m_pts.group(1)}/{m_pts.group(2)}点" if m_pts else ""
    m_odds_prob = re.search(r"The Odds API 额度状态\s*[^·（]*（([^）]+)）", odds_head)
    if "额度已用尽" in odds_head:
        alerts.append("Odds API 额度用尽" + (f"（{pts_txt}）" if pts_txt else ""))
    elif m_odds_prob:
        alerts.append(f"Odds API {m_odds_prob.group(1)}" + (f"（{pts_txt}）" if pts_txt else ""))
    elif "暂停探测" in odds_head:
        alerts.append("Odds API 暂停探测")
    elif m_pts and int(m_pts.group(2)) > 0 and int(m_pts.group(1)) >= int(m_pts.group(2)):
        alerts.append(f"Odds API 今日预算已满（{pts_txt}）")
    if "补采异常" in odds_s or "暂停补采" in odds_s:
        alerts.append("API-Football 补采受限")
    if "500暂停（" in bf_s:
        alerts.append("500网暂熔断")
    if "DeepSeek 直连余额不足" in ai_s or "DEEPSEEK HTTP 402（直连" in ai_s:
        alerts.append("DeepSeek 余额不足")
    elif "DEEPSEEK HTTP 402" in ai_s:
        alerts.append("DeepSeek 计费异常")
    if "内置规则" in ai_s:
        alerts.append("AI降级为内置规则")
    elif "复核失败" in ai_s or "保留初判" in ai_s:
        alerts.append("红队复核未通过（保留初判）")

    alert_html = ""
    if alerts:
        alert_html = (
            "<div style='background:#231420;border-left:3px solid #fb7185;border-radius:4px;"
            "padding:5px 8px;margin:6px 0 8px;font-size:12px;color:#fda4af;line-height:1.5;'>"
            "<strong>⚠ 异常提醒：</strong>" + html_lib.escape(" · ".join(alerts)) + "</div>"
        )

    # 2) 欧亚指数 row (structured per-match freshness grouping, eliminating repetitive text)
    now_ts = time.time()
    both_valid = sum(bool(market.triple(it["jc"].get("euro_pin")) and market.triple(it["jc"].get("euro"))) for it in items)
    filled_500 = sum(it["jc"].get("euro_feed") == "500网欧赔参考" for it in items)
    m_rem = re.search(r"The Odds API 额度状态\s*([^\s·（]+)", odds_head)
    odds_top_parts = []
    if m_rem:
        rem_txt = f"The Odds API 余 {m_rem.group(1)} 点" if m_rem.group(1).isdigit() else f"The Odds API {m_rem.group(1)}"
        odds_top_parts.append(rem_txt + (f"（今日 {pts_txt}）" if pts_txt else ""))
    elif pts_txt:
        odds_top_parts.append(f"The Odds API 今日 {pts_txt}")
    m_wait = re.search(r"(预算或轮次限额轮候\d+个联赛)", odds_head)
    if m_wait:
        odds_top_parts.append(m_wait.group(1))
    both_color = "#34d399" if (n and both_valid == n) else ("#fbbf24" if both_valid else "#fb7185")
    odds_line1 = html_lib.escape(" · ".join(odds_top_parts))
    if n:
        sep = " · " if odds_line1 else ""
        odds_line1 += f"{sep}双有效 <strong style='color:{both_color};'>{both_valid}/{n} 场</strong>"

    sub_sources = []
    if filled_500:
        sub_sources.append(f"500网参考 {filled_500} 场")
    if "API-Football补采上限为0" in odds_s or "未配置 API_FOOTBALL_KEY" in odds_s:
        sub_sources.append("API-Football 已停用")
    else:
        m_af = re.search(r"(API-Football[^·]+)", odds_s)
        if m_af:
            sub_sources.append(m_af.group(1).strip())
    if "iSports未配置" in odds_s:
        sub_sources.append("iSports 未配置")
    else:
        m_is = re.search(r"(iSports综合欧赔有效\d+场)", odds_s)
        if m_is:
            sub_sources.append(m_is.group(1))
    odds_lines = [odds_line1] if odds_line1 else []
    if sub_sources:
        odds_lines.append(f"<span style='color:#94a3b8;'>{html_lib.escape(' · '.join(sub_sources))}</span>")

    fresh_groups = {"较新": [], "留意": [], "偏旧": []}
    missing_pin = []
    for it in items:
        jc = it["jc"]
        num = str(jc.get("match_num", ""))
        has_pin = bool(market.triple(jc.get("raw_pin", jc.get("euro_pin"))))
        if not has_pin:
            missing_pin.append(num)
            continue
        age = backup_odds.quote_age(jc.get("pin_updated"), now_ts)
        hhmm = ""
        if jc.get("pin_updated"):
            try:
                hhmm = datetime.fromisoformat(jc["pin_updated"].replace("Z", "+00:00")).astimezone(BJ_TZ).strftime("%H:%M")
            except (ValueError, AttributeError):
                pass
        if age is None or age < 0 or age >= 3600:
            fresh_groups["偏旧"].append((num, int(age // 60) if (age is not None and age >= 0) else None, hhmm))
        elif age < 1800:
            fresh_groups["较新"].append((num, int(age // 60), hhmm))
        else:
            fresh_groups["留意"].append((num, int(age // 60), hhmm))

    grade_styles = (("较新", "#34d399"), ("留意", "#fbbf24"), ("偏旧", "#fb7185"))
    for grade, col in grade_styles:
        grp = fresh_groups[grade]
        if not grp:
            continue
        ages = [a for _, a, _ in grp if a is not None]
        age_rng = f"{min(ages)}m" if (ages and min(ages) == max(ages)) else (f"{min(ages)}-{max(ages)}m" if ages else "时间未知")
        times = sorted({t for _, _, t in grp if t})
        t_hint = f" · {times[0]}" if len(times) == 1 else ""
        nums_txt = _compact_match_nums([num for num, _, _ in grp])
        odds_lines.append(
            f"<span style='color:{col};font-weight:600;'>{grade}({age_rng}{t_hint})：</span>"
            f"<span style='color:#cbd5e1;'>{html_lib.escape(nums_txt)}</span>"
        )
    if missing_pin:
        odds_lines.append(
            f"<span style='color:#fbbf24;font-weight:600;'>缺平博({len(missing_pin)})：</span>"
            f"<span style='color:#cbd5e1;'>{html_lib.escape(_compact_match_nums(missing_pin))}</span>"
        )

    # 3) 竞彩 / 捷报 row
    m_jc_pulled = re.search(r"已拉取\s*(\d+)\s*场", jc_s)
    jc_extra = f"，拉取 {m_jc_pulled.group(1)} 场" if m_jc_pulled else ""
    jc_line = f"竞彩 <strong style='color:#e2e8f0;'>{jc_off_cnt}/{n} 场</strong><span style='color:#94a3b8;'>（胜平负 {had_count} · 让球 {hhad_count}{jc_extra}）</span>"
    m_ns_pulled = re.search(r"已拉取\s*(\d+)\s*场", ns_s)
    ns_extra = f"（拉取 {m_ns_pulled.group(1)} 场）" if m_ns_pulled else ""
    ns_gap = ""
    if " · " in ns_s:
        gap_txt = ns_s.split(" · ", 1)[1].strip()
        if gap_txt:
            ns_gap = f" · <span style='color:#fbbf24;'>{html_lib.escape(gap_txt)}</span>"
    ns_line = f"捷报 <strong style='color:#e2e8f0;'>{ns_matched_cnt}/{n} 场</strong><span style='color:#94a3b8;'>{ns_extra}</span>{ns_gap}"

    # 4) 必发资金 row
    trade_hits = sum(bool(it["jc"].get("bf_big_trades")) for it in items)
    m_bf_exp = re.search(r"BFindex导出\s*(\d+)\s*场", bf_s)
    m_bf_time = re.search(r"采集\s*\d{2}-\d{2}\s*(\d{2}:\d{2})", bf_s)
    bf_top = []
    if m_bf_exp:
        t_part = f" · {m_bf_time.group(1)}" if m_bf_time else ""
        bf_top.append(f"BFindex 命中 <strong style='color:#e2e8f0;'>{bfindex_cnt}/{m_bf_exp.group(1)} 场</strong><span style='color:#94a3b8;'>{t_part}</span>")
    elif bfindex_cnt:
        bf_top.append(f"BFindex 命中 <strong style='color:#e2e8f0;'>{bfindex_cnt} 场</strong>")
    if trade_hits:
        bf_top.append(f"近1h大单 <strong style='color:#e2e8f0;'>{trade_hits} 场</strong>")
    bf_top.append(f"<span style='color:#94a3b8;'>Arb {arb_matched_cnt} · 500 {bf500_cnt}</span>")
    m_500_trip = re.search(r"(500暂停（[^）]+）)", bf_s)
    if m_500_trip:
        bf_top.append(f"<span style='color:#fbbf24;'>{html_lib.escape(m_500_trip.group(1))}</span>")
    bf_lines = [" · ".join(bf_top)]
    bt_brief = _format_big_trade_brief(bf_s)
    if bt_brief:
        bf_lines.append(f"<span style='color:#94a3b8;'>大单：{html_lib.escape(bt_brief)}</span>")
    elif not m_bf_exp and bf_s:
        bf_lines.append(f"<span style='color:#94a3b8;'>{html_lib.escape(bf_s)}</span>")

    # 5) PM 市场 row (compact grouped per-match status, no repeated '仅观察（成交不足）')
    pm_eff = sum(
        all(market.pm_effective(((i.get("pm") or {}).get("by_side") or {}).get(k)) for k in market.SIDES)
        for i in items
    )
    pm_lines = [
        f"匹配 <strong style='color:#e2e8f0;'>{matched_cnt}/{n} 场</strong> · "
        f"三项齐全 {pm_full} 场 · 三项有效 <strong style='color:{'#34d399' if (n and pm_eff == n) else '#fbbf24'};'>{pm_eff} 场</strong>"
        "<span style='color:#94a3b8;'>（门槛 ≥$2,000）</span>"
    ]
    pm_thin, pm_unmatched = [], []
    for it in items:
        num = str(it["jc"].get("match_num", ""))
        miss = pm_missing(it)
        if miss:
            pm_unmatched.append(num + (f"(缺{'/'.join(miss)})" if it.get("pm") else ""))
            continue
        thin_sides = [
            lbl for k, lbl in zip(market.SIDES, ("胜", "平", "客"))
            if not market.pm_effective(it["pm"]["by_side"].get(k))
        ]
        if thin_sides:
            pm_thin.append(f"{num}({'/'.join(thin_sides)})")
    if pm_thin:
        pm_lines.append(
            f"<span style='color:#94a3b8;'>成交不足({len(pm_thin)}场)：{html_lib.escape(_compact_match_nums(pm_thin))}</span>"
        )
    if pm_unmatched:
        pm_lines.append(
            f"<span style='color:#fbbf24;font-weight:600;'>未匹配({len(pm_unmatched)})：</span>"
            f"<span style='color:#cbd5e1;'>{html_lib.escape(_compact_match_nums(pm_unmatched))}</span>"
        )
    kalshi_hits = sum(bool(it.get("kalshi")) for it in items)
    if kalshi_hits:
        kalshi_full = sum(
            all(((it.get("kalshi") or {}).get("by_side") or {}).get(k) for k in ("home", "draw", "away"))
            for it in items
        )
        kalshi_flow_cnt = sum(
            any((((it.get("kalshi") or {}).get("by_side") or {}).get(k) or {}).get("trade_flow", {}).get("trade_count", 0) > 0
                for k in ("home", "draw", "away"))
            for it in items
        )
        pm_lines.append(
            f"Kalshi 匹配 <strong style='color:#38bdf8;'>{kalshi_hits}/{n} 场</strong> · "
            f"三项齐全 {kalshi_full} 场 · 近30m活跃 {kalshi_flow_cnt} 场"
        )

    # 6) AI 引擎 row
    ai_parts = [p.strip() for p in ai_s.split(" · ") if p.strip()]
    head_txt = html_lib.escape(ai_parts[0]) if ai_parts else "未运行"
    m_rev = re.search(r"跨通道复核方向一致(\d+/\d+场)", ai_s)
    if "复核失败" in ai_s or "保留初判" in ai_s:
        rev_html = "<strong style='color:#fb7185;'>复核失败（保留初判）</strong>"
    elif m_rev:
        rev_html = f"<strong style='color:#34d399;'>复核一致 {m_rev.group(1)}</strong>"
    elif "红队风控复核通过" in ai_s:
        rev_html = "<strong style='color:#34d399;'>红队复核通过</strong>"
    elif "复核跳过" in ai_s:
        rev_html = "<span style='color:#fbbf24;'>复核跳过</span>"
    else:
        rev_html = ""
    m_judge = re.search(r"AI研判(\d+/\d+场)", ai_s)
    m_reuse = re.search(r"早盘复用(\d+场)", ai_s)
    ai_top = [f"<strong style='color:#e2e8f0;'>{head_txt}</strong>"]
    if m_judge:
        ai_top.append(f"研判 {m_judge.group(1)}")
    if m_reuse:
        ai_top.append(f"早盘复用 {m_reuse.group(1)}")
    if rev_html:
        ai_top.append(rev_html)

    ai_sub = []
    m_inj_web = re.search(r"伤停联网有引用(\d+/\d+场)", ai_s)
    m_inj_cache = re.search(r"伤停引用缓存(\d+场)", ai_s)
    if m_inj_web or m_inj_cache:
        inj_bits = []
        if m_inj_web:
            inj_bits.append(f"伤停联网 {m_inj_web.group(1)}")
        if m_inj_cache:
            inj_bits.append(f"缓存 {m_inj_cache.group(1)}")
        ai_sub.append(" / ".join(inj_bits))
    elif "未联网" in ai_s:
        ai_sub.append("伤停未联网")
    m_resp = re.search(r"本轮成功响应(\d+次)", ai_s)
    if m_resp:
        ai_sub.append(f"响应 {m_resp.group(1)}")
    m_tok = re.search(r"已知([\d,]+)\s*Tokens", ai_s)
    m_cost = re.search(r"¥([\d.]+)", ai_s)
    if m_tok:
        ai_sub.append(f"{m_tok.group(1)} Tokens")
    if m_cost:
        try:
            cv = float(m_cost.group(1))
            cost_txt = f"¥{cv:.2f}" if cv >= 0.01 else f"¥{cv:.4f}"
        except ValueError:
            cost_txt = f"¥{m_cost.group(1)}"
        ai_sub.append(f"估算 {cost_txt}（不含搜索费）")

    # Preserve any channel error/fallback remarks (e.g. HTTP 403 / 字段不合格)
    known_re = re.compile(
        r"^(?:V\d|.+红队风控复核|复核失败|复核跳过|AI研判|早盘复用|千问Flash|伤停引用缓存|未联网|"
        r"本轮成功响应|已知[\d,]+\s*Tokens|已知标价估算|不含搜索工具费|仅文字变化|盘口或字段变化|方向变化|策略调整)"
    )
    ai_notes = [p for p in ai_parts[1:] if not known_re.search(p)]
    ai_lines = [" · ".join(ai_top)]
    if ai_sub:
        ai_lines.append(f"<span style='color:#94a3b8;'>{html_lib.escape(' · '.join(ai_sub))}</span>")
    if ai_notes:
        ai_lines.append(f"<span style='color:#b4690e;'>通道备注：{html_lib.escape(' · '.join(ai_notes))}</span>")

    def _row(label: str, lines: list[str], first: bool = False) -> str:
        border = "" if first else "border-top:1px solid #e9e7e4;"
        return (
            f"<tr>"
            f"<td style='width:74px;vertical-align:top;padding:6px 8px 6px 0;{border}color:#6f6b63;font-weight:600;font-size:12px;white-space:nowrap;'>{label}</td>"
            f"<td style='vertical-align:top;padding:6px 0;{border}color:#37352f;font-size:12px;line-height:1.6;overflow-wrap:anywhere;word-break:break-word;'>"
            + "<br/>".join(lines)
            + "</td></tr>"
        )

    rows_html = "".join([
        _row("欧亚指数", odds_lines or ["暂无欧亚数据"], first=True),
        _row("竞彩/捷报", [jc_line, ns_line]),
        _row("必发资金", bf_lines),
        _row("PM 市场", pm_lines),
        _row("AI 引擎", ai_lines),
    ])

    return _mail_panel(
        '<div style="background:#ffffff;border:1px solid #e9e7e4;padding:14px 16px;margin-bottom:16px;border-radius:4px;'
        'font-size:12.5px;color:#37352f;line-height:1.6;overflow-wrap:anywhere;">'
        '<div style="margin-bottom:6px;"><strong style="color:#37352f;font-size:14px;">数据来源与引擎</strong>'
        '　<span style="color:#6f6b63;font-size:11.5px;">已归档 records.csv</span></div>'
        f'{source_badges(items, odds_s, ai_s, pm_full)}'
        f'{alert_html}'
        f'<table role="presentation" style="width:100%;border-collapse:collapse;margin-top:4px;">{rows_html}</table>'
        '</div>'
    )


def _strip_external_imgs(html_fragment: str) -> str:
    """Remove external ESPN logo img tags from frozen cards so archived matches make zero HTTP calls."""
    return re.sub(r"<img\b[^>]*src=['\"]https://a\.espncdn\.com/[^'\"]+['\"][^>]*>", "", str(html_fragment or ""))


def _update_daily_cards(prev_daily, biz_date: str, items: list, cards: list[str], now_str: str) -> dict:
    """Cache each open match's latest rendered pre-match card for the current biz_date."""
    if isinstance(prev_daily, dict) and prev_daily.get("biz_date") == biz_date and isinstance(prev_daily.get("cards"), dict):
        store = dict(prev_daily["cards"])
    else:
        store = {}
    for it, card_html in zip(items, cards):
        jc = it["jc"]
        key = jc.get("key")
        if not key:
            continue
        store[key] = {
            "match_num": str(jc.get("match_num") or ""),
            "kickoff_ts": jc.get("kickoff_ts") or 0,
            "kickoff_str": str(jc.get("kickoff_str") or ""),
            "home": str(jc.get("home") or ""),
            "away": str(jc.get("away") or ""),
            "league": str(jc.get("league") or ""),
            "frozen_at": now_str,
            "card_html": _strip_external_imgs(card_html),
        }
    return {"biz_date": biz_date, "cards": store}


def build_frozen_cards_section(daily_cards, active_keys: set[str], biz_date: str, now_ts: float) -> tuple[str, int]:
    """Render frozen pre-match cards for same-day matches that have already started or finished."""
    if not isinstance(daily_cards, dict) or daily_cards.get("biz_date") != biz_date:
        return "", 0
    raw_cards = daily_cards.get("cards")
    if not isinstance(raw_cards, dict):
        return "", 0
    frozen = [
        entry for k, entry in raw_cards.items()
        if k not in active_keys
        and isinstance(entry, dict)
        and entry.get("card_html")
        and (not entry.get("kickoff_ts") or now_ts >= float(entry["kickoff_ts"]) - audit.FREEZE_LEAD_SECONDS)
    ]
    if not frozen:
        return "", 0
    frozen.sort(key=lambda e: (e.get("kickoff_ts") or 0, e.get("match_num") or ""))

    blocks = []
    for entry in frozen:
        ko_ts = entry.get("kickoff_ts") or 0
        if ko_ts and now_ts >= ko_ts + 7200:
            status_lbl, status_col = "已完赛归档", "#94a3b8"
        elif ko_ts and now_ts >= ko_ts:
            status_lbl, status_col = "已开赛归档", "#fbbf24"
        else:
            status_lbl, status_col = "已截售归档", "#fbbf24"
        frozen_at = html_lib.escape(str(entry.get("frozen_at") or ""))
        inner_card = re.sub(r"margin:0 0 24px;", "margin:0;", entry["card_html"], count=1)
        blocks.append(
            '<div style="border:1px solid #334155;border-radius:8px;margin:0 0 20px;overflow:hidden;">'
            f'<div style="background:#1e293b;padding:6px 12px;font-size:12px;color:#94a3b8;border-bottom:1px solid #334155;">'
            f'<strong style="color:{status_col};">🔒 {status_lbl}</strong>'
            f'　·　赛前终版冻结于 {frozen_at}（已停止采集，不消耗资源）</div>'
            f'{inner_card}</div>'
        )
    header = (
        '<div style="background:#111827;border:1px solid #334155;border-left:4px solid #64748b;'
        'border-radius:8px;padding:10px 12px;margin:20px 0 14px;">'
        f'<div style="font-size:14px;font-weight:700;color:#cbd5e1;">🔒 当日已开赛 / 已结束归档（{len(frozen)} 场）</div>'
        '<div style="font-size:12px;color:#94a3b8;margin-top:2px;">以下场次保留开赛前最后一次完整分析与观点演变，已冻结不再发起数据采集或 AI 调用。</div>'
        '</div>'
    )
    return header + "".join(blocks), len(frozen)


def _mail_panel(fragment: str) -> str:
    """Normalize email sub-panels to the Notion light-paper palette (design.md)."""
    if not fragment:
        return ""
    tones = {
        "#c43c3c": "dc2626 b91c1c ef4444 be123c 991b1b 9f1239 e11d48 f87171 7f1d1d fb7185 eb5757",
        "#2b7a4b": "15803d 16a34a 166534 047857 065f46 14532d 059669 0f766e 22c55e 34d399 4ade80",
        "#b4690e": "d97706 b45309 f59e0b 92400e c2410c ea580c 9a3412 78350f fbbf24",
        "#1b7ea8": "1d4ed8 2563eb 0369a1 1e40af 0c4a6e 0284c7 075985 3730a3 4338ca 7e22ce 7dd3fc 38bdf8 2eaadc",
        "#6f6b63": "64748b 475569 94a3b8 6b7280 9ca3af 999 666 aabad0 cbd5e1",
        "#37352f": "0f172a 1e293b 334155 e2e8f0 f8fafc fff ffffff",
    }
    ink = {"#" + code: tone for tone, group in tones.items() for code in group.split()}
    bg_map = {
        "#ffffff": "#ffffff", "#fff": "#ffffff",
        "#f7f6f3": "#f7f6f3", "#f8fafc": "#f7f6f3", "#f9fafb": "#f7f6f3", "#f0f9ff": "#f7f6f3",
        "#efedea": "#efedea", "#f1f5f9": "#efedea", "#fffbeb": "#f7f6f3", "#fef3c7": "#f7f6f3",
        "#fee2e2": "#fdf2f2", "#fef2f2": "#fdf2f2", "#dcfce7": "#f2f8f4", "#e0f2fe": "#f2f8fb",
        "#0f1624": "#ffffff", "#131c2e": "#ffffff", "#1a263d": "#f7f6f3", "#111827": "#f7f6f3",
        "#070b14": "#f7f6f3", "#231420": "#fdf2f2", "#1e293b": "#efedea",
    }

    def recolor(match):
        prop, value = match.group(1).lower(), match.group(2).lower()
        if prop == "color":
            return "color:" + ink.get(value, "#37352f")
        if prop.startswith("border"):
            return prop + (ink.get(value, "#e9e7e4") if "left" in prop else "#e9e7e4")
        if value in bg_map:
            return prop + ":" + bg_map[value]
        if value in ink:
            return prop + ":" + ink[value]
        return prop + ":#f7f6f3"

    def style(match):
        tag, quote, css = match.groups()
        css = re.sub(r"(?<![\w-])(color|background(?:-color)?|border(?:-\w+)?\s*:\s*[.\d]+px solid )\s*:?[ ]*(#[a-f\d]{6}\b|#[a-f\d]{3}\b)", recolor, css, flags=re.I)
        css = re.sub(r"(?:box-shadow|text-shadow):[^;]*;?", "", css)
        css = re.sub(r"font-size:(?:9|10|11)(?:\.5)?px", "font-size:12px", css)
        if tag.lower().startswith(("<td ", "<th ")):
            css = re.sub(r"padding:([\d.]+px) [\d.]+px", r"padding:\1 3px", css)
            css = css.replace("text-align:right", "text-align:center")
            css = css.replace("white-space:nowrap", "white-space:normal")
            css = css.rstrip(";") + ";box-sizing:border-box;overflow-wrap:anywhere;word-wrap:break-word;"
        elif tag.lower().startswith("<table "):
            css = css.rstrip(";") + ";max-width:100%;box-sizing:border-box;"
            if "table-layout:" not in css and "width:100%" in match.group(3):
                css += "table-layout:fixed;"
        elif tag.lower().startswith(("<span ", "<div ")):
            css = css.replace("white-space:nowrap", "white-space:normal")
            if "display:inline-block" in css:
                css = css.rstrip(";") + ";max-width:100%;box-sizing:border-box;"
        return tag + quote + css + quote

    return re.sub(r"""(<[a-z]+\s+[^<>]*?\bstyle=)(["'])(.*?)\2""", style, fragment, flags=re.I | re.S)


def _mail_metric(label: str, value: str, detail: str) -> str:
    return (
        '<tr><td style="width:100px;line-height:1.45;box-sizing:border-box;padding:6px 4px;vertical-align:top;border-bottom:1px solid #e9e7e4;color:#6f6b63;font-size:12px;">'
        f'{label}</td><td style="padding:4px 10px 4px 6px;line-height:1.45;font-size:12px;vertical-align:top;border-bottom:1px solid #e9e7e4;text-align:left;overflow-wrap:anywhere;color:#37352f;">'
        f'<strong style="font-size:14px;margin-right:8px;color:#37352f;">{value}</strong>'
        f'<span style="display:inline-block;max-width:100%;vertical-align:top;line-height:1.6;font-size:12px;color:#6f6b63;">{detail}</span></td></tr>'
    )


def _mail_badge(text: str, tone: str = "#1b7ea8") -> str:
    return (f'<span style="display:inline-block;color:{tone};background:#efedea;border:1px solid #e9e7e4;'
            f'font-size:12px;line-height:1.4;padding:1px 6px;margin:1px 4px 1px 0;border-radius:4px;font-weight:500;">{text}</span>')


def main():
    # Dispatch must explicitly choose a mode. Preserve direct CLI behavior.
    default_mode = "" if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" else "采集并发送邮件"
    mode = os.getenv("MONITOR_MODE", default_mode)
    if mode not in ("仅采集", "采集并发送邮件"):
        print("未选择有效操作，跳过赛前任务")
        return
    if outside_window():
        return
    send_report = mode == "采集并发送邮件"
    now_bj = datetime.now(BJ_TZ)
    now_str, now_hm = now_bj.strftime("%Y-%m-%d %H:%M"), now_bj.strftime("%H:%M")
    prev_snap = load_snapshot()
    skip_auto, skip_reason = _auto_run_cooldown_skip(prev_snap)
    if skip_auto:
        print(f"[自动冷却跳过] {skip_reason}")
        return
    prev_time, prev_matches, prev_odds_cache = prev_snap.get("_updated_at", "首次运行"), prev_snap.get("matches", {}), prev_snap.get("_odds_cache", {})

    jc_matches, target_wk, biz_date, jc_err, session_500 = fetch_jc_today()
    # The settlement reference never enters prediction or AI inputs.
    if not jc_err:
        market.save_closes(RECORDS_FILE, jc_matches, biz_date, time.time(), CSV_FIELDS)
    jc_matches = list({audit.event_key(dict(m, biz_date=biz_date)): m for m in jc_matches
                       if audit.open_for_prediction(m)}.values())
    if outside_window() or (automatic_monitor() and not jc_matches and not jc_err):
        return
    bfindex_map, bfindex_note = load_latest_bfindex_data(biz_date) if jc_matches else ({}, "")
    odds_events, new_odds_cache, odds_note = fetch_odds_api_smart(
        jc_matches, prev_odds_cache, line_markets=not bfindex_map) if jc_matches else ([], prev_odds_cache, "")
    pm_events = fetch_polymarket_all_events(hours=168) if jc_matches else []
    if jc_matches:
        backup_history = {k:v for k,v in (prev_odds_cache.get("backup") or {}).items()
                          if isinstance(v, dict) and (k=="_daily" or time.time() - v.get("attempt", 0) < 28800)}
        new_odds_cache["backup"] = backup_history
        odds_note += " · " + backup_odds.supplement(jc_matches, lambda j: eligible_primary(match_odds_api_event(j, odds_events), time.time()), _get_en_pair, _norm_en_text, backup_history)
    extra_rows = []
    extra_key = os.getenv("ISPORTS_API_KEY","").strip()
    new_odds_cache["extra"] = prev_odds_cache.get("extra") or {}
    extra_needed = any(needs_extra_consensus(g,match_odds_api_event(g,odds_events),time.time())
                       for g in jc_matches)
    if extra_needed and not extra_key:
        odds_note += " · iSports未配置，综合欧赔备用源不可用"
    if extra_key and extra_needed:
        extra_rows,new_odds_cache["extra"],note = quality.extra_feed(extra_key,new_odds_cache["extra"],time.time())
        odds_note += " · "+note
    arb_rows, arb_note = fetch_arbworld_moneyway() if jc_matches else ([], "未拉取")
    bf_bm_map, bf_bm_note = load_latest_bfindex_bookmakers() if jc_matches else ({}, "")
    if bf_bm_note:
        bfindex_note = (bfindex_note + " · " + bf_bm_note) if bfindex_note else bf_bm_note
    bf_big_trades, bf_big_note = load_latest_bfindex_big_trades() if jc_matches else ([], "")
    trade_state = {}
    trade_now = time.time()
    if jc_matches:
        bf_big_trades, trade_state, bf_big_note = recent_trade_window(
            bf_big_trades,prev_snap.get("_bf_window"),trade_now)
    if bf_big_note:
        bfindex_note = f"{bfindex_note} + {bf_big_note}" if bfindex_note else bf_big_note
    if bfindex_note:
        stamp = os.getenv("BF45_CAPTURED","")
        if stamp.isdigit():
            when = datetime.fromtimestamp(int(stamp),timezone(timedelta(hours=8))).strftime("%m-%d %H:%M")
            bfindex_note += f" · 本次重新采集 {when}（北京时间）"
        elif os.getenv("BF45_TRIGGER")=="workflow_dispatch":
            bfindex_note += " · 使用仓库上次导出"
        elif os.getenv("BF45_TRIGGER")=="push":
            bfindex_note += " · 使用本次上传数据"
        print(f"[BFindex] {bfindex_note}")
    jc_rate_map, jc_rate_note = fetch_sporttery_support_rates() if jc_matches else ({}, "未拉取")
    # 优先使用体彩官方总进球/比分赔率，仅当官方缺失时才兜底抓取 500 网子页面，减少请求耗时
    if jc_matches:
        missing_jqs = any(not (jc_rate_map.get(m["match_num"]) or {}).get("ttg") for m in jc_matches)
        missing_bf = any(not (jc_rate_map.get(m["match_num"]) or {}).get("crs") for m in jc_matches)
        jqs_fb = fetch_500_jqs(session_500) if missing_jqs else {}
        bf_fb = fetch_500_bf(session_500) if missing_bf else {}
        for m in jc_matches:
            if not m["jqs"] and jqs_fb.get(m["key"]):
                m["jqs"] = jqs_fb[m["key"]]
            if not m["bf"] and bf_fb.get(m["key"]):
                m["bf"] = bf_fb[m["key"]]

    nowscore_rows, ns_note = [], "未拉取"
    if jc_matches:
        try:
            nowscore_rows = fetch_nowscore_odds_summary()
            ns_note = f"捷报已拉取 {len(nowscore_rows)} 场"
        except Exception as e:
            ns_note = f"捷报拉取异常({type(e).__name__})"

    espn_events = fetch_espn_scoreboard_events(jc_matches) if jc_matches else []

    items, new_matches_snap, missing_teams, bf500_debug = [], dict(prev_matches), set(), []
    kalshi_events_cache = {}
    # Select by kickoff without changing the order of the report cards.
    extra_500 = extra_consensus_targets(jc_matches,odds_events,bfindex_map)
    bf500_cb = breaker_500(prev_snap.get("_500_breaker") or {}, time.time())

    now_ts = time.time()
    for jc in jc_matches:
        if not audit.open_for_prediction(jc):
            continue
        jc["event_id"] = audit.event_key(dict(jc, biz_date=biz_date))
        jc["key"] = key = jc["event_id"]
        init_d, prev_d, init_time, hist_pts = get_dual_history(prev_matches, key)
        prev_entry = prev_matches.get(key) if isinstance(prev_matches.get(key), dict) else {}
        ai_history = list(prev_entry.get("ai_history") or [])
        if jc.get("kickoff_ts"):
            hrs_left = round((jc["kickoff_ts"] - now_ts) / 3600.0, 1)
            jc["hours_left"] = hrs_left
            jc["phase"] = "临场" if jc["kickoff_ts"] - now_ts <= STRATEGY_WINDOW_HOURS * 3600 else "早盘"
        else:
            jc["hours_left"] = None
            continue

        if not _get_en_pair(jc)[0]:
            missing_teams.add(jc["home"])
        if not _get_en_pair(jc)[1]:
            missing_teams.add(jc["away"])

        ev_o = match_odds_api_event(jc, odds_events)
        if ev_o:
            jc["en_home"], jc["en_away"] = ev_o.get("home") or "", ev_o.get("away") or ""
        espn_ev = match_espn_event(jc, espn_events)
        jc["home_logo"], jc["away_logo"], jc["espn_event_id"] = espn_ev["home_logo"], espn_ev["away_logo"], espn_ev["event_id"]
        jc["league_logo"] = get_league_logo_url(jc.get("league", ""))
        select_quotes(jc, ev_o, time.time())
        jc["pin_feed"] = "API-Football" if jc.get("backup_pin") else "The Odds API" if jc["euro_pin"] else ""
        jc["euro_soft"], jc["ah_water_split"] = (None if jc.get("backup_euro") else ev_o.get("euro_soft")), ev_o.get("ah_water_split")
        jc["bf_back"], jc["bf_lay"], jc["asian"] = ev_o.get("bf_back"), ev_o.get("bf_lay"), ev_o.get("asian", "")
        jc["pin_ou"] = ev_o.get("pin_ou")
        jc["bf_arb"] = match_arbworld_event(jc, arb_rows)

        bfi = bfindex_map.get(jc["match_num"])
        if bfi and not (_cn_team_match(jc["home"], bfi.get("home", "")) and
                        _cn_team_match(jc["away"], bfi.get("away", ""))):
            bfi = None
        if not bfi and bfindex_map:
            for cand in bfindex_map.values():
                if _cn_team_match(jc["home"], cand.get("home", "")) and _cn_team_match(jc["away"], cand.get("away", "")):
                    bfi = cand
                    break
        if bfi and bfi.get("kickoff_ts") and abs(bfi["kickoff_ts"] - jc["kickoff_ts"]) > 900:
            bfi = None
        jc["bfindex"] = bfi
        if bfi:
            ord_sides = market.ordered(bfi.get("sides"))
            if len(ord_sides) == 3:
                pairs = [market.bf_quote_pair(s) for s in ord_sides]
                if not jc["bf_back"] and all(p[0] is not None for p in pairs):
                    jc["bf_back_feed"] = "BFindex"
                    jc["bf_back"] = [round(p[0], 2) for p in pairs]
                if not jc["bf_lay"] and all(p[1] is not None for p in pairs):
                    jc["bf_lay"] = [round(p[1], 2) for p in pairs]
        matched_bt = match_big_trades_for_match(jc["home"], jc["away"], bf_big_trades)
        matched_bt = [t for t in matched_bt if t.get("kickoff_ts") and
                      abs(t["kickoff_ts"] - jc["kickoff_ts"]) <= 900]
        bt_snap = None
        if matched_bt:
            prev_bt_snap = prev_d.get("bf_big_trades") if isinstance(prev_d, dict) else None
            matched_bt, bt_snap = annotate_big_trades_delta(matched_bt, prev_bt_snap)
            jc["bf_big_trades"] = matched_bt
            jc["bf_big_trades_delta"] = bt_snap
            jc["bf_big_trades_ou"] = summarize_ou_big_trades(matched_bt)
            jc["bf_big_trades_ah"] = summarize_ah_big_trades(matched_bt, *_get_en_pair(jc))
            if isinstance(jc.get("bfindex"), dict):
                jc["bfindex"] = dict(jc["bfindex"], big_trades=matched_bt, big_trades_delta=bt_snap)
        cur_bf_ou = (jc.get("bfindex") or {}).get("ou") if isinstance(jc.get("bfindex"), dict) else None
        jc["ou_lean"] = analyze_ou_trajectory(
            cur_bf_ou,
            init_d.get("bf_ou") if isinstance(init_d, dict) else None,
            prev_d.get("bf_ou") if isinstance(prev_d, dict) else None,
        )
        cur_bf_snap = extract_bfindex_snapshot(jc.get("bfindex"))
        bf_changes = compute_bfindex_changes(
            jc.get("bfindex"),
            prev_d.get("bf_snap") if isinstance(prev_d, dict) else None,
            init_d.get("bf_snap") if isinstance(init_d, dict) else None,
        )
        if bf_changes and isinstance(jc.get("bfindex"), dict):
            jc["bfindex"] = dict(jc["bfindex"], changes=bf_changes)
            jc["bf_changes"] = bf_changes
        bm_entry = match_bf_bookmakers_for_match(jc["match_num"], jc["home"], jc["away"], bf_bm_map, kickoff_ts=jc.get("kickoff_ts"))
        bfi_cur = jc.get("bfindex") if isinstance(jc.get("bfindex"), dict) else {}
        bf_bm_sum = summarize_bf_bookmakers(
            bm_entry,
            prev_d.get("bf_bm_snap") if isinstance(prev_d, dict) else None,
            init_d.get("bf_bm_snap") if isinstance(init_d, dict) else None,
            bf_total_vol=int(bfi_cur.get("total_vol") or 0),
            ou_total_vol=int(((bfi_cur.get("ou") or {}).get("total_vol")) or 0),
            kickoff_ts=jc.get("kickoff_ts"),
        )
        cur_bf_bm_snap = bf_bm_sum["snap"] if bf_bm_sum else None
        if bf_bm_sum:
            jc["bf_bookmakers"] = bf_bm_sum
            if isinstance(jc.get("bfindex"), dict):
                jc["bfindex"] = dict(jc["bfindex"], bookmakers_summary=bf_bm_sum)
            if bf_bm_sum.get("ou_trajectory"):
                jc["ou_lean"] = bf_bm_sum["ou_trajectory"]
            top10_ou_fb = (bf_bm_sum.get("top10") or {}).get("ou_fallback")
            if top10_ou_fb and not jc.get("bf_big_trades_ou"):
                jc["bf_big_trades_ou"] = top10_ou_fb

        rate_info = jc_rate_map.get(jc["match_num"]) if isinstance(jc_rate_map.get(jc["match_num"]), dict) else {}
        if not jc["jqs"] and rate_info.get("ttg"):
            jc["jqs"] = rate_info["ttg"]
        if not jc["bf"] and rate_info.get("crs"):
            jc["bf"] = rate_info["crs"]
        jc["jc_official"] = calc_jc_official_metrics(jc["had"], rate_info.get("had"))
        jc["jc_official_hhad"] = calc_jc_official_metrics(jc["hhad"], rate_info.get("hhad"))
        jc["jc_jqs_probs"] = _calc_pool_implied_probs(jc["jqs"], top_n=5)
        jc["jc_bf_probs"] = _calc_pool_implied_probs(jc["bf"], top_n=5)

        ns = match_nowscore_odds(jc["home"], jc["away"], nowscore_rows)
        jc["ns_euro"], jc["ns_asian"] = ns["euro_text"], ns["asian_text"]
        jc["asian_lean"] = analyze_asian_lean(jc["ns_asian"], jc["asian"])
        if not (jc.get("asian_lean") or {}).get("label") and isinstance(jc.get("ah_500"), dict) and jc["ah_500"].get("text"):
            jc["asian_lean"] = analyze_asian_lean("", jc["ah_500"]["text"])
        if not jc["asian"] and not jc["ns_asian"] and bf_bm_sum:
            bm_ah_str = format_bf_bm_asian(bf_bm_sum)
            if bm_ah_str:
                jc["asian_lean"] = analyze_asian_lean("", bm_ah_str)
            ah_traj = bf_bm_sum.get("ah_trajectory")
            if isinstance(ah_traj, dict) and ah_traj.get("signal") and not (jc["asian_lean"] or {}).get("lean"):
                jc["asian_lean"] = {"lean": ah_traj["signal"], "label": ah_traj["signal"], "detail": ah_traj.get("text", "")}

        jc["euro_feed"] = ("API-Football 中位数" if jc.get("backup_euro") else
                           "The Odds API" if market.triple(jc["euro"]) else "")
        if extra_rows and not eligible_primary(jc,time.time()).get("euro"):
            home,away = _get_en_pair(jc)
            quote_ext = quality.extra_consensus(extra_rows,jc["kickoff_ts"],
                backup_odds.team_keys(jc["home"],home,_norm_en_text),
                backup_odds.team_keys(jc["away"],away,_norm_en_text),_norm_en_text,time.time())
            if quote_ext and compatible_extra(jc,quote_ext,time.time()):
                jc["euro"],jc["euro_updated"] = quote_ext
                jc.update(euro_feed="iSports 中位数",kelly_var=None,euro_soft=None)
        odds_only = bool(jc.get("bfindex"))
        need_extra = odds_only and not jc["euro_feed"] and jc.get("fid") in extra_500
        cached_shuju = prev_d.get("shuju_500") if isinstance(prev_d, dict) else None
        lines_500_ts = prev_d.get("lines_500_ts") if isinstance(prev_d, dict) else None
        early_reuse_500 = (
            not odds_only
            and jc.get("phase") == "早盘"
            and automatic_monitor()
            and isinstance(prev_d, dict)
            and isinstance(lines_500_ts, (int, float))
            and 0 <= now_ts - lines_500_ts < 5400
            and bool(prev_d.get("ah_500"))
        )
        if early_reuse_500:
            jc["bf500"] = prev_d.get("bf500")
            jc["ah_500"] = prev_d.get("ah_500")
            jc["ou_500"] = prev_d.get("ou_500")
            jc["ouzhi_500"] = prev_d.get("ouzhi_500")
            jc["shuju_500"] = cached_shuju
            apply_500_euro(jc, jc["bf500"])
        elif (not odds_only or need_extra) and jc.get("fid") and PROXY_500_URL and not bf500_cb["tripped"]:
            bf500 = fetch_500_betfair(session_500, jc["fid"], debug_log=bf500_debug, cb_state=bf500_cb)
            if not odds_only:
                jc["bf500"] = bf500
            apply_500_euro(jc, bf500)
            if not odds_only and not bf500_cb["tripped"]:
                lines = fetch_500_lines(
                    session_500,
                    jc["fid"],
                    cb_state=bf500_cb,
                    include_ouzhi=True,
                    include_shuju=not bool(cached_shuju),
                    home=jc["home"],
                    away=jc["away"],
                    kickoff_ts=jc.get("kickoff_ts"),
                )
                jc["ah_500"] = lines.get("ah")
                jc["ou_500"] = lines.get("ou")
                jc["ouzhi_500"] = lines.get("ouzhi")
                jc["shuju_500"] = lines.get("shuju") or cached_shuju
                if bf500 or lines:
                    lines_500_ts = int(now_ts)
            if not bf500_cb["tripped"]:
                time.sleep(0.4)
        if cached_shuju and not jc.get("shuju_500"):
            jc["shuju_500"] = cached_shuju

        if jc["euro_feed"]=="500网欧赔参考":
            jc["euro_updated"] = None
        bm_fetched_at = bm_entry.get("fetched_at") if isinstance(bm_entry, dict) else None
        if bf_bm_sum and bm_fetched_at:
            if not market.triple(jc.get("euro_pin")) and market.triple(bf_bm_sum.get("pin_euro")):
                jc["euro_pin"] = list(bf_bm_sum["pin_euro"])
                jc["raw_pin"] = list(bf_bm_sum["pin_euro"])
                jc["pin_updated"] = bm_fetched_at
                jc["pin_feed"] = "BFindex平博"
            if not market.triple(jc.get("euro")) and market.triple(bf_bm_sum.get("euro")) and int(bf_bm_sum.get("n_euro_books") or 0) >= 3:
                jc["euro"] = list(bf_bm_sum["euro"])
                jc["raw_consensus"] = list(bf_bm_sum["euro"])
                jc["euro_updated"] = bm_fetched_at
                jc["euro_feed"] = "BFindex机构中位数"
        apply_price_quality(jc, time.time())
        if not (jc.get("asian_lean") or {}).get("label") and isinstance(jc.get("ah_500"), dict):
            ah_cons = jc["ah_500"].get("consensus")
            if isinstance(ah_cons, dict) and ah_cons.get("signal"):
                jc["asian_lean"] = {
                    "lean": ah_cons["signal"],
                    "label": ah_cons["signal"],
                    "detail": ah_cons.get("summary", ""),
                }
            elif jc["ah_500"].get("text"):
                jc["asian_lean"] = analyze_asian_lean("", jc["ah_500"]["text"])
        if not (jc.get("ou_lean") or {}).get("text") and isinstance(jc.get("ou_500"), dict):
            ou_cons = jc["ou_500"].get("consensus")
            jc["ou_lean"] = {
                "signal": (ou_cons.get("signal") if isinstance(ou_cons, dict) else None) or "500大小参考",
                "text": jc["ou_500"].get("consensus_text") or jc["ou_500"].get("display", ""),
            }
        jc["euro_ah_500"] = diagnose_500_euro_asian(jc)
        # Use the same benchmark for direction, display, and historical comparisons.
        source, prices = market.benchmark(jc)
        jc["anchor_prices"] = prices
        jc["anchor_source"] = source
        jc["anchor_feed"] = anchor_feed(jc,source)
        if prices:
            def earlier(snapshot):
                return snapshot.get("anchor_prices") if same_anchor(jc,snapshot) else None
            jc["pin_factor"] = calc_pinnacle_price_discovery(
                list(prices), jc["had"], earlier(init_d), earlier(prev_d),
                source={"Pinnacle": "平博", "consensus": "欧赔参考", "Betfair": "必发参考"}[source]
            )
        else:
            ns_live_euro = _parse_ns_live_euro(jc["ns_euro"])
            if market.triple(ns_live_euro):
                jc.update(anchor_source="NS",anchor_feed="捷报",anchor_prices=ns_live_euro)
            jc["pin_factor"] = calc_pinnacle_price_discovery(
                ns_live_euro, jc["had"], _parse_ns_live_euro(init_d.get("ns_euro", "")), _parse_ns_live_euro(prev_d.get("ns_euro", "")), source="捷报参考"
            )

        def same_euro(snapshot):
            return snapshot.get("euro") if snapshot.get("euro_feed")==jc["euro_feed"] else None
        euro_html, euro_flag = calc_jc_euro_html(jc["had"], jc["euro"], jc["euro_pin"], same_euro(prev_d), same_euro(init_d))
        if euro_html and jc["euro_feed"] and jc.get("euro"):
            euro_html += "（"+jc["euro_feed"]+"）"
        if jc["price_quality"]["warning"]:
            euro_html = (euro_html or "") + "<br/>仅观察或降级 · "+jc["price_quality"]["warning"]
            for name, field, effective in (("平博","raw_pin","euro_pin"),("综合欧赔","raw_consensus","euro")):
                if not jc.get(effective) and market.triple(jc.get(field)):
                    euro_html += "<br/>"+name+"原始报价 "+" / ".join(f"{v:.2f}" for v in market.triple(jc[field]))
        pm_data = match_all_pm_events(jc, pm_events)
        kalshi_data = None
        try:
            k_home_en, k_away_en = _get_en_pair(jc)
            kalshi_data = kalshi_client.fetch_match_kalshi_data(
                jc.get("league", ""),
                k_home_en,
                k_away_en,
                kickoff_ts=jc.get("kickoff_ts"),
                include_trades=True,
                trade_window_minutes=30,
                events_cache=kalshi_events_cache,
            )
        except Exception:
            kalshi_data = None
        jc["kalshi"] = kalshi_data
        cross_html, cross_data = build_cross_validation(jc, pm_data)

        if jc["had"]:
            if not hist_pts or hist_pts[-1].get("t") != now_hm:
                hist_pts.append({"t": now_hm, "had": jc["had"]})
                hist_pts = hist_pts[-12:]

        cur_state = {
            "raw_pin":jc["raw_pin"], "raw_consensus":jc["raw_consensus"], "price_quality":jc["price_quality"],
            "euro_updated":jc["euro_updated"],
            "anchor_source": jc["anchor_source"], "anchor_feed":jc["anchor_feed"], "anchor_prices": jc["anchor_prices"], "pin_updated": jc.get("pin_updated"), "euro_feed": jc["euro_feed"], "pin_feed": jc["pin_feed"], "goal_line": jc.get("goal_line"),
            "home": jc["home"], "away": jc["away"], "bf_back": jc.get("bf_back"),
            "had": jc["had"], "hhad": jc["hhad"], "euro": jc["euro"], "euro_pin": jc["euro_pin"], "asian": jc["asian"],
            "ns_euro": jc["ns_euro"], "ns_asian": jc["ns_asian"], "jqs": jc["jqs"], "bf": jc["bf"],
            "bf_big_trades": bt_snap or (prev_d.get("bf_big_trades") if isinstance(prev_d, dict) else None),
            "bf_ou": cur_bf_ou or (prev_d.get("bf_ou") if isinstance(prev_d, dict) else None),
            "bf_snap": cur_bf_snap or (prev_d.get("bf_snap") if isinstance(prev_d, dict) else None),
            "bf_bm_snap": cur_bf_bm_snap or (prev_d.get("bf_bm_snap") if isinstance(prev_d, dict) else None),
            "bf500": jc.get("bf500"),
            "ah_500": jc.get("ah_500"),
            "ou_500": jc.get("ou_500"),
            "ouzhi_500": jc.get("ouzhi_500"),
            "shuju_500": jc.get("shuju_500"),
            "lines_500_ts": lines_500_ts,
            "pm": pm_data, "ai_verdict": prev_d.get("ai_verdict", ""),
        }
        if not init_d:
            init_d, init_time = cur_state, now_str
        else:
            if not init_d.get("euro") and jc["euro"]:
                init_d = dict(init_d, euro=jc["euro"], euro_feed=jc["euro_feed"])
            if not init_d.get("euro_pin") and jc["euro_pin"]:
                init_d = dict(init_d, euro_pin=jc["euro_pin"], pin_feed=jc["pin_feed"])
            if not init_d.get("bf_ou") and cur_bf_ou:
                init_d = dict(init_d, bf_ou=cur_bf_ou)
            if not init_d.get("bf_snap") and cur_bf_snap:
                init_d = dict(init_d, bf_snap=cur_bf_snap)
            if not init_d.get("bf_bm_snap") and cur_bf_bm_snap:
                init_d = dict(init_d, bf_bm_snap=cur_bf_bm_snap)
            for k500 in ("ah_500", "ou_500", "ouzhi_500", "shuju_500"):
                if not init_d.get(k500) and jc.get(k500):
                    init_d = dict(init_d, **{k500: jc[k500]})

        jc["changes_500"] = compute_500_changes(jc, prev_d, init_d)
        anomalies = detect_anomalies(jc, init_d, prev_d, pm_data, euro_flag)
        if pm_data:
            pm_data["by_side"] = dict(zip(("home", "draw", "away"), extract_pm_hda(jc, pm_data)))
        quant_data = run_prematch_quant(jc, pm_data)
        samples, observation = market.observe(jc, prev_entry.get("samples_v4") or [], time.time())
        signal_tags = evaluate_signal_tags(jc, init_d, pm_data, euro_flag, quant=quant_data)
        bf_top = sorted(jc["bf"].items(), key=lambda x: x[1])[:5]

        items.append({
            "jc": jc, "init": init_d, "prev": prev_d, "init_time": init_time, "history": hist_pts, "ai_history": ai_history,
            "pm": pm_data, "kalshi": kalshi_data, "euro_html": euro_html, "cross_html": cross_html,
            "jc_dist_html": build_jc_dist_html(jc),
            "charts_html": build_charts_html(jc, hist_pts, pm_data),
            "bf500_html": build_bfindex_html(jc.get("bfindex"), bf500=jc.get("bf500")) or build_betfair_500_html(jc["bf500"]),
            "quant": quant_data, "observation_v4": observation,
            "quant_html": build_quant_html(quant_data),
            "alert_level": alert_level(jc, init_d, prev_d, anomalies),
            "cross_data": cross_data, "anomalies": anomalies, "signal_tags": signal_tags, "bf_top": bf_top,
        })
        transition, alert_state = quality.transition(prev_entry.get("alert_v60"),items[-1]["alert_level"],anomalies)
        items[-1]["transition"] = transition
        jc["price_quality"].update(transition=transition,pin_feed=jc.get("pin_feed"),euro_feed=jc.get("euro_feed"))
        odds_traj = list(prev_entry.get("odds_trajectory") or [])
        hrs_v = jc.get("hours_left")
        t_bucket = "<2h" if (hrs_v is not None and hrs_v <= 2.0) else ("2-6h" if (hrs_v is not None and hrs_v <= 6.0) else ("6-24h" if (hrs_v is not None and hrs_v <= 24.0) else ">24h"))
        traj_node = {
            "t": now_hm,
            "bucket": t_bucket,
            "hrs": hrs_v,
            "pin": jc.get("euro_pin"), "pin_feed": jc.get("pin_feed"),
            "soft": jc.get("euro_soft") or jc.get("euro"),
            "soft_feed": "The Odds API soft" if jc.get("euro_soft") else jc.get("euro_feed"),
            "asian": jc.get("asian") or None,
        }
        if traj_node["pin"] or traj_node["soft"]:
            if not odds_traj or any(odds_traj[-1].get(k) != traj_node[k]
                                    for k in ("soft_feed","pin_feed","bucket","pin","soft","asian")):
                odds_traj.append(traj_node)
                odds_traj = odds_traj[-8:]
        jc["odds_trajectory"] = [node for node in odds_traj
                                 if node.get("soft_feed")==traj_node["soft_feed"]
                                 and node.get("pin_feed")==traj_node["pin_feed"]]

        tracks, items[-1]["anchor_changes"] = anchor_tracks.track(
            jc, pm_data, prev_entry.get("anchor_tracks_v65"), time.time())
        new_matches_snap[key] = {"anchor_tracks_v65": tracks, "alert_v60":alert_state,"samples_v4": samples, "init": init_d, "prev": cur_state, "init_time": init_time, "history": hist_pts, "ai_history": ai_history, "odds_trajectory": odds_traj}

    if missing_teams:
        print(f"[队名缺失] 未收录到 TEAM_NAME_MAP: {sorted(missing_teams)}")
    if bf500_debug:
        print(f"[500必发诊断] {' | '.join(bf500_debug)}")
    if len(new_matches_snap) > 120:
        new_matches_snap = {k: new_matches_snap[k] for k in list(new_matches_snap.keys())[-120:]}

    items = [it for it in items if audit.open_for_prediction(it["jc"])]
    eligible_nums = {it["jc"]["match_num"] for it in items if it["jc"]["phase"] == "临场"}
    if outside_window():
        return
    cost_state = prev_snap.get("_ai_cost_v67")
    if not isinstance(cost_state,dict):
        cost_state = {}
    ai_map, ai_mode = fetch_batch_analysis(items, strategy_eligible_nums=eligible_nums, cost_state=cost_state)
    items = [it for it in items if audit.open_for_prediction(it["jc"])]
    check_trade_claims(ai_map,items,trade_now)
    for it_q in items:
        key = it_q["jc"]["key"]
        it_q["engine_status"] = ai_mode
        if key in ai_map:
            ai_map[key], it_q["decision"] = verdicts.guard(it_q,*audit.unpack(ai_map[key]))
        w_note = it_q["jc"].get("web_injury_note") or it_q["jc"].get("web_injury_status")
        if w_note and it_q.get("quant"):
            it_q["quant_html"] = build_quant_html(it_q["quant"], web_injury_note=w_note,
                                                  web_injury_detail=it_q["jc"].get("web_injury_detail"))

    item_by_key = {x["jc"]["key"]: x for x in items}
    for k, v in ai_map.items():
        if k in item_by_key and k in new_matches_snap and isinstance(new_matches_snap[k].get("prev"), dict) and isinstance(v, str) and v.strip():
            new_matches_snap[k]["prev"]["ai_verdict"] = v
            it_ref = item_by_key.get(k)
            if it_ref:
                jc_r, pm_r = it_ref["jc"], it_ref["pm"]
                stars, direction = _extract_verdict_meta(v, jc_r["home"], jc_r["away"])
                decision = it_ref.get("decision", {})
                direction = audit.SIDES.get(decision.get("primary_1x2"), "未判定")
                pm_obi = None
                liquid = {k:v for k,v in ((pm_r or {}).get("1x2") or {}).items() if market.pm_effective(v)}
                if liquid:
                    tk = max(liquid, key=lambda x: pm_r["1x2"][x]["prob"])
                    pm_obi = pm_r["1x2"][tk].get("obi")
                bf_vol = (jc_r.get("bfindex") or {}).get("total_vol") or (jc_r.get("bf_arb") or {}).get("total_vol") or (jc_r.get("bf500") or {}).get("total_vol") or 0
                pt_rec = {
                    "t": now_str,
                    "phase": jc_r.get("phase", "临场"),
                    "accepted": it_ref.get("accepted"),
                    "change": it_ref.get("change"),
                    "stars": stars,
                    "dir": direction,
                    "had": jc_r.get("had"),
                    "anchor_source":jc_r.get("anchor_source"), "anchor_feed":jc_r.get("anchor_feed"),
                    "pin_probs": (jc_r.get("pin_factor") or {}).get("pin_probs"),
                    "bf_vol": bf_vol,
                    "pm_vol": pm_r["1x2"][tk].get("vol") if liquid else None,
                    "pm_direction": tk if liquid else "",
                    "pm_obi": pm_obi,
                    "asian": jc_r.get("asian") or jc_r.get("ns_asian") or "",
                }
                ah = list(it_ref.get("ai_history") or [])
                if not ah or ah[-1].get("t") != now_str:
                    ah.append(pt_rec)
                    ah = ah[-6:]
                else:
                    ah[-1] = pt_rec
                it_ref["ai_history"] = ah
                new_matches_snap[k]["ai_history"] = ah

    eligible_items = [it for it in items if it["jc"]["phase"] == "临场" and audit.open_for_prediction(it["jc"])]
    validated_strategies, st_html = ([], "")
    raw_strat = {}
    if eligible_items:
        raw_strat = ai_map.get("_strategies") if isinstance(ai_map.get("_strategies"), dict) else None
        if not raw_strat or not any(k in raw_strat for k in ("稳胆", "二串≥2.0", "二串≥3.0", "博单≥10.0")):
            raw_strat = build_quant_fallback_strategies([i for i in eligible_items if not i.get("direction_blocked")])
            if raw_strat:
                ai_map["_strategies"] = raw_strat
        if any(i.get("direction_blocked") for i in eligible_items):
            raw_strat = dict(raw_strat or {},风险避坑="、".join(i["jc"]["match_num"] for i in eligible_items if i.get("direction_blocked"))+"方向待核")
        validated_strategies, st_html = validate_and_build_strategies(eligible_items, raw_strat)

        # The dashboard must display the same validated legs as the email.
        ai_map["_strategies"] = {st["strategy"]: st for st in validated_strategies}
        for rejected in eligible_items[0].get("strategy_blocks",[]):
            ai_map["_strategies"][rejected["strategy"]] = "空仓（"+rejected["reason"]+"）"
    else:
        risk = ai_map.get("_strategies")
        ai_map["_strategies"] = {"风险避坑": risk["风险避坑"]} if isinstance(risk, dict) and risk.get("风险避坑") else {}

    blocks = eligible_items[0].get("strategy_blocks",[]) if eligible_items else []
    nominations = market_audit.nomination_map(raw_strat,validated_strategies,blocks)
    for it in items:
        it["market_audit"] = market_audit.audit_item(it,nominations)

    if items:
        upsert_records_csv(items, biz_date, ai_map)

    cards = []
    matched_cnt = sum(1 for x in items if x["pm"])
    pm_full = sum(not pm_missing(it) for it in items)
    pin_detail, pm_detail = coverage_details(items)
    ns_matched_cnt = sum(1 for x in items if x["jc"]["ns_euro"] or x["jc"]["ns_asian"])
    if nowscore_rows and ns_matched_cnt<len(items):
        ns_note += nowscore_gaps(items,nowscore_rows)
    had_count = sum(bool(x["jc"].get("had")) for x in items)
    hhad_count = sum(bool(x["jc"].get("hhad")) for x in items)
    anomaly_cnt = sum(1 for x in items if x["anomalies"] and x.get("alert_level") != "普通波动")
    transitions = [(name,sum(i["transition"]==name for i in items))
                   for name in ("新增","升级","变更","持续","降级","解除","基线")]
    change_summary = " · ".join(f"{name}{n}" for name,n in transitions if n) or "无异动"
    euro_cnt = sum(1 for x in items if x["jc"].get("euro_pin") or x["jc"]["euro"] or x["jc"]["asian"] or x["jc"]["ns_euro"] or x["jc"]["ns_asian"])
    bfindex_cnt = sum(1 for x in items if x["jc"].get("bfindex"))
    bf500_cnt, arb_matched_cnt = sum(1 for x in items if x["bf500_html"] and not x["jc"].get("bfindex")), sum(1 for x in items if x["jc"].get("bf_arb"))
    bf_any_cnt = sum(1 for x in items if x["bf500_html"] or x["jc"].get("bf_arb"))
    jc_off_cnt = sum(1 for x in items if x["jc"].get("jc_official") or x["jc"].get("jc_official_hhad"))

    def kv_row(label: str, val_html: str, idx: int = 0) -> str:
        bg = "#ffffff" if idx % 2 == 0 else "#f8fafc"
        return f"<tr style='background:{bg};'><td style='padding:7px 10px;width:28%;color:#64748b;font-weight:700;font-size:12.5px;vertical-align:top;white-space:nowrap;border-bottom:1px solid #e2e8f0;'>{label}</td><td style='padding:7px 10px;color:#0f172a;font-size:13px;line-height:1.65;border-bottom:1px solid #e2e8f0;'>{val_html}</td></tr>"

    for it in items:
        jc, init_d, prev_d, pm = it["jc"], it["init"], it["prev"], it["pm"]
        p_had = prev_d.get("had") if (isinstance(prev_d.get("had"), list) and len(prev_d["had"]) >= 3) else [None, None, None]
        i_had = init_d.get("had") if (isinstance(init_d.get("had"), list) and len(init_d["had"]) >= 3) else [None, None, None]
        p_hhad = prev_d.get("hhad") if (isinstance(prev_d.get("hhad"), list) and len(prev_d["hhad"]) >= 3) else [None, None, None]
        i_hhad = init_d.get("hhad") if (isinstance(init_d.get("hhad"), list) and len(init_d["hhad"]) >= 3) else [None, None, None]

        had_html = f"胜 {fmt_dual_odds(jc['had'][0], p_had[0], i_had[0])} &nbsp;|&nbsp; 平 {fmt_dual_odds(jc['had'][1], p_had[1], i_had[1])} &nbsp;|&nbsp; 负 {fmt_dual_odds(jc['had'][2], p_had[2], i_had[2])}" if jc["had"] else "<span style='color:#94a3b8;'>未开售</span>"
        hhad_html = f"<span style='color:#1d4ed8;font-weight:700;'>({jc['goal_line'] or '让'})</span> 胜 {fmt_dual_odds(jc['hhad'][0], p_hhad[0], i_hhad[0])} &nbsp;|&nbsp; 平 {fmt_dual_odds(jc['hhad'][1], p_hhad[1], i_hhad[1])} &nbsp;|&nbsp; 负 {fmt_dual_odds(jc['hhad'][2], p_hhad[2], i_hhad[2])}" if jc["hhad"] else "<span style='color:#94a3b8;'>未开售</span>"
        jqs_str = " &nbsp;|&nbsp; ".join(f"{k}:{fmt_dual_odds(v, (prev_d.get('jqs') or {}).get(k), (init_d.get('jqs') or {}).get(k))}" for k, v in sorted(jc["jqs"].items(), key=lambda x: x[1])[:4]) if jc["jqs"] else "<span style='color:#94a3b8;'>暂未获取</span>"
        bf_str = " &nbsp;|&nbsp; ".join(f"{k}:{fmt_dual_odds(v, (prev_d.get('bf') or {}).get(k), (init_d.get('bf') or {}).get(k))}" for k, v in it["bf_top"][:5]) if it["bf_top"] else "<span style='color:#94a3b8;'>暂未获取</span>"

        raw_odds_pairs = [("竞彩胜平负", had_html), ("竞彩让球", hhad_html)]
        if it["euro_html"]:
            raw_odds_pairs.append(("欧赔参考", f"<span style='color:#0369a1;'>{it['euro_html']}</span>"))
        if pf_html := fmt_pin_factor_html(jc.get("pin_factor")):
            pf_label = "平博价格锚" if (jc["pin_factor"].get("source") or "平博") == "平博" else "价格锚参考"
            raw_odds_pairs.append((pf_label, pf_html))
        if jc["ns_euro"]:
            raw_odds_pairs.append(("捷报欧赔", f"<span style='color:#0f766e;font-weight:600;'>{jc['ns_euro']}</span>"))
        if jc["ns_asian"]:
            raw_odds_pairs.append(("捷报亚指", f"<span style='color:#7e22ce;font-weight:600;'>{jc['ns_asian']}</span>"))
        if isinstance(jc.get("ah_500"), dict) and jc["ah_500"].get("display"):
            ah_html = f"<span style='color:#7c3aed;font-weight:600;'>{html_lib.escape(jc['ah_500']['display'])}</span>"
            if jc["ah_500"].get("consensus_text"):
                ah_html += f"<br/><span style='color:#64748b;font-size:11px;'>{html_lib.escape(jc['ah_500']['consensus_text'])}</span>"
            raw_odds_pairs.append(("500亚盘", ah_html))
        if isinstance(jc.get("ouzhi_500"), dict) and jc["ouzhi_500"].get("summary"):
            oz_html = f"<span style='color:#0369a1;font-weight:600;'>{html_lib.escape(jc['ouzhi_500']['summary'])}</span>"
            if isinstance(jc.get("euro_ah_500"), dict) and jc["euro_ah_500"].get("status") != "欧亚吻合":
                oz_html += f"<br/><span style='color:#b91c1c;font-weight:700;font-size:11px;'>⚠ {html_lib.escape(jc['euro_ah_500'].get('summary', ''))}</span>"
            raw_odds_pairs.append(("500欧指", oz_html))
        elif isinstance(jc.get("euro_ah_500"), dict) and jc["euro_ah_500"].get("status") != "欧亚吻合":
            raw_odds_pairs.append(("欧亚核验", f"<span style='color:#b91c1c;font-weight:700;font-size:11px;'>⚠ {html_lib.escape(jc['euro_ah_500'].get('summary', ''))}</span>"))
        if isinstance(jc.get("ou_500"), dict) and jc["ou_500"].get("display"):
            ou_html = f"<span style='color:#7c3aed;font-weight:600;'>{html_lib.escape(jc['ou_500']['display'])}</span>"
            if jc["ou_500"].get("consensus_text"):
                ou_html += f"<br/><span style='color:#64748b;font-size:11px;'>{html_lib.escape(jc['ou_500']['consensus_text'])}</span>"
            raw_odds_pairs.append(("500大小", ou_html))
        if isinstance(jc.get("shuju_500"), dict) and jc["shuju_500"].get("summary"):
            raw_odds_pairs.append(("500基本面", f"<span style='color:#475569;font-size:11.5px;'>{html_lib.escape(jc['shuju_500']['summary'])}</span>"))
        if jc.get("asian_lean") and jc["asian_lean"].get("label"):
            al = jc["asian_lean"]
            al_c = "#15803d" if al["lean"] == "上盘" else ("#b91c1c" if al["lean"] == "下盘" else "#475569")
            raw_odds_pairs.append(("亚指倾向", f"<strong style='color:{al_c};'>{al['label']}</strong><br/><span style='color:#64748b;font-size:11px;'>({al['detail']})</span>"))
        if kv_html := fmt_kelly_var_html(jc.get("kelly_var")):
            raw_odds_pairs.append(("凯利方差", kv_html))
        if bf_html := fmt_betfair_html(jc.get("bf_back"), jc.get("bf_lay")):
            raw_odds_pairs.append(("必发买卖", bf_html))
        if not jc.get("bfindex") and (arb_html := fmt_arbworld_html(jc.get("bf_arb"))):
            raw_odds_pairs.append(("必发资金流", arb_html))
        if jc["asian"]:
            raw_odds_pairs.append(("国际亚指", f"<span style='color:#0369a1;font-weight:600;'>{jc['asian']}</span>"))
        if isinstance(jc.get("pin_ou"), dict) and jc["pin_ou"].get("over") and jc["pin_ou"].get("under"):
            ou = jc["pin_ou"]
            raw_odds_pairs.append(("平博大小", f"<span style='color:#0369a1;font-weight:600;'>大{ou['line']:g} {float(ou['over']):.2f} | 小 {float(ou['under']):.2f}</span>"))
        if isinstance(it.get("kalshi"), dict) and (it["kalshi"].get("by_side") or {}):
            ks = it["kalshi"]["by_side"]
            k_probs = " / ".join(f"{(ks.get(s) or {}).get('prob', '-')}" + ("%" if ks.get(s) else "") for s in ("home", "draw", "away"))
            k_vol = sum((ks.get(s) or {}).get("vol") or 0 for s in ("home", "draw", "away"))
            k_oi = sum((ks.get(s) or {}).get("open_interest") or 0 for s in ("home", "draw", "away"))
            k_flow_bits = []
            for s, lbl in (("home", "主"), ("draw", "平"), ("away", "客")):
                tf = (ks.get(s) or {}).get("trade_flow")
                if isinstance(tf, dict) and tf.get("trade_count", 0) > 0:
                    ok_tag = "稳" if tf.get("direction_preserved") else "集中"
                    k_flow_bits.append(f"{lbl}{tf['net_active_contracts']:+.0f}({ok_tag})")
            flow_str = f" · 30m净主动 {' '.join(k_flow_bits)}" if k_flow_bits else ""
            raw_odds_pairs.append(("Kalshi盘口", f"<span style='color:#0369a1;font-weight:600;'>{k_probs}</span> <span style='color:#64748b;font-size:11px;'>(量{k_vol:,.0f} · OI {k_oi:,.0f}{flow_str})</span>"))
            k_tot = it["kalshi"].get("totals") or {}
            k_btts = it["kalshi"].get("btts")
            tb_parts = []
            for ln in ("1.5", "2.5", "3.5"):
                if isinstance(k_tot.get(ln), dict):
                    tv = k_tot[ln]
                    tb_parts.append(f"大{ln} {tv['prob']}%<span style='color:#64748b;font-size:11px;'>(量{tv['vol']:,.0f})</span>")
            if isinstance(k_btts, dict) and k_btts.get("prob") is not None:
                tb_parts.append(f"双方进球 {k_btts['prob']}%<span style='color:#64748b;font-size:11px;'>(量{k_btts['vol']:,.0f})</span>")
            if tb_parts:
                raw_odds_pairs.append(("Kalshi大小/进球", f"<span style='color:#0f766e;font-weight:600;'>{' | '.join(tb_parts)}</span>"))
            k_sp_active = [
                sp for sp in (it["kalshi"].get("spreads") or [])
                if (sp.get("vol") or 0) > 0
            ]
            if k_sp_active:
                sp_parts = [
                    f"{'主' if sp.get('side') == 'home' else '客'}-{sp.get('line')} {sp.get('prob')}%<span style='color:#64748b;font-size:11px;'>(量{sp['vol']:,.0f})</span>"
                    for sp in sorted(k_sp_active, key=lambda x: x.get("vol") or 0, reverse=True)[:3]
                ]
                raw_odds_pairs.append(("Kalshi让球", f"<span style='color:#7c3aed;font-weight:600;'>{' | '.join(sp_parts)}</span>"))
        raw_odds_pairs.append(("热门总进球", jqs_str))
        raw_odds_pairs.append(("比分Top5", bf_str))
        odds_rows = [kv_row(lbl, val, i) for i, (lbl, val) in enumerate(raw_odds_pairs)]

        # 顶部 3 卡核心速览条（价格锚EV / 亚指倾向 / 资金面主信号），0.5秒扫完核心重点
        pf_d = jc.get("pin_factor")
        if pf_d and pf_d.get("pin_probs"):
            pp = pf_d["pin_probs"]
            top_p_i = max(range(3), key=lambda i: pp[i])
            k1_main = f"{['主胜','平局','客胜'][top_p_i]} {pp[top_p_i]:.1f}%"
            if pf_d.get("jc_evs"):
                evs = pf_d["jc_evs"]
                best_ev_i = max(range(3), key=lambda i: evs[i])
                ev_v = evs[best_ev_i]
                ev_c = "#15803d" if ev_v > 0 else ("#dc2626" if ev_v < -12 else "#475569")
                k1_sub = f"最优EV {['主','平','客'][best_ev_i]} <strong style='color:{ev_c};'>{ev_v:+.1f}%</strong>"
            else:
                k1_sub = f"锚源：{pf_d.get('source', '平博')}"
        else:
            k1_main, k1_sub = "暂缺价格锚", "等待欧亚开盘"

        al_d = jc.get("asian_lean") or {}
        if al_d.get("label"):
            al_c = "#15803d" if al_d.get("lean") == "上盘" else ("#b91c1c" if al_d.get("lean") == "下盘" else "#475569")
            k2_main = f"<span style='color:{al_c};'>{al_d['label']}</span>"
            k2_sub = al_d.get("detail", "")
        else:
            k2_main, k2_sub = "盘口平稳/暂缺", jc.get("asian") or "无显著亚指异动"

        bfi_d = jc.get("bfindex")
        if bfi_d and bfi_d.get("sides"):
            top_s = max(bfi_d["sides"], key=lambda s: s["vol"])
            pnl_s = top_s.get("pnl")
            pnl_c = "#dc2626" if (pnl_s is not None and pnl_s < 0) else "#15803d"
            k3_main = f"必发 {_fmt_vol_cn(bfi_d['total_vol'])}"
            k3_sub = f"最热{top_s['key']} {top_s['prop']} · 盈亏 <strong style='color:{pnl_c};'>{pnl_s:+.1f}</strong>" if pnl_s is not None else f"最热{top_s['key']} {top_s['prop']}"
        elif pm and pm.get("1x2"):
            tk = max(pm["1x2"], key=lambda x: pm["1x2"][x]["prob"])
            tv = pm["1x2"][tk]
            oc = "#15803d" if (tv["obi"] or 0) >= 0.1 else ("#dc2626" if (tv["obi"] or 0) <= -0.1 else "#475569")
            k3_main = f"PM {_fmt_vol_cn(pm['total_vol'])}"
            k3_sub = f"{tk[:8]} {tv['prob']}% · OBI <strong style='color:{oc};'>{format(tv['obi'], '+.2f') if tv['obi'] is not None else '缺失'}</strong>"
            if not market.pm_effective(tv):
                k3_sub = "成交或报价未达门槛，仅观察"
        else:
            k3_main, k3_sub = "资金面观察中", "等待必发/PM放量"

        observed = (it.get("quant") or {}).get("exchange_observation", {}).get("exposure") or {}
        if observed.get("ratios"):
            ratios = " / ".join(f"{market.LABELS[k]}{v:+.1%}" for k, v in observed["ratios"].items())
            k3_sub += f"<br/>模拟盈亏比（{observed['source']}，仅观察）{ratios}"
        kpi_strip_html = (
            '<table role="presentation" style="width:100%;table-layout:fixed;border-collapse:collapse;margin-bottom:7px;">'
            + _mail_metric("数据质量", quality_line(it), "")
            + _mail_metric("价格锚公允概率", k1_main, _mail_panel(k1_sub))
            + _mail_metric("机构亚指倾向", _mail_panel(k2_main), k2_sub)
            + _mail_metric("资金面主信号", k3_main, _mail_panel(k3_sub))
            + '</table>'
        )

        badges = []
        for tg in it["signal_tags"]:
            if tg.startswith("[冷"):
                badges.append(_mail_badge(tg, "#fb7185"))
            else:
                badges.append(_mail_badge(tg, "#34d399"))
        if jc.get("pin_factor") and jc["pin_factor"].get("tags"):
            for ptg in jc["pin_factor"]["tags"]:
                if "★" in ptg:
                    badges.append(_mail_badge(ptg, "#34d399"))
                elif "⚡" in ptg:
                    badges.append(_mail_badge(ptg))
        if jc.get("jc_official") or jc.get("jc_official_hhad") or jc.get("had") or jc.get("hhad"):
            badges.append(_mail_badge("竞彩"))
        if jc["ns_euro"] or jc["ns_asian"]:
            badges.append(_mail_badge("捷报"))
        if jc.get("bfindex"):
            badges.append(_mail_badge("BFindex必发"))
        elif it["bf500_html"] or jc.get("bf_arb"):
            badges.append(_mail_badge("必发"))
        if pm:
            badges.append(_mail_badge("PM"))

        quick_links = ""

        pm_html = ""
        if pm:
            prev_pm = prev_d.get("pm") or {}
            pm_inner = []
            if pm["1x2"]:
                prev_1x2 = prev_pm.get("1x2") if isinstance(prev_pm.get("1x2"), dict) else {}
                rows = []
                for r_i, (dn, dv) in enumerate(pm["1x2"].items()):
                    r_bg = "#ffffff" if r_i % 2 == 0 else "#f8fafc"
                    px = dv.get("price", round(dv["prob"] / 100.0, 3))
                    bb, ba = dv.get("best_bid"), dv.get("best_ask")
                    px_sub = f"${px:.3f}" + (f" (买{bb:.2f}/卖{ba:.2f})" if (bb is not None and ba is not None) else "")
                    if not market.pm_effective(dv):
                        px_sub += " · 仅观察"
                    rows.append(
                        f"<tr style='background:{r_bg};'><td style='padding:7px 10px;border-bottom:1px solid #e2e8f0;font-weight:700;color:#0f172a;'>{dn}</td>"
                        f"<td style='padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:center;'>{fmt_num_diff(dv['prob'], prev_1x2.get(dn, {}).get('prob') if isinstance(prev_1x2.get(dn), dict) else None, '%', 1)}<div style='font-size:11px;color:#64748b;'>{px_sub}</div></td>"
                        f"<td style='padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:right;font-weight:600;'>${fmt_num_diff(dv['vol'], prev_1x2.get(dn, {}).get('vol') if isinstance(prev_1x2.get(dn), dict) else None, '', 0)}</td>"
                        f"<td style='padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:right;'>${fmt_num_diff(dv['bid'], prev_1x2.get(dn, {}).get('bid') if isinstance(prev_1x2.get(dn), dict) else None, '', 0)}</td>"
                        f"<td style='padding:7px 10px;border-bottom:1px solid #e2e8f0;text-align:right;color:{'#15803d' if (dv['obi'] or 0)>=0.1 else ('#dc2626' if (dv['obi'] or 0)<=-0.1 else '#64748b')};font-weight:700;'>{fmt_num_diff(dv['obi'], prev_1x2.get(dn, {}).get('obi') if isinstance(prev_1x2.get(dn), dict) else None, '', 2)}</td></tr>"
                    )
                pm_inner.append(f"<table style='width:100%;border-collapse:collapse;font-size:13px;background:#ffffff;'><tr style='background:#f0f9ff;color:#0369a1;font-size:12px;'><th style='padding:7px 10px;text-align:left;border-bottom:1px solid #bae6fd;'>胜平负方向</th><th style='padding:7px 10px;text-align:center;border-bottom:1px solid #bae6fd;'>支持率 / 价格</th><th style='padding:7px 10px;text-align:right;border-bottom:1px solid #bae6fd;'>成交额</th><th style='padding:7px 10px;text-align:right;border-bottom:1px solid #bae6fd;'>买盘深度</th><th style='padding:7px 10px;text-align:right;border-bottom:1px solid #bae6fd;'>OBI</th></tr>{''.join(rows)}</table>")
            if pm["spreads"]:
                prev_sp = prev_pm.get("spreads", {})
                active_sp = sorted(pm["spreads"].items(), key=lambda x: (x[1].get("vol", 0), x[1].get("prob", 0)), reverse=True)[:4]
                if active_sp:
                    sp_lines = []
                    for k, v in active_sp:
                        opp_p = v.get("opp_prob", round(100.0 - v["prob"], 1))
                        lv = v.get("line")
                        if lv is None:
                            lm = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", k)
                            lv = float(lm.group(1)) if lm else None
                        if lv is not None and lv < 0:
                            side_txt = f"让球 {fmt_num_diff(v['prob'], prev_sp.get(k, {}).get('prob') if isinstance(prev_sp.get(k), dict) else None, '%', 1)} / 对手受让({-lv:+g}) <strong>{opp_p:.1f}%</strong>"
                        elif lv is not None and lv > 0:
                            side_txt = f"受让 {fmt_num_diff(v['prob'], prev_sp.get(k, {}).get('prob') if isinstance(prev_sp.get(k), dict) else None, '%', 1)} / 对手让球({-lv:+g}) <strong>{opp_p:.1f}%</strong>"
                        else:
                            side_txt = f"支持率 {fmt_num_diff(v['prob'], prev_sp.get(k, {}).get('prob') if isinstance(prev_sp.get(k), dict) else None, '%', 1)} / 对手 <strong>{opp_p:.1f}%</strong>"
                        sp_lines.append(f"<div style='margin-bottom:3px;'>• <strong>{k}</strong>：{side_txt} &nbsp;|&nbsp; 成交 <strong>${v['vol']:,.0f}</strong></div>")
                    pm_inner.append(f"<div style='background:#f5f3ff;border-top:1px solid #ddd6fe;padding:8px 12px;font-size:12.5px;line-height:1.75;color:#3b0764;'><div style='font-weight:700;color:#6d28d9;margin-bottom:3px;'>📌 让球与受让球支持率（≤{MAX_SPREAD_LINE:g}球）</div>{''.join(sp_lines)}</div>")
            if pm["totals"]:
                tot_items = [f"<span style='display:inline-block;margin:2px 6px 2px 0;'><span style='background:#dcfce7;color:#15803d;font-weight:700;padding:1px 6px;border-radius:4px;'>{k}</span> <strong style='color:#166534;'>${v['vol']:,.0f}</strong> <span style='color:#15803d;'>(大<strong>{v.get('over_prob', v.get('prob', 0.0)):.1f}%</strong>/小<strong>{v.get('under_prob', round(100.0-v.get('over_prob', v.get('prob', 0.0)),1)):.1f}%</strong>)</span></span>" for k, v in sorted(pm["totals"].items(), key=parse_total_sort_key)[:6]]
                pm_inner.append(f"<div style='background:#f0fdf4;border-top:1px solid #bbf7d0;padding:8px 12px;font-size:12.5px;line-height:1.85;color:#14532d;'><strong style='color:#15803d;'>⚽ PM大小球：</strong>{''.join(tot_items)}</div>")
            if pm.get("btts"):
                bt = pm["btts"]
                pm_inner.append(f"<div style='background:#f7f6f3;border-top:1px solid #e9e7e4;padding:7px 12px;font-size:12.5px;line-height:1.7;color:#37352f;'><strong style='color:#2b7a4b;'>🤝 PM双方进球(BTTS)：</strong>是 <strong>{bt['yes_prob']:.1f}%</strong> / 否 <strong>{bt['no_prob']:.1f}%</strong> &nbsp;|&nbsp; 成交 <strong>${bt['vol']:,.0f}</strong></div>")
            if pm["scores"]:
                prev_sc = prev_pm.get("scores", {})
                sc_by_prob = sorted([(s, v) for s, v in pm["scores"].items() if s != "其它比分"], key=lambda x: (x[1]["prob"], x[1]["vol"]), reverse=True)[:4]
                sc_by_vol = sorted(pm["scores"].items(), key=lambda x: (x[1]["vol"], x[1]["prob"]), reverse=True)[:4]
                sc_merged, sc_seen = [], set()
                for s, v in sc_by_prob + sc_by_vol:
                    if s not in sc_seen:
                        sc_seen.add(s)
                        sc_merged.append((s, v))
                sc_items = [f"<span style='display:inline-block;margin:2px 8px 2px 0;'><span style='background:#ffe4e6;color:#be123c;font-weight:700;padding:1px 6px;border-radius:4px;'>{s}</span> <strong style='color:#9f1239;'>{fmt_num_diff(v['prob'], prev_sc.get(s, {}).get('prob') if isinstance(prev_sc.get(s), dict) else None, '%', 1)}</strong><span style='color:#881337;'>(${fmt_num_diff(v['vol'], prev_sc.get(s, {}).get('vol') if isinstance(prev_sc.get(s), dict) else None, '', 0)})</span></span>" for s, v in sc_merged[:6]]
                pm_inner.append(f"<div style='background:#fff1f2;border-top:1px solid #fecdd3;padding:8px 12px;font-size:12.5px;line-height:1.85;'><strong style='color:#be123c;'>🎯 PM比分支持率与买量：</strong>{''.join(sc_items)}</div>")
            pm_html = f"""
            <div style="border:1px solid #7dd3fc;border-radius:10px;overflow:hidden;margin:12px 0;font-size:13px;">
              <div style="background:#e0f2fe;padding:8px 12px;font-weight:700;color:#0c4a6e;border-bottom:1px solid #7dd3fc;">
                💎 Polymarket 全玩法资金面 <span style="font-weight:500;color:#0369a1;font-size:12px;margin-left:6px;">总成交 ${fmt_num_diff(pm['total_vol'], prev_pm.get('total_vol'), '', 0)}</span>
              </div>
              {''.join(pm_inner)}
            </div>"""

        raw_ai = ai_map.get(jc["key"]) or build_clear_rule_analysis(it)
        if jc["key"] in ai_map:
            locked = audit.SIDES.get(it.get("decision", {}).get("primary_1x2"), "未判定")
            raw_ai = f"【胜平负记录】{locked}\n" + raw_ai
        ai_lines = [ln.strip() for ln in str(raw_ai).split("\n") if ln.strip()]
        ai_paras = []
        for ln in ai_lines:
            styled = re.sub(
                r"(【[^】]+】)",
                r"<strong style='color:#1b7ea8;'>\1</strong>",
                html_lib.escape(ln),
            )
            ai_paras.append(f"<div style='margin-bottom:6px;'>{styled}</div>")
        ai_html = "".join(ai_paras)
        evo_html = _build_ai_evolution_html(it.get("ai_history") or [], jc, pm, it.get("anchor_changes", ""))

        level = it.get("alert_level") or ("异动预警" if it["anomalies"] else "")
        if it["transition"]:
            level = it["transition"]+" · "+level if level else it["transition"]
        is_hot = it.get("alert_level") in ("值得关注","重大异动")
        tone = {"值得关注":"#b4690e","重大异动":"#c43c3c"}.get(it.get("alert_level"),"#1b7ea8")
        border_color = "#eb5757" if is_hot else "#2eaadc"
        phase_pill = _mail_badge("临场", "#2b7a4b") if jc.get("phase") == "临场" else _mail_badge("早盘", "#b4690e")
        lg_logo = jc.get("league_logo") or ""
        league_icon = f"<img src='{lg_logo}' alt='' width='18' height='18' style='vertical-align:middle;margin-right:4px;'/>" if lg_logo else ""
        league_pill = league_icon + html_lib.escape(jc["league"] or "")
        h_logo_img = (
            f"<img src='{jc['home_logo']}' alt='' width='24' height='24' style='width:24px;height:24px;object-fit:contain;vertical-align:-5px;margin-right:6px;'>"
            if jc.get("home_logo") else ""
        )
        a_logo_img = (
            f"<img src='{jc['away_logo']}' alt='' width='24' height='24' style='width:24px;height:24px;object-fit:contain;vertical-align:-5px;margin-left:6px;'>"
            if jc.get("away_logo") else ""
        )

        # Card layer order: 1(Header+KPI) -> 2(AI) -> 3(Odds) -> 8(Quant) -> 7(Window) -> 9(PM) -> 6(BFindex) -> 5(Cross) -> 4(JC dist)
        details = _mail_panel("".join([
            it.get("quant_html") or "",
            window_html(jc.get("bf_big_trades") or [], trade_now),
            pm_html,
            it["bf500_html"] or "",
            it["charts_html"] or "",
            it["cross_html"] or "",
            it["jc_dist_html"] or "",
        ]))
        cards.append(f"""
        <div style="background:#ffffff;color:#37352f;border:1px solid #e9e7e4;border-top:3px solid {border_color};border-radius:4px;margin:0 0 20px;">
          <div style="padding:10px 14px;background:#f7f6f3;border-bottom:1px solid #e9e7e4;line-height:1.45;">
            <div style="color:#6f6b63;font-size:12px;line-height:1.4;">
              <b style="color:#1b7ea8;">{jc['match_num']}</b>　{league_pill}　{jc['kickoff_str']}　{phase_pill}
            </div>
            <div style="font-size:17px;font-weight:600;color:#37352f;margin:3px 0;">
              {h_logo_img}{jc['home']} <span style="color:#6f6b63;font-size:13px;font-weight:400;">vs</span> {jc['away']}{a_logo_img}
            </div>
            <div>{_mail_badge(level, tone) if level else ""}{''.join(badges)}{quick_links}</div>
          </div>
          <div style="padding:4px 14px 14px;">
            {kpi_strip_html}
            <div style="max-width:708px;padding:10px 14px;background:#f7f6f3;border:1px solid #e9e7e4;border-left:3px solid #2eaadc;border-radius:4px;margin:10px 0 14px;font-size:14px;line-height:1.65;color:#37352f;">
              <div style="font-size:13px;font-weight:600;color:#1b7ea8;margin-bottom:6px;">AI 智能体深度研判</div>
              {_mail_panel(evo_html)}{ai_html}
            </div>
            <div style="font-size:13.5px;font-weight:600;color:#37352f;margin:12px 0 6px;">竞彩与欧亚盘口明细</div>
            <table style="width:100%;table-layout:fixed;border-collapse:collapse;font-size:13px;">
              {_mail_panel(''.join(odds_rows))}
            </table>
            {details}
          </div>
        </div>""")

    if items:
        no_pin = sum(not market.triple(it["jc"].get("euro_pin")) for it in items)
        missing_euro = [str(it["jc"].get("match_num","")) for it in items if not market.triple(it["jc"].get("euro"))]
        filled_500 = sum(it["jc"].get("euro_feed")=="500网欧赔参考" for it in items)
        both = sum(bool(market.triple(it["jc"].get("euro_pin")) and market.triple(it["jc"].get("euro"))) for it in items)
        odds_note += f" · 平博与综合欧赔同时有效{both}/{len(items)}场（报价不足60分钟，时间差不超过30分钟）"
        if extra_key:
            used_extra = sum(i["jc"].get("euro_feed")=="iSports 中位数" and bool(i["jc"].get("euro")) for i in items)
            odds_note += f" · iSports综合欧赔有效{used_extra}场"
        odds_note += f" · 500网欧赔仅参考{filled_500}场（无报价时间）" if filled_500 else " · 500网欧赔补充0场"
        odds_note += f" · 平博未达有效门槛{no_pin}场，综合欧赔未达有效门槛{len(missing_euro)}场"
        if missing_euro:
            odds_note += "（"+html_lib.escape("、".join(missing_euro))+"）"
    if bf_big_trades:
        trade_hits = sum(bool(it["jc"].get("bf_big_trades")) for it in items)
        bfindex_note += f" · 近1小时大单匹配{trade_hits}场"
    bf_parts = []
    if bfindex_note or bfindex_cnt > 0:
        bf_parts.append(f"{bfindex_note}（赛事表命中 {bfindex_cnt} 场）")
    bf_parts.append(f"{arb_note}（命中 {arb_matched_cnt} 场）")
    if bf500_cb.get("recovered") and not bf500_cb["tripped"]:
        bf_parts.append("500恢复检查通过，已取得有效数据")
    elif bf500_cb.get("empty_probe") and not bf500_cb["tripped"]:
        bf_parts.append("500页面可访问，尚无有效数据")
    if bf500_cb.get("probe"):
        bf_parts.append("500等待恢复检查")
    if bf500_cb["tripped"]:
        resume = datetime.fromtimestamp(bf500_cb["until"], BJ_TZ).strftime("%m/%d %H:%M")
        bf_parts.append(f"500暂停（{html_lib.escape(bf500_cb['reason'])}，{resume}后按需重试）")
    elif bf500_cnt > 0:
        bf_parts.append(f"500命中 {bf500_cnt} 场")
    if not bf500_cb["tripped"]:
        ah500_cnt = sum(bool(it["jc"].get("ah_500")) for it in items)
        oz500_cnt = sum(bool(it["jc"].get("ouzhi_500")) for it in items)
        ou500_cnt = sum(bool(it["jc"].get("ou_500")) for it in items)
        sj500_cnt = sum(bool(it["jc"].get("shuju_500")) for it in items)
        if ah500_cnt or oz500_cnt or ou500_cnt or sj500_cnt:
            bf_parts.append(f"500指数(亚{ah500_cnt}/欧{oz500_cnt}/大{ou500_cnt}/数{sj500_cnt})")
    bf_status = " / ".join(bf_parts)

    daily_cards = _update_daily_cards(prev_snap.get("_daily_cards"), biz_date, items, cards, now_str)
    save_snapshot({
        "_ai_cost_v67": cost_state,
        "_500_breaker": bf500_cb if bf500_cb["tripped"] or bf500_cb.get("probe") else {},
        "_updated_at": now_str,
        "_last_auto_run_ts": time.time() if (automatic_monitor() or send_report) else prev_snap.get("_last_auto_run_ts"),
        "_bf_window": trade_state,
        "_odds_cache": new_odds_cache,
        "_daily_cards": daily_cards,
        "matches": new_matches_snap,
    })
    active_keys = {it["jc"]["key"] for it in items}
    frozen_section_html, frozen_cnt = build_frozen_cards_section(daily_cards, active_keys, biz_date, time.time())

    if outside_window():
        return
    if send_report and validated_strategies:
        upsert_strategies_to_sheet(biz_date, validated_strategies)

    if generate_dashboard_html is not None:
        try:
            dash_path = generate_dashboard_html(
                items,
                ai_map,
                meta={
                    "now_str": now_str,
                    "target_wk": target_wk,
                    "ai_mode": ai_mode,
                    "bf_status": bf_status,
                    "odds_note": odds_note,
                    "ns_note": ns_note,
                },
            )
            print(f"[Dashboard] 金融终端网页已生成 -> {dash_path}")
        except Exception as e:
            print(f"[Dashboard] 生成异常(已忽略): {type(e).__name__}: {e}")

    if not send_report:
        if jc_err:
            raise RuntimeError(jc_err)
        print(f"仅采集完成，共 {len(items)} 场。未发送邮件，未写入 Google 表格。")
        return

    err_banner = f"<div style='background:#fef2f2;color:#b91c1c;padding:8px 12px;border-radius:6px;font-size:12px;margin-bottom:12px;'>⚠ {jc_err}</div>" if jc_err else ""
    empty_msg = (
        f"<div style='background:#fff;padding:16px;border-radius:8px;text-align:center;color:#64748b;margin-bottom:12px;'>今日【{target_wk}】期次比赛均已开赛，以下为当日赛前终版归档。</div>"
        if frozen_cnt
        else f"<div style='background:#fff;padding:20px;border-radius:8px;text-align:center;color:#64748b;'>今日【{target_wk}】期次比赛已全部开赛或暂未开售。</div>"
    )
    frozen_badge = f"　<span style='color:#94a3b8;font-size:14px;font-weight:500;'>已开赛归档 {frozen_cnt} 场</span>" if frozen_cnt else ""

    html = f"""
    <html><head><meta name="viewport" content="width=device-width,initial-scale=1.0">
    <meta name="color-scheme" content="light"></head>
    <body style="margin:0;background:#f7f6f3;color:#37352f;font-family:ui-sans-serif,-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
    <div style="background:#f7f6f3;color:#37352f;padding:16px 12px 48px;overflow-wrap:anywhere;word-wrap:break-word;font-size:14px;line-height:1.6;font-variant-numeric:tabular-nums;">
      <div style="max-width:780px;margin:0 auto;">
        <div style="padding:16px;margin-bottom:16px;background:#ffffff;border:1px solid #e9e7e4;border-radius:4px;">
          <div style="color:#1b7ea8;font-size:12px;font-weight:600;">绿茵风向标　/　{target_wk}赛前快照</div>
          <div style="font-size:22px;font-weight:600;color:#37352f;margin:6px 0;">未开赛 {len(items)} 场　<span style="color:#eb5757;">当前异动 {anomaly_cnt} 场</span>{frozen_badge}<div style="font-size:13px;color:#6f6b63;font-weight:400;">{change_summary}</div></div>
          <div style="color:#6f6b63;font-size:12px;">{now_str} 北京时间 · 上次推送 {prev_time}</div>
          <table role="presentation" style="width:100%;border-collapse:collapse;table-layout:fixed;margin-top:12px;text-align:center;background:#f7f6f3;border:1px solid #e9e7e4;border-radius:4px;font-size:12px;color:#6f6b63;">
            <tr>
              <td style="padding:8px 0;border-right:1px solid #e9e7e4;">欧亚指数<br><b style="color:#37352f;font-size:16px;">{euro_cnt} 场</b></td>
              <td style="padding:8px 0;border-right:1px solid #e9e7e4;">选号 / 必发<br><b style="color:#37352f;font-size:16px;">{jc_off_cnt} / {bf_any_cnt} 场</b></td>
              <td style="padding:8px 0;">Polymarket<br><b style="color:#37352f;font-size:16px;">{matched_cnt} 场</b></td>
            </tr>
          </table>
        </div>
        {_mail_panel(err_banner)}
        {build_source_panel_html(items, odds_note, ns_note, ns_matched_cnt, jc_rate_note, jc_off_cnt, had_count, hhad_count, bf_status, bf_any_cnt, bfindex_cnt, arb_matched_cnt, bf500_cnt, matched_cnt, pm_full, ai_mode)}
        {''.join(cards) if cards else _mail_panel(empty_msg)}
        {_mail_panel(frozen_section_html)}
        {_mail_panel(market_audit.appendix_html(items, eligible_items)) if cards else ""}
      </div>
    </div></body></html>"""

    subject = f"【绿茵风向标】{target_wk}赛事信号 ({now_bj.strftime('%m-%d %H:%M')} | {change_summary})"
    email_html, inline_imgs = _embed_email_logos_as_cid(html)
    if inline_imgs:
        msg = MIMEMultipart("related")
        msg.attach(MIMEText(email_html, "html", "utf-8"))
        for cid, img_bytes, subtype in inline_imgs:
            img_part = MIMEImage(img_bytes, _subtype=subtype)
            img_part.add_header("Content-ID", f"<{cid}>")
            img_part.add_header("Content-Disposition", "inline", filename=f"{cid.split('@')[0]}.{subtype}")
            msg.attach(img_part)
    else:
        msg = MIMEText(email_html, "html", "utf-8")
    msg["From"] = formataddr((str(Header("绿茵风向标", "utf-8")), SENDER_EMAIL))
    msg["To"], msg["Subject"] = RECEIVER_EMAIL, Header(subject, "utf-8")
    last_smtp_err = None
    for attempt in range(2):
        if outside_window():
            return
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
    print(f"发送成功 | 今日【{target_wk}】{len(items)} 场 | 选号盈亏 {jc_off_cnt} 场 | 捷报 {ns_matched_cnt} 场 | 必发(Arb {arb_matched_cnt}/500 {bf500_cnt}) | PM {matched_cnt} 场 | {ai_mode}")


def _embed_email_logos_as_cid(html: str) -> tuple[str, list[tuple[str, bytes, str]]]:
    """将邮件内 ESPN 外链队标/联赛标下载为 64x64 小图并转为 MIME CID 内嵌附件，彻底解决国内邮箱裂图。"""
    urls = list(dict.fromkeys(re.findall(r"src=['\"](https://a\.espncdn\.com/[^'\"]+)['\"]", html)))
    if not urls:
        return html, []

    inline_imgs: list[tuple[str, bytes, str]] = []
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0"})
    out_html = html

    for idx, url in enumerate(urls):
        img_bytes = None
        subtype = "png"
        # 优先通过 ESPN combiner 拉取 64x64 轻量化小图（~2-3KB），失败再回退原图
        fetch_cands = []
        m_path = re.match(r"https://a\.espncdn\.com(/i/.+)", url)
        if m_path:
            fetch_cands.append(f"https://a.espncdn.com/combiner/i?img={m_path.group(1)}&w=64&h=64")
        fetch_cands.append(url)

        for f_url in fetch_cands:
            try:
                r = sess.get(f_url, timeout=(3, 6))
                ctype = (r.headers.get("Content-Type") or "").lower()
                if r.status_code == 200 and r.content and len(r.content) <= 120_000 and ("image/" in ctype or r.content[:4] == b"\x89PNG"):
                    img_bytes = r.content
                    if "jpeg" in ctype or "jpg" in ctype:
                        subtype = "jpeg"
                    elif "webp" in ctype:
                        subtype = "webp"
                    else:
                        subtype = "png"
                    break
            except Exception:
                continue

        if img_bytes:
            cid = f"logo_{idx}@jcmon"
            out_html = out_html.replace(f"src='{url}'", f"src='cid:{cid}'").replace(f'src="{url}"', f'src="cid:{cid}"')
            inline_imgs.append((cid, img_bytes, subtype))
        else:
            # 下载失败时移除该 img 标签，避免邮箱显示难看的裂图框
            out_html = re.sub(rf"<img\b[^>]*src=['\"]{re.escape(url)}['\"][^>]*>", "", out_html)

    return out_html, inline_imgs


if __name__ == "__main__":
    main()
