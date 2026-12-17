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


# Exact aliases only. No inference from a single team or kickoff alone.
ALIASES = {
    "贝红星": ("Crvena Zvezda","FK Crvena Zvezda","Red Star Belgrade"),
    "特拉布宗": ("Trabzonspor",), "阿拉木图": ("Kairat Almaty","Kairat","FC Kairat"),
    "斯海杜克": ("Hajduk Split","HNK Hajduk Split"),
    "米亚尔比": ("Mjallby","Mjallby AIF"), "北西兰": ("Nordsjaelland","FC Nordsjaelland"),
    "库奥皮奥": ("KuPS","KuPS Kuopio"), "赫塔菲": ("Getafe","Getafe CF"), "赫塔费": ("Getafe","Getafe CF"),
    "特温特": ("Twente","FC Twente"), "中日德兰": ("FC Midtjylland",),
    "布兰": ("Brann","SK Brann"), "根特": ("KAA Gent","Gent"),
}


def team_keys(team, mapped, normalize):
    return {normalize(name) for name in (mapped,*ALIASES.get(team,())) if name} - {""}


def supplement(matches, primary, names, normalize, history=None):
    key = env("API_FOOTBALL_KEY")
    budget = limit("ODDS_BACKUP_CALLS", 5, 20)
    if not key:
        return "API-Football未配置 API_FOOTBALL_KEY"
    if not budget:
        return "API-Football补采上限为0"
    now = time.time()
    fixtures = {}
    calls = hits = reused = missing = unmatched = invalid = deferred = 0
    history = history if history is not None else {}
    failure = "接口或格式异常"

    def fetch(resource, **params):
        nonlocal calls, failure
        calls += 1
        r = requests.get("https://v3.football.api-sports.io/" + resource,
                         headers={"x-apisports-key": key}, params=params,
                         timeout=(5, 12), allow_redirects=False)
        if r.status_code != 200:
            failure = f"HTTP {r.status_code}"
            raise ValueError
        obj = r.json()
        if obj.get("errors"):
            codes = str(obj["errors"]).lower()
            failure = ("额度或频率受限" if any(k in codes for k in ("limit","quota","requests")) else
                       "套餐或权限不足" if any(k in codes for k in ("access","plan","key")) else "接口返回错误")
            raise ValueError
        if not isinstance(obj["response"], list):
            raise ValueError
        return obj["response"]

    active = [j for j in matches if 1800 < (j.get("kickoff_ts") or 0) - now <= 27000]
    if not active:
        return "API-Football等待补采窗口（赛前7.5小时至30分钟）"
    pending = []
    for jc in active:
        if triple(primary(jc).get("euro_pin")):
            continue
        h,a = names(jc)
        home = team_keys(jc.get("home"),h,normalize)
        away = team_keys(jc.get("away"),a,normalize)
        if not home or not away or home & away:
            missing += 1
            continue
        ts = jc["kickoff_ts"]
        ident = f"{ts}|{sorted(home)[0]}|{sorted(away)[0]}"
        state = history.setdefault(ident, {})
        if triple(state.get("prices")) and now < state.get("until", 0):
            jc["backup_pin"], jc["pin_updated"] = state["prices"], state["updated"]
            reused += 1
            continue
        pending.append((ts, home, away, jc, state))
    if not pending and not missing and not reused:
        return "API-Football无需补采（主源已覆盖）"
    try:
        for index, (ts, home, away, jc, state) in enumerate(sorted(
                pending, key=lambda item: (item[4].get("attempt", 0), item[0]))):
            day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
            if calls >= budget:
                deferred = len(pending) - index
                break
            if day not in fixtures:
                if calls + 2 > budget:
                    deferred += 1
                    continue
                fixtures[day] = fetch("fixtures", date=day, timezone="UTC")
            state["attempt"] = now
            ids = [f["fixture"]["id"] for f in fixtures[day]
                   if f["fixture"]["status"]["short"] == "NS"
                   and abs(f["fixture"]["timestamp"] - ts) <= 900
                   and normalize(f["teams"]["home"]["name"]) in home
                   and normalize(f["teams"]["away"]["name"]) in away]
            if len(ids) != 1:
                unmatched += 1
                continue
            rows = fetch("odds", fixture=ids[0], bookmaker=4, bet=1)
            try:
                quote = pinnacle(rows, ids[0], time.time())
            except (ValueError, LookupError, TypeError, AttributeError, OverflowError):
                quote = None
            if quote and ts > time.time() + 1800:
                jc["backup_pin"], jc["pin_updated"] = quote
                hits += 1
                updated = datetime.fromisoformat(quote[1].replace("Z", "+00:00")).timestamp()
                state.update(prices=quote[0], updated=quote[1], until=min(updated+10800, now+900))
            else:
                invalid += 1
    except (requests.RequestException, ValueError, LookupError, TypeError, AttributeError, OverflowError):
        return f"API-Football补齐{hits}场，补采异常（{failure}），已停止补采"
    stats = [(reused,"缓存"), (missing,"缺队名"), (unmatched,"未唯一匹配"),
             (invalid,"缺有效报价"), (deferred,"额度轮候")]
    detail = "".join(f"，{name}{count}场" for count, name in stats if count)
    return f"API-Football补齐平博{hits}场（{calls}次请求）{detail}"
