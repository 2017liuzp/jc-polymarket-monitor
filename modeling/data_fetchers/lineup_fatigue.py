"""Dynamic lineup, rest-day fatigue, and standings motivation features (ESPN + local history)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from modeling.cache import ModelingCache
from modeling.entity_mapper import (
    cn_to_en_key,
    match_team_in_candidates,
    normalize_en_key,
    resolve_league,
)

HEADERS_API = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def compute_rest_days_from_history(
    match_history: list[dict[str, Any]],
    team_key: str,
    match_date: datetime,
    default_rest: float = 6.0,
) -> dict[str, Any]:
    """Compute days since a team's last match and 14-day match congestion from cached match history."""
    last_dt: datetime | None = None
    recent_14d = 0
    for m in match_history:
        if m.get("home_key") != team_key and m.get("away_key") != team_key:
            continue
        ds = str(m.get("match_date") or "")[:10]
        try:
            dt = datetime.strptime(ds, "%Y-%m-%d")
        except ValueError:
            continue
        diff = (match_date.replace(tzinfo=None) - dt).days
        if diff <= 0:
            continue
        if last_dt is None or dt > last_dt:
            last_dt = dt
        if diff <= 14:
            recent_14d += 1

    rest_days = float((match_date.replace(tzinfo=None) - last_dt).days) if last_dt else default_rest
    return {
        "rest_days": min(rest_days, 21.0),
        "short_rest": rest_days <= 4.0,
        "matches_last_14d": recent_14d,
        "congested": recent_14d >= 4,
    }


def fetch_espn_standings(
    league_name: str,
    cache: ModelingCache | None = None,
    max_age_seconds: float = 43200.0,
    timeout: int = 12,
) -> list[dict[str, Any]]:
    """Fetch league standings from ESPN public API (cached for 12h)."""
    info = resolve_league(league_name)
    if not info or not info.espn_slug:
        return []

    store = cache or ModelingCache()
    cache_key = f"espn_standings:{info.espn_slug}"
    cached = store.get_kv(cache_key, max_age_seconds=max_age_seconds)
    if isinstance(cached, list) and cached:
        return cached

    url = f"https://site.api.espn.com/apis/v2/sports/soccer/{info.espn_slug}/standings"
    try:
        resp = requests.get(url, headers=HEADERS_API, timeout=timeout)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except (requests.RequestException, ValueError):
        return []

    rows: list[dict[str, Any]] = []
    for child in data.get("children") or []:
        entries = (child.get("standings") or {}).get("entries") or []
        for idx, entry in enumerate(entries, start=1):
            team_obj = entry.get("team") or {}
            t_name = team_obj.get("displayName") or team_obj.get("name") or ""
            if not t_name:
                continue
            stats = {s.get("name"): s.get("value") for s in (entry.get("stats") or []) if s.get("name")}
            rows.append(
                {
                    "team_name": t_name,
                    "team_key": normalize_en_key(t_name),
                    "rank": int(stats.get("rank") or idx),
                    "played": int(stats.get("gamesPlayed") or 0),
                    "points": float(stats.get("points") or 0.0),
                    "gd": float(stats.get("pointDifferential") or 0.0),
                }
            )
    if rows:
        store.set_kv(cache_key, rows)
    return rows


_CUP_LEAGUE_CODES = {
    "UCL", "UEL", "UECL", "EFL_CUP", "FA_CUP",
    "COPA_DEL_REY", "DFB_POKAL", "COPPA_ITALIA", "COUPE_DE_FRANCE",
}


