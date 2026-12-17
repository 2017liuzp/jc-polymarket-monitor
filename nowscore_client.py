import os
import requests
from urllib.parse import urlsplit, parse_qs

_raw_relay = os.getenv("PROXY_500_URL", "").strip().strip('"').strip("'")
RELAY_BASE = _raw_relay if "://" in _raw_relay or not _raw_relay else "https://" + _raw_relay
RELAY_TOKEN = os.getenv("RELAY_TOKEN", "").strip()

EURO_URL = "https://m.nowscore.com/phone/txt/euroOdds_0_0.txt"
ASIAN_URL = "https://m.nowscore.com/phone/txt/asianOdds_0_0.txt"

# 捷报常见主流公司 ID（优先取这些公司，避免杂牌公司干扰）
PREFERRED_COMPANIES = ["8", "3", "24", "31", "23", "1"]  # Bet365 / 皇冠 / 沙巴 / 利记 / 金宝博 / 澳门


def goal_to_cn(val: str) -> str:
    """将捷报数字盘口转为易读盘口（如 0.75 -> 0.5/1，-0.5 -> -0.5）"""
    try:
        g = float(val)
    except (ValueError, TypeError):
        return str(val or "")
    sign = "-" if g < 0 else ""
    ag = abs(g)
    whole = int(ag)
    frac = round(ag - whole, 2)
    if frac == 0:
        return f"{sign}{whole}" if whole != 0 else "0"
    if frac == 0.25:
        return f"{sign}{whole}/{whole + 0.5:g}"
    if frac == 0.5:
        return f"{sign}{whole + 0.5:g}"
    if frac == 0.75:
        return f"{sign}{whole + 0.5:g}/{whole + 1}"
    return f"{sign}{ag:g}"


def _fetch_via_relay(target_url: str) -> str:
    if RELAY_BASE:
        try:
            params = {"url": target_url}
            target = urlsplit(RELAY_BASE)
            if RELAY_TOKEN and "token" not in parse_qs(target.query):
                if target.scheme != "https":
                    raise ValueError("单独配置的中转令牌仅通过 HTTPS 发送")
                params["token"] = RELAY_TOKEN
            r = requests.get(RELAY_BASE, params=params, timeout=(6, 12), allow_redirects=False)
            if r.status_code == 200 and r.text.strip():
                r.encoding = "utf-8"
                return r.text
        except (requests.RequestException, ValueError):
            pass
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://m.nowscore.com/",
    }
    r = requests.get(target_url, headers=headers, timeout=(6, 12))
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def _parse_nowscore_txt(raw_text: str, is_euro: bool) -> dict:
    """
    解析捷报 $$ / ! / ^ 三级分隔文本
    返回: {mId: {"home": ..., "away": ..., "state": ..., "odds": {cId: {...}}}}
    """
    if not raw_text:
        return {}
    domains = raw_text.split("$$")
    if len(domains) < 3:
        return {}

    matches = {}
    for rec in domains[1].split("!"):
        cols = rec.split("^")
        if len(cols) < 6:
            continue
        mid, lid, mtime, home, away, state = cols[0], cols[1], cols[2], cols[3], cols[4], cols[5]
        if state != "0":  # 只保留未开赛场次
            continue
        matches[mid] = {
            "mid": mid,
            "home": home.strip(),
            "away": away.strip(),
            "odds": {},
        }

    for rec in domains[2].split("!"):
        cols = rec.split("^")
        if len(cols) < 5:
            continue
        mid, cid = cols[0], cols[1]
        if mid not in matches:
            continue

        # 捷报部分接口 cols[2] 是赔率 ID（5位以上纯数字），自动跳过该列
        offset = 3 if (len(cols) >= 9 and cols[2].isdigit() and len(cols[2]) >= 5) else 2
        if len(cols) >= offset + 6:
            item = {
                "init": (cols[offset], cols[offset + 1], cols[offset + 2]),
                "live": (cols[offset + 3], cols[offset + 4], cols[offset + 5]),
            }
        elif len(cols) >= offset + 3:
            item = {
                "init": None,
                "live": (cols[offset], cols[offset + 1], cols[offset + 2]),
            }
        else:
            continue

        matches[mid]["odds"][cid] = item

    return matches


def _pick_company(odds_map: dict):
    for cid in PREFERRED_COMPANIES:
        if cid in odds_map:
            return cid, odds_map[cid]
    if odds_map:
        cid = next(iter(odds_map))
        return cid, odds_map[cid]
    return None, None


def _fmt_delta(a: str, b: str) -> str:
    try:
        diff = float(b) - float(a)
        if abs(diff) < 1e-6:
            return "平"
        return f"{diff:+.2f}"
    except (ValueError, TypeError):
        return "-"


def fetch_nowscore_odds_summary() -> list:
    """
    返回未开赛场次的欧亚指数及变化摘要列表，便于按队名匹配并提交给分析引擎
    """
    euro_data, asian_data = {}, {}
    euro_err = None
    try:
        euro_data = _parse_nowscore_txt(_fetch_via_relay(EURO_URL), is_euro=True)
    except Exception as e:
        euro_err = e
    try:
        asian_data = _parse_nowscore_txt(_fetch_via_relay(ASIAN_URL), is_euro=False)
    except Exception:
        asian_data = {}

    if not euro_data and not asian_data and euro_err is not None:
        raise euro_err

    results = []
    all_mids = list(dict.fromkeys(list(euro_data.keys()) + list(asian_data.keys())))
    for mid in all_mids:
        e_match = euro_data.get(mid) or {}
        a_match = asian_data.get(mid) or {}
        m = e_match or a_match
        _, e_item = _pick_company(e_match.get("odds", {}))
        _, a_item = _pick_company(a_match.get("odds", {}))

        euro_str = "无"
        if e_item:
            l_h, l_d, l_a = e_item["live"]
            if e_item["init"]:
                i_h, i_d, i_a = e_item["init"]
                euro_str = (
                    f"初({i_h}/{i_d}/{i_a}) -> 即({l_h}/{l_d}/{l_a}) "
                    f"[主{_fmt_delta(i_h, l_h)} 平{_fmt_delta(i_d, l_d)} 客{_fmt_delta(i_a, l_a)}]"
                )
            else:
                euro_str = f"即({l_h}/{l_d}/{l_a})"

        asian_str = "无"
        if a_item:
            l_g, l_hw, l_aw = a_item["live"]
            if a_item["init"]:
                i_g, i_hw, i_aw = a_item["init"]
                asian_str = (
                    f"初({goal_to_cn(i_g)} | {i_hw}/{i_aw}) -> 即({goal_to_cn(l_g)} | {l_hw}/{l_aw}) "
                    f"[主水{_fmt_delta(i_hw, l_hw)} 客水{_fmt_delta(i_aw, l_aw)}]"
                )
            else:
                asian_str = f"即({goal_to_cn(l_g)} | {l_hw}/{l_aw})"

        results.append({
            "mid": mid,
            "home": m["home"],
            "away": m["away"],
            "euro_text": euro_str,
            "asian_text": asian_str,
        })

    return results


if __name__ == "__main__":
    rows = fetch_nowscore_odds_summary()
    print(f"共抓到未开赛场次: {len(rows)}")
    for r in rows[:5]:
        print(f"{r['home']} vs {r['away']} | 欧赔: {r['euro_text']} | 亚指: {r['asian_text']}")
