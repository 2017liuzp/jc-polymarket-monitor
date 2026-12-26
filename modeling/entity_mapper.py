"""Unified league and team entity mapping across JC (CN), Understat, FotMob, ESPN, and Polymarket."""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable

_MONITOR_CN_ALIASES: dict[str, str] = {}
_MONITOR_TEAM_MAP: dict[str, str] = {}
_DAILY_LEAGUE_TO_ESPN: dict[str, str] = {}


def _get_monitor_maps() -> tuple[dict[str, str], dict[str, str]]:
    """Lazily read CN_TEAM_ALIASES/TEAM_NAME_MAP so circular imports at startup never cache empty dicts."""
    global _MONITOR_CN_ALIASES, _MONITOR_TEAM_MAP
    if _MONITOR_TEAM_MAP and _MONITOR_CN_ALIASES:
        return _MONITOR_CN_ALIASES, _MONITOR_TEAM_MAP
    mod = sys.modules.get("jc_polymarket_monitor")
    if mod is None:
        try:
            import jc_polymarket_monitor as mod
        except Exception:
            mod = None
    if mod is not None:
        aliases = getattr(mod, "CN_TEAM_ALIASES", None)
        tmap = getattr(mod, "TEAM_NAME_MAP", None)
        if isinstance(aliases, dict) and aliases:
            _MONITOR_CN_ALIASES = aliases
        if isinstance(tmap, dict) and tmap:
            _MONITOR_TEAM_MAP = tmap
    return _MONITOR_CN_ALIASES, _MONITOR_TEAM_MAP


def _get_daily_league_map() -> dict[str, str]:
    global _DAILY_LEAGUE_TO_ESPN
    if _DAILY_LEAGUE_TO_ESPN:
        return _DAILY_LEAGUE_TO_ESPN
    mod = sys.modules.get("daily_review")
    if mod is None:
        try:
            import daily_review as mod
        except Exception:
            mod = None
    if mod is not None:
        lmap = getattr(mod, "LEAGUE_TO_ESPN", None)
        if isinstance(lmap, dict) and lmap:
            _DAILY_LEAGUE_TO_ESPN = lmap
    return _DAILY_LEAGUE_TO_ESPN


@dataclass(frozen=True)
class LeagueInfo:
    code: str
    cn_name: str
    understat_slug: str | None = None
    fotmob_id: int | None = None
    espn_slug: str | None = None
    tier: int = 2  # 1 = Top 5 / Major UEFA, 2 = Secondary / Domestic


