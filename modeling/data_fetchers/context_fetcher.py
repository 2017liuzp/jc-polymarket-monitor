"""Contextual match features: Open-Meteo free weather API (stadium coordinates) and referee profile."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import requests

from modeling.cache import ModelingCache
from modeling.entity_mapper import cn_to_en_key

# Static (lat, lon) coordinates for major European & Asian club home stadiums/cities
TEAM_CITY_COORDS: dict[str, tuple[float, float]] = {
    # England
    "arsenal": (51.555, -0.108),
    "chelsea": (51.482, -0.191),
    "tottenham": (51.604, -0.066),
    "west ham united": (51.539, -0.016),
    "fulham": (51.475, -0.222),
    "brentford": (51.491, -0.289),
    "crystal palace": (51.398, -0.085),
    "manchester city": (53.483, -2.200),
    "manchester united": (53.463, -2.291),
    "liverpool": (53.431, -2.961),
    "everton": (53.439, -2.966),
    "newcastle united": (54.976, -1.622),
    "aston villa": (52.509, -1.885),
    "wolverhampton wanderers": (52.590, -2.130),
    "brighton and hove albion": (50.862, -0.084),
    "nottingham forest": (52.940, -1.133),
    "bournemouth": (50.735, -1.838),
    "leicester city": (52.620, -1.142),
    "leeds united": (53.778, -1.572),
    # Spain
    "real madrid": (40.453, -3.688),
    "atletico madrid": (40.436, -3.599),
    "barcelona": (41.365, 2.156),
    "sevilla": (37.384, -5.971),
    "real betis": (37.356, -5.982),
    "valencia": (39.475, -0.358),
    "athletic club": (43.264, -2.949),
    "real sociedad": (43.301, -1.974),
    "villarreal": (39.944, -0.103),
    "girona": (41.961, 2.828),
    # Germany
    "bayern munich": (48.219, 11.625),
    "borussia dortmund": (51.493, 7.452),
    "bayer leverkusen": (51.038, 7.002),
    "rasenballsport leipzig": (51.346, 12.348),
    "eintracht frankfurt": (50.069, 8.645),
    "vfb stuttgart": (48.792, 9.232),
    "sc freiburg": (48.021, 7.830),
    "borussia monchengladbach": (51.175, 6.385),
    "werder bremen": (53.066, 8.838),
    "union berlin": (52.457, 13.568),
    # Italy
    "inter": (45.478, 9.124),
    "milan": (45.478, 9.124),
    "juventus": (45.110, 7.641),
    "napoli": (40.828, 14.193),
    "roma": (41.934, 12.455),
    "lazio": (41.934, 12.455),
    "atalanta": (45.709, 9.681),
    "fiorentina": (43.781, 11.282),
    "bologna": (44.492, 11.310),
    # France
    "paris saint germain": (48.841, 2.253),
    "olympique marseille": (43.270, 5.396),
    "olympique lyonnais": (45.765, 4.982),
    "monaco": (43.728, 7.416),
    "losc lille": (50.612, 3.130),
    "nice": (43.705, 7.193),
    "toulouse": (43.583, 1.434),
}


def compute_weather_goal_multiplier(
    rain_mm: float | None,
    wind_kmh: float | None,
    temp_c: float | None = None,
) -> dict[str, Any]:
    """
    Estimate how matchday weather impacts total expected goals.
    Heavy rain or strong wind disrupts passing accuracy and depresses scoring (~4-9%).
    """
    mult = 1.0
    flags: list[str] = []
    if rain_mm is not None and rain_mm >= 3.0:
        mult *= 0.94
        flags.append(f"heavy_rain({rain_mm:.1f}mm)")
    elif rain_mm is not None and rain_mm >= 1.0:
        mult *= 0.975
        flags.append(f"rain({rain_mm:.1f}mm)")

    if wind_kmh is not None and wind_kmh >= 35.0:
        mult *= 0.945
        flags.append(f"strong_wind({wind_kmh:.0f}km/h)")
    elif wind_kmh is not None and wind_kmh >= 24.0:
        mult *= 0.98
        flags.append(f"windy({wind_kmh:.0f}km/h)")

    if temp_c is not None and (temp_c >= 32.0 or temp_c <= -2.0):
        mult *= 0.97
        flags.append(f"extreme_temp({temp_c:.0f}C)")

    return {
        "weather_goal_mult": round(max(0.88, min(1.02, mult)), 4),
        "weather_flags": flags,
        "adverse_weather": len(flags) > 0,
    }


def fetch_kickoff_weather(
    home_team: str,
    kickoff_utc: datetime | None = None,
    cache: ModelingCache | None = None,
    timeout: int = 8,
) -> dict[str, Any]:
    """Fetch kickoff-hour weather from free Open-Meteo API (no API key required)."""
    key = cn_to_en_key(home_team)
    coords = TEAM_CITY_COORDS.get(key)
    if not coords:
        return {"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}

    dt = kickoff_utc or datetime.now(timezone.utc)
    date_str = dt.strftime("%Y-%m-%d")
    target_hour = dt.strftime("%Y-%m-%dT%H:00")

    store = cache or ModelingCache()
    cache_key = f"open_meteo:{key}:{date_str}"
    data = store.get_kv(cache_key, max_age_seconds=10800.0)

    if not data:
        lat, lon = coords
        url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&hourly=temperature_2m,rain,wind_speed_10m"
            f"&start_date={date_str}&end_date={date_str}&timezone=UTC"
        )
        try:
            resp = requests.get(url, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                store.set_kv(cache_key, data)
        except (requests.RequestException, ValueError):
            data = None

    if not isinstance(data, dict):
        return {"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}

    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    idx = times.index(target_hour) if target_hour in times else (len(times) // 2 if times else -1)
    if idx < 0:
        return {"available": False, "weather_goal_mult": 1.0, "weather_flags": [], "adverse_weather": False}

    rain = (hourly.get("rain") or [None])[idx]
    wind = (hourly.get("wind_speed_10m") or [None])[idx]
    temp = (hourly.get("temperature_2m") or [None])[idx]

    impact = compute_weather_goal_multiplier(rain, wind, temp)
    return {
        "available": True,
        "rain_mm": rain,
        "wind_kmh": wind,
        "temp_c": temp,
        **impact,
    }
