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


def build_bfindex_html(bfi: dict | None, bf500: dict | None = None) -> str:
    if not bfi or not bfi.get("sides"):
        return ""
    rows = []
    for idx_i, s in enumerate(bfi["sides"]):
        row_bg = "#ffffff" if idx_i % 2 == 0 else "#fffbf5"
        idx_v = s.get("index")
        idx_bg = "#fee2e2" if (idx_v is not None and idx_v >= 60) else ("#e0f2fe" if (idx_v is not None and idx_v >= 45) else "#f1f5f9")
        idx_c = "#b91c1c" if (idx_v is not None and idx_v >= 60) else ("#0369a1" if (idx_v is not None and idx_v >= 45) else "#334155")
        pnl_v = s.get("pnl")
        pnl_c = "#dc2626" if (pnl_v is not None and pnl_v < 0) else "#15803d"
        pnl_txt = f"{pnl_v:+.1f}" if pnl_v is not None else "-"
        kelly_txt = f"{s['kelly']:.2f}" if s.get("kelly") is not None else "-"
        bid_txt = f"买${s['bid_vol']:,}@{_fmt_price(s['bid_price'])}" if s["bid_vol"] or s["bid_price"] else "买-"
        ask_txt = f"卖${s['ask_vol']:,}@{_fmt_price(s['ask_price'])}" if s["ask_vol"] or s["ask_price"] else "卖-"
        idx_badge = f"<span style='display:inline-block;background:{idx_bg};color:{idx_c};font-weight:700;padding:1px 5px;border-radius:3px;font-size:11px;'>指{idx_v if idx_v is not None else '-'}</span>"
        short_name = str(s["name"] or "")[:5]
        rows.append(f"""
        <tr style="background:{row_bg};">
          <td style="padding:6px 6px;border-bottom:1px solid #f1f5f9;vertical-align:middle;">
            <div style="font-weight:700;color:#0f172a;font-size:12.5px;">{s['key']}({short_name})</div>
            <div style="color:#64748b;font-size:11.5px;">@{_fmt_price(s['price'])}</div>
          </td>
          <td style="padding:6px 5px;border-bottom:1px solid #f1f5f9;text-align:right;font-size:11.5px;line-height:1.45;vertical-align:middle;">
            <div style="color:#15803d;">{bid_txt}</div>
            <div style="color:#b91c1c;">{ask_txt}</div>
          </td>
          <td style="padding:6px 5px;border-bottom:1px solid #f1f5f9;text-align:right;line-height:1.45;vertical-align:middle;">
            <div style="font-weight:700;color:#0f172a;font-size:12.5px;">${s['vol']:,}</div>
            <div style="color:#64748b;font-size:11.5px;">{s['prop']} {idx_badge}</div>
          </td>
          <td style="padding:6px 6px;border-bottom:1px solid #f1f5f9;text-align:right;line-height:1.45;vertical-align:middle;">
            <div style="color:{pnl_c};font-weight:700;font-size:12.5px;">{pnl_txt}</div>
            <div style="color:#64748b;font-size:11.5px;">凯{kelly_txt}</div>
          </td>
        </tr>""")

    extra_blocks = []
    ou = bfi.get("ou")
    if ou and ou.get("total_vol", 0) > 0:
        ov, un = ou["over"], ou["under"]
        ov_pnl = f"{ov['pnl']:+.1f}" if ov.get("pnl") is not None else "-"
        un_pnl = f"{un['pnl']:+.1f}" if un.get("pnl") is not None else "-"
        extra_blocks.append(
            f"<div style='padding:7px 10px;background:#fffbeb;border-top:1px solid #fed7aa;font-size:12.5px;color:#78350f;line-height:1.65;'>"
            f"<strong style='color:#9a3412;'>⚽ 必发大小({ou['line']})</strong> <span style='color:#92400e;font-size:11.5px;'>(总${ou['total_vol']:,})</span><br/>"
            f"<span style='display:inline-block;background:#dcfce7;color:#15803d;font-weight:700;padding:1px 6px;border-radius:3px;margin-right:4px;font-size:12px;'>大{ov['prop']}</span>"
            f"<b>${ov['vol']:,}</b> @{_fmt_price(ov['price'])} · 指<b>{ov.get('index','-')}</b> · 盈亏<b>{ov_pnl}</b><br/>"
            f"<span style='display:inline-block;background:#dbeafe;color:#1d4ed8;font-weight:700;padding:1px 6px;border-radius:3px;margin-right:4px;font-size:12px;'>小{un['prop']}</span>"
            f"<b>${un['vol']:,}</b> @{_fmt_price(un['price'])} · 指<b>{un.get('index','-')}</b> · 盈亏<b>{un_pnl}</b>"
            f"</div>"
        )

    ah_top = bfi.get("ah_top") or []
    if ah_top:
        ah_rows = []
        for p in ah_top:
            h, a = p["home"], p["away"]
            h_hi = "background:#fef3c7;" if h["pct"] >= 65 else ""
            a_hi = "background:#fef3c7;" if a["pct"] >= 65 else ""
            ah_rows.append(
                f"<tr>"
                f"<td style='width:50%;padding:6px 8px;border-bottom:1px solid #fde68a;vertical-align:top;line-height:1.45;{h_hi}'>"
                f"<div style='font-size:12.5px;'><strong style='color:#0f172a;'>{h['name']}</strong> <span style='color:#c2410c;font-weight:700;'>{h['prop']}</span></div>"
                f"<div style='font-size:11.5px;color:#334155;'>${h['vol']:,} @{_fmt_price(h['price'])} <span style='color:#64748b;'>(买${h['bid_vol']:,}/卖${h['ask_vol']:,})</span></div>"
                f"</td>"
                f"<td style='width:50%;padding:6px 8px;border-bottom:1px solid #fde68a;border-left:1px solid #fde68a;vertical-align:top;line-height:1.45;{a_hi}'>"
                f"<div style='font-size:12.5px;'><strong style='color:#0f172a;'>{a['name']}</strong> <span style='color:#0369a1;font-weight:700;'>{a['prop']}</span></div>"
                f"<div style='font-size:11.5px;color:#334155;'>${a['vol']:,} @{_fmt_price(a['price'])} <span style='color:#64748b;'>(买${a['bid_vol']:,}/卖${a['ask_vol']:,})</span></div>"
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
        brief["必发大额交易"] = [
            f"{'[新增]' if t.get('is_new') else ''}{_bt_phase_tag(t)}[{t['market']}]{t['option']} {t['side']} ${t['amount']:,}@{_fmt_price(t['price'])}({t['pct_str']} {_trade_clock(t)})"
            for t in bt[:6]
        ]
        bt_delta = bfi.get("big_trades_delta") or {}
        if bt_delta.get("delta_summary"):
            brief["必发大单较上轮增量"] = bt_delta["delta_summary"]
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