def estimate_motivation(
    standings: list[dict[str, Any]],
    team_name: str,
    league_code: str | None = None,
) -> dict[str, Any]:
    """
    Estimate team motivation (0.0 to 1.0) based on standings pressure:
    high when fighting for title/top-4/relegation late in season; lower for mid-table dead-rubber.
    Cup / continental competitions skip domestic 38-round / relegation-zone assumptions.
    """
    code = str(league_code or "").upper()
    if code in _CUP_LEAGUE_CODES:
        return {"motivation": 0.5, "zone": "cup_competition", "rank": None}
    if not standings or len(standings) < 6:
        return {"motivation": 0.5, "zone": "unknown", "rank": None}

    by_name = {r["team_name"]: r for r in standings}
    matched = match_team_in_candidates(team_name, by_name.keys())
    if not matched:
        return {"motivation": 0.5, "zone": "unknown", "rank": None}

    row = by_name[matched]
    n_teams = len(standings)
    rank = row["rank"]
    played = row["played"]
    pts = row["points"]

    # Season progress (MLS plays 34 regular-season games across two conferences with no relegation)
    est_total = 34 if code == "MLS" else max(2 * (n_teams - 1), 20)
    progress = min(1.0, played / est_total)

    sorted_s = sorted(standings, key=lambda x: x["rank"])
    top_pts = sorted_s[0]["points"]
    ucl_pts = sorted_s[min(3, n_teams - 1)]["points"]
    releg_pts = sorted_s[max(0, n_teams - 4)]["points"]

    if code != "MLS" and abs(pts - releg_pts) <= 6 and rank >= n_teams - 6:
        zone = "relegation_battle"
        base_mot = 0.65 + 0.30 * progress
    elif abs(top_pts - pts) <= 6 and rank <= 3:
        zone = "title_race"
        base_mot = 0.65 + 0.30 * progress
    elif abs(ucl_pts - pts) <= 5 and rank <= 7:
        zone = "europe_race"
        base_mot = 0.60 + 0.25 * progress
    else:
        zone = "mid_table"
        # Mid-table teams lose urgency in the final 25% of the season
        base_mot = 0.50 - 0.20 * max(0.0, (progress - 0.65) / 0.35)

    return {
        "motivation": round(max(0.2, min(1.0, base_mot)), 3),
        "zone": zone,
        "rank": rank,
        "points": pts,
        "season_progress": round(progress, 3),
    }


def compute_dynamic_goal_multipliers(
    home_fatigue: dict[str, Any] | None = None,
    away_fatigue: dict[str, Any] | None = None,
    home_motivation: dict[str, Any] | None = None,
    away_motivation: dict[str, Any] | None = None,
    home_missing_share: float = 0.0,
    away_missing_share: float = 0.0,
) -> dict[str, float]:
    """
    Convert dynamic fatigue, motivation, and key-player absence share (0..0.4) into
    bounded multiplicative goal-rate adjustments (lam_h_mult, lam_a_mult) for Dixon-Coles.
    """
    h_mult = 1.0
    a_mult = 1.0

    # 1. Rest-day asymmetry (short rest <= 4 days penalizes pressing & sharpness by ~4-5%)
    if home_fatigue and away_fatigue:
        if home_fatigue.get("short_rest") and not away_fatigue.get("short_rest"):
            h_mult *= 0.955
            a_mult *= 1.025
        elif away_fatigue.get("short_rest") and not home_fatigue.get("short_rest"):
            a_mult *= 0.955
            h_mult *= 1.025
        if home_fatigue.get("congested") and not away_fatigue.get("congested"):
            h_mult *= 0.975
        elif away_fatigue.get("congested") and not home_fatigue.get("congested"):
            a_mult *= 0.975

    # 2. Asymmetric motivation (up to +/- 6% shift in late-season dead-rubber vs survival battle)
    if home_motivation and away_motivation:
        mot_diff = float(home_motivation.get("motivation", 0.5)) - float(away_motivation.get("motivation", 0.5))
        h_mult *= 1.0 + 0.12 * mot_diff
        a_mult *= 1.0 - 0.12 * mot_diff

    # 3. Key-player absence drop-off (missing_share = fraction of team xG/impact missing, capped at 0.35)
    h_miss = max(0.0, min(0.35, float(home_missing_share or 0.0)))
    a_miss = max(0.0, min(0.35, float(away_missing_share or 0.0)))
    h_mult *= 1.0 - 0.45 * h_miss
    a_mult *= 1.0 - 0.45 * a_miss

    return {
        "lam_h_mult": round(max(0.75, min(1.25, h_mult)), 4),
        "lam_a_mult": round(max(0.75, min(1.25, a_mult)), 4),
    }


