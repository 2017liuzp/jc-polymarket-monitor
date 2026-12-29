import csv
import glob
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BJ_TZ = timezone(timedelta(hours=8))
# 优先竞彩赛事导出（带周X编号，匹配最准），其次兼容“今日赛事”等其它导出
CSV_PATTERNS = ("足球_竞彩赛事_*.csv", "足球_*赛事_*.csv")
BIG_TRADE_PATTERNS = {
    "标盘": ("标盘_竞彩赛事_*.csv", "标盘_*赛事_*.csv"),
    "大小": ("大小_竞彩赛事_*.csv", "大小_*赛事_*.csv"),
    "亚盘": ("亚盘_竞彩赛事_*.csv", "亚盘_*赛事_*.csv"),
}


def _parse_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = str(val).replace(",", "").replace("%", "").replace("$", "").strip()
    if not s or s == "-":
        return None
    try:
        return float(s)
    except (ValueError, TypeError):
        return None


def _parse_int(val: str | None) -> int:
    v = _parse_float(val)
    return int(round(v)) if v is not None else 0


def find_latest_bfindex_csv(biz_date: str | None = None, max_age_hours: float = 36.0) -> str | None:
    """
    自动查找最新的 BFindex 导出 CSV，优先级：
    1. 环境变量 BFINDEX_CSV_PATH
    2. 本机下载目录 ~/Downloads/足球_*赛事_*.csv（仅取最近 max_age_hours 小时内、最新修改的文件，兼容浏览器自动加的 "(1)" 后缀）
    3. 项目目录 ./bfindex_data/ 或根目录（云端 GitHub Actions 使用）
    """
    env_path = os.getenv("BFINDEX_CSV_PATH", "").strip().strip('"').strip("'")
    if env_path and os.path.isfile(env_path):
        return env_path

    base_dir = Path(__file__).resolve().parent
    downloads = Path.home() / "Downloads"
    # 本机下载目录优先（刚导出的最新），其次是仓库内 bfindex_data（云端使用）
    search_dirs = [downloads, base_dir / "bfindex_data", base_dir]
    now_ts = time.time()
    candidates = []
    seen = set()
    for priority, d in enumerate(search_dirs):
        if not d.is_dir():
            continue
        for pat_rank, pat in enumerate(CSV_PATTERNS):
            for fp in glob.glob(str(d / pat)):
                if fp in seen:
                    continue
                seen.add(fp)
                try:
                    mtime = os.path.getmtime(fp)
                except OSError:
                    continue
                # 云端 checkout 后 mtime 无意义，只对下载目录做时效过滤；仓库内文件靠开赛时间过滤
                if d == downloads and (now_ts - mtime) > max_age_hours * 3600:
                    continue
                date_hit = 0 if (biz_date and biz_date in os.path.basename(fp)) else 1
                candidates.append((priority, pat_rank, -mtime, date_hit, fp))

    if not candidates:
        return None
    candidates.sort()
    return candidates[0][4]


def _parse_header_kickoff(header: str) -> float | None:
    m = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2}),?\s*(\d{1,2}):(\d{2})", header or "")
    if not m:
        return None
    try:
        y, mo, d, hh, mm = map(int, m.groups())
        return datetime(y, mo, d, hh, mm, tzinfo=BJ_TZ).timestamp()
    except ValueError:
        return None


def _read_csv_rows(csv_path: str) -> list[list[str]]:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            with open(csv_path, "r", encoding=enc, newline="") as f:
                return list(csv.reader(f))
        except UnicodeDecodeError:
            continue
    return []


def _parse_side_row(row: list[str], key: str) -> dict:
    cols = (row + [""] * 11)[:11]
    bid_vol = _parse_int(cols[1])
    bid_price = _parse_float(cols[2])
    ask_vol = _parse_int(cols[3])
    ask_price = _parse_float(cols[4])
    vol = _parse_int(cols[5])
    pct = _parse_float(cols[6]) or 0.0
    price = _parse_float(cols[7])
    bf_idx = _parse_int(cols[8]) if _parse_float(cols[8]) is not None else None
    pnl = _parse_float(cols[9])
    kelly = _parse_float(cols[10])
    return {
        "key": key,
        "name": cols[0].strip(),
        "bid_vol": bid_vol,
        "bid_price": bid_price,
        "ask_vol": ask_vol,
        "ask_price": ask_price,
        "vol": vol,
        "prop": cols[6].strip() or f"{pct:.0f}%",
        "pct": pct,
        "price": price,
        "index": bf_idx,
        "pnl": pnl,
        "kelly": kelly,
    }


def _extract_ah_line(label: str) -> float | None:
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*$", (label or "").strip())
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def parse_bfindex_csv(csv_path: str) -> dict[str, dict]:
    """解析 BFindex 导出的竞彩赛事 CSV，返回 {match_num: {...}}"""
    rows = _read_csv_rows(csv_path)
    if not rows:
        return {}

    blocks: list[list[list[str]]] = []
    cur_block: list[list[str]] = []
    for row in rows:
        if not row or not any(c.strip() for c in row):
            continue
        if len(row) >= 6 and "买家挂牌" in row[1] and "成交量" in row[5]:
            if cur_block:
                blocks.append(cur_block)
            cur_block = [row]
        elif cur_block:
            cur_block.append(row)
    if cur_block:
        blocks.append(cur_block)

    result: dict[str, dict] = {}
    for blk in blocks:
        if len(blk) < 4:
            continue
        header = blk[0][0].strip()
        m_num = re.search(r"(周[一二三四五六日]\d{3})", header)
        match_num = m_num.group(1) if m_num else ""

        home_side = _parse_side_row(blk[1], "主")
        draw_side = _parse_side_row(blk[2], "平")
        away_side = _parse_side_row(blk[3], "客")
        ranks = draw_side["name"]
        draw_side["name"] = "平局"

        sides = [home_side, draw_side, away_side]
        total_vol = sum(s["vol"] for s in sides)

        ou_data = None
        ah_ratio = ""
        ah_start = 4
        if len(blk) >= 6 and re.search(r"大[於于]", blk[4][0]) and re.search(r"小[於于]", blk[5][0]):
            over_s = _parse_side_row(blk[4], "大")
            under_s = _parse_side_row(blk[5], "小")
            lm = re.search(r"(\d+(?:\.\d+)?)", blk[4][0])
            line_lbl = f"{lm.group(1)}球" if lm else "2.5球"
            ou_data = {
                "line": line_lbl,
                "total_vol": over_s["vol"] + under_s["vol"],
                "over": over_s,
                "under": under_s,
            }
            if len(blk[5]) >= 11 and "%" in blk[5][10]:
                ah_ratio = blk[5][10].strip()
            ah_start = 6

        # 解析必发亚盘成对盘口（主/客连续两行）
        ah_pairs = []
        ah_rows = blk[ah_start:]
        for i in range(0, len(ah_rows) - 1, 2):
            h_ah = _parse_side_row(ah_rows[i], "主亚")
            a_ah = _parse_side_row(ah_rows[i + 1], "客亚")
            pair_vol = h_ah["vol"] + a_ah["vol"]
            if pair_vol <= 0:
                continue
            h_line = _extract_ah_line(h_ah["name"])
            prices = [p for p in (h_ah["price"], a_ah["price"]) if p and p > 1.0]
            # 优先识别主流均衡盘口（至少一侧价位在 1.35~3.50 且无 1.08 极端刷量）
            is_main = bool(prices and any(1.35 <= p <= 3.50 for p in prices) and all(p >= 1.20 for p in prices))
            ah_pairs.append({
                "line": f"{h_line:+g}" if (h_line is not None and h_line != 0) else ("0" if h_line == 0 else ""),
                "is_main": is_main,
                "total_vol": pair_vol,
                "home": h_ah,
                "away": a_ah,
            })

        ah_pairs.sort(key=lambda x: (0 if x["is_main"] else 1, -x["total_vol"]))
        ah_top = ah_pairs[:3]

        item = {
            "match_num": match_num,
            "header": header,
            "kickoff_ts": _parse_header_kickoff(header),
            "home": home_side["name"],
            "away": away_side["name"],
            "ranks": ranks if "[" in ranks else "",
            "total_vol": total_vol,
            "sides": sides,
            "ou": ou_data,
            "ah_ratio": ah_ratio,
            "ah_top": ah_top,
        }
        key = match_num or f"{home_side['name']}_{away_side['name']}"
        result[key] = item

    return result


def filter_fresh_matches(data: dict[str, dict], past_hours: float = 3.0, future_hours: float = 48.0) -> dict[str, dict]:
    """只保留开赛时间在 [现在-3h, 现在+48h] 内的场次，防止旧文件的“周二001”串到下周"""
    now_ts = time.time()
    fresh = {}
    for k, v in data.items():
        ko = v.get("kickoff_ts")
        if ko is None or (now_ts - past_hours * 3600) <= ko <= (now_ts + future_hours * 3600):
            fresh[k] = v
    return fresh


def load_latest_bfindex_data(biz_date: str | None = None) -> tuple[dict[str, dict], str]:
    path = find_latest_bfindex_csv(biz_date=biz_date)
    if not path:
        return {}, ""
    try:
        raw = parse_bfindex_csv(path)
        data = filter_fresh_matches(raw)
        fname = os.path.basename(path)
        if not data:
            if raw:
                print(f"[BFindex] {fname} 中 {len(raw)} 场均已过期，已忽略")
            return {}, ""
        try:
            exported = datetime.fromtimestamp(os.path.getmtime(path), BJ_TZ).strftime("%m-%d %H:%M")
        except OSError:
            exported = ""
        when = f" 导出于{exported}" if exported and "Downloads" in path else ""
        return data, f"BFindex导出 {len(data)} 场({fname}{when})"
    except Exception as e:
        print(f"[BFindex] 解析 {path} 异常: {type(e).__name__}: {e}")
        return {}, ""


def _fmt_price(p: float | None) -> str:
    return f"{p:.2f}" if (p is not None and p > 0) else "-"


def extract_bfindex_snapshot(bfi: dict | None) -> dict[str, Any] | None:
    """提取 BFindex 紧凑快照（标盘/大小/核心亚盘），用于跨轮追踪指数、盈亏、成交与挂牌变化。"""
    if not isinstance(bfi, dict) or not bfi.get("sides"):
        return None
    sides_snap: dict[str, dict[str, Any]] = {}
    for s in bfi.get("sides") or []:
        k = str(s.get("key") or "").strip()
        if not k:
            continue
        sides_snap[k] = {
            "vol": int(s.get("vol") or 0),
            "pct": float(s.get("pct") or 0.0),
            "price": s.get("price"),
            "index": s.get("index"),
            "pnl": s.get("pnl"),
            "kelly": s.get("kelly"),
            "bid_vol": int(s.get("bid_vol") or 0),
            "ask_vol": int(s.get("ask_vol") or 0),
        }
    ou_snap = None
    ou = bfi.get("ou")
    if isinstance(ou, dict) and ou.get("over") and ou.get("under"):
        def _side_ou(d: dict) -> dict[str, Any]:
            return {
                "vol": int(d.get("vol") or 0),
                "pct": float(d.get("pct") or 0.0),
                "price": d.get("price"),
                "index": d.get("index"),
                "pnl": d.get("pnl"),
                "bid_vol": int(d.get("bid_vol") or 0),
                "ask_vol": int(d.get("ask_vol") or 0),
            }
        ou_snap = {
            "line": str(ou.get("line") or ""),
            "total_vol": int(ou.get("total_vol") or 0),
            "over": _side_ou(ou["over"]),
            "under": _side_ou(ou["under"]),
        }
    ah_snap: dict[str, dict[str, Any]] = {}
    for p in bfi.get("ah_top") or []:
        line = str(p.get("line") or "").strip()
        if not line:
            continue
        h, a = p.get("home") or {}, p.get("away") or {}
        ah_snap[line] = {
            "total_vol": int(p.get("total_vol") or 0),
            "h_vol": int(h.get("vol") or 0),
            "a_vol": int(a.get("vol") or 0),
            "h_pct": float(h.get("pct") or 0.0),
            "a_pct": float(a.get("pct") or 0.0),
            "h_price": h.get("price"),
            "a_price": a.get("price"),
        }
    return {
        "total_vol": int(bfi.get("total_vol") or 0),
        "ah_ratio": str(bfi.get("ah_ratio") or ""),
        "sides": sides_snap,
        "ou": ou_snap,
        "ah": ah_snap,
    }


