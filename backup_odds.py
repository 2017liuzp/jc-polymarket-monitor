"""Optional API-Football v3 pre-match Pinnacle 1X2 fallback."""
from datetime import datetime, timezone
import math
import os
import time
from statistics import median
import requests
from ai_channels import env, limit
from market_v4 import triple


def diagnose(errors, status):
    # Never include provider messages, URLs or credentials in the report.
    msg = str(errors).lower()
    if status == 429 or any(k in msg for k in ("rate limit","per minute","too many")):
        return "请求频率或配额受限"
    if any(k in msg for k in ("quota","requests limit","daily limit","request limit","reached the limit")):
        return "请求额度已用尽"
    if any(k in msg for k in ("account is not active","activate your account","verify your email","confirm your email")):
        return "账户未激活，请核对注册邮箱与账户状态"
    if "domain" in msg or "referer" in msg or "referrer" in msg:
        return "来源域名受限，请检查官方后台域名限制"
    if any(k in msg for k in ("ip address","allowed ip","your ip","ip is","ip not","ip whitelist")):
        return "出口IP受限"
    if "not subscribed" in msg or "subscription" in msg or "plan" in msg:
        return "套餐限制" + ("（日期或赛季）" if "date" in msg or "season" in msg else "")
    if "suspended" in msg:
        return "服务端已限制访问（账号被暂停 suspended），请在官方后台核对账户"
    if "disabled" in msg:
        return "服务端已限制访问（密钥或账号已禁用 disabled），请在官方后台核对账户"
    if "blocked" in msg:
        return "服务端已限制访问（访问被拦截 blocked），请在官方后台核对账户"
    if status==401 or any(k in msg for k in ("api key","apikey","api-key","token","invalid key")):
        return "请检查密钥及直连接口"
    if status==403 or "access" in msg:
        return "访问被拒绝"
    return "接口错误，原因未确认"


def _quotes_with_time(rows, fixture_id, now):
    books, updates = {}, {}
    pin = None
    pin_ts = float("-inf")
    for row in rows:
        if row["fixture"]["id"] != fixture_id:
            continue
        stamp = datetime.fromisoformat(row["update"].replace("Z", "+00:00"))
        if not stamp.tzinfo or not 0 <= now-stamp.timestamp() <= 10800:
            continue
        for book in row["bookmakers"]:
            for bet in book["bets"]:
                if bet["id"] != 1 or bet["name"] != "Match Winner" or len(bet["values"]) != 3:
                    continue
                prices = {v["value"]: v["odd"] for v in bet["values"]}
                result = triple([prices.get(k) for k in ("Home","Draw","Away")])
                if not result:
                    continue
                name = book["name"].strip().casefold()
                if book["id"]==4 and name=="pinnacle":
                    if stamp.timestamp()>pin_ts:
                        pin, pin_ts = (list(result),row["update"]),stamp.timestamp()
                elif name and name!="pinnacle" and book["id"]!=4:
                    if stamp.timestamp() <= updates.get(book["id"],0):
                        continue
                    books[book["id"]] = result
                    updates[book["id"]] = stamp.timestamp()
    fresh = {k:v for k,v in books.items() if now-updates[k]<3600}
    if len(fresh)>=3:
        books = fresh
    consensus = [round(median(col),3) for col in zip(*books.values())] if len(books)>=3 else None
    return pin, consensus, min(updates[k] for k in books) if consensus else None


def quotes(rows, fixture_id, now):
    return _quotes_with_time(rows, fixture_id, now)[:2]


def pinnacle(rows, fixture_id, now):
    return quotes(rows,fixture_id,now)[0]