def _classify_injury_weight(status_str: str, pos_str: str) -> tuple[str, float]:
    """Classify ESPN injury status & position into (bucket, missing_share_weight)."""
    st = (status_str or "").lower()
    pos = (pos_str or "").upper()
    is_key_pos = pos in ("G", "GK", "F", "FW", "ST", "M", "MF", "AM")
    if any(k in st for k in ("out", "suspend", "injur", "red")):
        return "out", (0.06 if is_key_pos else 0.045)
    if any(k in st for k in ("doubt", "question", "gtd")):
        return "doubtful", 0.025
    return "other", 0.0


def parse_espn_summary_injuries_and_lineups(
    data: dict[str, Any],
    home_name: str,
    away_name: str,
) -> dict[str, Any]:
    """Parse ESPN match summary JSON for player injuries/suspensions and confirmed starting XI."""
    if not isinstance(data, dict):
        return {"available": False}

    home_injuries: list[str] = []
    away_injuries: list[str] = []
    h_miss = 0.0
    a_miss = 0.0

    for blk in data.get("injuries") or []:
        if not isinstance(blk, dict):
            continue
        t_name = str(((blk.get("team") or {}).get("displayName")) or ((blk.get("team") or {}).get("name")) or "")
        if not t_name:
            continue
        matched_side = match_team_in_candidates(t_name, [home_name, away_name], min_ratio=0.55)
        if not matched_side:
            continue
        is_home = matched_side == home_name
        for inj in blk.get("injuries") or []:
            if not isinstance(inj, dict):
                continue
            ath = inj.get("athlete") or {}
            p_name = str(ath.get("shortName") or ath.get("displayName") or "").strip()
            pos = str(((ath.get("position") or {}).get("abbreviation")) or "")
            status = str(inj.get("status") or ((inj.get("type") or {}).get("description")) or "")
            bucket, w = _classify_injury_weight(status, pos)
            if bucket == "other" or not p_name:
                continue
            tag = f"{p_name}({pos or '?'}/{'缺' if bucket == 'out' else '疑'})"
            if is_home:
                home_injuries.append(tag)
                h_miss += w
            else:
                away_injuries.append(tag)
                a_miss += w

    home_formation = ""
    away_formation = ""
    h_starters = 0
    a_starters = 0
    for ros in data.get("rosters") or []:
        if not isinstance(ros, dict):
            continue
        t_name = str(((ros.get("team") or {}).get("displayName")) or ((ros.get("team") or {}).get("name")) or "")
        home_away = str(ros.get("homeAway") or "").lower()
        matched_team = match_team_in_candidates(t_name, [home_name, away_name], min_ratio=0.55) if t_name else None
        if matched_team == home_name:
            is_home = True
        elif matched_team == away_name:
            is_home = False
        else:
            is_home = (home_away == "home")
        formation = str(ros.get("formation") or "").strip()
        starters = sum(1 for p in (ros.get("roster") or []) if isinstance(p, dict) and p.get("starter"))
        if is_home:
            home_formation = formation or home_formation
            h_starters = max(h_starters, starters)
        else:
            away_formation = formation or away_formation
            a_starters = max(a_starters, starters)

    lineups_confirmed = h_starters >= 11 and a_starters >= 11
    h_miss = round(min(0.30, h_miss), 4)
    a_miss = round(min(0.30, a_miss), 4)

    notes: list[str] = []
    if lineups_confirmed:
        f_txt = f"({home_formation} vs {away_formation})" if (home_formation and away_formation) else ""
        notes.append(f"双方首发已公布{f_txt}")
    if home_injuries:
        notes.append(f"主缺阵({len(home_injuries)}): {','.join(home_injuries[:3])}")
    if away_injuries:
        notes.append(f"客缺阵({len(away_injuries)}): {','.join(away_injuries[:3])}")

    return {
        "available": bool(home_injuries or away_injuries or lineups_confirmed),
        "lineups_confirmed": lineups_confirmed,
        "home_injuries": home_injuries,
        "away_injuries": away_injuries,
        "home_missing_share": h_miss,
        "away_missing_share": a_miss,
        "home_formation": home_formation,
        "away_formation": away_formation,
        "summary_note": " | ".join(notes),
    }