def _num_delta(cur: Any, old: Any, ndigits: int = 2) -> float | None:
    if cur is None or old is None:
        return None
    try:
        return round(float(cur) - float(old), ndigits)
    except (TypeError, ValueError):
        return None


def _fmt_k(amt: int) -> str:
    sign = "+" if amt > 0 else ("-" if amt < 0 else "")
    v = abs(amt)
    return f"{sign}${v/1000:.1f}k" if v >= 1000 else f"{sign}${v:,}"


def _diff_bf_pair(cur: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    std: dict[str, dict[str, Any]] = {}
    std_hi: list[str] = []
    ou_hi: list[str] = []
    ah_hi: list[str] = []
    d_total = int(cur.get("total_vol") or 0) - int(base.get("total_vol") or 0)
    if abs(d_total) >= 3000:
        std_hi.append(f"标盘总成交{_fmt_k(d_total)}")

    side_names = {"主": "主胜", "平": "平局", "客": "客胜"}
    for k in ("主", "平", "客"):
        cs = (cur.get("sides") or {}).get(k)
        bs = (base.get("sides") or {}).get(k)
        if not cs or not bs:
            continue
        d_idx = _num_delta(cs.get("index"), bs.get("index"), 0)
        d_pnl = _num_delta(cs.get("pnl"), bs.get("pnl"), 1)
        d_vol = int(cs.get("vol") or 0) - int(bs.get("vol") or 0)
        d_pct = _num_delta(cs.get("pct"), bs.get("pct"), 1)
        d_price = _num_delta(cs.get("price"), bs.get("price"), 2)
        d_bid = int(cs.get("bid_vol") or 0) - int(bs.get("bid_vol") or 0)
        d_ask = int(cs.get("ask_vol") or 0) - int(bs.get("ask_vol") or 0)
        std[k] = {
            "d_index": int(d_idx) if d_idx is not None else None,
            "d_pnl": d_pnl,
            "d_vol": d_vol,
            "d_pct": d_pct,
            "d_price": d_price,
            "d_bid": d_bid,
            "d_ask": d_ask,
        }
        cn = side_names[k]
        if d_idx is not None and abs(d_idx) >= 5:
            std_hi.append(f"{cn}指数{bs['index']}→{cs['index']}({int(d_idx):+d})")
        if d_price is not None and abs(d_price) >= 0.05:
            std_hi.append(f"{cn}价位{bs['price']:.2f}→{cs['price']:.2f}({d_price:+.2f})")
        if d_pct is not None and abs(d_pct) >= 4.0 and cs["vol"] >= 3000:
            std_hi.append(f"{cn}成交占比{bs['pct']:.0f}%→{cs['pct']:.0f}%({d_pct:+.0f}%)")
        if d_pnl is not None and abs(d_pnl) >= 15.0:
            std_hi.append(f"{cn}来源盈亏{bs['pnl']:+.1f}→{cs['pnl']:+.1f}")
        if abs(d_bid) >= 5000:
            std_hi.append(f"{cn}买挂{_fmt_k(d_bid)}")
        if abs(d_ask) >= 5000:
            std_hi.append(f"{cn}卖挂{_fmt_k(d_ask)}")

    ou_diff: dict[str, Any] | None = None
    c_ou, b_ou = cur.get("ou"), base.get("ou")
    if isinstance(c_ou, dict) and isinstance(b_ou, dict) and c_ou.get("line") == b_ou.get("line"):
        d_ou_tot = int(c_ou.get("total_vol") or 0) - int(b_ou.get("total_vol") or 0)
        ou_diff = {"line": c_ou["line"], "d_total_vol": d_ou_tot}
        for sk, cn in (("over", f"大{c_ou['line']}"), ("under", f"小{c_ou['line']}")):
            co, bo = c_ou.get(sk) or {}, b_ou.get(sk) or {}
            d_idx = _num_delta(co.get("index"), bo.get("index"), 0)
            d_pnl = _num_delta(co.get("pnl"), bo.get("pnl"), 1)
            d_vol = int(co.get("vol") or 0) - int(bo.get("vol") or 0)
            d_pct = _num_delta(co.get("pct"), bo.get("pct"), 1)
            d_price = _num_delta(co.get("price"), bo.get("price"), 2)
            ou_diff[sk] = {
                "d_index": int(d_idx) if d_idx is not None else None,
                "d_pnl": d_pnl,
                "d_vol": d_vol,
                "d_pct": d_pct,
                "d_price": d_price,
            }
            if d_idx is not None and abs(d_idx) >= 5:
                ou_hi.append(f"{cn}指数{bo['index']}→{co['index']}({int(d_idx):+d})")
            if d_price is not None and abs(d_price) >= 0.05:
                ou_hi.append(f"{cn}价位{bo['price']:.2f}→{co['price']:.2f}({d_price:+.2f})")
        if abs(d_ou_tot) >= 2000:
            ou_hi.append(f"大小({c_ou['line']})成交{_fmt_k(d_ou_tot)}")

    ah_diff: dict[str, dict[str, Any]] = {}
    c_ah, b_ah = cur.get("ah") or {}, base.get("ah") or {}
    for line, ca in c_ah.items():
        ba = b_ah.get(line)
        if not ba:
            continue
        d_tot = int(ca.get("total_vol") or 0) - int(ba.get("total_vol") or 0)
        d_hpct = _num_delta(ca.get("h_pct"), ba.get("h_pct"), 1)
        d_hp = _num_delta(ca.get("h_price"), ba.get("h_price"), 2)
        d_ap = _num_delta(ca.get("a_price"), ba.get("a_price"), 2)
        ah_diff[line] = {
            "d_total_vol": d_tot,
            "d_h_pct": d_hpct,
            "d_h_price": d_hp,
            "d_a_price": d_ap,
        }
        if d_hpct is not None and abs(d_hpct) >= 6.0 and ca["total_vol"] >= 2000:
            ah_hi.append(f"亚盘({line})主占比{ba['h_pct']:.0f}%→{ca['h_pct']:.0f}%({d_hpct:+.0f}%)")
        elif abs(d_tot) >= 4000:
            ah_hi.append(f"亚盘({line})成交{_fmt_k(d_tot)}")

    highlights = std_hi[:4] + ou_hi[:2] + ah_hi[:2]
    unchanged = (
        d_total == 0
        and all((v.get("d_index") or 0) == 0 and (v.get("d_price") or 0) == 0 and (v.get("d_bid") or 0) == 0 and (v.get("d_ask") or 0) == 0 for v in std.values())
        and (ou_diff is None or ou_diff.get("d_total_vol", 0) == 0)
        and all(v.get("d_total_vol", 0) == 0 for v in ah_diff.values())
    )
    return {
        "d_total_vol": d_total,
        "std": std,
        "ou": ou_diff,
        "ah": ah_diff,
        "highlights": highlights,
        "unchanged": unchanged,
    }


def compute_bfindex_changes(
    cur_bfi: dict | None,
    prev_snap: dict[str, Any] | None = None,
    init_snap: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    对比上一轮快照（prev）与首次快照（init），计算 BFindex 标盘/大小/核心亚盘的
    指数、盈亏、成交量、价位、挂牌墙与占比跨轮变化。
    """
    cur_snap = extract_bfindex_snapshot(cur_bfi)
    if not cur_snap:
        return None
    vs_prev = _diff_bf_pair(cur_snap, prev_snap) if isinstance(prev_snap, dict) and prev_snap.get("sides") else None
    vs_init = _diff_bf_pair(cur_snap, init_snap) if isinstance(init_snap, dict) and init_snap.get("sides") else None
    if vs_prev is None and vs_init is None:
        return None

    # Deduplicate when init_snap == prev_snap (2nd round)
    same_base = bool(prev_snap and init_snap and prev_snap == init_snap)
    prev_txt = "；".join((vs_prev or {}).get("highlights") or [])
    init_txt = "" if same_base else "；".join((vs_init or {}).get("highlights") or [])

    return {
        "vs_prev": vs_prev,
        "vs_init": None if same_base else vs_init,
        "prev_summary": prev_txt,
        "init_summary": init_txt,
        "has_changes": bool(prev_txt or init_txt),
    }


def build_bfindex_html(bfi: dict | None, bf500: dict | None = None) -> str:
    if not bfi or not bfi.get("sides"):
        return ""
    changes = bfi.get("changes") if isinstance(bfi.get("changes"), dict) else None
    vs_prev = (changes.get("vs_prev") or {}) if changes else {}
    std_ch = vs_prev.get("std") or {}
    ou_ch = vs_prev.get("ou") or {}
    ah_ch = vs_prev.get("ah") or {}

    def _d_idx_html(d: int | None) -> str:
        if d is None or abs(d) < 3:
            return ""
        c = "#b91c1c" if d > 0 else "#15803d"
        arr = "↑" if d > 0 else "↓"
        return f"<span style='color:{c};font-weight:700;font-size:10.5px;margin-left:2px;'>{arr}{abs(d)}</span>"

    def _d_price_html(d: float | None) -> str:
        if d is None or abs(d) < 0.03:
            return ""
        c = "#0369a1" if d < 0 else "#b45309"
        arr = "↓" if d < 0 else "↑"
        return f"<span style='color:{c};font-size:10.5px;margin-left:2px;'>{arr}{abs(d):.2f}</span>"

    def _d_vol_html(d: int | None) -> str:
        if not d or abs(d) < 1000:
            return ""
        c = "#0369a1" if d > 0 else "#64748b"
        return f"<span style='color:{c};font-size:10.5px;margin-left:3px;'>{_fmt_k(d)}</span>"

    rows = []
    for idx_i, s in enumerate(bfi["sides"]):
        row_bg = "#ffffff" if idx_i % 2 == 0 else "#fffbf5"
        sch = std_ch.get(s.get("key") or "") or {}
        idx_v = s.get("index")
        idx_bg = "#fee2e2" if (idx_v is not None and idx_v >= 60) else ("#e0f2fe" if (idx_v is not None and idx_v >= 45) else "#f1f5f9")
        idx_c = "#b91c1c" if (idx_v is not None and idx_v >= 60) else ("#0369a1" if (idx_v is not None and idx_v >= 45) else "#334155")
        pnl_v = s.get("pnl")
        pnl_c = "#dc2626" if (pnl_v is not None and pnl_v < 0) else "#15803d"
        pnl_txt = f"{pnl_v:+.1f}" if pnl_v is not None else "-"
        kelly_txt = f"{s['kelly']:.2f}" if s.get("kelly") is not None else "-"
        bid_txt = f"买${s['bid_vol']:,}@{_fmt_price(s['bid_price'])}" if s["bid_vol"] or s["bid_price"] else "买-"
        ask_txt = f"卖${s['ask_vol']:,}@{_fmt_price(s['ask_price'])}" if s["ask_vol"] or s["ask_price"] else "卖-"
        idx_badge = f"<span style='display:inline-block;background:{idx_bg};color:{idx_c};font-weight:700;padding:1px 5px;border-radius:3px;font-size:11px;'>指{idx_v if idx_v is not None else '-'}</span>{_d_idx_html(sch.get('d_index'))}"
        short_name = str(s["name"] or "")[:5]
        rows.append(f"""
        <tr style="background:{row_bg};">
          <td style="padding:6px 6px;border-bottom:1px solid #f1f5f9;vertical-align:middle;">
            <div style="font-weight:700;color:#0f172a;font-size:12.5px;">{s['key']}({short_name})</div>
            <div style="color:#64748b;font-size:11.5px;">@{_fmt_price(s['price'])}{_d_price_html(sch.get('d_price'))}</div>
          </td>
          <td style="padding:6px 5px;border-bottom:1px solid #f1f5f9;text-align:right;font-size:11.5px;line-height:1.45;vertical-align:middle;">
            <div style="color:#15803d;">{bid_txt}</div>
            <div style="color:#b91c1c;">{ask_txt}</div>
          </td>
          <td style="padding:6px 5px;border-bottom:1px solid #f1f5f9;text-align:right;line-height:1.45;vertical-align:middle;">
            <div style="font-weight:700;color:#0f172a;font-size:12.5px;">${s['vol']:,}{_d_vol_html(sch.get('d_vol'))}</div>
            <div style="color:#64748b;font-size:11.5px;">{s['prop']} {idx_badge}</div>
          </td>
          <td style="padding:6px 6px;border-bottom:1px solid #f1f5f9;text-align:right;line-height:1.45;vertical-align:middle;">
            <div style="color:{pnl_c};font-weight:700;font-size:12.5px;">{pnl_txt}</div>
            <div style="color:#64748b;font-size:11.5px;">凯{kelly_txt}</div>
          </td>
        </tr>""")

    extra_blocks = []
    if changes and changes.get("has_changes"):
        from html import escape as _esc
        ch_lines = []
        if changes.get("prev_summary"):
            ch_lines.append(f"<b>较上轮：</b>{_esc(changes['prev_summary'])}")
        if changes.get("init_summary"):
            ch_lines.append(f"<b>较初录：</b>{_esc(changes['init_summary'])}")
        if ch_lines:
            extra_blocks.append(
                "<div style='padding:6px 10px;background:#f8fafc;border-top:1px solid #fed7aa;font-size:11.5px;color:#334155;line-height:1.55;'>"
                "<strong style='color:#0369a1;'>📈 必发指数跨轮变化</strong><br/>"
                + "<br/>".join(ch_lines)
                + "</div>"
            )
    ou = bfi.get("ou")
    if ou and ou.get("total_vol", 0) > 0:
        ov, un = ou["over"], ou["under"]
        ov_pnl = f"{ov['pnl']:+.1f}" if ov.get("pnl") is not None else "-"
        un_pnl = f"{un['pnl']:+.1f}" if un.get("pnl") is not None else "-"
        ov_c = ou_ch.get("over") or {}
        un_c = ou_ch.get("under") or {}
        extra_blocks.append(
            f"<div style='padding:7px 10px;background:#fffbeb;border-top:1px solid #fed7aa;font-size:12.5px;color:#78350f;line-height:1.65;'>"
            f"<strong style='color:#9a3412;'>⚽ 必发大小({ou['line']})</strong> <span style='color:#92400e;font-size:11.5px;'>(总${ou['total_vol']:,}{_d_vol_html(ou_ch.get('d_total_vol'))})</span><br/>"
            f"<span style='display:inline-block;background:#dcfce7;color:#15803d;font-weight:700;padding:1px 6px;border-radius:3px;margin-right:4px;font-size:12px;'>大{ov['prop']}</span>"
            f"<b>${ov['vol']:,}</b> @{_fmt_price(ov['price'])}{_d_price_html(ov_c.get('d_price'))} · 指<b>{ov.get('index','-')}</b>{_d_idx_html(ov_c.get('d_index'))} · 盈亏<b>{ov_pnl}</b><br/>"
            f"<span style='display:inline-block;background:#dbeafe;color:#1d4ed8;font-weight:700;padding:1px 6px;border-radius:3px;margin-right:4px;font-size:12px;'>小{un['prop']}</span>"
            f"<b>${un['vol']:,}</b> @{_fmt_price(un['price'])}{_d_price_html(un_c.get('d_price'))} · 指<b>{un.get('index','-')}</b>{_d_idx_html(un_c.get('d_index'))} · 盈亏<b>{un_pnl}</b>"
            f"</div>"
        )

    ah_top = bfi.get("ah_top") or []
    if ah_top:
        ah_rows = []
        for p in ah_top:
            h, a = p["home"], p["away"]
            ac = ah_ch.get(str(p.get("line") or "")) or {}
            h_hi = "background:#fef3c7;" if h["pct"] >= 65 else ""
            a_hi = "background:#fef3c7;" if a["pct"] >= 65 else ""
            dhp = ac.get("d_h_pct")
            hp_tag = f"<span style='color:{'#b91c1c' if dhp > 0 else '#15803d'};font-size:10.5px;margin-left:2px;'>{'↑' if dhp > 0 else '↓'}{abs(dhp):.0f}%</span>" if (dhp is not None and abs(dhp) >= 4.0) else ""
            ah_rows.append(
                f"<tr>"
                f"<td style='width:50%;padding:6px 8px;border-bottom:1px solid #fde68a;vertical-align:top;line-height:1.45;{h_hi}'>"
                f"<div style='font-size:12.5px;'><strong style='color:#0f172a;'>{h['name']}</strong> <span style='color:#c2410c;font-weight:700;'>{h['prop']}</span>{hp_tag}</div>"
                f"<div style='font-size:11.5px;color:#334155;'>${h['vol']:,} @{_fmt_price(h['price'])}{_d_price_html(ac.get('d_h_price'))} <span style='color:#64748b;'>(买${h['bid_vol']:,}/卖${h['ask_vol']:,})</span></div>"
                f"</td>"
                f"<td style='width:50%;padding:6px 8px;border-bottom:1px solid #fde68a;border-left:1px solid #fde68a;vertical-align:top;line-height:1.45;{a_hi}'>"
                f"<div style='font-size:12.5px;'><strong style='color:#0f172a;'>{a['name']}</strong> <span style='color:#0369a1;font-weight:700;'>{a['prop']}</span></div>"
                f"<div style='font-size:11.5px;color:#334155;'>${a['vol']:,} @{_fmt_price(a['price'])}{_d_price_html(ac.get('d_a_price'))} <span style='color:#64748b;'>(买${a['bid_vol']:,}/卖${a['ask_vol']:,})</span></div>"
                f"</td>"
                f"</tr>"
            )
        ratio_txt = f" · 亚指占标盘 {bfi['ah_ratio']}" if bfi.get("ah_ratio") else ""
        extra_blocks.append(
            f"<div style='padding:7px 9px;background:#fff7ed;border-top:1px solid #fed7aa;font-size:12.5px;color:#7c2d12;'>"
            f"<div style='font-weight:700;color:#9a3412;margin-bottom:4px;'>⚖️ 必发核心亚盘 Top{len(ah_top)}{ratio_txt}</div>"
            f"<table style='width:100%;table-layout:fixed;border-collapse:collapse;background:#ffffff;border:1px solid #fde68a;'>{''.join(ah_rows)}</table>"
            f"</div>"
        )

    # 优先展示 BFindex 自身大额交易（标盘/大小/亚盘），若无则兜底 500 源大单
    bm_sum = bfi.get("bookmakers_summary") if isinstance(bfi.get("bookmakers_summary"), dict) else None
    if bm_sum:
        bm_html = build_bf_bookmakers_html(bm_sum)
        if bm_html:
            extra_blocks.append(bm_html)
        top10_html = build_bf_top10_html(bm_sum.get("top10"))
        if top10_html:
            extra_blocks.append(top10_html)
    bfi_big = bfi.get("big_trades") or []
    if bfi_big:
        extra_blocks.append(_render_bfi_big_trades_html(bfi_big, bfi.get("big_trades_delta")))
    elif bf500 and bf500.get("big_trades"):
        bs = bf500.get("big_summary") or {}
        sum_parts = [
            f"{k}:买{bs[k][0]//1000}k/卖{bs[k][1]//1000}k"
            for k in ("主", "平", "客")
            if k in bs and (bs[k][0] or bs[k][1])
        ]
        top_trades = " | ".join(
            f"{t['dir']}{t['side']} HK${t['vol']:,}({t['time']})"
            for t in bf500["big_trades"][:3]
        )
        extra_blocks.append(
            f"<div style='padding:4px 8px;background:#fef2f2;border-top:1px solid #fecaca;font-size:10.5px;color:#7f1d1d;line-height:1.45;'>"
            f"<strong style='color:#b91c1c;'>🔥 必发大单买卖(500源)</strong>"
            f"{(' · ' + ' / '.join(sum_parts)) if sum_parts else ''}<br/>"
            f"<span>最大单笔：{top_trades}</span>"
            f"</div>"
        )

    ranks_txt = f" · 排名 {bfi['ranks']}" if bfi.get("ranks") else ""
    return f"""
    <div style="border:1px solid #fdba74;border-radius:8px;overflow:hidden;margin:8px 0;font-size:12.5px;">
      <div style="background:#ffedd5;padding:7px 10px;font-weight:700;color:#9a3412;border-bottom:1px solid #fdba74;font-size:13px;">
        🏦 BFindex 必发深度指数
        <span style="font-weight:500;color:#c2410c;font-size:12px;margin-left:6px;">标盘总成交 ${bfi['total_vol']:,}{ranks_txt}</span>
      </div>
      <table style="width:100%;table-layout:fixed;border-collapse:collapse;background:#ffffff;">
        <tr style="background:#fffbeb;color:#92400e;font-size:12px;">
          <th style="width:24%;padding:6px 6px;text-align:left;border-bottom:1px solid #fde68a;">方向/@价</th>
          <th style="width:30%;padding:6px 5px;text-align:right;border-bottom:1px solid #fde68a;">买/卖挂单</th>
          <th style="width:26%;padding:6px 5px;text-align:right;border-bottom:1px solid #fde68a;">成交/占比/指数</th>
          <th style="width:20%;padding:6px 6px;text-align:right;border-bottom:1px solid #fde68a;">盈亏/凯利</th>
        </tr>
        {''.join(rows)}
      </table>
      {''.join(extra_blocks)}
    </div>"""


def build_bfindex_ai_brief(bfi: dict | None) -> dict | None:
    if not bfi or not bfi.get("sides"):
        return None
    brief = {
        "标盘总成交": bfi["total_vol"],
        "标盘明细": [
            {
                s["key"]: f"占比{s['prop']}/量${s['vol']:,}@价{_fmt_price(s['price'])}/指数{s.get('index','-')}/盈亏{s.get('pnl','-')}/凯利{s.get('kelly','-')}/买挂${s['bid_vol']:,}/卖挂${s['ask_vol']:,}"
            }
            for s in bfi["sides"]
        ],
    }
    ou = bfi.get("ou")
    if ou and ou.get("total_vol", 0) > 0:
        ov, un = ou["over"], ou["under"]
        brief[f"必发大小{ou['line']}"] = {
            "总成交": ou["total_vol"],
            "大球": f"{ov['prop']}(${ov['vol']:,}@{_fmt_price(ov['price'])} 指数{ov.get('index','-')} 盈亏{ov.get('pnl','-')})",
            "小球": f"{un['prop']}(${un['vol']:,}@{_fmt_price(un['price'])} 指数{un.get('index','-')} 盈亏{un.get('pnl','-')})",
        }
    if bfi.get("ah_top"):
        brief["必发核心亚盘"] = [
            f"{p['home']['name']} ${p['home']['vol']:,}({p['home']['prop']}@{_fmt_price(p['home']['price'])}) vs {p['away']['name']} ${p['away']['vol']:,}({p['away']['prop']}@{_fmt_price(p['away']['price'])})"
            for p in bfi["ah_top"]
        ]
    if bfi.get("big_trades"):
        bt = bfi["big_trades"]
        def _bt_phase_tag(t: dict) -> str:
            h = t.get("hours_before_kickoff")
            if h is None:
                return ""
            if h <= 3.0:
                return "[赛前3小时内]"
            if h > 12.0:
                return "[早盘]"
            return ""
        # 避免小额噪音单挤占关键亚盘/标盘主力大单：优先保底亚盘与标盘高金额/高占比大单，再按重要性与时间补齐至8笔
        selected_bt: list[dict] = []
        seen_bt_ids: set[int] = set()
        for mkt_name in ("亚盘", "标盘"):
            mkt_significant = sorted(
                [t for t in bt if t.get("market") == mkt_name and (int(t.get("amount") or 0) >= 1000 or float(t.get("pct") or 0.0) >= 10.0)],
                key=lambda t: (bool(t.get("is_new")), int(t.get("amount") or 0), float(t.get("pct") or 0.0)),
                reverse=True,
            )
            for t in mkt_significant[:3]:
                if id(t) not in seen_bt_ids:
                    seen_bt_ids.add(id(t))
                    selected_bt.append(t)
        rest_bt = sorted(
            bt,
            key=lambda t: (
                int(t.get("amount") or 0) >= 1000 or float(t.get("pct") or 0.0) >= 10.0,
                t.get("record_ts") or 0,
                int(t.get("amount") or 0),
            ),
            reverse=True,
        )
        for t in rest_bt:
            if len(selected_bt) >= 8:
                break
            if id(t) not in seen_bt_ids:
                seen_bt_ids.add(id(t))
                selected_bt.append(t)
        selected_bt.sort(key=lambda t: (t.get("record_ts") or 0, int(t.get("amount") or 0)), reverse=True)
        brief["必发大额交易"] = [
            f"{'[新增]' if t.get('is_new') else ''}{_bt_phase_tag(t)}[{t['market']}]{t['option']} {t['side']} ${t['amount']:,}@{_fmt_price(t['price'])}({t['pct_str']} {_trade_clock(t)})"
            for t in selected_bt
        ]
        bt_delta = bfi.get("big_trades_delta") or {}
        if bt_delta.get("delta_summary"):
            brief["必发大单较上轮增量"] = bt_delta["delta_summary"]
    ch = bfi.get("changes") if isinstance(bfi.get("changes"), dict) else None
    if ch and ch.get("has_changes"):
        if ch.get("prev_summary"):
            brief["必发指数较上轮变化"] = ch["prev_summary"]
        if ch.get("init_summary"):
            brief["必发指数较初录累计变化"] = ch["init_summary"]
    bm_sum = bfi.get("bookmakers_summary") if isinstance(bfi.get("bookmakers_summary"), dict) else None
    if bm_sum and bm_sum.get("brief_text"):
        brief["BF机构指数共识"] = bm_sum["brief_text"]
    if bm_sum and isinstance(bm_sum.get("top10"), dict) and bm_sum["top10"].get("brief_text"):
        brief["必发单场十大成交(完整无截断)"] = bm_sum["top10"]["brief_text"]
    return brief


# ================= BFindex 大额交易（标盘 / 大小 / 亚盘） =================

def _trade_clock(t):
    # Old display strings also participate in stored fingerprints. Leave those intact.
    if t.get("record_ts"):
        return datetime.fromtimestamp(t["record_ts"],BJ_TZ).strftime("%m/%d %H:%M")
    return t.get("record_time","")


def _parse_bt_datetime(raw: str) -> float | None:
    s = re.sub(r"\s+", " ", str(raw or "").replace(",", " ").strip())
    for fmt in ("%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=BJ_TZ)
            return dt.timestamp()
        except ValueError:
            continue
    return None


def _parse_bt_pct(raw: str) -> tuple[float, str]:
    """BFindex 大额交易 CSV 里的占总成交常为 '0.3288%'（实际是 32.9%），兼容真实百分数。"""
    val = _parse_float(raw)
    if val is None:
        return 0.0, "-"
    pct = val * 100.0 if val <= 1.0 else val
    pct = min(100.0, max(0.0, pct))
    return round(pct, 1), f"{pct:.0f}%"


def parse_bfindex_big_trades_csv(csv_path: str) -> list[dict]:
    """解析 BFindex 导出的 标盘/大小/亚盘 大额交易 CSV。"""
    rows: list[dict] = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            home = str(r.get("主队") or "").strip()
            away = str(r.get("客队") or "").strip()
            amount = _parse_int(r.get("大额"))
            if not home or not away or amount <= 0:
                continue
            pct, pct_str = _parse_bt_pct(r.get("占总成交") or "")
            rec_raw = str(r.get("纪录时间") or "").replace(",", " ").strip()
            rec_short = rec_raw[-11:] if len(rec_raw) >= 11 else rec_raw
            ko_ts = _parse_bt_datetime(r.get("开赛时间") or "")
            rec_ts = _parse_bt_datetime(rec_raw)
            hrs_before = round((ko_ts - rec_ts) / 3600.0, 2) if (ko_ts and rec_ts) else None
            rows.append(
                {
                    "kickoff_ts": ko_ts,
                    "record_ts": rec_ts,
                    "hours_before_kickoff": hrs_before,
                    "league": str(r.get("联赛") or "").strip(),
                    "home": home,
                    "away": away,
                    "total_vol": _parse_int(r.get("总成交量")),
                    "market": str(r.get("市场") or "").strip(),
                    "option": str(r.get("选项") or "").strip(),
                    "price": _parse_float(r.get("价位")),
                    "amount": amount,
                    "pct": pct,
                    "pct_str": pct_str,
                    "side": str(r.get("属性") or "").strip(),  # 买 / 卖 / 平 / 中
                    "record_time": rec_short,
                }
            )
    return rows


def find_latest_big_trade_csvs(max_age_hours: float = 36.0) -> dict[str, str]:
    """按市场（标盘/大小/亚盘）分别查找最新的大额交易 CSV（本机 Downloads 优先，其次 bfindex_data/）。"""
    base_dir = Path(__file__).resolve().parent
    search_dirs = [Path.home() / "Downloads", base_dir / "bfindex_data", base_dir]
    now_ts = time.time()
    result: dict[str, str] = {}

    for mkt, patterns in BIG_TRADE_PATTERNS.items():
        for d in search_dirs:
            if not d.is_dir():
                continue
            is_dl = d == Path.home() / "Downloads"
            cands = []
            for pat in patterns:
                for fp in glob.glob(str(d / pat)):
                    try:
                        mt = os.path.getmtime(fp)
                    except OSError:
                        continue
                    if is_dl and (now_ts - mt) > max_age_hours * 3600:
                        continue
                    cands.append((mt, fp))
            if cands:
                cands.sort(key=lambda x: x[0], reverse=True)
                result[mkt] = cands[0][1]
                break
    return result


def recent_trade_window(rows, previous, now):
    """Track the visible limited export, using trade timestamps rather than file mtimes."""
    recent, state, parts = [], {}, []
    for market in BIG_TRADE_PATTERNS:
        unique = {big_trade_uid(t):t for t in rows if t.get("market")==market
                  and t.get("kickoff_ts",0) and t["kickoff_ts"] > now
                  and 0 < (t.get("record_ts") or 0) <= now}
        prior = (previous or {}).get(market) or {}
        combined = {big_trade_uid(t):t for t in prior.get("recent",[])
                    if t.get("market")==market and (t.get("kickoff_ts") or 0)>now
                    and 0 <= now-t["record_ts"] <= 3600}
        current = {uid:t for uid,t in unique.items() if now-t["record_ts"]<=3600}
        combined.update(current)
        live = sorted(combined.values(),key=lambda t:t["record_ts"],reverse=True)
        recent.extend(live)
        ids = sorted(unique)
        latest = max((t["record_ts"] for t in unique.values()),default=0)
        state[market] = dict(ids=ids,latest=latest,recent=live)
        if not unique:
            parts.append(market+"本轮无有效记录"+(f"·近1小时仅往批{len(live)}笔" if live else ""))
            continue
        age = int((now-latest)//60)
        status = "·样本未变" if ids==prior.get("ids") else "·时间回退" if latest < prior.get("latest",0) else ""
        if not live:
            status += "·仅历史"
        elif len(live)>len(current):
            status += f"·含往批{len(live)-len(current)}笔"
        parts.append(f"{market}本轮{len(ids)}笔·本轮最新距今{age}分·近1小时去重{len(live)}笔{status}")
    recent.sort(key=lambda t:t["record_ts"],reverse=True)
    return recent,state,"BF大单限量样本（"+"/".join(parts)+"）"


def load_latest_bfindex_big_trades(max_age_hours: float = 36.0) -> tuple[list[dict], str]:
    """加载并合并最新的 标盘 + 大小 + 亚盘 大额交易记录，过滤已过期场次。"""
    paths = find_latest_big_trade_csvs(max_age_hours=max_age_hours)
    if not paths:
        return [], ""
    now_ts = time.time()
    all_rows: list[dict] = []
    loaded_mkts: list[str] = []
    for mkt, fp in paths.items():
        try:
            parsed = parse_bfindex_big_trades_csv(fp)
            fresh = [
                r for r in parsed
                if r["kickoff_ts"] is None or (now_ts - 3 * 3600) <= r["kickoff_ts"] <= (now_ts + 72 * 3600)
            ]
            if fresh:
                fresh = list({big_trade_uid(t):t for t in fresh if t.get("record_ts")
                              and t["record_ts"] <= min(now_ts+300,t.get("kickoff_ts") or now_ts)}.values())
                if fresh:
                    all_rows.extend(fresh)
                    age = max(0,int((now_ts-max(t["record_ts"] for t in fresh))/60))
                    loaded_mkts.append(f"{mkt}{len(fresh)}笔·最新距今{age}分")
        except Exception as e:
            print(f"[BFindex大单] 解析 {fp} 异常: {type(e).__name__}: {e}")
    all_rows.sort(key=lambda x: x["amount"], reverse=True)
    status = f"BF大单({'/'.join(loaded_mkts)})" if loaded_mkts else ""
    return all_rows, status


def _cn_fuzzy_eq(a: str, b: str) -> bool:
    if not a or not b:
        return False
    sa = re.sub(r"\s+", "", a)
    sb = re.sub(r"\s+", "", b)
    if sa in sb or sb in sa:
        return True
    short, long_s = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if len(short) >= 2:
        it = iter(long_s)
        if all(ch in it for ch in short):
            return True
    return False


def match_big_trades_for_match(home: str, away: str, all_big_trades: list[dict]) -> list[dict]:
    """按主客队中文模糊匹配某场比赛的全部大额交易（按记录时间降序）。"""
    if not all_big_trades:
        return []
    matched = [
        t for t in all_big_trades
        if _cn_fuzzy_eq(home, t["home"]) and _cn_fuzzy_eq(away, t["away"])
    ]
    matched.sort(key=lambda x: (x.get("record_ts") or 0,x["amount"]), reverse=True)
    return matched


def _big_trade_time_weight(hours_before_kickoff: float | None) -> float:
    """时间衰减权重：临场3h内实锤大单 1.5x，中盘(3-12h) 1.0x，早盘(>12h对冲/铺货) 0.5x。"""
    if hours_before_kickoff is None:
        return 1.0
    if hours_before_kickoff <= 3.0:
        return 1.5
    if hours_before_kickoff <= 12.0:
        return 1.0
    return 0.5


def summarize_std_big_trades(trades: list[dict]) -> dict[str, dict[str, int | float | list[float]]]:
    """
    统计标盘大额交易中 主胜/平局/客胜 的 买/卖/换手(平) 总额、时间加权额、临场3h实锤额、单笔最大占比(pct)及主力单统计，
    遵循必发主力资金定义（单笔占比 >=10% 或连续 >=5%）。
    """
    summary: dict[str, dict[str, int | float | list[float]]] = {
        "home": {"buy": 0, "sell": 0, "weighted_buy": 0, "weighted_sell": 0, "late_buy": 0, "late_sell": 0, "turnover": 0, "max_pct": 0.0, "major_sell": 0, "major_buy": 0, "turnover_prices": []},
        "draw": {"buy": 0, "sell": 0, "weighted_buy": 0, "weighted_sell": 0, "late_buy": 0, "late_sell": 0, "turnover": 0, "max_pct": 0.0, "major_sell": 0, "major_buy": 0, "turnover_prices": []},
        "away": {"buy": 0, "sell": 0, "weighted_buy": 0, "weighted_sell": 0, "late_buy": 0, "late_sell": 0, "turnover": 0, "max_pct": 0.0, "major_sell": 0, "major_buy": 0, "turnover_prices": []},
    }
    side_counts: dict[tuple[str, str], int] = {}
    for t in trades:
        if t.get("market") != "标盘":
            continue
        opt = t.get("option") or ""
        side_key = "home" if "主" in opt else ("away" if "客" in opt else ("draw" if "平" in opt else None))
        if not side_key:
            continue
        attr = t.get("side") or ""
        amt = int(t.get("amount") or 0)
        pct = float(t.get("pct") or 0.0)
        price = t.get("price")
        hrs = t.get("hours_before_kickoff")
        w = _big_trade_time_weight(hrs)
        w_amt = int(round(amt * w))
        is_late = (hrs is not None and hrs <= 3.0)
        bucket = summary[side_key]
        if pct > float(bucket["max_pct"]):
            bucket["max_pct"] = round(pct, 1)
        if attr == "买":
            bucket["buy"] = int(bucket["buy"]) + amt
            bucket["weighted_buy"] = int(bucket["weighted_buy"]) + w_amt
            if is_late:
                bucket["late_buy"] = int(bucket["late_buy"]) + amt
            side_counts[(side_key, "买")] = side_counts.get((side_key, "买"), 0) + 1
            if pct >= 10.0:
                bucket["major_buy"] = int(bucket["major_buy"]) + w_amt
        elif attr == "卖":
            bucket["sell"] = int(bucket["sell"]) + amt
            bucket["weighted_sell"] = int(bucket["weighted_sell"]) + w_amt
            if is_late:
                bucket["late_sell"] = int(bucket["late_sell"]) + amt
            side_counts[(side_key, "卖")] = side_counts.get((side_key, "卖"), 0) + 1
            if pct >= 10.0:
                bucket["major_sell"] = int(bucket["major_sell"]) + w_amt
        elif attr in ("平", "中"):
            bucket["turnover"] = int(bucket["turnover"]) + amt
            if price is not None and float(price) > 1.0:
                bucket["turnover_prices"].append(float(price))  # type: ignore[union-attr]

    # 连续多笔出手时，单笔 >=5% 亦计入主力资金（第2.1节定义）
    for t in trades:
        if t.get("market") != "标盘":
            continue
        opt = t.get("option") or ""
        side_key = "home" if "主" in opt else ("away" if "客" in opt else ("draw" if "平" in opt else None))
        if not side_key:
            continue
        attr = t.get("side") or ""
        pct = float(t.get("pct") or 0.0)
        amt = int(t.get("amount") or 0)
        w_amt = int(round(amt * _big_trade_time_weight(t.get("hours_before_kickoff"))))
        if 5.0 <= pct < 10.0 and side_counts.get((side_key, attr), 0) >= 2:
            if attr == "买":
                summary[side_key]["major_buy"] = int(summary[side_key]["major_buy"]) + w_amt
            elif attr == "卖":
                summary[side_key]["major_sell"] = int(summary[side_key]["major_sell"]) + w_amt

    return summary


def summarize_ou_big_trades(trades: list[dict]) -> dict[str, Any] | None:
    """
    统计 BFindex 大小盘（market == '大小'）大额交易中 大球/小球 的 买/卖/换手(平/中)、
    时间加权额、临场3h额、单笔最大占比(pct)及主力单统计（限量样本，仅描述已观察记录）。
    """
    summary: dict[str, dict[str, int | float | list[float]]] = {
        "over": {"buy": 0, "sell": 0, "weighted_buy": 0, "weighted_sell": 0, "late_buy": 0, "late_sell": 0, "turnover": 0, "max_pct": 0.0, "major_sell": 0, "major_buy": 0, "count": 0},
        "under": {"buy": 0, "sell": 0, "weighted_buy": 0, "weighted_sell": 0, "late_buy": 0, "late_sell": 0, "turnover": 0, "max_pct": 0.0, "major_sell": 0, "major_buy": 0, "count": 0},
    }
    side_counts: dict[tuple[str, str], int] = {}
    total_trades = 0
    for t in trades or []:
        if t.get("market") != "大小":
            continue
        opt = str(t.get("option") or "").strip().lower()
        side_key = "over" if ("大" in opt or "over" in opt) else ("under" if ("小" in opt or "under" in opt) else None)
        if not side_key:
            continue
        total_trades += 1
        attr = str(t.get("side") or "").strip()
        amt = int(t.get("amount") or 0)
        pct = float(t.get("pct") or 0.0)
        hrs = t.get("hours_before_kickoff")
        w = _big_trade_time_weight(hrs)
        w_amt = int(round(amt * w))
        is_late = (hrs is not None and hrs <= 3.0)
        bucket = summary[side_key]
        bucket["count"] = int(bucket["count"]) + 1
        if pct > float(bucket["max_pct"]):
            bucket["max_pct"] = round(pct, 1)
        if attr == "买":
            bucket["buy"] = int(bucket["buy"]) + amt
            bucket["weighted_buy"] = int(bucket["weighted_buy"]) + w_amt
            if is_late:
                bucket["late_buy"] = int(bucket["late_buy"]) + amt
            side_counts[(side_key, "买")] = side_counts.get((side_key, "买"), 0) + 1
            if pct >= 10.0:
                bucket["major_buy"] = int(bucket["major_buy"]) + w_amt
        elif attr == "卖":
            bucket["sell"] = int(bucket["sell"]) + amt
            bucket["weighted_sell"] = int(bucket["weighted_sell"]) + w_amt
            if is_late:
                bucket["late_sell"] = int(bucket["late_sell"]) + amt
            side_counts[(side_key, "卖")] = side_counts.get((side_key, "卖"), 0) + 1
            if pct >= 10.0:
                bucket["major_sell"] = int(bucket["major_sell"]) + w_amt
        elif attr in ("平", "中"):
            bucket["turnover"] = int(bucket["turnover"]) + amt

    if not total_trades:
        return None

    for t in trades or []:
        if t.get("market") != "大小":
            continue
        opt = str(t.get("option") or "").strip().lower()
        side_key = "over" if ("大" in opt or "over" in opt) else ("under" if ("小" in opt or "under" in opt) else None)
        if not side_key:
            continue
        attr = str(t.get("side") or "").strip()
        pct = float(t.get("pct") or 0.0)
        amt = int(t.get("amount") or 0)
        w_amt = int(round(amt * _big_trade_time_weight(t.get("hours_before_kickoff"))))
        if 5.0 <= pct < 10.0 and side_counts.get((side_key, attr), 0) >= 2:
            if attr == "买":
                summary[side_key]["major_buy"] = int(summary[side_key]["major_buy"]) + w_amt
            elif attr == "卖":
                summary[side_key]["major_sell"] = int(summary[side_key]["major_sell"]) + w_amt

    parts: list[str] = []
    for k, cn in (("over", "大球"), ("under", "小球")):
        b = summary[k]
        segs = []
        if b["buy"]:
            segs.append(f"买${int(b['buy']):,}")
        if b["sell"]:
            segs.append(f"卖${int(b['sell']):,}")
        if b["turnover"]:
            segs.append(f"平/中${int(b['turnover']):,}")
        if segs:
            pct_s = f"(最大占比{b['max_pct']:.0f}%)" if float(b["max_pct"]) >= 5.0 else ""
            parts.append(f"{cn}{' '.join(segs)}{pct_s}")

    return {
        "over": summary["over"],
        "under": summary["under"],
        "total_trades": total_trades,
        "summary_text": " / ".join(parts) + "（限量样本）" if parts else "",
    }


def summarize_ah_big_trades(trades: list[dict], en_home: str = "", en_away: str = "") -> dict[str, Any] | None:
    """
    统计 BFindex 亚盘（market == '亚盘'）大额交易中 主向支持(主买+客卖) / 客向支持(客买+主卖) / 平仓(平/中)，
    并列出最高金额/占比的核心单（保留精确整数金额供 AI 核对引用，限量样本）。
    """
    ah_rows = [t for t in (trades or []) if t.get("market") == "亚盘" and int(t.get("amount") or 0) > 0]
    if not ah_rows:
        return None

    def _norm_tok(s: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9\s]", " ", str(s or "").lower()).split())

    nh, na = _norm_tok(en_home), _norm_tok(en_away)
    home_support = 0
    away_support = 0
    turnover = 0
    max_home_pct = 0.0
    max_away_pct = 0.0

    for t in ah_rows:
        opt_raw = str(t.get("option") or "").strip()
        team_part = _norm_tok(re.sub(r"\s*[+-]?\d+(?:\.\d+)?\s*$", "", opt_raw))
        amt = int(t.get("amount") or 0)
        pct = float(t.get("pct") or 0.0)
        attr = str(t.get("side") or "").strip()
        is_h = bool(nh and team_part and (nh in team_part or team_part in nh))
        is_a = bool(na and team_part and (na in team_part or team_part in na))
        if attr in ("平", "中"):
            turnover += amt
        elif is_h and not is_a:
            if attr == "买":
                home_support += amt
                max_home_pct = max(max_home_pct, pct)
            elif attr == "卖":
                away_support += amt
                max_away_pct = max(max_away_pct, pct)
        elif is_a and not is_h:
            if attr == "买":
                away_support += amt
                max_away_pct = max(max_away_pct, pct)
            elif attr == "卖":
                home_support += amt
                max_home_pct = max(max_home_pct, pct)

    top_rows = sorted(
        ah_rows,
        key=lambda t: (t.get("side") in ("买", "卖"), int(t.get("amount") or 0), float(t.get("pct") or 0.0)),
        reverse=True,
    )[:3]
    top_desc = [
        f"{t['option']} {t['side']} ${int(t['amount']):,}@{_fmt_price(t.get('price'))}({t.get('pct_str', '-')}, {_trade_clock(t)})"
        for t in top_rows
    ]
    dir_parts = []
    if home_support or away_support:
        h_pct = f"(最大占比{max_home_pct:.0f}%)" if max_home_pct >= 10.0 else ""
        a_pct = f"(最大占比{max_away_pct:.0f}%)" if max_away_pct >= 10.0 else ""
        if away_support >= home_support:
            dir_parts.append(f"客向支持(客买+主卖)${away_support:,}{a_pct} vs 主向支持(主买+客卖)${home_support:,}{h_pct}")
        else:
            dir_parts.append(f"主向支持(主买+客卖)${home_support:,}{h_pct} vs 客向支持(客买+主卖)${away_support:,}{a_pct}")
    if turnover:
        dir_parts.append(f"平/中${turnover:,}")
    head = " / ".join(dir_parts)
    body = "；核心单：" + "、".join(top_desc) if top_desc else ""
    summary_text = ((head + body) if head else ("核心单：" + "、".join(top_desc))) + "（限量样本）"
    return {
        "home_support": home_support,
        "away_support": away_support,
        "turnover": turnover,
        "max_home_pct": round(max_home_pct, 1),
        "max_away_pct": round(max_away_pct, 1),
        "total_trades": len(ah_rows),
        "summary_text": summary_text,
    }


def _extract_ou_snapshot(ou: dict | None) -> dict[str, float] | None:
    if not isinstance(ou, dict):
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", str(ou.get("line") or ""))
    if not m:
        return None
    line = float(m.group(1))
    ov = ou.get("over") if isinstance(ou.get("over"), dict) else {}
    un = ou.get("under") if isinstance(ou.get("under"), dict) else {}
    op = ov.get("price") or ov.get("bid_price")
    up = un.get("price") or un.get("bid_price")
    try:
        op_f = float(op) if op and float(op) > 1.0 else None
        up_f = float(up) if up and float(up) > 1.0 else None
    except (TypeError, ValueError):
        return None
    if op_f is None or up_f is None:
        return None
    return {
        "line": line,
        "over_price": round(op_f, 2),
        "under_price": round(up_f, 2),
        "total_vol": float(ou.get("total_vol") or 0.0),
    }


def analyze_ou_trajectory(
    cur_ou: dict | None,
    init_ou: dict | None = None,
    prev_ou: dict | None = None,
) -> dict[str, Any] | None:
    """
    分析大小球盘口从初盘到即盘的线位变化与水位变化（分离 line 与 price，避免把升盘高水误判为大球走热）。
    """
    cur = _extract_ou_snapshot(cur_ou)
    if not cur:
        return None
    ini = _extract_ou_snapshot(init_ou) or _extract_ou_snapshot(prev_ou)
    if not ini:
        return {
            "line": cur["line"],
            "over_price": cur["over_price"],
            "under_price": cur["under_price"],
            "line_delta": 0.0,
            "over_delta": 0.0,
            "under_delta": 0.0,
            "signal": "单时点报价",
            "text": f"即({cur['line']:g} | 大{cur['over_price']:.2f}/小{cur['under_price']:.2f})",
        }

    line_d = round(cur["line"] - ini["line"], 2)
    ov_d = round(cur["over_price"] - ini["over_price"], 2)
    un_d = round(cur["under_price"] - ini["under_price"], 2)

    if line_d >= 0.25:
        if cur["over_price"] >= 2.00:
            signal = "升盘高水(防诱大/分歧)"
        else:
            signal = "升盘稳水(大球预期走强)"
    elif line_d <= -0.25:
        if cur["under_price"] <= 1.88:
            signal = "降盘低水(小球预期走强)"
        else:
            signal = "降盘高水(分歧观察)"
    else:
        if ov_d <= -0.06 and un_d >= 0.04:
            signal = "平盘大球降水(大球走热)"
        elif un_d <= -0.06 and ov_d >= 0.04:
            signal = "平盘小球降水(小球走热)"
        else:
            signal = "平盘稳水"

    text = (
        f"初({ini['line']:g} | 大{ini['over_price']:.2f}/小{ini['under_price']:.2f}) -> "
        f"即({cur['line']:g} | 大{cur['over_price']:.2f}/小{cur['under_price']:.2f}) [{signal}]"
    )
    return {
        "init_line": ini["line"],
        "line": cur["line"],
        "over_price": cur["over_price"],
        "under_price": cur["under_price"],
        "line_delta": line_d,
        "over_delta": ov_d,
        "under_delta": un_d,
        "signal": signal,
        "text": text,
    }


# ================= BFindex 机构指数（皇冠/365/澳门/马会/韦德 等欧亚大小） =================

def load_latest_bfindex_bookmakers() -> tuple[dict[str, dict], str]:
    """加载 bfindex_data/bookmakers_latest.json 并过滤已过期场次。"""
    import json

    fp = Path(__file__).resolve().parent / "bfindex_data" / "bookmakers_latest.json"
    if not fp.is_file():
        return {}, ""
    try:
        payload = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}, ""
    raw = payload.get("matches") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {}, ""
    now_ts = time.time()
    fresh: dict[str, dict] = {}
    for k, v in raw.items():
        if not isinstance(v, dict) or not v.get("companies"):
            continue
        ko = v.get("kickoff_ts")
        if ko is not None:
            try:
                ko_f = float(ko)
                if not (now_ts - 3 * 3600 <= ko_f <= now_ts + 72 * 3600):
                    continue
            except (TypeError, ValueError):
                pass
        fresh[k] = v
    note = f"机构指数 {len(fresh)} 场" if fresh else ""
    return fresh, note


def match_bf_bookmakers_for_match(
    match_num: str,
    home: str,
    away: str,
    bm_map: dict[str, dict] | None,
    kickoff_ts: float | None = None,
) -> dict | None:
    if not bm_map:
        return None

    def _time_ok(entry: dict) -> bool:
        if kickoff_ts is None or entry.get("kickoff_ts") is None:
            return True
        try:
            return abs(float(kickoff_ts) - float(entry["kickoff_ts"])) <= 36 * 3600
        except (TypeError, ValueError):
            return True

    if match_num and match_num in bm_map and _time_ok(bm_map[match_num]):
        return bm_map[match_num]
    for entry in bm_map.values():
        if not _time_ok(entry):
            continue
        if _cn_fuzzy_eq(home, entry.get("home", "")) and _cn_fuzzy_eq(away, entry.get("away", "")):
            return entry
    return None


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 == 1 else 0.5 * (s[mid - 1] + s[mid])


def _mode_line(lines: list[float]) -> float:
    counts: dict[float, int] = {}
    for x in lines:
        counts[x] = counts.get(x, 0) + 1
    med = _median(lines)
    return max(counts, key=lambda x: (counts[x], -abs(x - med)))


def _water_pair_to_decimal(w1: float, w2: float) -> tuple[float, float]:
    """Convert HK water pair (sum < 2.6, e.g. 0.90/0.95) to decimal odds; pass through decimal odds."""
    if (w1 + w2) < 2.6:
        return round(1.0 + w1, 3), round(1.0 + w2, 3)
    return round(w1, 3), round(w2, 3)


def _fmt_usd_k(amt: int) -> str:
    return f"${amt/1000:.1f}k" if amt >= 1000 else f"${amt:,}"


def format_bf_bm_asian(bm_sum: dict[str, Any] | None) -> str:
    """Format BFindex bookmaker consensus AH into standard 'BF机构：主(±x) h | 客 a' string."""
    ah = (bm_sum or {}).get("ah") if isinstance(bm_sum, dict) else None
    if not isinstance(ah, dict):
        return ""
    try:
        hl = float(ah["home_line"])
        h_dec = float(ah["home_odds"])
        a_dec = float(ah["away_odds"])
    except (KeyError, TypeError, ValueError):
        return ""
    if h_dec <= 1.0 or a_dec <= 1.0:
        return ""
    hl_s = f"{hl:+g}" if hl != 0 else "0"
    return f"BF机构：主({hl_s}) {h_dec:.2f} | 客 {a_dec:.2f}"


def summarize_match_top10(
    entry: dict[str, Any] | None,
    bf_total_vol: int = 0,
    ou_total_vol: int = 0,
    kickoff_ts: float | None = None,
) -> dict[str, Any] | None:
    """汇总单场独立赛前十大成交（标盘 主/平/客 + 大小 大/小），无全站10笔会籍截断。"""
    if not isinstance(entry, dict):
        return None
    raw_std = entry.get("top10_std") if isinstance(entry.get("top10_std"), dict) else None
    raw_ou = entry.get("top10_ou") if isinstance(entry.get("top10_ou"), dict) else None
    if not raw_std and not raw_ou:
        return None

    def _agg_bucket(trades: Any, total_vol: int) -> dict[str, Any] | None:
        if not isinstance(trades, list):
            return None
        valid: list[dict[str, Any]] = []
        for t in trades:
            if not isinstance(t, dict):
                continue
            try:
                amt = int(t.get("amount") or 0)
                prc = float(t.get("price") or 0.0)
            except (TypeError, ValueError):
                continue
            if amt <= 0 or prc <= 1.0:
                continue
            side = str(t.get("side") or "").strip()
            tm = str(t.get("time") or "").strip()
            valid.append({"amount": amt, "price": round(prc, 2), "side": side, "time": tm})
        if not valid:
            return None
        valid.sort(key=lambda x: x["amount"], reverse=True)
        buy = sum(x["amount"] for x in valid if x["side"] == "买")
        sell = sum(x["amount"] for x in valid if x["side"] == "卖")
        mid = sum(x["amount"] for x in valid if x["side"] not in ("买", "卖"))
        buy_w = sum(x["amount"] * x["price"] for x in valid if x["side"] == "买")
        sell_w = sum(x["amount"] * x["price"] for x in valid if x["side"] == "卖")
        top1 = valid[0]
        max_pct = round(top1["amount"] / total_vol * 100.0, 1) if total_vol > 0 else 0.0
        return {
            "count": len(valid),
            "buy": buy,
            "sell": sell,
            "turnover": mid,
            "total": buy + sell + mid,
            "net": buy - sell,
            "avg_buy_price": round(buy_w / buy, 2) if buy > 0 else None,
            "avg_sell_price": round(sell_w / sell, 2) if sell > 0 else None,
            "max_trade": top1,
            "max_pct": max_pct,
            "top3": valid[:3],
        }

    std_map: dict[str, dict[str, Any]] = {}
    if raw_std:
        for k in ("home", "draw", "away"):
            b = _agg_bucket(raw_std.get(k), bf_total_vol)
            if b:
                std_map[k] = b

    ou_map: dict[str, dict[str, Any]] = {}
    if raw_ou:
        for k in ("over", "under"):
            b = _agg_bucket(raw_ou.get(k), ou_total_vol)
            if b:
                ou_map[k] = b

    if not std_map and not ou_map:
        return None

    def _fmt_bucket_brief(cn: str, b: dict[str, Any]) -> str:
        segs = []
        if b["buy"]:
            ap = f"@{b['avg_buy_price']:.2f}" if b.get("avg_buy_price") else ""
            segs.append(f"买{_fmt_usd_k(b['buy'])}{ap}")
        if b["sell"]:
            ap = f"@{b['avg_sell_price']:.2f}" if b.get("avg_sell_price") else ""
            segs.append(f"卖{_fmt_usd_k(b['sell'])}{ap}")
        if b["turnover"]:
            segs.append(f"中{_fmt_usd_k(b['turnover'])}")
        mt = b["max_trade"]
        pct_s = f"/占{b['max_pct']:.0f}%" if b["max_pct"] >= 5.0 else ""
        return f"{cn}({'/'.join(segs)}, 最大{_fmt_usd_k(mt['amount'])}@{mt['price']:.2f}{mt['side']}{pct_s})"

    brief_sections: list[str] = []
    std_count = sum(b["count"] for b in std_map.values())
    ou_count = sum(b["count"] for b in ou_map.values())
    if std_map:
        std_cn = {"home": "主胜", "draw": "平局", "away": "客胜"}
        brief_sections.append(
            f"标盘十大({std_count}笔): " + " ; ".join(_fmt_bucket_brief(std_cn[k], std_map[k]) for k in ("home", "draw", "away") if k in std_map)
        )
    std_fallback = None
    if raw_std and std_map:
        ko_ts_val = kickoff_ts
        if ko_ts_val is None:
            raw_ko = entry.get("kickoff_ts")
            if isinstance(raw_ko, (int, float)) and raw_ko > 0:
                ko_ts_val = float(raw_ko)
        std_opt_map = {"home": "主胜", "draw": "平局", "away": "客胜"}
        synth_rows: list[dict[str, Any]] = []
        for sk, opt_label in std_opt_map.items():
            trades = raw_std.get(sk)
            if not isinstance(trades, list):
                continue
            for t in trades:
                if not isinstance(t, dict):
                    continue
                try:
                    amt = int(t.get("amount") or 0)
                    prc = float(t.get("price") or 0.0)
                except (TypeError, ValueError):
                    continue
                if amt <= 0 or prc <= 1.0:
                    continue
                tm_str = str(t.get("time") or "").strip()
                hrs_before = None
                if ko_ts_val and tm_str:
                    rec_ts = _parse_bt_datetime(tm_str)
                    if rec_ts is not None:
                        hrs_before = round((float(ko_ts_val) - rec_ts) / 3600.0, 2)
                synth_rows.append(
                    {
                        "market": "标盘",
                        "option": opt_label,
                        "side": str(t.get("side") or "").strip(),
                        "amount": amt,
                        "price": prc,
                        "pct": round(amt / bf_total_vol * 100.0, 1) if bf_total_vol > 0 else 0.0,
                        "hours_before_kickoff": hrs_before,
                    }
                )
        if synth_rows:
            std_fallback = summarize_std_big_trades(synth_rows)
    ou_fallback = None
    if ou_map:
        ou_cn = {"over": "大球", "under": "小球"}
        ou_brief_parts = [_fmt_bucket_brief(ou_cn[k], ou_map[k]) for k in ("over", "under") if k in ou_map]
        brief_sections.append(f"大小十大({ou_count}笔): " + " ; ".join(ou_brief_parts))
        ou_fallback = {
            "over": ou_map.get("over") or {"buy": 0, "sell": 0, "turnover": 0, "count": 0, "max_pct": 0.0},
            "under": ou_map.get("under") or {"buy": 0, "sell": 0, "turnover": 0, "count": 0, "max_pct": 0.0},
            "total_trades": ou_count,
            "summary_text": " / ".join(ou_brief_parts) + "（单场独立十大成交）",
        }

    return {
        "std": std_map,
        "ou": ou_map,
        "std_count": std_count,
        "ou_count": ou_count,
        "std_fallback": std_fallback,
        "ou_fallback": ou_fallback,
        "brief_text": " | ".join(brief_sections),
    }


def analyze_ah_trajectory(
    init_a: dict[str, Any] | None,
    live_a: dict[str, Any] | None,
    euro_cons: list[float] | None = None,
    changes: int = 0,
    company: str = "",
) -> dict[str, Any] | None:
    """
    结构化解析机构亚盘真初 -> 即盘的盘口与水位变化（Constantinou 2020 / Hegarty & Whelan 复杂盘口框架）：
    分离盘口线位变动（升盘/退盘）与水位变动（稳水/高水防诱），并标注四分之一球（±0.25/±0.75）赢半/输半结构。
    """
    if not isinstance(init_a, dict) or not isinstance(live_a, dict):
        return None
    try:
        il, ll = float(init_a["line"]), float(live_a["line"])
        ih, ia = float(init_a["v1"]), float(init_a["v3"])
        lh, la = float(live_a["v1"]), float(live_a["v3"])
    except (KeyError, TypeError, ValueError):
        return None

    if il < 0 and ll <= 0:
        fav_side = "home"
    elif il > 0 and ll >= 0:
        fav_side = "away"
    elif ll < 0 and il == 0:
        fav_side = "home"
    elif ll > 0 and il == 0:
        fav_side = "away"
    elif isinstance(euro_cons, (list, tuple)) and len(euro_cons) == 3 and float(euro_cons[2]) < float(euro_cons[0]):
        fav_side = "away"
    else:
        fav_side = "home"

    # BFindex AH lines are home-perspective signed (negative = home gives goals, positive = away gives goals).
    # Favorite handicap depth delta > 0 means favorite gives MORE goals (升盘), < 0 means FEWER goals (退盘).
    line_d = round(ll - il, 2)
    fav_depth_d = round((il - ll) if fav_side == "home" else (ll - il), 2)
    fav_w_live = lh if fav_side == "home" else la
    dog_w_live = la if fav_side == "home" else lh
    fav_w_delta = round((lh - ih) if fav_side == "home" else (la - ia), 2)
    is_quarter = abs((abs(ll * 4.0) % 2.0) - 1.0) < 1e-6

    if fav_depth_d >= 0.25:
        signal = "升盘高水(防诱上/分歧)" if fav_w_live >= 1.00 else "升盘稳水(上盘预期走强)"
    elif fav_depth_d <= -0.25:
        signal = "退盘低水(下盘预期走强)" if dog_w_live <= 0.94 else "退盘高水(分歧观察)"
    else:
        if fav_w_delta <= -0.06:
            signal = "平盘上盘降水(上盘走热)"
        elif fav_w_delta >= 0.06:
            signal = "平盘下盘降水(下盘走热)"
        else:
            signal = "平盘稳水"

    init_t = str(init_a.get("time") or "")[5:16]
    q_tag = "·1/4球" if is_quarter else ""
    text = (
        f"{company}亚盘真初({init_t} {il:g}|{ih:.2f}/{ia:.2f}) -> "
        f"即({ll:g}|{lh:.2f}/{la:.2f}) [{signal}{q_tag} · {int(changes)}次变动]"
    )
    return {
        "company": company,
        "init_time": init_t,
        "init_line": il,
        "live_line": ll,
        "line_delta": line_d,
        "fav_depth_delta": fav_depth_d,
        "fav_side": fav_side,
        "fav_water_live": round(fav_w_live, 2),
        "fav_water_delta": fav_w_delta,
        "is_quarter_ball": is_quarter,
        "changes": int(changes),
        "signal": signal,
        "text": text,
    }


def summarize_bf_bookmakers(
    entry: dict[str, Any] | None,
    prev_snap: dict[str, Any] | None = None,
    init_snap: dict[str, Any] | None = None,
    bf_total_vol: int = 0,
    ou_total_vol: int = 0,
    kickoff_ts: float | None = None,
) -> dict[str, Any] | None:
    """
    汇总 BFindex 机构指数（皇冠/Bet365/澳门/马会/韦德等）的主流大小球盘口+水位、
    亚盘盘口+水位、均欧赔率，并追踪跨轮盘口与水位变化。
    """
    if not isinstance(entry, dict):
        return None
    companies = [c for c in (entry.get("companies") or []) if isinstance(c, dict)]
    if not companies:
        return None

    ou_rows: list[tuple[float, float, float, str]] = []
    ah_rows: list[tuple[float, float, float, str]] = []
    eu_rows: list[tuple[float, float, float, str]] = []
    pin_euro: list[float] | None = None

    for c in companies:
        cname = str(c.get("name") or "")
        eu = c.get("euro")
        if isinstance(eu, (list, tuple)) and len(eu) == 3 and all(isinstance(x, (int, float)) and x > 1.0 for x in eu):
            eu_tuple = (float(eu[0]), float(eu[1]), float(eu[2]), cname)
            eu_rows.append(eu_tuple)
            if pin_euro is None and cname.startswith("平"):
                pin_euro = [round(eu_tuple[0], 2), round(eu_tuple[1], 2), round(eu_tuple[2], 2)]
        ou = c.get("ou")
        if isinstance(ou, dict):
            try:
                ol = float(ou["line"])
                ow, uw = float(ou["over_water"]), float(ou["under_water"])
                if 0.5 <= ol <= 8.0 and ow > 0 and uw > 0:
                    ou_rows.append((ol, ow, uw, cname))
            except (KeyError, TypeError, ValueError):
                pass
        ah = c.get("ah")
        if isinstance(ah, dict):
            try:
                al = float(ah["line"])
                hw, aw = float(ah["home_water"]), float(ah["away_water"])
                if abs(al) <= 6.0 and hw > 0 and aw > 0:
                    # BFindex #/bookmaker/<id> already uses home-perspective signed lines (<0 home fav, >0 away fav).
                    ah_rows.append((al, hw, aw, cname))
            except (KeyError, TypeError, ValueError):
                pass

    ou_cons = None
    if ou_rows:
        main_ou_line = _mode_line([r[0] for r in ou_rows])
        at_line = [r for r in ou_rows if abs(r[0] - main_ou_line) < 1e-6]
        ov_w = round(_median([r[1] for r in at_line]), 2)
        un_w = round(_median([r[2] for r in at_line]), 2)
        ov_dec, un_dec = _water_pair_to_decimal(ov_w, un_w)
        lo_l, hi_l = min(r[0] for r in ou_rows), max(r[0] for r in ou_rows)
        ou_cons = {
            "line": main_ou_line,
            "over_water": ov_w,
            "under_water": un_w,
            "over_odds": ov_dec,
            "under_odds": un_dec,
            "n_books": len(ou_rows),
            "line_range": f"{lo_l:g}~{hi_l:g}" if abs(hi_l - lo_l) > 1e-6 else f"{main_ou_line:g}",
        }

    ah_cons = None
    if ah_rows:
        main_ah_line = _mode_line([r[0] for r in ah_rows])
        at_line = [r for r in ah_rows if abs(r[0] - main_ah_line) < 1e-6]
        hw = round(_median([r[1] for r in at_line]), 2)
        aw = round(_median([r[2] for r in at_line]), 2)
        h_dec, a_dec = _water_pair_to_decimal(hw, aw)
        ah_cons = {
            "home_line": main_ah_line,
            "home_water": hw,
            "away_water": aw,
            "home_odds": h_dec,
            "away_odds": a_dec,
            "n_books": len(ah_rows),
        }

    eu_cons = None
    euro_prob_std = None
    shin_z_med = None
    if eu_rows:
        eu_cons = [
            round(_median([r[0] for r in eu_rows]), 2),
            round(_median([r[1] for r in eu_rows]), 2),
            round(_median([r[2] for r in eu_rows]), 2),
        ]
        try:
            from modeling.devig import devig_1x2 as _devig_1x2
            shin_rows = [_devig_1x2(r[0], r[1], r[2], method="shin") for r in eu_rows]
            sharp_z_vals: list[float] = []
            adj_z_vals: list[float] = []
            for r, dv in zip(eu_rows, shin_rows):
                z_raw = dv.get("shin_z")
                if z_raw is None:
                    continue
                z_f = float(z_raw)
                or_f = float(dv.get("overround") or 0.0)
                if r[3].startswith("平") or or_f <= 0.058:
                    sharp_z_vals.append(z_f)
                else:
                    adj_z_vals.append(max(0.0, z_f - max(0.0, (or_f - 0.045) * 0.55)))
            if sharp_z_vals:
                shin_z_med = round(_median(sharp_z_vals), 5)
            elif adj_z_vals:
                shin_z_med = round(_median(adj_z_vals), 5)
            if len(shin_rows) >= 3:
                def _std(vals: list[float]) -> float:
                    mu = sum(vals) / len(vals)
                    return round((sum((v - mu) ** 2 for v in vals) / len(vals)) ** 0.5, 5)
                euro_prob_std = {
                    "home": _std([float(x["home"]) for x in shin_rows]),
                    "draw": _std([float(x["draw"]) for x in shin_rows]),
                    "away": _std([float(x["away"]) for x in shin_rows]),
                }
        except Exception:
            pass

    if not ou_cons and not ah_cons and not eu_cons:
        return None

    snap = {
        "ou_line": ou_cons["line"] if ou_cons else None,
        "ou_over_odds": ou_cons["over_odds"] if ou_cons else None,
        "ou_under_odds": ou_cons["under_odds"] if ou_cons else None,
        "ah_home_line": ah_cons["home_line"] if ah_cons else None,
        "ah_home_odds": ah_cons["home_odds"] if ah_cons else None,
        "ah_away_odds": ah_cons["away_odds"] if ah_cons else None,
        "euro": eu_cons,
    }

    # Build real-market O/U & AH true-opening trajectory (prefer + popover history, fallback cross-round snapshots)
    anchor_hist = entry.get("anchor_history") if isinstance(entry.get("anchor_history"), dict) else None
    anchor_co = str((anchor_hist or {}).get("company") or "")
    ou_traj = None
    ah_traj_text = ""

    if isinstance((anchor_hist or {}).get("ou"), dict):
        oh = anchor_hist["ou"]
        init_o, live_o = oh.get("init"), oh.get("live")
        if isinstance(init_o, dict) and isinstance(live_o, dict):
            io_dec, iu_dec = _water_pair_to_decimal(float(init_o["v1"]), float(init_o["v3"]))
            lo_dec, lu_dec = _water_pair_to_decimal(float(live_o["v1"]), float(live_o["v3"]))
            ou_traj = analyze_ou_trajectory(
                {"line": f"{float(live_o['line']):g}球", "over": {"price": lo_dec}, "under": {"price": lu_dec}},
                {"line": f"{float(init_o['line']):g}球", "over": {"price": io_dec}, "under": {"price": iu_dec}},
            )
            if ou_traj:
                init_t = str(init_o.get("time") or "")[5:16]
                chg_n = int(oh.get("changes") or 0)
                ou_traj["source_company"] = anchor_co
                ou_traj["init_time"] = init_t
                ou_traj["changes"] = chg_n
                ou_traj["text"] = f"{anchor_co}真初({init_t} {ou_traj['text']} · {chg_n}次变动)"

    if ou_traj is None and ou_cons:
        cur_ou_obj = {"line": f"{ou_cons['line']:g}球", "over": {"price": ou_cons["over_odds"]}, "under": {"price": ou_cons["under_odds"]}}
        base_s = init_snap if (isinstance(init_snap, dict) and init_snap.get("ou_line") is not None) else prev_snap
        base_ou_obj = (
            {"line": f"{base_s['ou_line']:g}球", "over": {"price": base_s["ou_over_odds"]}, "under": {"price": base_s["ou_under_odds"]}}
            if isinstance(base_s, dict) and base_s.get("ou_line") is not None and base_s.get("ou_over_odds") and base_s.get("ou_under_odds")
            else None
        )
        ou_traj = analyze_ou_trajectory(cur_ou_obj, base_ou_obj)

    ah_traj = None
    if isinstance((anchor_hist or {}).get("ah"), dict):
        ah_h = anchor_hist["ah"]
        ah_traj = analyze_ah_trajectory(
            ah_h.get("init"),
            ah_h.get("live"),
            euro_cons=eu_cons,
            changes=int(ah_h.get("changes") or 0),
            company=anchor_co,
        )
        if ah_traj:
            ah_traj_text = ah_traj["text"]

    parts = []
    if ou_cons:
        parts.append(f"主流大小{ou_cons['line']:g}球(大{ou_cons['over_water']:.2f}/小{ou_cons['under_water']:.2f}, {ou_cons['n_books']}家)")
    if ah_cons:
        hl_s = f"{ah_cons['home_line']:+g}" if ah_cons["home_line"] != 0 else "0"
        parts.append(f"主流亚盘主({hl_s})({ah_cons['home_water']:.2f}/{ah_cons['away_water']:.2f})")
    if eu_cons:
        parts.append(f"机构均欧{eu_cons[0]:.2f}/{eu_cons[1]:.2f}/{eu_cons[2]:.2f}")
    if shin_z_med is not None and shin_z_med >= 0.035:
        parts.append(f"Shin内幕系数z={shin_z_med:.3f}(机构防信息不对称偏高)")
    if ou_traj and ou_traj.get("signal") != "单时点报价":
        parts.append(f"大小变盘:{ou_traj['text']}")
    if ah_traj_text:
        parts.append(ah_traj_text)

    top10_sum = summarize_match_top10(entry, bf_total_vol=bf_total_vol, ou_total_vol=ou_total_vol, kickoff_ts=kickoff_ts)

    return {
        "n_companies": len(companies),
        "n_euro_books": len(eu_rows),
        "company_names": [str(c.get("name") or "") for c in companies[:6]],
        "ou": ou_cons,
        "ah": ah_cons,
        "euro": eu_cons,
        "pin_euro": pin_euro,
        "euro_prob_std": euro_prob_std,
        "shin_z_median": shin_z_med,
        "shin_z_alert": bool(shin_z_med is not None and shin_z_med >= 0.035),
        "ou_trajectory": ou_traj,
        "ah_trajectory": ah_traj,
        "ah_trajectory_text": ah_traj_text,
        "top10": top10_sum,
        "snap": snap,
        "brief_text": " | ".join(parts),
    }


def build_bf_top10_html(top10_sum: dict[str, Any] | None) -> str:
    """渲染单场独立赛前十大成交（标盘 + 大小球），与全站限量样本明确区分。"""
    if not isinstance(top10_sum, dict) or (not top10_sum.get("std") and not top10_sum.get("ou")):
        return ""
    from html import escape as _esc

    def _render_group(title: str, group: dict[str, dict[str, Any]], keys: tuple[tuple[str, str], ...]) -> str:
        lines: list[str] = []
        for k, cn in keys:
            b = group.get(k)
            if not b:
                continue
            segs: list[str] = []
            if b["buy"]:
                segs.append(f"<span style='color:#1d4ed8;font-weight:700;'>买{_fmt_usd_k(b['buy'])}</span>")
            if b["sell"]:
                segs.append(f"<span style='color:#dc2626;font-weight:700;'>卖{_fmt_usd_k(b['sell'])}</span>")
            if b["turnover"]:
                segs.append(f"<span style='color:#475569;'>中{_fmt_usd_k(b['turnover'])}</span>")
            mt = b["max_trade"]
            mt_sc = "#1d4ed8" if mt["side"] == "买" else ("#dc2626" if mt["side"] == "卖" else "#475569")
            tm_short = mt["time"][-5:] if len(mt["time"]) >= 5 else mt["time"]
            tm_part = f" {_esc(tm_short)}" if tm_short else ""
            pct_part = f" 占{b['max_pct']:.0f}%" if b["max_pct"] >= 5.0 else ""
            meta_bits = [x for x in (pct_part.strip(), tm_part.strip()) if x]
            meta_html = f"<span style='color:#64748b;font-size:11px;'> ({' · '.join(meta_bits)})</span>" if meta_bits else ""
            lines.append(
                f"<div style='font-size:11.5px;color:#334155;line-height:1.55;'>"
                f"<b style='color:#0f172a;'>{cn}</b>({b['count']}笔)：{' / '.join(segs)} · "
                f"<span style='color:#64748b;'>最大单笔</span> "
                f"<b>${mt['amount']:,}</b> @{mt['price']:.2f} "
                f"<span style='color:{mt_sc};font-weight:700;'>{_esc(mt['side'])}</span>"
                f"{meta_html}"
                f"</div>"
            )
        if not lines:
            return ""
        return (
            f"<div style='margin-top:3px;'>"
            f"<span style='font-size:11px;font-weight:700;color:#4338ca;background:#e0e7ff;padding:0 5px;border-radius:3px;'>{title}</span>"
            + "".join(lines)
            + "</div>"
        )

    blocks = []
    if top10_sum.get("std"):
        blocks.append(_render_group("标盘赛前十大", top10_sum["std"], (("home", "主胜"), ("draw", "平局"), ("away", "客胜"))))
    if top10_sum.get("ou"):
        blocks.append(_render_group("大小赛前十大", top10_sum["ou"], (("over", "大球"), ("under", "小球"))))
    blocks = [b for b in blocks if b]
    if not blocks:
        return ""

    cnt_tags = []
    if top10_sum.get("std_count"):
        cnt_tags.append(f"标盘{top10_sum['std_count']}笔")
    if top10_sum.get("ou_count"):
        cnt_tags.append(f"大小{top10_sum['ou_count']}笔")
    return (
        "<div style='padding:6px 10px;background:#eef2ff;border-top:1px solid #c7d2fe;font-size:12px;color:#1e1b4b;'>"
        "<strong style='color:#3730a3;'>🏆 单场赛前十大成交</strong> "
        f"<span style='color:#4338ca;font-size:11px;'>(单场独立无截断 · {' / '.join(cnt_tags)})</span>"
        + "".join(blocks)
        + "</div>"
    )


def build_bf_bookmakers_html(bm_sum: dict[str, Any] | None) -> str:
    if not isinstance(bm_sum, dict) or not bm_sum.get("brief_text"):
        return ""
    from html import escape as _esc

    items: list[str] = []
    ou = bm_sum.get("ou")
    if ou:
        rng = f" (区间{ou['line_range']})" if "~" in str(ou.get("line_range", "")) else ""
        items.append(
            f"大小 <b>{ou['line']:g}球</b> 大<b>{ou['over_water']:.2f}</b> / 小<b>{ou['under_water']:.2f}</b>{rng}"
        )
    ah = bm_sum.get("ah")
    if ah:
        hl_s = f"{ah['home_line']:+g}" if ah["home_line"] != 0 else "0"
        items.append(f"亚盘 <b>主({hl_s})</b> {ah['home_water']:.2f}/{ah['away_water']:.2f}")
    eu = bm_sum.get("euro")
    if eu:
        items.append(f"均欧 {eu[0]:.2f}/{eu[1]:.2f}/{eu[2]:.2f}")
    traj = bm_sum.get("ou_trajectory")
    traj_lines = []
    if traj and traj.get("signal") != "单时点报价":
        traj_lines.append(f"<span style='color:#0369a1;'>大小变盘：{_esc(traj['text'])}</span>")
    if bm_sum.get("ah_trajectory_text"):
        traj_lines.append(f"<span style='color:#475569;'>{_esc(bm_sum['ah_trajectory_text'])}</span>")
    traj_html = ("<br/>" + "<br/>".join(traj_lines)) if traj_lines else ""
    names = "、".join(bm_sum.get("company_names") or [])
    return (
        "<div style='padding:6px 10px;background:#f0f9ff;border-top:1px solid #bae6fd;font-size:12px;color:#0f172a;line-height:1.55;'>"
        f"<strong style='color:#0369a1;'>🏛️ BF机构指数共识</strong> "
        f"<span style='color:#64748b;font-size:11px;'>({_esc(names)} 等{bm_sum['n_companies']}家)</span><br/>"
        + " &nbsp;|&nbsp; ".join(items)
        + traj_html
        + "</div>"
    )


def _legacy_uid(t: dict) -> str:
    """单笔大额交易唯一指纹，用于跨轮对比识别本轮新出现的大单。"""
    return f"{t.get('market','')}|{t.get('option','')}|{t.get('side','')}|{t.get('amount',0)}|{t.get('record_time','')}"


def big_trade_uid(t: dict) -> str:
    return "|".join(str(t.get(k) or "") for k in
                    ("kickoff_ts","home","away","record_ts","price")) + "|" + _legacy_uid(t)


def annotate_big_trades_delta(
    trades: list[dict],
    prev_snap: dict | None = None,
) -> tuple[list[dict], dict]:
    """
    对比上一轮快照，给本轮新冒出的大单打上 is_new=True 标记，
    只计算新观察到的交易，限量窗口中消失的记录不代表反向成交。
    """
    history = (prev_snap or {}).get("uids") or []
    prev_uids = set(history)
    latest = (prev_snap or {}).get("latest") or {}
    seen = set()
    next_latest = dict(latest)
    prev_net = (prev_snap or {}).get("std_net") if isinstance((prev_snap or {}).get("std_net"), dict) else None
    has_prev = bool(prev_uids) or (prev_net is not None)

    annotated: list[dict] = []
    cur_uids: list[str] = []
    new_count = 0
    for t in trades:
        uid = big_trade_uid(t)
        if uid in seen:
            continue
        seen.add(uid)
        cur_uids.append(uid)
        market = t.get("market","")
        stamp = t.get("record_ts") or 0
        next_latest[market] = max(stamp,next_latest.get(market,0))
        is_new = bool(has_prev and uid not in prev_uids and _legacy_uid(t) not in prev_uids
                      and stamp and stamp >= latest.get(market,0))
        if is_new:
            new_count += 1
        item = dict(t)
        item["is_new"] = is_new
        annotated.append(item)

    std_sum = summarize_std_big_trades(annotated)
    cur_net = {
        k: int(std_sum[k]["buy"]) - int(std_sum[k]["sell"])
        for k in ("home", "draw", "away")
    }

    delta_parts: list[str] = []
    if new_count:
        delta_parts.append(f"新见{new_count}笔（限量样本）")
        added = summarize_std_big_trades([t for t in annotated if t["is_new"]])
        side_cn = {"home": "主胜", "draw": "平局", "away": "客胜"}
        for k in ("home", "draw", "away"):
            diff = added[k]["buy"] - added[k]["sell"]
            if abs(diff) >= 1000:
                if diff > 0:
                    delta_parts.append(f"{side_cn[k]}净买+${diff/1000:.1f}k")
                else:
                    delta_parts.append(f"{side_cn[k]}净卖+${abs(diff)/1000:.1f}k")


    delta_summary = " / ".join(delta_parts)
    snap_payload = {
        "uids": list(dict.fromkeys(cur_uids + list(history)))[:512],
        "latest": next_latest,
        "std_net": cur_net,
        "new_count": new_count,
        "delta_summary": delta_summary,
    }
    return annotated, snap_payload


def trade_windows(trades, now):
    """Nested windows for observed trades only. Never offset different lines."""
    groups = {}
    seen = set()
    for t in trades:
        uid = big_trade_uid(t)
        age = now-(t.get("record_ts") or 0)
        if uid in seen or not 0 <= age <= 3600 or (t.get("kickoff_ts") or 0)<=now:
            continue
        seen.add(uid)
        key = (t["market"], t["option"])
        buckets = groups.setdefault(key,[[0,0,0] for _ in range(3)])
        index = {"买":0,"卖":1}.get(t.get("side"),2)
        for minutes,bucket in zip((15,30,60),buckets):
            if age <= minutes*60:
                bucket[index] += t["amount"]
    return sorted(groups.items(),key=lambda pair:sum(pair[1][-1]),reverse=True)


def window_html(trades, now):
    from html import escape
    groups = trade_windows(trades,now)
    if not groups:
        return ""
    lines = []
    for (market,option),buckets in groups[:3]:
        amounts = []
        for buy,sell,other in buckets:
            parts = [f"{label}${amount:,}" for label,amount in
                     zip(("买","卖","其他"),(buy,sell,other)) if amount]
            amounts.append(" ".join(parts) or "—")
        lines.append(f"{escape(market)} {escape(option)} · "+" / ".join(amounts))
    return ("<div style='font-size:11.5px;color:#334155;background:#f1f5f9;padding:6px 10px;line-height:1.6;'>"
            "限量样本 · 近15 / 30 / 60分钟累计（按金额取前3项，— 表示未观察到）<br>"
            +"<br>".join(lines)+"</div>")


def _render_bfi_big_trades_html(trades: list[dict], delta_info: dict | None = None) -> str:
    """紧凑手机竖屏友好的 BFindex 大额交易展示区块（支持标亮本轮🆕新增大单与净流向变化）。"""
    if not trades:
        return ""
    # 按市场+选项+属性聚合汇总
    agg: dict[tuple[str, str, str], int] = {}
    for t in trades:
        k = (t["market"], t["option"], t["side"])
        agg[k] = agg.get(k, 0) + t["amount"]

    top_agg = sorted(agg.items(), key=lambda x: x[1], reverse=True)[:4]
    chips = []
    for (mkt, opt, side), amt in top_agg:
        if side == "买":
            bg, fg = "#dbeafe", "#1d4ed8"
        elif side == "卖":
            bg, fg = "#fee2e2", "#b91c1c"
        else:
            bg, fg = "#f1f5f9", "#475569"
        amt_s = f"${amt/1000:.1f}k" if amt >= 1000 else f"${amt}"
        chips.append(
            f"<span style='display:inline-block;background:{bg};color:{fg};font-weight:700;"
            f"padding:1px 6px;border-radius:4px;margin:2px 4px 2px 0;font-size:11.5px;'>"
            f"[{mkt}]{opt} {side}{amt_s}</span>"
        )

    lines = []
    for t in trades[:4]:
        side = t["side"]
        sc = "#1d4ed8" if side == "买" else ("#dc2626" if side == "卖" else "#64748b")
        new_badge = "<span style='background:#fef08a;color:#854d0e;font-weight:700;padding:0 4px;border-radius:3px;font-size:10.5px;margin-right:3px;'>🆕新增</span>" if t.get("is_new") else ""
        lines.append(
            f"<div style='font-size:12px;color:#334155;line-height:1.55;'>"
            f"{new_badge}<span style='color:#64748b;'>[{t['market']}]</span> "
            f"<b>{t['option']}</b> <span style='color:{sc};font-weight:700;'>{side}</span> "
            f"<b>${t['amount']:,}</b> @{_fmt_price(t['price'])} "
            f"<span style='color:#64748b;font-size:11.5px;'>({t['pct_str']} · {t['record_time'][-5:]})</span>"
            f"</div>"
        )

    di = delta_info or {}
    new_cnt = int(di.get("new_count") or 0)
    new_tag = f" <span style='background:#fef08a;color:#854d0e;padding:0 5px;border-radius:4px;font-size:11px;'>+{new_cnt}笔🆕</span>" if new_cnt > 0 else ""
    delta_line = (
        f"<div style='font-size:11.5px;color:#b45309;font-weight:700;margin-bottom:3px;'>⚡ 较上轮变化：{di['delta_summary']}</div>"
        if di.get("delta_summary")
        else ""
    )

    return (
        "<div style='padding:7px 10px;background:#fef2f2;border-top:1px solid #fecaca;'>"
        f"<div style='font-weight:700;color:#991b1b;font-size:12.5px;margin-bottom:3px;'>🔥 BFindex 大额交易 ({len(trades)}笔){new_tag}</div>"
        f"{delta_line}"
        f"<div style='margin-bottom:3px;'>{''.join(chips)}</div>"
        f"{''.join(lines)}"
        "</div>"
    )
