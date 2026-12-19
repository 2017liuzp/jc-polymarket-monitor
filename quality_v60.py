"""Pure quality checks, optional independent 1X2 feed and post-match summaries."""
from datetime import datetime, timezone
import re
from statistics import median
from urllib.parse import urlsplit

import requests
import market_v4 as market


def transition(old, level, reasons):
    ranks = {"值得关注": 1, "重大异动": 2}
    rank = ranks.get(level, 0)
    keys = sorted({re.sub(r"[+$0-9.,%()]+$", "", r) for r in reasons}) if rank else []
    state = dict(rank=rank, keys=keys)
    if old is None:
        label = "基线" if rank else ""
    elif not rank:
        label = "解除" if old["rank"] else ""
    elif not old["rank"]:
        label = "新增"
    elif rank > old["rank"]:
        label = "升级"
    elif rank < old["rank"]:
        label = "降级"
    elif keys != old["keys"]:
        label = "变更"
    else:
        label = "持续"
    return label, state


def citation(note):
    # Do not fetch model-provided URLs or trust citation text as team news.
    if not note:
        return ""
    try:
        u = urlsplit(str(note).split()[-1])
        if u.scheme=="https" and not u.username and u.hostname and re.fullmatch(r"[a-z0-9.-]+[.][a-z]+",u.hostname):
            return f"伤停引文 {u.hostname}（内容未独立核实）"
    except (IndexError,ValueError):
        pass
    return "伤停引用无效，未采信"


def citation_detail(note):
    # Display-only summary + source link for the human reader. Never fed back to the AI brief.
    if not note:
        return None
    parts = str(note).split()
    if len(parts) < 2:
        return None
    url = parts[-1]
    try:
        u = urlsplit(url)
    except ValueError:
        return None
    if not (u.scheme=="https" and not u.username and u.hostname and len(url)<=300
            and re.fullmatch(r"[a-z0-9.-]+[.][a-z]+",u.hostname)):
        return None
    text = re.sub(r"https?://\S+|\[ref_\d+\]", "", " ".join(parts[:-1]))
    text = re.sub(r"[\x00-\x1f\x7f]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ：:-—")[:120]
    if not text:
        return None
    return dict(text=text, url=url, host=u.hostname)


def extra_feed(key, previous, now):
    if not key:
        return [], {}, ""
    if now < previous.get("until",0):
        return [], previous, "iSports等待重试"
    try:
        response = requests.get("https://api.isportsapi.com/sport/football/odds/european/all",
                                params={"api_key":key,"day":1},timeout=(4,12),allow_redirects=False)
        if response.status_code != 200:
            raise ValueError()
        payload = response.json()
        if str(payload.get("code",0))!="0" or not isinstance(payload.get("data"),list):
            raise ValueError()
        return payload["data"], {"until":now+90}, "iSports已查询"
    except (requests.RequestException, ValueError, AttributeError):
        return [], {"until":now+1800}, "iSports未获取数据，暂停30分钟"


def extra_consensus(rows, kickoff, home, away, normalize, now):
    if not home or not away or home & away or kickoff-now<=1800:
        return None
    hits = [r for r in rows if isinstance(r,dict) and isinstance(r.get("matchTime"),int)
            and abs(r["matchTime"]-kickoff)<=900 and isinstance(r.get("homeName"),str)
            and isinstance(r.get("awayName"),str) and normalize(r["homeName"]) in home
            and normalize(r["awayName"]) in away]
    if len(hits)!=1 or not isinstance(hits[0].get("odds"),list):
        return None
    books = {}
    for row in hits[0]["odds"]:
        if not isinstance(row,dict):
            continue
        stamp = row.get("changeTime")
        if not isinstance(stamp,int) or not 0<=now-stamp<3600:
            continue
        details = row.get("oddsDetail")
        for entry in details if isinstance(details,list) else [details]:
            fields = str(entry).split(",")
            if len(fields)<8 or not fields[0].isdigit():
                continue
            name = re.sub(r"[^a-z0-9]","",fields[1].lower())
            if not name or name.startswith(("pinn","betfair","ps3838","pinny")):
                continue
            prices = market.triple(fields[5:8])
            if prices and stamp>books.get(fields[0],(0,))[0]:
                books[fields[0]] = (stamp,prices,name)
    if len({v[2] for v in books.values()})<3:
        return None
    unique = {v[2]:v for v in sorted(books.values())}
    return ([median(col) for col in zip(*(v[1] for v in unique.values()))],
            datetime.fromtimestamp(min(v[0] for v in unique.values()),timezone.utc).isoformat())


def quality_report(rows):
    # Each row is the final pre-freeze prediction for one settled fixture in a phase.
    grades, sources = {}, {}
    for row in rows:
        for key, age in row.get("_ages",{}).items():
            feed = row.get("_feeds",{}).get(key) or "未知"
            src = sources.setdefault(key+"@"+feed,dict(observed=0,valid=0,ages=[]))
            src["observed"] += 1
            src["valid"] += int(key in row["_valid"])
            if isinstance(age,(int,float)) and age>=0:
                src["ages"].append(age)
        try:
            probs = [float(row["model_"+side]) for side in "hda"]
            actual = ("主胜","平局","客胜").index(row["result"])
        except (KeyError,TypeError,ValueError):
            continue
        if probs.count(max(probs))!=1 or not all(0<=p<=1 for p in probs) or abs(sum(probs)-1)>.001:
            continue
        grade = row.get("_grade") or "未知"
        brier = sum((p-int(i==actual))**2 for i,p in enumerate(probs))
        grades.setdefault(grade,[]).append((max(probs),int(probs.index(max(probs))==actual),brier))
    for src in sources.values():
        ages = src.pop("ages")
        src["median_age_min"] = round(median(ages)/60,1) if ages else None
    return dict(sample_size=len(rows),sources=sources,grades={g:dict(n=len(v),mean_confidence=sum(p for p,_,_ in v)/len(v),
                hit_rate=sum(h for _,h,_ in v)/len(v),brier=sum(b for _,_,b in v)/len(v))
                for g,v in grades.items()})