def fetch_espn_match_injuries_and_lineups(
    league_name: str,
    home_name: str,
    away_name: str,
    espn_event_id: str | None = None,
    cache: ModelingCache | None = None,
    max_age_seconds: float = 1800.0,
    timeout: int = 10,
) -> dict[str, Any]:
    """Fetch pre-match injuries & confirmed starting lineups from ESPN summary endpoint (cached 30m)."""
    if not espn_event_id:
        return {"available": False}
    info = resolve_league(league_name)
    slug = (info.espn_slug if info and info.espn_slug else None) or "all"
    store = cache or ModelingCache()
    cache_key = f"espn_summary:{espn_event_id}"
    cached = store.get_kv(cache_key, max_age_seconds=max_age_seconds)
    if isinstance(cached, dict) and "available" in cached:
        return cached

    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary"
    try:
        resp = requests.get(url, params={"event": str(espn_event_id)}, headers=HEADERS_API, timeout=timeout)
        if resp.status_code != 200:
            return {"available": False}
        parsed = parse_espn_summary_injuries_and_lineups(resp.json(), home_name, away_name)
        store.set_kv(cache_key, parsed)
        return parsed
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {"available": False}


def build_dynamic_context(
    league_name: str,
    home_name: str,
    away_name: str,
    match_date: datetime | None = None,
    cache: ModelingCache | None = None,
    fetch_standings: bool = True,
    espn_event_id: str | None = None,
    fetch_lineups: bool = False,
) -> dict[str, Any]:
    """Aggregate fatigue, motivation, and injury/lineup context for a single fixture."""
    dt = match_date or datetime.now(timezone.utc)
    info = resolve_league(league_name)
    store = cache or ModelingCache()

    league_hist = store.get_match_history(info.code) if info else []
    h_key = cn_to_en_key(home_name)
    a_key = cn_to_en_key(away_name)
    cross_hist = store.get_team_match_history([h_key, a_key]) if hasattr(store, "get_team_match_history") else []
    seen_matches: set[tuple[str, str, str]] = set()
    history: list[dict[str, Any]] = []
    for row in list(league_hist) + list(cross_hist):
        dedup_k = (
            str(row.get("match_date") or "")[:10],
            str(row.get("home_key") or ""),
            str(row.get("away_key") or ""),
        )
        if dedup_k not in seen_matches:
            seen_matches.add(dedup_k)
            history.append(row)

    h_fat = compute_rest_days_from_history(history, h_key, dt)
    a_fat = compute_rest_days_from_history(history, a_key, dt)

    is_cup = bool(info and info.code in _CUP_LEAGUE_CODES)
    standings = fetch_espn_standings(league_name, cache=store) if (fetch_standings and info and not is_cup) else []
    h_mot = estimate_motivation(standings, home_name, league_code=info.code if info else None)
    a_mot = estimate_motivation(standings, away_name, league_code=info.code if info else None)

    lineup_info = (
        fetch_espn_match_injuries_and_lineups(
            league_name, home_name, away_name, espn_event_id=espn_event_id, cache=store
        )
        if (fetch_lineups and espn_event_id)
        else {"available": False, "home_missing_share": 0.0, "away_missing_share": 0.0}
    )

    mults = compute_dynamic_goal_multipliers(
        h_fat,
        a_fat,
        h_mot,
        a_mot,
        home_missing_share=float(lineup_info.get("home_missing_share") or 0.0),
        away_missing_share=float(lineup_info.get("away_missing_share") or 0.0),
    )
    return {
        "home_fatigue": h_fat,
        "away_fatigue": a_fat,
        "home_motivation": h_mot,
        "away_motivation": a_mot,
        "lineup_injury": lineup_info,
        **mults,
    }