LEAGUE_REGISTRY: dict[str, LeagueInfo] = {
    "英超": LeagueInfo("EPL", "英超", "EPL", 47, "eng.1", tier=1),
    "西甲": LeagueInfo("LA_LIGA", "西甲", "La_liga", 87, "esp.1", tier=1),
    "德甲": LeagueInfo("BUNDESLIGA", "德甲", "Bundesliga", 54, "ger.1", tier=1),
    "意甲": LeagueInfo("SERIE_A", "意甲", "Serie_A", 55, "ita.1", tier=1),
    "法甲": LeagueInfo("LIGUE_1", "法甲", "Ligue_1", 53, "fra.1", tier=1),
    "欧冠": LeagueInfo("UCL", "欧冠", None, 42, "uefa.champions", tier=1),
    "欧联": LeagueInfo("UEL", "欧联", None, 73, "uefa.europa", tier=1),
    "欧罗巴": LeagueInfo("UEL", "欧联", None, 73, "uefa.europa", tier=1),
    "欧协联": LeagueInfo("UECL", "欧协联", None, 10216, "uefa.europa.conf", tier=2),
    "欧会杯": LeagueInfo("UECL", "欧协联", None, 10216, "uefa.europa.conf", tier=2),
    "英冠": LeagueInfo("CHAMPIONSHIP", "英冠", None, 48, "eng.2", tier=2),
    "西乙": LeagueInfo("LA_LIGA_2", "西乙", None, 140, "esp.2", tier=2),
    "德乙": LeagueInfo("BUNDESLIGA_2", "德乙", None, 146, "ger.2", tier=2),
    "意乙": LeagueInfo("SERIE_B", "意乙", None, 86, "ita.2", tier=2),
    "法乙": LeagueInfo("LIGUE_2", "法乙", None, 110, "fra.2", tier=2),
    "荷甲": LeagueInfo("EREDIVISIE", "荷甲", None, 57, "ned.1", tier=2),
    "荷乙": LeagueInfo("EERSTE_DIVISIE", "荷乙", None, 111, "ned.2", tier=2),
    "葡超": LeagueInfo("PRIMEIRA_LIGA", "葡超", None, 61, "por.1", tier=2),
    "苏超": LeagueInfo("SCOTTISH_PREM", "苏超", None, 64, "sco.1", tier=2),
    "土超": LeagueInfo("SUPER_LIG", "土超", None, 71, "tur.1", tier=2),
    "比甲": LeagueInfo("PRO_LEAGUE", "比甲", None, 40, "bel.1", tier=2),
    "挪超": LeagueInfo("ELITESERIEN", "挪超", None, 59, "nor.1", tier=2),
    "瑞超": LeagueInfo("ALLSVENSKAN", "瑞超", None, 67, "swe.1", tier=2),
    "日职": LeagueInfo("J1_LEAGUE", "日职", None, 223, "jpn.1", tier=2),
    "日职联": LeagueInfo("J1_LEAGUE", "日职", None, 223, "jpn.1", tier=2),
    "J联赛": LeagueInfo("J1_LEAGUE", "日职", None, 223, "jpn.1", tier=2),
    "日乙": LeagueInfo("J2_LEAGUE", "日乙", None, 224, "jpn.2", tier=2),
    "韩职": LeagueInfo("K_LEAGUE_1", "韩职", None, 9080, "kor.1", tier=2),
    "澳超": LeagueInfo("A_LEAGUE", "澳超", None, 113, "aus.1", tier=2),
    "美职": LeagueInfo("MLS", "美职", None, 130, "usa.1", tier=2),
    "美职联": LeagueInfo("MLS", "美职", None, 130, "usa.1", tier=2),
    "巴甲": LeagueInfo("BRASILEIRAO", "巴甲", None, 268, "bra.1", tier=2),
    "英联杯": LeagueInfo("EFL_CUP", "英联杯", None, None, "eng.league_cup", tier=2),
    "联赛杯": LeagueInfo("EFL_CUP", "英联杯", None, None, "eng.league_cup", tier=2),
    "足总杯": LeagueInfo("FA_CUP", "足总杯", None, None, "eng.fa", tier=2),
    "国王杯": LeagueInfo("COPA_DEL_REY", "国王杯", None, None, "esp.copa_del_rey", tier=2),
    "德国杯": LeagueInfo("DFB_POKAL", "德国杯", None, None, "ger.dfb_pokal", tier=2),
    "意杯": LeagueInfo("COPPA_ITALIA", "意杯", None, None, "ita.coppa_italia", tier=2),
    "意大利杯": LeagueInfo("COPPA_ITALIA", "意杯", None, None, "ita.coppa_italia", tier=2),
    "法国杯": LeagueInfo("COUPE_DE_FRANCE", "法国杯", None, None, "fra.coupe_de_france", tier=2),
}

_LATIN_TRANS = str.maketrans(
    {
        "ø": "o", "Ø": "o", "ł": "l", "Ł": "l",
        "đ": "d", "Đ": "d", "ß": "ss", "æ": "ae",
        "Æ": "ae", "œ": "oe", "Œ": "oe",
    }
)

_STOP_TOKENS = {
    "fc", "cf", "sc", "ac", "afc", "rc", "cd", "ud", "sd", "sv", "tsg",
    "vfb", "vfl", "fsv", "bsc", "rb", "as", "ogc", "olympique", "club",
    "de", "la", "le", "les", "st", "saint", "calcio", "sporting", "real",
    "fk", "bk", "if", "sk", "ik", "kv", "rsc", "krc", "ss", "us", "ssc",
}

