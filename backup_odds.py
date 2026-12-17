"""Optional API-Football v3 pre-match Pinnacle 1X2 fallback."""
from datetime import datetime, timezone
import time
import requests
from ai_channels import env, limit
from market_v4 import triple


def pinnacle(rows, fixture_id, now):
    for row in rows:
        if row["fixture"]["id"] != fixture_id:
            continue
        stamp = datetime.fromisoformat(row["update"].replace("Z", "+00:00"))
        if not stamp.tzinfo or not 0 <= now - stamp.timestamp() <= 3 * 3600:
            continue
        for book in row["bookmakers"]:
            if book["id"] != 4 or book["name"].casefold() != "pinnacle":
                continue
            for bet in book["bets"]:
                if bet["id"] != 1 or bet["name"] != "Match Winner" or len(bet["values"]) != 3:
                    continue
                odds = {v["value"]: v["odd"] for v in bet["values"]}
                result = triple([odds.get(k) for k in ("Home", "Draw", "Away")])
                if result:
                    return list(result), row["update"]
    return None


def supplement(matches, primary, names, normalize):
    key = env("API_FOOTBALL_KEY")
    budget = limit("ODDS_BACKUP_CALLS", 5, 20)
    if not key or not budget:
        return "API-Football未启用"
    now = time.time()
    fixtures = {}
    calls = hits = 0

    def fetch(resource, **params):
        nonlocal calls
        calls += 1
        r = requests.get("https://v3.football.api-sports.io/" + resource,
                         headers={"x-apisports-key": key}, params=params,
                         timeout=(5, 12), allow_redirects=False)
        if r.status_code != 200:
            raise ValueError
        obj = r.json()
        if obj.get("errors") or not isinstance(obj["response"], list):
            raise ValueError
        return obj["response"]

    try:
        for jc in sorted(matches, key=lambda j: j.get("kickoff_ts") or 0):
            ts = jc.get("kickoff_ts") or 0
            if not 1800 < ts - now <= 27000 or triple(primary(jc).get("euro_pin")):
                continue
            home, away = map(normalize, names(jc))
            if not home or not away or home == away:
                continue
            day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
            if calls >= budget:
                break
            if day not in fixtures:
                if calls + 2 > budget:
                    break
                fixtures[day] = fetch("fixtures", date=day, timezone="UTC")
            ids = [f["fixture"]["id"] for f in fixtures[day]
                   if f["fixture"]["status"]["short"] == "NS"
                   and abs(f["fixture"]["timestamp"] - ts) <= 900
                   and normalize(f["teams"]["home"]["name"]) == home
                   and normalize(f["teams"]["away"]["name"]) == away]
            if len(ids) != 1:
                continue
            quote = pinnacle(fetch("odds", fixture=ids[0], bookmaker=4, bet=1), ids[0], now)
            if quote and ts > time.time() + 1800:
                jc["backup_pin"], jc["pin_updated"] = quote
                hits += 1
    except (requests.RequestException, ValueError, LookupError, TypeError, AttributeError, OverflowError):
        return f"API-Football补齐{hits}场，接口或格式异常，已停止补采"
    return f"API-Football补齐平博{hits}场（{calls}次请求）"
