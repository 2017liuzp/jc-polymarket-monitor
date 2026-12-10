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


def estimate_motivation(
    standings: list[dict[str, Any]],
    team_name: str,
) -> dict[str, Any]:
    """
    Estimate team motivation (0.0 to 1.0) based on standings pressure:
    high when fighting for title/top-4/relegation late in season; lower for mid-table dead-rubber.
    """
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

    # Season progress (assume ~38 matches for 20-team leagues, ~34 for 18-team)
    est_total = max(2 * (n_teams - 1), 20)
    progress = min(1.0, played / est_total)

    sorted_s = sorted(standings, key=lambda x: x["rank"])
    top_pts = sorted_s[0]["points"]
    ucl_pts = sorted_s[min(3, n_teams - 1)]["points"]
    releg_pts = sorted_s[max(0, n_teams - 4)]["points"]

    if abs(pts - releg_pts) <= 6 and rank >= n_teams - 6:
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


def build_dynamic_context(
    league_name: str,
    home_name: str,
    away_name: str,
    match_date: datetime | None = None,
    cache: ModelingCache | None = None,
    fetch_standings: bool = True,
) -> dict[str, Any]:
    """Aggregate fatigue and motivation context for a single fixture."""
    dt = match_date or datetime.now(timezone.utc)
    info = resolve_league(league_name)
    store = cache or ModelingCache()

    history = store.get_match_history(info.code) if info else []
    h_key = cn_to_en_key(home_name)
    a_key = cn_to_en_key(away_name)

    h_fat = compute_rest_days_from_history(history, h_key, dt)
    a_fat = compute_rest_days_from_history(history, a_key, dt)

    standings = fetch_espn_standings(league_name, cache=store) if (fetch_standings and info) else []
    h_mot = estimate_motivation(standings, home_name)
    a_mot = estimate_motivation(standings, away_name)

    mults = compute_dynamic_goal_multipliers(h_fat, a_fat, h_mot, a_mot)
    return {
        "home_fatigue": h_fat,
        "away_fatigue": a_fat,
        "home_motivation": h_mot,
        "away_motivation": a_mot,
        **mults,
    }
