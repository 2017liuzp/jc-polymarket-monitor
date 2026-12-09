import csv
import glob
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ_TZ = timezone(timedelta(hours=8))
# 优先竞彩赛事导出（带周X编号，匹配最准），其次兼容“今日赛事”等其它导出
CSV_PATTERNS = ("足球_竞彩赛事_*.csv", "足球_*赛事_*.csv")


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


def build_bfindex_html(bfi: dict | None) -> str:
    if not bfi or not bfi.get("sides"):
        return ""
    rows = []
    for idx_i, s in enumerate(bfi["sides"]):
        row_bg = "#ffffff" if idx_i % 2 == 0 else "#fffbf5"
        idx_v = s.get("index")
        idx_bg = "#fee2e2" if (idx_v is not None and idx_v >= 60) else ("#e0f2fe" if (idx_v is not None and idx_v >= 45) else "transparent")
        idx_c = "#b91c1c" if (idx_v is not None and idx_v >= 60) else ("#0369a1" if (idx_v is not None and idx_v >= 45) else "#334155")
        pnl_v = s.get("pnl")
        pnl_c = "#dc2626" if (pnl_v is not None and pnl_v < 0) else "#15803d"
        pnl_txt = f"{pnl_v:+.2f}" if pnl_v is not None else "-"
        kelly_txt = f"{s['kelly']:.2f}" if s.get("kelly") is not None else "-"
        bid_txt = f"${s['bid_vol']:,} <span style='color:#64748b;'>@{_fmt_price(s['bid_price'])}</span>" if s["bid_vol"] or s["bid_price"] else "-"
        ask_txt = f"${s['ask_vol']:,} <span style='color:#64748b;'>@{_fmt_price(s['ask_price'])}</span>" if s["ask_vol"] or s["ask_price"] else "-"
        idx_badge = f"<span style='display:inline-block;background:{idx_bg};color:{idx_c};font-weight:700;padding:1px 6px;border-radius:4px;'>{idx_v if idx_v is not None else '-'}</span>"
        rows.append(f"""
        <tr style="background:{row_bg};">
          <td style="padding:7px 8px;border-bottom:1px solid #f1f5f9;font-weight:700;color:#0f172a;white-space:nowrap;">{s['key']}({s['name']})</td>
          <td style="padding:7px 6px;border-bottom:1px solid #f1f5f9;text-align:right;color:#15803d;font-size:12px;white-space:nowrap;">{bid_txt}</td>
          <td style="padding:7px 6px;border-bottom:1px solid #f1f5f9;text-align:right;color:#b91c1c;font-size:12px;white-space:nowrap;">{ask_txt}</td>
          <td style="padding:7px 8px;border-bottom:1px solid #f1f5f9;text-align:right;font-weight:700;color:#0f172a;white-space:nowrap;">${s['vol']:,} <span style="color:#64748b;font-weight:500;">({s['prop']})</span></td>
          <td style="padding:7px 6px;border-bottom:1px solid #f1f5f9;text-align:center;font-weight:600;color:#334155;">{_fmt_price(s['price'])}</td>
          <td style="padding:7px 6px;border-bottom:1px solid #f1f5f9;text-align:center;">{idx_badge}</td>
          <td style="padding:7px 8px;border-bottom:1px solid #f1f5f9;text-align:right;color:{pnl_c};font-weight:700;white-space:nowrap;">{pnl_txt}</td>
          <td style="padding:7px 6px;border-bottom:1px solid #f1f5f9;text-align:center;color:#475569;">{kelly_txt}</td>
        </tr>""")

    extra_blocks = []
    ou = bfi.get("ou")
    if ou and ou.get("total_vol", 0) > 0:
        ov, un = ou["over"], ou["under"]
        ov_pnl = f"{ov['pnl']:+.1f}" if ov.get("pnl") is not None else "-"
        un_pnl = f"{un['pnl']:+.1f}" if un.get("pnl") is not None else "-"
        extra_blocks.append(
            f"<div style='padding:8px 12px;background:#fffbeb;border-top:1px solid #fed7aa;font-size:12.5px;color:#78350f;line-height:1.75;'>"
            f"<strong style='color:#9a3412;'>⚽ 必发大小({ou['line']})</strong> <span style='color:#92400e;'>(总成交 ${ou['total_vol']:,})</span><br/>"
            f"<span style='display:inline-block;background:#dcfce7;color:#15803d;font-weight:700;padding:1px 6px;border-radius:4px;margin-right:4px;'>大球 {ov['prop']}</span>"
            f"<strong>${ov['vol']:,}</strong> @{_fmt_price(ov['price'])} · 指数 <strong>{ov.get('index','-')}</strong> · 盈亏 <strong>{ov_pnl}</strong>"
            f"&nbsp;&nbsp;|&nbsp;&nbsp;"
            f"<span style='display:inline-block;background:#dbeafe;color:#1d4ed8;font-weight:700;padding:1px 6px;border-radius:4px;margin-right:4px;'>小球 {un['prop']}</span>"
            f"<strong>${un['vol']:,}</strong> @{_fmt_price(un['price'])} · 指数 <strong>{un.get('index','-')}</strong> · 盈亏 <strong>{un_pnl}</strong>"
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
                f"<td style='padding:6px 8px;border-bottom:1px solid #fde68a;{h_hi}'>"
                f"<strong style='color:#0f172a;'>{h['name']}</strong> "
                f"<span style='color:#c2410c;font-weight:700;'>{h['prop']}</span> "
                f"<span style='color:#334155;'>${h['vol']:,} @{_fmt_price(h['price'])}</span> "
                f"<span style='color:#64748b;font-size:11.5px;'>(买${h['bid_vol']:,}/卖${h['ask_vol']:,})</span>"
                f"</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #fde68a;{a_hi}'>"
                f"<strong style='color:#0f172a;'>{a['name']}</strong> "
                f"<span style='color:#0369a1;font-weight:700;'>{a['prop']}</span> "
                f"<span style='color:#334155;'>${a['vol']:,} @{_fmt_price(a['price'])}</span> "
                f"<span style='color:#64748b;font-size:11.5px;'>(买${a['bid_vol']:,}/卖${a['ask_vol']:,})</span>"
                f"</td>"
                f"</tr>"
            )
        ratio_txt = f" · 亚指占标盘 {bfi['ah_ratio']}" if bfi.get("ah_ratio") else ""
        extra_blocks.append(
            f"<div style='padding:8px 12px;background:#fff7ed;border-top:1px solid #fed7aa;font-size:12.5px;color:#7c2d12;'>"
            f"<div style='font-weight:700;color:#9a3412;margin-bottom:5px;'>⚖️ 必发核心亚盘 Top{len(ah_top)}{ratio_txt}</div>"
            f"<table style='width:100%;border-collapse:collapse;font-size:12px;background:#ffffff;border:1px solid #fde68a;border-radius:6px;'>{''.join(ah_rows)}</table>"
            f"</div>"
        )

    ranks_txt = f" · 排名 {bfi['ranks']}" if bfi.get("ranks") else ""
    return f"""
    <div style="border:1px solid #fdba74;border-radius:10px;overflow:hidden;margin:12px 0;font-size:13px;">
      <div style="background:#ffedd5;padding:8px 12px;font-weight:700;color:#9a3412;border-bottom:1px solid #fdba74;font-size:13px;">
        🏦 BFindex 必发深度指数（标盘 × 大小球 × 亚盘）
        <span style="font-weight:500;color:#c2410c;font-size:12px;margin-left:6px;">标盘总成交 ${bfi['total_vol']:,}{ranks_txt}</span>
      </div>
      <table style="width:100%;border-collapse:collapse;font-size:12.5px;background:#ffffff;">
        <tr style="background:#fffbeb;color:#92400e;font-size:12px;">
          <th style="padding:7px 8px;text-align:left;border-bottom:1px solid #fde68a;">方向</th>
          <th style="padding:7px 6px;text-align:right;border-bottom:1px solid #fde68a;">买挂@价</th>
          <th style="padding:7px 6px;text-align:right;border-bottom:1px solid #fde68a;">卖挂@价</th>
          <th style="padding:7px 8px;text-align:right;border-bottom:1px solid #fde68a;">成交量(占比)</th>
          <th style="padding:7px 6px;text-align:center;border-bottom:1px solid #fde68a;">成交价</th>
          <th style="padding:7px 6px;text-align:center;border-bottom:1px solid #fde68a;">指数</th>
          <th style="padding:7px 8px;text-align:right;border-bottom:1px solid #fde68a;">庄家盈亏</th>
          <th style="padding:7px 6px;text-align:center;border-bottom:1px solid #fde68a;">凯利</th>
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
    return brief