# Canonical English aliases to bridge Understat / FotMob / Polymarket naming variations
EN_CANONICAL_ALIASES: dict[str, str] = {
    "1 fc nurnberg":"nurnberg", "1 fc nuernberg":"nurnberg", "fc nurnberg":"nurnberg",
    "vfl osnabruck":"osnabruck", "west brom":"west bromwich albion",
    "west bromwich":"west bromwich albion", "heracles almelo":"heracles",
    "ogc nice":"nice", "toulouse fc":"toulouse", "bv de graafschap":"de graafschap",
    "man city": "manchester city",
    "man utd": "manchester united",
    "man united": "manchester united",
    "spurs": "tottenham",
    "tottenham hotspur": "tottenham",
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "nottm forest": "nottingham forest",
    "nott m forest": "nottingham forest",
    "newcastle utd": "newcastle united",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "brighton": "brighton and hove albion",
    "brighton hove albion": "brighton and hove albion",
    "sheffield utd": "sheffield united",
    "leicester": "leicester city",
    "ipswich": "ipswich town",
    "leeds": "leeds united",
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "inter milan": "inter",
    "internazionale": "inter",
    "fc internazionale milano": "inter",
    "ac milan": "milan",
    "as roma": "roma",
    "ss lazio": "lazio",
    "hellas verona": "verona",
    "atletico": "atletico madrid",
    "atletico de madrid": "atletico madrid",
    "athletic bilbao": "athletic club",
    "real betis": "real betis",
    "betis": "real betis",
    "celta": "celta vigo",
    "celta de vigo": "celta vigo",
    "bayern": "bayern munich",
    "fc bayern munchen": "bayern munich",
    "bayern munchen": "bayern munich",
    "dortmund": "borussia dortmund",
    "bvb": "borussia dortmund",
    "gladbach": "borussia monchengladbach",
    "m gladbach": "borussia monchengladbach",
    "borussia m gladbach": "borussia monchengladbach",
    "leverkusen": "bayer leverkusen",
    "leipzig": "rasenballsport leipzig",
    "rb leipzig": "rasenballsport leipzig",
    "frankfurt": "eintracht frankfurt",
    "stuttgart": "vfb stuttgart",
    "freiburg": "sc freiburg",
    "mainz": "mainz 05",
    "st pauli": "fc st pauli",
    "hoffenheim": "tsg hoffenheim",
    "wolfsburg": "vfl wolfsburg",
    "werder": "werder bremen",
    "union berlin": "union berlin",
    "marseille": "olympique marseille",
    "lyon": "olympique lyonnais",
    "lille": "losc lille",
    "rennes": "stade rennais",
    "brest": "stade brestois",
    "reims": "stade de reims",
    "psv eindhoven": "psv",
    "az alkmaar": "az",
    "fc utrecht": "utrecht",
    "fc twente": "twente",
}