# Exact aliases only. No inference from a single team or kickoff alone.
ALIASES = {
    "温哥华": ("Vancouver Whitecaps","Vancouver Whitecaps FC"),
    "新英格兰": ("New England Revolution","New England Revs"),
    "奥斯纳": ("VfL Osnabruck","Osnabruck","VfL Osnabrück"),
    "纽伦堡": ("1. FC Nürnberg","FC Nurnberg","Nurnberg"),
    "格拉夫": ("De Graafschap",), "赫拉克勒": ("Heracles Almelo",),
    "西布罗姆": ("West Brom","West Bromwich Albion"), "谢菲联": ("Sheffield Utd","Sheffield United"),
    "拜仁": ("Bayern Munich","Bayern München","FC Bayern München"),
    "不来梅": ("SV Werder Bremen","Werder Bremen"),
    "悉尼FC": ("Sydney FC",), "珀斯": ("Perth Glory","Perth Glory FC"),
    "尼斯": ("OGC Nice",), "图卢兹": ("Toulouse FC",),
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


def quote_age(value, now):
    try:
        if value.endswith(("+00", "-00")):
            value += ":00"
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo:
            return now - stamp.timestamp()
    except (ValueError, AttributeError, TypeError, OverflowError, OSError):
        pass
    return None


def refresh_due(value,now):
    age = quote_age(value,now)
    return age is not None and 2700<=age<3600


def current_quote(value, now):
    age = quote_age(value, now)
    return age is not None and 0 <= age < 3600


def pin_expiry(state, early):
    """Recompute the window from the last successful fetch, never from a cache read."""
    until = state.get("until", 0)
    fetched = state.get("pin_fetched")
    if fetched is None:
        # Only migrate legacy entries whose 15-minute TTL proves a successful fetch.
        fetched = state.get("early_attempt")
        if fetched is None or until != fetched + 900 or state.get("miss_at"):
            return until
    try:
        stamp = datetime.fromisoformat(state["updated"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError, OverflowError):
        return 0
    return min(stamp + 10800, fetched + (3600 if early else 900))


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
    composites = cooling = euro_wait = 0
    stale_pin = stale_euro = unchanged = 0
    failure = "接口或格式异常"

    # Bound this account's free-plan usage across persisted workflow snapshots.
    day_key = datetime.fromtimestamp(now,timezone.utc).date().isoformat()
    meter = history.get("_daily") or {}
    if meter.get("day") != day_key:
        meter = {"day":day_key,"left":100}
    history["_daily"] = meter
    meter["attempt"] = now
    budget = min(budget,meter["left"])

    def charge():
        nonlocal calls
        calls += 1
        meter["left"] = max(0,meter["left"]-1)

    def reconcile(response):
        nonlocal budget
        header = str(getattr(response,"headers",{}).get("x-ratelimit-requests-remaining",""))
        if header.isascii() and header.isdigit() and len(header)<=9:
            meter["left"] = min(meter["left"],int(header))
            budget = min(budget,calls+meter["left"])

    def account_status():
        nonlocal calls
        charge()
        try:
            response = requests.get("https://v3.football.api-sports.io/status",
                                    headers={"x-apisports-key":key},timeout=(5,8),allow_redirects=False)
            reconcile(response)
            data = response.json()
            if response.status_code != 200 or data.get("errors"):
                return "账户检查：" + diagnose(data.get("errors"),response.status_code)
            info = data["response"]
            active = info["subscription"]["active"]
            quota = info.get("requests",{})
            used, cap = quota.get("current_day"), quota.get("limit_day")
            if active is False:
                return "订阅未激活"
            if type(used) is int and type(cap) is int and used >= cap > 0:
                return "当日额度已用尽"
            if active is True:
                return "订阅有效，请核对接口权限和出口IP"
        except (requests.RequestException,ValueError,TypeError,AttributeError,KeyError):
            pass
        return "账户状态未确认"

    gate = history.get("_access") or {}
    recovered = False

    def fetch(resource, **params):
        nonlocal calls, failure, recovered
        charge()
        failure = resource+" 网络连接异常"
        r = requests.get("https://v3.football.api-sports.io/" + resource,
                         headers={"x-apisports-key": key}, params=params,
                         timeout=(5, 12), allow_redirects=False)
        reconcile(r)
        failure = f"{resource} HTTP {r.status_code}"
        try:
            obj = r.json()
        except ValueError:
            failure += "，非JSON响应"
            raise
        if r.status_code != 200 or obj.get("errors"):
            reason = diagnose(obj.get("errors"),r.status_code)
            failure += "，" + reason
            if reason.startswith(("访问被拒绝","请检查密钥","出口IP","来源域名","服务端已限制","账户未激活")):
                history["_access"] = {"attempt":now, "restricted":True}
                if reason.startswith("服务端已限制"):
                    history["_access"]["hard"] = True
            if calls < budget and (reason in ("访问被拒绝","请检查密钥及直连接口") or reason.startswith("服务端已限制")):
                acct = account_status()
                if acct == "账户检查：访问被拒绝":
                    failure += "，" + acct + "，请核对直连 API_FOOTBALL_KEY 与出口IP限制"
                elif acct and acct != "账户检查：" + reason:
                    failure += "，" + acct
            raise ValueError
        if not isinstance(obj["response"], list):
            raise ValueError
        if history.pop("_access",None):
            recovered = True
        return obj["response"]

    active = [j for j in matches if 1800 < (j.get("kickoff_ts") or 0) - now <= 86400]
    if not active:
        return "API-Football等待补采窗口（赛前24小时至30分钟）"
    pending = []
    for jc in active:
        if jc.get("backup_pin"):
            jc.pop("pin_updated", None)
        for field in ("backup_pin", "pin_cache_minutes", "pin_retry_minutes", "backup_euro_updated", "backup_euro"):
            jc.pop(field, None)
        source = primary(jc) or {}
        primary_pin = bool(triple(source.get("euro_pin")))
        if primary_pin and triple(source.get("euro")):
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
        early = ts-now > 27000
        if (triple(state.get("median")) and now < state.get("median_until",0)
                and current_quote(state.get("median_updated"),now) and not triple(source.get("euro"))):
            jc["backup_euro"] = state["median"]
            jc["backup_euro_updated"] = state.get("median_updated")
            reused += 1
        need_euro = not (triple(source.get("euro")) or triple(jc.get("backup_euro")))
        need_pin = not primary_pin
        if (need_pin and triple(state.get("prices")) and (now < pin_expiry(state, early)
                or (ts-now<=23400 and refresh_due(state.get("updated"),now)))
                and current_quote(state.get("updated"),now)):
            fetched = state.get("pin_fetched", state.get("early_attempt", now))
            jc["pin_cache_minutes"] = max(0, int((now-fetched)/60))
            jc["backup_pin"], jc["pin_updated"] = state["prices"], state["updated"]
            reused += int(not jc.get("backup_euro"))
            need_pin = False
        # Refresh cached backup lines without discarding a valid quote on failed probes.
        if ts-now<=23400 and meter["left"]>10 and now-state.get("attempt",0)>=1200:
            if jc.get("backup_pin") and refresh_due(jc.get("pin_updated"),now):
                need_pin = True
            if jc.get("backup_euro") and refresh_due(jc.get("backup_euro_updated"),now):
                need_euro = True
        if not need_pin:
            # A consensus-only retry must not replace a valid Pinnacle line.
            if not need_euro:
                continue
            if now-state.get("attempt", -86400) < (3600 if early else 1200):
                euro_wait += 1
                continue
            pending.append((ts, home, away, jc, state, True, False))
            continue
        # A missing line is not a reason to repeat the same call on every trigger.
        delay = 600 if ts-now<=7200 else 1200
        # Repeated supplier snapshots may still be stale after a successful request.
        if (not early and not history.get("_access") and not current_quote(state.get("updated"),now)
                and 0 <= now-state.get("pin_fetched",-86400) < delay):
            jc["pin_retry_minutes"] = math.ceil((state["pin_fetched"]+delay-now)/60)
            cooling += 1
            continue
        if not early and not history.get("_access") and 0 <= now-state.get("miss_at",-86400)<delay:
            jc["pin_retry_minutes"] = max(1, math.ceil((state["miss_at"] + delay - now)/60))
            cooling += 1
            continue
        if early and not history.get("_access") and 0 <= now-state.get("early_attempt",-86400) < 3600:
            jc["pin_retry_minutes"] = max(1, math.ceil((state["early_attempt"] + 3600 - now)/60))
            cooling += 1
            continue
        pending.append((ts, home, away, jc, state, need_euro, True))
    if not pending and not missing and not reused and not cooling and not euro_wait:
        return "API-Football无需补采（主源已覆盖）"
    if pending and not budget:
        return f"API-Football当日预算已用完，复用{reused}项"
    manual = os.getenv("BF45_TRIGGER")=="workflow_dispatch"
    delay = 1800 if gate.get("hard") or not manual else 600 if gate.get("restricted") else 0
    elapsed = now-gate.get("attempt",-1800)
    if pending and 0<=elapsed<delay:
        wait = math.ceil((delay-elapsed)/60)
        return f"API-Football上次访问被拒，暂停补采，约{wait}分钟后按需重试（复用{reused}场）"
    def priority(item):
        ts, _, _, _, state, _, need_pin = item
        left = ts-now
        tier = 0 if left<=7200 else 1 if left<=23400 else 2 if left<=27000 else 3
        age = quote_age(state.get("updated"), now)
        stale = age is not None and age >= 3600 and left <= 27000 and not state.get("miss_at")
        return tier, not need_pin, not stale, state.get("attempt",0), ts

    try:
        for index, (ts, home, away, jc, state, need_euro, need_pin) in enumerate(sorted(pending,key=priority)):
            if ts-now>27000 and meter["left"]<=10:
                deferred += len(pending)-index
                break
            day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
            if calls >= budget:
                deferred = len(pending) - index
                break
            if day not in fixtures:
                if calls + 2 > budget:
                    deferred += 1
                    continue
                fixtures[day] = fetch("fixtures", date=day, timezone="UTC")
            if calls>=budget:
                deferred += len(pending)-index
                break
            state["attempt"] = now
            if need_pin and ts-now > 27000:
                state["early_attempt"] = now
            ids = [f["fixture"]["id"] for f in fixtures[day]
                   if f["fixture"]["status"]["short"] == "NS"
                   and abs(f["fixture"]["timestamp"] - ts) <= 900
                   and normalize(f["teams"]["home"]["name"]) in home
                   and normalize(f["teams"]["away"]["name"]) in away]
            if len(ids) != 1:
                if need_pin:
                    state["miss_at"] = now
                unmatched += 1
                continue
            rows = fetch("odds", fixture=ids[0], bet=1)
            try:
                quote, composite, oldest = _quotes_with_time(rows, ids[0], time.time())
            except (ValueError, LookupError, TypeError, AttributeError, OverflowError):
                quote, composite = None, None
            received = time.time()
            if ts<=received+1800:
                continue
            # Keep a newer snapshot if a supplier rolls back. Never re-date an old price.
            prev_age = quote_age(state.get("median_updated"),received)
            if (need_euro and composite and triple(state.get("median")) and prev_age is not None
                    and 0<=prev_age<received-oldest):
                if not jc.get("backup_euro"):
                    jc["backup_euro"],jc["backup_euro_updated"] = state["median"],state["median_updated"]
                    if prev_age<3600:
                        reused += 1
                    else:
                        stale_euro += 1
                composite = None
            if need_euro and composite and jc.get("backup_euro") and oldest<=received-quote_age(jc["backup_euro_updated"],received):
                composite = None
            if need_euro and composite:
                jc["backup_euro"] = composite
                # Bound cache life by the oldest eligible provider update.
                jc["backup_euro_updated"] = datetime.fromtimestamp(oldest,timezone.utc).isoformat()
                state.update(median=composite, median_updated=jc["backup_euro_updated"],
                             median_until=min(oldest+10800,now+3600))
                if received-oldest<3600:
                    composites += 1
                else:
                    stale_euro += 1
            if not need_pin:
                continue
            prev_age = quote_age(state.get("updated"),received)
            if (quote and triple(state.get("prices")) and prev_age is not None
                    and 0<=prev_age<quote_age(quote[1],received)):
                jc["backup_pin"],jc["pin_updated"] = state["prices"],state["updated"]
                if state.get("pin_fetched"):
                    jc["pin_cache_minutes"] = max(0,int((received-state["pin_fetched"])/60))
                if prev_age>=3600:
                    stale_pin += 1
                state["miss_at"] = now
                unchanged += 1
                continue
            if jc.get("backup_pin") and (not quote or quote_age(quote[1],received)>=quote_age(jc["pin_updated"],received)):
                unchanged += 1
                continue
            if quote and ts > time.time() + 1800:
                jc["backup_pin"], jc["pin_updated"] = quote
                state.pop("miss_at",None)
                jc.pop("pin_cache_minutes",None)
                if current_quote(quote[1],received):
                    hits += 1
                else:
                    stale_pin += 1
                updated = datetime.fromisoformat(quote[1].replace("Z", "+00:00")).timestamp()
                state.update(prices=quote[0], updated=quote[1], pin_fetched=now,
                             until=min(updated+10800, now+(3600 if ts-now>27000 else 900)))
            else:
                state["miss_at"] = now
                invalid += 1
    except (requests.RequestException, ValueError, LookupError, TypeError, AttributeError, OverflowError):
        return f"API-Football补齐平博{hits}场，综合补充{composites}场（{calls}次请求），补采异常（{failure}），已停止补采"
    stats = [(stale_pin,"平博旧报价仅观察"),(stale_euro,"综合欧赔旧报价仅观察"),
             (unchanged,"平博未更新沿用缓存"),(euro_wait,"综合欧赔等待重试"), (cooling,"等待重试"), (composites,"另补综合欧赔"), (reused,"缓存"), (missing,"缺队名"), (unmatched,"未唯一匹配"),
             (invalid,"缺有效平博报价"), (deferred,"额度轮候")]
    detail = "".join(f"，{name}{count}场" for count, name in stats if count)
    if recovered:
        detail += "，已恢复接口访问"
    return f"API-Football补齐平博{hits}场（{calls}次请求）{detail}，日预算余{meter['left']}"
