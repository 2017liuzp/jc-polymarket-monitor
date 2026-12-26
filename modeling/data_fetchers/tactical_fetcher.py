"""Free high-information-density tactical data fetchers (Understat + FotMob) with SQLite caching."""

from __future__ import annotations

import codecs
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from modeling.cache import ModelingCache
from modeling.entity_mapper import (
    LeagueInfo, strict_team_key,
    match_team_in_candidates,
    normalize_en_key,
    resolve_league,
)

HEADERS_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def infer_european_season(now: datetime | None = None) -> int:
    """Return the starting year of the current European football season (e.g. 2025 for 2025/26)."""
    dt = now or datetime.now(timezone.utc)
    return dt.year if dt.month >= 8 else dt.year - 1


def _extract_understat_json(html_text: str, var_name: str) -> Any | None:
    pattern = rf"var\s+{re.escape(var_name)}\s*=\s*JSON\.parse\('([^']+)'\)"
    m = re.search(pattern, html_text)
    if not m:
        return None
    raw_escaped = m.group(1)
    raw_str = codecs.decode(raw_escaped, "unicode_escape")
    raw_bytes = raw_str.encode("latin-1", errors="ignore")
    try:
        decoded = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        decoded = raw_str
    return json.loads(decoded)


def _safe_float(v: Any, default: float | None = None) -> float | None:
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _calc_ppda(ppda_obj: dict[str, Any] | None) -> float | None:
    if not isinstance(ppda_obj, dict):
        return None
    att = _safe_float(ppda_obj.get("att"))
    dfn = _safe_float(ppda_obj.get("def"))
    if att is None or dfn is None or dfn <= 0:
        return None
    return att / dfn


def _aggregate_understat_team_history(
    team_name: str,
    history: list[dict[str, Any]],
    league_code: str,
    season: int,
    recent_n: int = 10,
) -> dict[str, Any]:
    """Compute per-match tactical metrics (full season + recent form) from Understat team history."""
    n = len(history)
    if n == 0:
        return {
            "source": "understat",
            "league_code": league_code,
            "season": str(season),
            "team_key": normalize_en_key(team_name),
            "team_name": team_name,
            "matches_played": 0,
        }

    def _agg(slice_rows: list[dict[str, Any]]) -> dict[str, float | None]:
        k = len(slice_rows)
        if k == 0:
            return {}
        npxg_f = sum(_safe_float(x.get("npxG"), 0.0) or 0.0 for x in slice_rows) / k
        npxg_a = sum(_safe_float(x.get("npxGA"), 0.0) or 0.0 for x in slice_rows) / k
        xg_f = sum(_safe_float(x.get("xG"), 0.0) or 0.0 for x in slice_rows) / k
        xg_a = sum(_safe_float(x.get("xGA"), 0.0) or 0.0 for x in slice_rows) / k
        g_f = sum(_safe_float(x.get("scored"), 0.0) or 0.0 for x in slice_rows) / k
        g_a = sum(_safe_float(x.get("missed"), 0.0) or 0.0 for x in slice_rows) / k

        ppda_vals = [v for v in (_calc_ppda(x.get("ppda")) for x in slice_rows) if v is not None]
        ppda_alw_vals = [
            v for v in (_calc_ppda(x.get("ppda_allowed")) for x in slice_rows) if v is not None
        ]
        deep_f = sum(_safe_float(x.get("deep"), 0.0) or 0.0 for x in slice_rows)
        deep_a = sum(_safe_float(x.get("deep_allowed"), 0.0) or 0.0 for x in slice_rows)
        field_tilt = (deep_f / (deep_f + deep_a)) if (deep_f + deep_a) > 0 else None

        return {
            "npxg_for": round(npxg_f, 4),
            "npxg_against": round(npxg_a, 4),
            "xg_for": round(xg_f, 4),
            "xg_against": round(xg_a, 4),
            "goals_for": round(g_f, 4),
            "goals_against": round(g_a, 4),
            "ppda": round(sum(ppda_vals) / len(ppda_vals), 3) if ppda_vals else None,
            "ppda_allowed": (
                round(sum(ppda_alw_vals) / len(ppda_alw_vals), 3) if ppda_alw_vals else None
            ),
            "field_tilt": round(field_tilt, 4) if field_tilt is not None else None,
            "finishing_luck": round(g_f - npxg_f, 4),
            "gk_luck": round(npxg_a - g_a, 4),
        }

    season_agg = _agg(history)
    recent_agg = _agg(history[-recent_n:])

    return {
        "source": "understat",
        "league_code": league_code,
        "season": str(season),
        "team_key": normalize_en_key(team_name),
        "team_name": team_name,
        "matches_played": n,
        "npxg_for": season_agg.get("npxg_for"),
        "npxg_against": season_agg.get("npxg_against"),
        "xg_for": season_agg.get("xg_for"),
        "xg_against": season_agg.get("xg_against"),
        "goals_for": season_agg.get("goals_for"),
        "goals_against": season_agg.get("goals_against"),
        "psxg_against": None,
        "ppda": season_agg.get("ppda"),
        "ppda_allowed": season_agg.get("ppda_allowed"),
        "field_tilt": season_agg.get("field_tilt"),
        "finishing_luck": season_agg.get("finishing_luck"),
        "gk_luck": season_agg.get("gk_luck"),
        "raw": {
            "recent_n": min(n, recent_n),
            "recent": recent_agg,
        },
    }