# Extended CN -> EN mappings layered on top of jc_polymarket_monitor.TEAM_NAME_MAP
CN_TO_EN_EXTRA: dict[str, str] = {
    "纽伦堡":"nurnberg", "奥斯纳":"osnabruck", "奥斯纳布吕克":"osnabruck",
    "西布罗姆":"west bromwich albion", "谢菲联":"sheffield united",
    "格拉夫":"de graafschap", "格拉夫夏普":"de graafschap", "赫拉克勒":"heracles",
    "阿森纳": "arsenal",
    "利物浦": "liverpool",
    "曼城": "manchester city",
    "曼联": "manchester united",
    "切尔西": "chelsea",
    "热刺": "tottenham",
    "托特纳姆热刺": "tottenham",
    "纽卡": "newcastle united",
    "纽卡斯尔": "newcastle united",
    "维拉": "aston villa",
    "阿斯顿维拉": "aston villa",
    "布莱顿": "brighton and hove albion",
    "西汉姆": "west ham united",
    "西汉姆联": "west ham united",
    "富勒姆": "fulham",
    "布伦特": "brentford",
    "布伦特福德": "brentford",
    "水晶宫": "crystal palace",
    "埃弗顿": "everton",
    "狼队": "wolverhampton wanderers",
    "伯恩茅斯": "bournemouth",
    "诺丁汉": "nottingham forest",
    "诺丁汉森林": "nottingham forest",
    "南安普顿": "southampton",
    "伊普斯维奇": "ipswich town",
    "莱斯特城": "leicester city",
    "莱斯特": "leicester city",
    "皇马": "real madrid",
    "皇家马德里": "real madrid",
    "巴萨": "barcelona",
    "巴塞罗那": "barcelona",
    "马竞": "atletico madrid",
    "马德里竞技": "atletico madrid",
    "毕尔巴鄂": "athletic club",
    "皇家社会": "real sociedad",
    "比利亚雷亚尔": "villarreal",
    "贝蒂斯": "real betis",
    "皇家贝蒂斯": "real betis",
    "塞维利亚": "sevilla",
    "瓦伦西亚": "valencia",
    "赫罗纳": "girona",
    "塞尔塔": "celta vigo",
    "奥萨苏纳": "osasuna",
    "马略卡": "mallorca",
    "赫塔费": "getafe",
    "巴列卡诺": "rayo vallecano",
    "阿拉维斯": "alaves",
    "西班牙人": "espanyol",
    "拜仁": "bayern munich",
    "拜仁慕尼黑": "bayern munich",
    "多特": "borussia dortmund",
    "多特蒙德": "borussia dortmund",
    "勒沃库森": "bayer leverkusen",
    "莱比锡": "rasenballsport leipzig",
    "莱红牛": "rasenballsport leipzig",
    "法兰克福": "eintracht frankfurt",
    "斯图加特": "vfb stuttgart",
    "弗赖堡": "sc freiburg",
    "门兴": "borussia monchengladbach",
    "美因茨": "mainz 05",
    "沃尔夫斯堡": "vfl wolfsburg",
    "不来梅": "werder bremen",
    "云达不来梅": "werder bremen",
    "奥格斯堡": "augsburg",
    "柏林联合": "union berlin",
    "霍芬海姆": "tsg hoffenheim",
    "海登海姆": "heidenheim",
    "圣保利": "fc st pauli",
    "国米": "inter",
    "国际米兰": "inter",
    "AC米兰": "milan",
    "米兰": "milan",
    "尤文": "juventus",
    "尤文图斯": "juventus",
    "那不勒斯": "napoli",
    "亚特兰大": "atalanta",
    "罗马": "roma",
    "拉齐奥": "lazio",
    "佛罗伦萨": "fiorentina",
    "博洛尼亚": "bologna",
    "都灵": "torino",
    "乌迪内斯": "udinese",
    "热那亚": "genoa",
    "卡利亚里": "cagliari",
    "帕尔马": "parma",
    "维罗纳": "verona",
    "莱切": "lecce",
    "科莫": "como",
    "恩波利": "empoli",
    "威尼斯": "venezia",
    "蒙扎": "monza",
    "巴黎": "paris saint germain",
    "巴黎圣曼": "paris saint germain",
    "巴黎圣日耳曼": "paris saint germain",
    "摩纳哥": "monaco",
    "马赛": "olympique marseille",
    "里尔": "losc lille",
    "里昂": "olympique lyonnais",
    "尼斯": "nice",
    "朗斯": "lens",
    "雷恩": "stade rennais",
    "布雷斯特": "stade brestois",
    "图卢兹": "toulouse",
    "斯特拉斯堡": "strasbourg",
    "兰斯": "stade de reims",
    "南特": "nantes",
    "欧塞尔": "auxerre",
    "昂热": "angers",
    "勒阿弗尔": "le havre",
    "蒙彼利埃": "montpellier",
    "圣埃蒂安": "saint etienne",
}


def strip_accents(text: str) -> str:
    s = str(text or "").translate(_LATIN_TRANS)
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    ).lower()


def normalize_en_key(name: str) -> str:
    """Normalize an English team name into a stable canonical lookup key."""
    cleaned = " ".join(re.sub(r"[^a-z0-9\s]", " ", strip_accents(name)).split())
    if not cleaned:
        return ""
    if cleaned in EN_CANONICAL_ALIASES:
        return EN_CANONICAL_ALIASES[cleaned]
    tokens = [t for t in cleaned.split() if t not in _STOP_TOKENS]
    reduced = " ".join(tokens) if tokens else cleaned
    return EN_CANONICAL_ALIASES.get(reduced, cleaned)