def fetch_understat_league(
    league_info: LeagueInfo,
    season: int | None = None,
    cache: ModelingCache | None = None,
    timeout: int = 15,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Fetch team tactical metrics and match-level xG history from Understat for a Top-5 league.
    Returns (team_stats_rows, match_history_rows).
    """
    if not league_info.understat_slug:
        return [], []

    target_season = season or infer_european_season()
    # Try Understat XHR JSON API first, then legacy inline HTML JSON.parse, for target_season and target_season - 1
    teams_data: dict[str, Any] | None = None
    dates_data: list[dict[str, Any]] | None = None
    used_season = target_season
    for cand_season in (target_season, target_season - 1):
        api_url = f"https://understat.com/getLeagueData/{league_info.understat_slug}/{cand_season}"
        xhr_headers = {
            **HEADERS_BROWSER,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"https://understat.com/league/{league_info.understat_slug}/{cand_season}",
        }
        try:
            resp = requests.get(api_url, headers=xhr_headers, timeout=timeout)
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and payload.get("teams"):
                    teams_data = payload["teams"]
                    dates_data = payload.get("dates") or []
                    used_season = cand_season
                    break
        except (requests.RequestException, ValueError):
            pass

        url = f"https://understat.com/league/{league_info.understat_slug}/{cand_season}"
        try:
            resp = requests.get(url, headers=HEADERS_BROWSER, timeout=timeout)
            if resp.status_code == 200 and "teamsData" in resp.text:
                teams_data = _extract_understat_json(resp.text, "teamsData") or {}
                dates_data = _extract_understat_json(resp.text, "datesData") or []
                if teams_data:
                    used_season = cand_season
                    break
        except (requests.RequestException, ValueError):
            continue

    if not teams_data:
        return [], []
    dates_data = dates_data or []

    team_rows: list[dict[str, Any]] = []
    for _tid, t_obj in teams_data.items():
        title = t_obj.get("title") or ""
        history = t_obj.get("history") or []
        if not title:
            continue
        team_rows.append(
            _aggregate_understat_team_history(
                team_name=title,
                history=history,
                league_code=league_info.code,
                season=used_season,
            )
        )

    match_rows: list[dict[str, Any]] = []
    for m in dates_data:
        if not m.get("isResult"):
            continue
        h_name = (m.get("h") or {}).get("title") or ""
        a_name = (m.get("a") or {}).get("title") or ""
        if not h_name or not a_name:
            continue
        goals = m.get("goals") or {}
        xg = m.get("xG") or {}
        match_rows.append(
            {
                "source": "understat",
                "league_code": league_info.code,
                "season": str(used_season),
                "match_id": str(m.get("id") or f"{m.get('datetime')}_{h_name}_{a_name}"),
                "match_date": str(m.get("datetime") or "")[:10],
                "home_team": h_name,
                "away_team": a_name,
                "home_key": normalize_en_key(h_name),
                "away_key": normalize_en_key(a_name),
                "home_goals": int(goals["h"]) if goals.get("h") is not None else None,
                "away_goals": int(goals["a"]) if goals.get("a") is not None else None,
                "home_xg": _safe_float(xg.get("h")),
                "away_xg": _safe_float(xg.get("a")),
                "home_npxg": None,
                "away_npxg": None,
                "home_ppda": None,
                "away_ppda": None,
            }
        )

    if cache is not None:
        if team_rows:
            cache.upsert_team_stats(team_rows)
        if match_rows:
            cache.upsert_match_history(match_rows)

    return team_rows, match_rows


def fetch_fotmob_league(
    league_info: LeagueInfo,
    cache: ModelingCache | None = None,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """
    Fetch team standings and xG table (when available) from FotMob public JSON API.
    Acts as primary source for secondary leagues (Championship, Eredivisie, J1, etc.)
    and fallback for Top-5 leagues.
    """
    if not league_info.fotmob_id:
        return []

    url = f"https://www.fotmob.com/api/leagues?id={league_info.fotmob_id}"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=timeout)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except (requests.RequestException, ValueError):
        return []

    season_str = str((data.get("details") or {}).get("selectedSeason") or infer_european_season())
    table_blocks = data.get("table") or []
    all_rows = []
    xg_map: dict[str, dict[str, float | None]] = {}

    for block in table_blocks:
        t_data = (block.get("data") or {}).get("table") or {}
        if isinstance(t_data.get("all"), list) and not all_rows:
            all_rows = t_data["all"]
        if isinstance(t_data.get("xg"), list):
            for x in t_data["xg"]:
                t_name = x.get("name") or x.get("shortName") or ""
                if t_name:
                    xg_map[normalize_en_key(t_name)] = {
                        "xg_for_tot": _safe_float(x.get("xg")),
                        "xg_against_tot": _safe_float(x.get("xgConceded")),
                    }

    team_rows: list[dict[str, Any]] = []
    for row in all_rows:
        t_name = row.get("name") or row.get("shortName") or ""
        played = int(row.get("played") or 0)
        if not t_name or played <= 0:
            continue
        t_key = normalize_en_key(t_name)
        scores_str = str(row.get("scoresStr") or "")
        gf = ga = None
        if "-" in scores_str:
            parts = scores_str.split("-", 1)
            gf_tot = _safe_float(parts[0])
            ga_tot = _safe_float(parts[1])
            if gf_tot is not None and ga_tot is not None:
                gf = round(gf_tot / played, 4)
                ga = round(ga_tot / played, 4)

        xg_info = xg_map.get(t_key, {})
        xg_f = round(xg_info["xg_for_tot"] / played, 4) if xg_info.get("xg_for_tot") is not None else None
        xg_a = round(xg_info["xg_against_tot"] / played, 4) if xg_info.get("xg_against_tot") is not None else None

        team_rows.append(
            {
                "source": "fotmob",
                "league_code": league_info.code,
                "season": season_str,
                "team_key": t_key,
                "team_name": t_name,
                "matches_played": played,
                "npxg_for": xg_f,  # Proxy when npxG isn't separated in FotMob summary
                "npxg_against": xg_a,
                "xg_for": xg_f,
                "xg_against": xg_a,
                "goals_for": gf,
                "goals_against": ga,
                "psxg_against": None,
                "ppda": None,
                "ppda_allowed": None,
                "field_tilt": None,
                "finishing_luck": round(gf - xg_f, 4) if (gf is not None and xg_f is not None) else None,
                "gk_luck": round(xg_a - ga, 4) if (ga is not None and xg_a is not None) else None,
                "raw": {"pts": row.get("pts"), "idx": row.get("idx")},
            }
        )

    if cache is not None and team_rows:
        cache.upsert_team_stats(team_rows)
    return team_rows


def fetch_espn_league_stats(
    league_info: LeagueInfo,
    cache: ModelingCache | None = None,
    timeout: int = 12,
) -> list[dict[str, Any]]:
    """
    Fetch team attacking/defensive stats (goals for/against, PPG, Pythagorean luck)
    from ESPN public standings API. Ultra-reliable, zero anti-bot, covers 30+ leagues including UCL/UEL.
    """
    if not league_info.espn_slug:
        return []

    url = f"https://site.api.espn.com/apis/v2/sports/soccer/{league_info.espn_slug}/standings"
    try:
        resp = requests.get(url, headers=HEADERS_BROWSER, timeout=timeout)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except (requests.RequestException, ValueError):
        return []

    season_str = str(infer_european_season())
    team_rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    if not isinstance(data,dict):
        return []
    tables = [c for c in (data.get("children") or []) if isinstance(c,dict)]
    if isinstance(data.get("standings"),dict):
        tables.append(data)
    for child in tables:
        entries = (child.get("standings") or {}).get("entries") or []
        for entry in entries:
            team_obj = entry.get("team") or {}
            t_name = team_obj.get("displayName") or team_obj.get("name") or ""
            if not t_name:
                continue
            t_key = normalize_en_key(t_name)
            if t_key in seen_keys:
                continue
            seen_keys.add(t_key)

            stats = {
                s.get("name"): _safe_float(s.get("value"))
                for s in (entry.get("stats") or [])
                if s.get("name")
            }
            played = int(stats.get("gamesPlayed") or 0)
            if played <= 0:
                continue

            gf_tot = stats.get("pointsFor") if stats.get("pointsFor") is not None else stats.get("goalsFor")
            ga_tot = stats.get("pointsAgainst") if stats.get("pointsAgainst") is not None else stats.get("goalsAgainst")
            if gf_tot is None or ga_tot is None or min(gf_tot,ga_tot)<0:
                continue
            pts = stats.get("points") or 0.0
            gf = round(gf_tot / played, 4) if gf_tot is not None else None
            ga = round(ga_tot / played, 4) if ga_tot is not None else None

            # Pythagorean expected PPG vs actual PPG -> luck / regression indicator
            fin_luck = None
            if gf_tot is not None and ga_tot is not None:
                exp_share = ((gf_tot + 1.0) ** 1.35) / (((gf_tot + 1.0) ** 1.35) + ((ga_tot + 1.0) ** 1.35))
                exp_ppg = 3.0 * exp_share
                act_ppg = pts / played
                # Convert PPG overperformance to approximate goal-equivalent regression risk
                fin_luck = round((act_ppg - exp_ppg) * 0.45, 4)

            team_rows.append(
                {
                    "source": "espn",
                    "league_code": league_info.code,
                    "season": season_str,
                    "team_key": t_key,
                    "team_name": t_name,
                    "matches_played": played,
                    "npxg_for": gf,
                    "npxg_against": ga,
                    "xg_for": gf,
                    "xg_against": ga,
                    "goals_for": gf,
                    "goals_against": ga,
                    "psxg_against": None,
                    "ppda": None,
                    "ppda_allowed": None,
                    "field_tilt": None,
                    "finishing_luck": fin_luck,
                    "gk_luck": 0.0,
                    "raw": {"pts": pts, "rank": stats.get("rank")},
                }
            )

    if cache is not None and team_rows:
        cache.upsert_team_stats(team_rows)
    return team_rows


def parse_espn_scoreboard_history(
    payload: dict[str, Any],
    league_code: str,
    season: str,
) -> list[dict[str, Any]]:
    """Parse completed matches from ESPN scoreboard JSON into tactical_match_history rows."""
    if not isinstance(payload, dict):
        return []
    rows: list[dict[str, Any]] = []
    for ev in payload.get("events") or []:
        if not isinstance(ev, dict):
            continue
        eid = str(ev.get("id") or "").strip()
        comps = ev.get("competitions") or []
        if not eid or not comps:
            continue
        comp = comps[0]
        if not ((comp.get("status") or {}).get("type") or {}).get("completed"):
            continue
        competitors = comp.get("competitors") or []
        h_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        a_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not h_c or not a_c:
            continue
        try:
            hg = int(str(h_c.get("score")))
            ag = int(str(a_c.get("score")))
        except (TypeError, ValueError):
            continue
        ht = (h_c.get("team") or {}).get("displayName") or (h_c.get("team") or {}).get("name") or ""
        at = (a_c.get("team") or {}).get("displayName") or (a_c.get("team") or {}).get("name") or ""
        m_date = str(ev.get("date") or "")[:10]
        if not ht or not at or len(m_date) != 10:
            continue
        rows.append(
            {
                "source": "espn",
                "league_code": league_code,
                "season": str(season),
                "match_id": eid,
                "match_date": m_date,
                "home_team": ht,
                "away_team": at,
                "home_key": normalize_en_key(ht),
                "away_key": normalize_en_key(at),
                "home_goals": hg,
                "away_goals": ag,
                "home_xg": None,
                "away_xg": None,
                "home_npxg": None,
                "away_npxg": None,
                "home_ppda": None,
                "away_ppda": None,
            }
        )
    return rows


def fetch_espn_league_match_history(
    league_info: LeagueInfo,
    cache: ModelingCache | None = None,
    lookback_days: int = 100,
    max_age_seconds: float = 43200.0,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """
    Fetch recent completed matches (up to ~100 days) from ESPN scoreboard API for any league
    and persist into SQLite match_history so Dixon-Coles MLE (home/away split + recency + SoS)
    covers non-Top-5 leagues (Eredivisie, Championship, J-League, A-League, Primeira Liga, etc.).
    """
    if not league_info.espn_slug:
        return []
    store = cache or ModelingCache()
    kv_key = f"espn_hist_ts:{league_info.code}"
    if store.get_kv(kv_key, max_age_seconds=max_age_seconds) is not None:
        return store.get_match_history(league_info.code)

    now_dt = datetime.now(timezone.utc)
    start_dt = now_dt - timedelta(days=lookback_days)
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_info.espn_slug}/scoreboard"
    season_str = str(infer_european_season(now_dt))
    by_id: dict[str, dict[str, Any]] = {}
    cur_start = start_dt
    while cur_start <= now_dt:
        cur_end = min(now_dt, cur_start + timedelta(days=29))
        date_range = f"{cur_start.strftime('%Y%m%d')}-{cur_end.strftime('%Y%m%d')}"
        try:
            resp = requests.get(url, params={"dates": date_range, "limit": 300}, headers=HEADERS_BROWSER, timeout=timeout)
            if resp.status_code == 200:
                chunk_rows = parse_espn_scoreboard_history(resp.json(), league_info.code, season_str)
                for r in chunk_rows:
                    mid = str(r.get("match_id") or "")
                    if mid:
                        by_id[mid] = r
        except (requests.RequestException, ValueError):
            pass
        cur_start = cur_end + timedelta(days=1)

    all_rows = list(by_id.values())
    if all_rows:
        store.upsert_match_history(all_rows)
        store.set_kv(kv_key, {"count": len(all_rows)})
    return all_rows


def get_league_tactical_stats(
    league_name: str,
    cache: ModelingCache | None = None,
    max_age_seconds: float = 43200.0,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Load cached tactical team stats for a league, refreshing from Understat/ESPN/FotMob if needed."""
    info = resolve_league(league_name)
    if not info:
        return []

    store = cache or ModelingCache()
    if not force_refresh:
        cached = store.get_league_team_stats(info.code, max_age_seconds=max_age_seconds)
        if cached:
            return cached

    if info.understat_slug:
        teams, _ = fetch_understat_league(info, cache=store)
        if teams:
            return teams

    if info.espn_slug:
        teams = fetch_espn_league_stats(info, cache=store)
        if teams:
            return teams

    teams = fetch_fotmob_league(info, cache=store)
    if teams:
        return teams

    # Stale cache fallback if network is unavailable
    return store.get_league_team_stats(info.code, max_age_seconds=0.0)


def cup_reference(home,away,rows):
    """Require exactly one same-season pair from a single reference league feed."""
    keys = (strict_team_key(home),strict_team_key(away))
    if not all(keys) or keys[0]==keys[1]:
        return []
    groups = {}
    for row in rows:
        if (row.get("league_code")!="LIGUE_1" or not row.get("source")
                or ("updated_at" in row and not 0 <= datetime.now(timezone.utc).timestamp() - float(row.get("updated_at") or 0) <= 43200)
                or str(row.get("season"))!=str(infer_european_season())
                or (row.get("matches_played") or 0)<5
                or any(row.get(k) is None for k in ("npxg_for","npxg_against"))):
            continue
        key = normalize_en_key(row.get("team_name") or "")
        if key in keys:
            groups.setdefault(row["source"],{}).setdefault(key,[]).append(row)
    for source in ("understat","espn","fotmob"):
        pair = groups.get(source,{})
        if all(len(pair.get(k,[]))==1 for k in keys):
            return [dict(pair[k][0],source=source+" · 法甲参考") for k in keys]
    return []


def _compute_league_averages(rows: list[dict[str, Any]]) -> tuple[float, float]:
    """Return sample-weighted (league_avg_goals, league_avg_metric) per team per match."""
    if not rows:
        return 1.32, 1.32

    g_num, g_den = 0.0, 0.0
    for r in rows:
        w = max(1.0, float(r.get("matches_played") or 1.0))
        gf = r.get("goals_for")
        ga = r.get("goals_against")
        if gf is not None and ga is not None:
            g_num += w * ((float(gf) + float(ga)) / 2.0)
            g_den += w
        elif gf is not None:
            g_num += w * float(gf)
            g_den += w
        elif r.get("xg_for") is not None:
            g_num += w * float(r["xg_for"])
            g_den += w
    lg_goals = (g_num / g_den) if g_den > 0 else 1.32
    lg_goals = max(0.85, min(2.20, lg_goals))

    def _weighted_avg(key: str) -> tuple[int, float | None]:
        cnt = 0
        num, den = 0.0, 0.0
        for r in rows:
            v = r.get(key)
            if v is not None:
                w = max(1.0, float(r.get("matches_played") or 1.0))
                num += w * float(v)
                den += w
                cnt += 1
        return cnt, ((num / den) if den > 0 else None)

    half = len(rows) * 0.5
    npxg_cnt, npxg_avg = _weighted_avg("npxg_for")
    xg_cnt, xg_avg = _weighted_avg("xg_for")
    if npxg_cnt >= half and npxg_avg is not None:
        lg_metric = npxg_avg
    elif xg_cnt >= half and xg_avg is not None:
        lg_metric = xg_avg
    else:
        lg_metric = lg_goals
    lg_metric = max(0.75, min(2.20, lg_metric))
    return round(lg_goals, 4), round(lg_metric, 4)


def get_match_tactical_profile(
    league_name: str,
    home_name: str,
    away_name: str,
    cache: ModelingCache | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Build a high-information-density tactical matchup profile for a single fixture.
    Gracefully degrades if the league or one of the teams is unavailable.
    """
    info = resolve_league(league_name)
    if not info:
        return {"available": False, "reason": f"Unsupported league: {league_name}"}

    rows = get_league_tactical_stats(league_name, cache=cache, force_refresh=force_refresh)
    if info.code=="COUPE_DE_FRANCE":
        reference = get_league_tactical_stats("法甲",cache=cache,force_refresh=force_refresh)
        rows = cup_reference(home_name,away_name,reference) or rows
    if not rows:
        return {"available": False, "league_code": info.code, "reason": "No tactical stats available"}

    by_name = {r["team_name"]: r for r in rows}
    h_match = match_team_in_candidates(home_name, by_name.keys())
    a_match = match_team_in_candidates(away_name, by_name.keys())
    if not h_match or not a_match or h_match==a_match:
        return {
            "available": False,
            "league_code": info.code,
            "home_matched": h_match,
            "away_matched": a_match,
            "reason": "Team entity match incomplete",
        }

    h = by_name[h_match]
    a = by_name[a_match]

    h_npxg_net = (
        round((h["npxg_for"] or 0.0) - (h["npxg_against"] or 0.0), 4)
        if h.get("npxg_for") is not None and h.get("npxg_against") is not None
        else None
    )
    a_npxg_net = (
        round((a["npxg_for"] or 0.0) - (a["npxg_against"] or 0.0), 4)
        if a.get("npxg_for") is not None and a.get("npxg_against") is not None
        else None
    )
    npxg_net_diff = (
        round(h_npxg_net - a_npxg_net, 4)
        if h_npxg_net is not None and a_npxg_net is not None
        else None
    )

    # Regression flags: positive luck > +0.35 goals/match indicates unsustainably hot finishing or GK
    h_overperf = (h.get("finishing_luck") or 0.0) + (h.get("gk_luck") or 0.0)
    a_overperf = (a.get("finishing_luck") or 0.0) + (a.get("gk_luck") or 0.0)
    lg_goals, lg_metric = _compute_league_averages(rows)

    return {
        "available": True,
        "source": h.get("source"),
        "league_code": info.code,
        "tier": info.tier,
        "league_avg_goals": lg_goals,
        "league_avg_metric": lg_metric,
        "home": {
            "matched_name": h_match,
            "matches_played": h.get("matches_played"),
            "npxg_for": h.get("npxg_for"),
            "npxg_against": h.get("npxg_against"),
            "xg_for": h.get("xg_for"),
            "xg_against": h.get("xg_against"),
            "goals_for": h.get("goals_for"),
            "goals_against": h.get("goals_against"),
            "npxg_net": h_npxg_net,
            "ppda": h.get("ppda"),
            "field_tilt": h.get("field_tilt"),
            "finishing_luck": h.get("finishing_luck"),
            "gk_luck": h.get("gk_luck"),
            "regression_risk": round(h_overperf, 4),
        },
        "away": {
            "matched_name": a_match,
            "matches_played": a.get("matches_played"),
            "npxg_for": a.get("npxg_for"),
            "npxg_against": a.get("npxg_against"),
            "xg_for": a.get("xg_for"),
            "xg_against": a.get("xg_against"),
            "goals_for": a.get("goals_for"),
            "goals_against": a.get("goals_against"),
            "npxg_net": a_npxg_net,
            "ppda": a.get("ppda"),
            "field_tilt": a.get("field_tilt"),
            "finishing_luck": a.get("finishing_luck"),
            "gk_luck": a.get("gk_luck"),
            "regression_risk": round(a_overperf, 4),
        },
        "matchup": {
            "npxg_net_diff": npxg_net_diff,
            "ppda_diff": (
                round(h["ppda"] - a["ppda"], 3)
                if h.get("ppda") is not None and a.get("ppda") is not None
                else None
            ),
            "expected_tempo": (
                "high"
                if (h.get("ppda") is not None and a.get("ppda") is not None and (h["ppda"] + a["ppda"]) / 2 < 10.5)
                else "normal"
            ),
        },
    }