def resolve_league(league_name: str) -> LeagueInfo | None:
    """Resolve Chinese or English league name to a unified LeagueInfo object."""
    s = (league_name or "").strip()
    if not s:
        return None
    if s in LEAGUE_REGISTRY:
        return LEAGUE_REGISTRY[s]
    s_upper = s.upper()
    for info in LEAGUE_REGISTRY.values():
        if info.code == s_upper or (info.understat_slug and info.understat_slug.upper() == s_upper):
            return info
    for cn_key, info in LEAGUE_REGISTRY.items():
        if cn_key in s or s in cn_key:
            return info
    espn_slug = _get_daily_league_map().get(s)
    if espn_slug:
        return LeagueInfo(code=espn_slug.upper().replace(".", "_"), cn_name=s, espn_slug=espn_slug, tier=2)
    return None


def cn_to_en_key(team_name: str) -> str:
    """Translate a Chinese or English team name into a canonical English key."""
    raw = re.sub(r"\[[^\]]*\]|\([^)]*\)|（[^）]*）", "", str(team_name or "")).strip()
    if not raw:
        return ""
    # If already ASCII/English
    if re.fullmatch(r"[A-Za-z0-9\s\.\-'&/]+", raw):
        return normalize_en_key(raw)

    mon_aliases, mon_team_map = _get_monitor_maps()
    aliased = mon_aliases.get(raw, raw)
    for cand in (raw, aliased):
        if cand in CN_TO_EN_EXTRA:
            return normalize_en_key(CN_TO_EN_EXTRA[cand])
        if cand in mon_team_map:
            return normalize_en_key(mon_team_map[cand])

    # Substring fallback against CN maps (longest match first)
    merged = {**mon_team_map, **CN_TO_EN_EXTRA}
    for cn_key in sorted(merged.keys(), key=len, reverse=True):
        if len(cn_key) >= 2 and (cn_key in aliased or aliased in cn_key):
            return normalize_en_key(merged[cn_key])
    return normalize_en_key(raw)


def match_team_in_candidates(
    query_name: str,
    candidates: Iterable[str],
    min_ratio: float = 0.72,
) -> str | None:
    """Match a Chinese or English team name against a list of English candidate names."""
    q_key = cn_to_en_key(query_name)
    if not q_key:
        return None

    cand_list = list(candidates)
    if not cand_list:
        return None

    q_tokens = set(t for t in q_key.split() if t not in _STOP_TOKENS) or set(q_key.split())

    # 1. Exact canonical key match
    for c in cand_list:
        if normalize_en_key(c) == q_key:
            return c

    # 2. Substring / token-subset match
    best_sub = None
    best_sub_score = 0.0
    for c in cand_list:
        c_key = normalize_en_key(c)
        c_tokens = set(t for t in c_key.split() if t not in _STOP_TOKENS) or set(c_key.split())
        if q_key in c_key or c_key in q_key:
            score = min(len(q_key), len(c_key)) / max(len(q_key), len(c_key), 1)
            if score > best_sub_score:
                best_sub_score = score
                best_sub = c
        elif q_tokens and c_tokens and (q_tokens.issubset(c_tokens) or c_tokens.issubset(q_tokens)):
            score = len(q_tokens & c_tokens) / max(len(q_tokens | c_tokens), 1)
            if score > best_sub_score:
                best_sub_score = score
                best_sub = c
    if best_sub is not None and best_sub_score >= 0.45:
        return best_sub

    # 3. SequenceMatcher fuzzy fallback
    best_fuzzy = None
    best_ratio = 0.0
    for c in cand_list:
        r = SequenceMatcher(None, q_key, normalize_en_key(c)).ratio()
        if r > best_ratio:
            best_ratio = r
            best_fuzzy = c
    if best_fuzzy is not None and best_ratio >= min_ratio:
        return best_fuzzy
    return None


def strict_team_key(name):
    raw = str(name or "").strip()
    _, mon_team_map = _get_monitor_maps()
    return normalize_en_key(CN_TO_EN_EXTRA.get(raw) or mon_team_map.get(raw)
                            or (raw if raw.isascii() else ""))
