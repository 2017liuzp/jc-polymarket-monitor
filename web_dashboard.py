"""
Financial-Terminal Dark-Theme Interactive Web Dashboard Generator (docs/index.html).
Zero-dependency pure Python generator consuming jc_polymarket_monitor items + records.csv.
Works locally (open docs/index.html) and on Cloudflare Pages / GitHub Pages.
"""

from __future__ import annotations

from audit_records import cohort, read_rows
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modeling.evaluator import evaluate_settled_records

BJ_TZ = timezone(timedelta(hours=8))
PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUT_PATH = PROJECT_DIR / "docs" / "index.html"


def _load_settled_records(csv_path: Path | None = None) -> list[dict[str, Any]]:
    path = csv_path or (PROJECT_DIR / "records.csv")
    if not path.is_file():
        return []
    return sorted(cohort(read_rows(path)), key=lambda r: r["biz_date"], reverse=True)


def _serialize_item(it: dict[str, Any], ai_text: str, idx: int) -> dict[str, Any]:
    jc = it.get("jc") or {}
    pm = it.get("pm") or {}
    quant = it.get("quant") or {}
    bfi = jc.get("bfindex") or {}
    pin = jc.get("pin_factor") or {}
    al = jc.get("asian_lean") or {}
    ua = quant.get("upset_alert") or {}
    vb = quant.get("best_value_bet")
    micro = quant.get("microstructure") or {}

    pm_1x2 = []
    for k, v in (pm.get("1x2") or {}).items():
        if isinstance(v, dict):
            pm_1x2.append(
                {
                    "name": k,
                    "prob": v.get("prob"),
                    "vol": v.get("vol"),
                    "obi": v.get("obi"),
                    "bid_depth": v.get("bid_depth"),
                    "ask_depth": v.get("ask_depth"),
                }
            )

    return {
        "id": f"match-{idx}",
        "match_num": jc.get("match_num") or f"M{idx:03d}",
        "league": jc.get("league") or "",
        "home": jc.get("home") or "",
        "away": jc.get("away") or "",
        "home_logo": jc.get("home_logo") or "",
        "away_logo": jc.get("away_logo") or "",
        "league_logo": jc.get("league_logo") or "",
        "kickoff": jc.get("kickoff_str") or "",
        "phase": jc.get("phase") or "早盘",
        "hours_left": jc.get("hours_left"),
        "is_hot": bool(it.get("anomalies")) and it.get("alert_level") != "普通波动",
        **({"alert_level": it["alert_level"]} if it.get("alert_level") else {}),
        "anomalies": list(it.get("anomalies") or []),
        "tags": list(it.get("signal_tags") or []),
        "had": jc.get("had"),
        "hhad": jc.get("hhad"),
        "goal_line": jc.get("goal_line") or "",
        "euro": jc.get("euro"),
        "euro_pin": jc.get("euro_pin"),
        "kelly_var": jc.get("kelly_var"),
        "asian": jc.get("asian") or "",
        "ns_euro": jc.get("ns_euro") or "",
        "ns_asian": jc.get("ns_asian") or "",
        "asian_lean": {"label": al.get("label", ""), "detail": al.get("detail", "")},
        "pin_factor": {
            "source": pin.get("source", ""),
            "pin_probs": pin.get("pin_probs"),
            "evs": pin.get("jc_evs") or pin.get("evs"),
            "best_ev": pin.get("best_ev"),
            "best_side": pin.get("best_side"),
        },
        "jc_official": jc.get("jc_official"),
        "jc_official_hhad": jc.get("jc_official_hhad"),
        "jc_jqs_probs": jc.get("jc_jqs_probs") or [],
        "jc_bf_probs": jc.get("jc_bf_probs") or [],
        "bfindex": {
            "total_vol": bfi.get("total_vol", 0),
            "ranks": bfi.get("ranks", ""),
            "sides": bfi.get("sides") or [],
            "ou": bfi.get("ou"),
            "ah_top": bfi.get("ah_top") or [],
            "ah_ratio": bfi.get("ah_ratio", ""),
            "big_trades": (bfi.get("big_trades") or jc.get("bf_big_trades") or [])[:8],
        }
        if (bfi.get("sides") or jc.get("bf_big_trades"))
        else None,
        "pm": {
            "total_vol": pm.get("total_vol", 0),
            "1x2": pm_1x2,
        }
        if pm_1x2
        else None,
        "quant": {
            "mode": quant.get("source_label") or quant.get("model_mode", "none"),
            "probs": quant.get("probs") or {},
            "goals": quant.get("goals"),
            "best_value_bet": vb,
            "upset_score": int(ua.get("score") or 0) if ua.get("favorite") else None,
            "upset_level": ua.get("level") or "NONE",
            "upset_reasons": ua.get("reasons") or [],
            "micro_highlights": micro.get("highlights") or [],
        },
        "history": (it.get("history") or [])[-12:],
        "ai_history": (it.get("ai_history") or [])[-4:],
        "ai_text": ai_text or "",
    }


def generate_dashboard_html(
    items: list[dict[str, Any]],
    ai_map: dict[str, Any],
    meta: dict[str, Any],
    out_path: str | Path | None = None,
) -> Path:
    """Build self-contained Financial Terminal dark-mode dashboard HTML and write to docs/index.html."""
    target = Path(out_path) if out_path else DEFAULT_OUT_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    serialized_matches = []
    for idx, it in enumerate(items, start=1):
        key = (it.get("jc") or {}).get("key", "")
        ai_txt = ai_map.get(key) if isinstance(ai_map.get(key), str) else ""
        serialized_matches.append(_serialize_item(it, ai_txt, idx))

    settled = _load_settled_records()
    eval_summary = evaluate_settled_records(settled)

    payload = {
        "meta": {
            "generated_at": meta.get("now_str") or datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M"),
            "target_wk": meta.get("target_wk") or "",
            "ai_mode": meta.get("ai_mode") or "",
            "bf_status": meta.get("bf_status") or "",
            "odds_note": meta.get("odds_note") or "",
            "ns_note": meta.get("ns_note") or "",
            "strategies": ai_map.get("_strategies") if isinstance(ai_map.get("_strategies"), dict) else None,
        },
        "matches": serialized_matches,
        "review": {
            "eval": eval_summary,
            "settled_count": len(settled),
            "fav_hits": sum(1 for r in settled if str(r.get("favorite_hit") or "") == "1"),
            "upset_hits": sum(1 for r in settled if str(r.get("upset_hit") or "") == "1"),
            "rows": settled[:120],
        },
    }

    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html_doc = _HTML_TEMPLATE.replace("__DASHBOARD_DATA__", safe_json)
    target.write_text(html_doc, encoding="utf-8")
    return target


def generate_preview_from_snapshot(out_path: str | Path | None = None) -> Path:
    """
    Generate a working dashboard preview directly from local history_snapshot.json & records.csv
    (useful for testing UI locally without triggering live scraping/AI calls).
    """
    snap_path = PROJECT_DIR / "history_snapshot.json"
    snap = json.loads(snap_path.read_text(encoding="utf-8")) if snap_path.is_file() else {}
    matches_map = snap.get("matches") or {}

    fake_items = []
    fake_ai = {}
    for idx, (k, entry) in enumerate(list(matches_map.items())[-12:], start=1):
        prev = entry.get("prev") or {}
        parts = k.split("_", 1)
        home = prev.get("home") or parts[0]
        away = prev.get("away") or (parts[1] if len(parts) > 1 else "")
        jc = {
            "key": k,
            "match_num": f"M{idx:03d}",
            "league": "历史快照",
            "home": home,
            "away": away,
            "kickoff_str": entry.get("init_time") or "",
            "phase": "快照",
            "had": prev.get("had"),
            "hhad": prev.get("hhad"),
            "euro": prev.get("euro"),
            "euro_pin": prev.get("euro_pin"),
            "asian": prev.get("asian") or "",
        }
        fake_ai[k] = prev.get("ai_verdict") or ""
        fake_items.append(
            {
                "jc": jc,
                "pm": None,
                "anomalies": [],
                "signal_tags": [],
                "history": entry.get("history") or [],
                "ai_history": entry.get("ai_history") or [],
                "quant": {},
            }
        )

    return generate_dashboard_html(
        fake_items,
        fake_ai,
        meta={"now_str": snap.get("_updated_at") or "", "target_wk": "快照预览", "ai_mode": "本地快照"},
        out_path=out_path,
    )


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>绿茵风向标 · 足球市场分析</title>
<style>
  :root {
    /* Notion Light Paper Design Tokens (design.md) */
    --color-ink: #37352f;
    --color-paper: #f7f6f3;
    --color-white-page: #ffffff;
    --color-hover-grey: #efedea;
    --color-hairline: #e9e7e4;
    --color-link-blue: #2eaadc;
    --color-marker-red: #eb5757;

    --bg-canvas: var(--color-paper);
    --bg-panel: var(--color-paper);
    --bg-card: var(--color-white-page);
    --bg-elevated: var(--color-hover-grey);
    --border: var(--color-hairline);
    --border-hot: var(--color-marker-red);
    --text-main: var(--color-ink);
    --text-muted: rgba(55, 53, 47, 0.65);
    --accent-cyan: var(--color-link-blue);
    --accent-blue: var(--color-ink);
    --accent-green: #2b7a4b;
    --accent-red: var(--color-marker-red);
    --accent-amber: #b4690e;
    --sidebar-w: 256px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { scroll-behavior: smooth; }
  body {
    font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg-canvas);
    color: var(--text-main);
    font-size: 14px;
    line-height: 1.6;
    font-variant-numeric: tabular-nums;
  }
  .app-shell { display: flex; min-height: 100vh; }

  /* ===== Left Fixed Sidebar (Desktop) ===== */
  .sidebar {
    position: fixed; top: 0; left: 0; bottom: 0;
    width: var(--sidebar-w);
    background: var(--bg-panel);
    border-right: 1px solid var(--border);
    display: flex; flex-direction: column;
    z-index: 40;
  }
  .brand {
    padding: 16px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-panel);
  }
  .brand-title { font-size: 18px; font-weight: 600; color: var(--color-ink); letter-spacing: -0.01em; display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .brand-sub { font-size: 12px; color: var(--text-muted); margin-top: 3px; }

  .sidebar-controls { padding: 10px 12px; border-bottom: 1px solid var(--border); }
  .search-input {
    width: 100%; background: var(--bg-card); border: 1px solid var(--border);
    color: var(--text-main); border-radius: 4px; padding: 6px 10px; font-size: 14px; min-height: 36px; outline: none;
    transition: border-color .15s;
  }
  .search-input::placeholder { color: rgba(55, 53, 47, 0.45); }
  .search-input:focus { border-color: var(--color-link-blue); }
  .filter-pills { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 8px; }
  .pill-btn {
    flex: 1; background: transparent; border: 1px solid var(--border); color: var(--text-muted);
    border-radius: 4px; padding: 4px 6px; font-size: 12px; font-weight: 500; cursor: pointer;
    transition: background-color .15s, color .15s;
  }
  .pill-btn:hover { background: var(--color-hover-grey); color: var(--color-ink); }
  .pill-btn.active { background: var(--color-ink); color: #ffffff; border-color: var(--color-ink); }

  .nav-list { flex: 1; overflow-y: auto; padding: 8px; min-height: 120px; }
  .nav-list::-webkit-scrollbar { width: 5px; }
  .nav-list::-webkit-scrollbar-thumb { background: #dad7d2; border-radius: 4px; }
  .nav-item {
    display: block; text-decoration: none; color: var(--text-main);
    padding: 8px 10px; border-radius: 4px; margin-bottom: 4px;
    border: 1px solid transparent; background: transparent;
    transition: background-color .15s;
  }
  .nav-item:hover { background: var(--color-hover-grey); }
  .nav-item.active { background: var(--color-hover-grey); border-left: 3px solid var(--color-link-blue); }
  .nav-item-top { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--text-muted); }
  .nav-num { color: var(--color-link-blue); font-weight: 600; font-family: ui-monospace, monospace; }
  .nav-teams { font-size: 13px; font-weight: 500; margin-top: 2px; white-space: normal; }
  .active .nav-teams { font-weight: 600; }
  .nav-badges { display: flex; gap: 4px; margin-top: 4px; flex-wrap: wrap; }
  .mini-tag { font-size: 11.5px; padding: 1px 6px; border-radius: 999px; font-weight: 500; }
  .tag-red { background: rgba(235, 87, 87, 0.12); color: #c43c3c; }
  .tag-amber { background: rgba(180, 105, 14, 0.12); color: #9a5708; }
  .tag-green { background: rgba(43, 122, 75, 0.12); color: #2b7a4b; }
  .tag-cyan { background: rgba(46, 170, 220, 0.14); color: #1b7ea8; }

  /* Parlay Calculator Box in Sidebar */
  .parlay-box {
    border-top: 1px solid var(--border);
    padding: 12px;
    background: var(--bg-card);
    font-size: 12px;
  }
  .parlay-head { display: flex; justify-content: space-between; align-items: center; font-weight: 600; color: var(--color-ink); margin-bottom: 6px; }
  .parlay-clear { background: none; border: none; color: var(--text-muted); font-size: 12px; cursor: pointer; }
  .parlay-clear:hover { color: var(--color-marker-red); }
  .parlay-legs { max-height: 110px; overflow-y: auto; margin-bottom: 6px; }
  .parlay-leg { display: flex; justify-content: space-between; align-items: center; padding: 3px 0; border-bottom: 1px solid var(--border); font-size: 12px; }
  .parlay-stats { display: flex; justify-content: space-between; font-family: ui-monospace, monospace; font-weight: 600; color: var(--color-ink); padding-top: 4px; }

  /* ===== Main Content ===== */
  .main { margin-left: var(--sidebar-w); flex: 1; padding: 24px 32px 64px; min-width: 0; max-width: 1080px; }

  .topbar {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    margin-bottom: 20px; padding-bottom: 12px; border-bottom: 1px solid var(--border);
  }
  .view-tabs { display: flex; gap: 4px; }
  .view-tab {
    background: transparent; border: none; border-bottom: 2px solid transparent; color: var(--text-muted);
    padding: 6px 12px; border-radius: 4px 4px 0 0; font-weight: 500; font-size: 14px; cursor: pointer;
    transition: background-color .15s, color .15s;
  }
  .view-tab:hover { background: var(--color-hover-grey); color: var(--color-ink); }
  .view-tab.active { color: var(--color-ink); font-weight: 600; border-bottom: 2px solid var(--color-ink); background: transparent; }
  .meta-line { font-size: 12px; color: var(--text-muted); font-family: ui-monospace, monospace; }

  .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 20px; }
  .kpi-card {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 4px; padding: 12px 14px;
  }
  .kpi-label { font-size: 12px; color: var(--text-muted); font-weight: 500; }
  .kpi-val { font-size: 20px; font-weight: 600; color: var(--color-ink); margin-top: 2px; font-family: ui-monospace, monospace; }
  #review-kpi-grid .kpi-val { font-size: 16px; }

  .strategy-banner {
    background: var(--color-hover-grey);
    border: 1px solid var(--border); border-left: 3px solid var(--accent-amber);
    border-radius: 4px; padding: 12px 16px; margin-bottom: 20px; font-size: 13.5px; color: var(--color-ink);
  }

  /* Match Card (Notion White Page Block) */
  .match-card {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 4px;
    margin-bottom: 20px; overflow: hidden; scroll-margin-top: 16px;
  }
  .match-card.hot { border-left: 3px solid var(--color-marker-red); }
  .card-header {
    background: var(--color-paper); padding: 12px 16px; border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
  }
  .match-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .num-badge { background: var(--color-ink); color: #ffffff; font-weight: 600; font-size: 12px; padding: 2px 7px; border-radius: 4px; font-family: ui-monospace, monospace; }
  .league-badge { background: var(--bg-card); border: 1px solid var(--border); color: var(--text-muted); font-size: 12px; padding: 2px 7px; border-radius: 4px; font-weight: 500; }
  .teams-title { font-size: 17px; font-weight: 600; color: var(--color-ink); display: flex; align-items: center; gap: 6px; min-width: 0; flex-wrap: wrap; }
  .team-logo { width: 20px; height: 20px; object-fit: contain; }
  .kickoff-info { font-size: 12px; color: var(--text-muted); font-family: ui-monospace, monospace; display: flex; align-items: center; gap: 8px; }

  .card-body { padding: 16px; }
  .quant-strip {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 14px;
  }
  .q-box {
    background: var(--color-paper); border: 1px solid var(--border); border-radius: 4px; padding: 10px 12px;
  }
  .q-box-title { font-size: 12px; color: var(--text-muted); margin-bottom: 4px; font-weight: 500; }
  .q-box-main { font-size: 15px; font-weight: 600; color: var(--color-ink); }
  .q-box-sub { font-size: 12px; color: var(--text-muted); margin-top: 3px; }

  .analysis { max-width: 708px; margin-bottom: 12px; line-height: 1.65; color: var(--color-ink); }
  .analysis p { white-space: pre-line; padding: 6px 0; }
  summary { cursor: pointer; color: var(--color-link-blue); font-size: 13.5px; font-weight: 500; padding-block: 6px; }
  .note { font-size: 12px; color: var(--text-muted); margin: 6px 0; }
  .risk { background: var(--color-hover-grey); border-left: 3px solid var(--accent-amber); border-radius: 4px; padding: 8px 12px; margin: 8px 0; font-size: 13.5px; }
  .scroll { overflow-x: auto; }
  .scroll th, .scroll td { white-space: nowrap; }
  .scroll tr > :first-child { position: sticky; left: 0; background: var(--bg-card); white-space: normal; min-width: 84px; max-width: 132px; }
  table.term-table th.num { text-align: right; }
  .odds { table-layout: fixed; }
  .odds th:first-child { width: 34%; }
  .odds .num { padding-inline: 4px; }
  .odds tr.current { background: var(--color-hover-grey); font-weight: 600; }
  .main, .sidebar { overflow-wrap: anywhere; }
  .sidebar { overflow-y: auto; }
  .snapshot { margin-left: auto; font-size: 12px; color: var(--text-muted); }
  .pick-btn:disabled { opacity: .55; cursor: not-allowed; }
  .drawer-close, .scrim { display: none; }
  button, summary { min-height: 36px; }
  :focus-visible, .search-input:focus-visible { outline: 2px solid var(--color-link-blue); outline-offset: -2px; }

  .card-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border); margin-bottom: 10px; flex-wrap: wrap; }
  .c-tab {
    background: transparent; border: none; border-bottom: 2px solid transparent; border-radius: 4px 4px 0 0;
    color: var(--text-muted); padding: 6px 12px; font-size: 13px; font-weight: 500; cursor: pointer;
    transition: background-color .15s, color .15s;
  }
  .c-tab:hover { background: var(--color-hover-grey); color: var(--color-ink); }
  .c-tab.active { color: var(--color-ink); font-weight: 600; border-bottom-color: var(--color-ink); }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }

  table.term-table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
  table.term-table th {
    text-align: left; padding: 7px 10px; background: var(--color-paper); color: var(--text-muted);
    border-bottom: 1px solid var(--border); font-weight: 500; font-size: 12px;
  }
  table.term-table td { padding: 8px 10px; border-bottom: 1px solid var(--border); color: var(--color-ink); }
  table.term-table tbody tr:hover { background: var(--color-hover-grey); transition: background-color .15s; }
  .num { text-align: right; font-family: ui-monospace, monospace; }
  .pos { color: var(--accent-green); font-weight: 600; }
  .neg { color: var(--color-marker-red); font-weight: 600; }
  .cyan { color: var(--color-link-blue); font-weight: 600; }

  .parlay-add-bar { display: flex; gap: 6px; margin-top: 10px; flex-wrap: wrap; align-items: center; }
  .pick-btn {
    background: transparent; border: 1px solid var(--border); color: var(--color-ink);
    border-radius: 4px; padding: 4px 10px; font-size: 12px; cursor: pointer; font-family: ui-monospace, monospace;
    transition: background-color .15s, color .15s;
  }
  .pick-btn:hover { background: var(--color-hover-grey); }
  .pick-btn.picked { background: var(--color-ink); color: #ffffff; border-color: var(--color-ink); font-weight: 600; }

  .big-trade-row { padding: 5px 0; border-bottom: 1px solid var(--border); font-size: 12.5px; display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }

  /* Mobile Responsive */
  .mobile-menu-btn { display: none; }
  @media (max-width: 920px) {
    .sidebar { transform: translateX(-100%); transition: transform .2s; width: 270px; }
    .sidebar.open { transform: translateX(0); box-shadow: 0 8px 24px rgba(15, 15, 15, 0.12); }
    .main { margin-left: 0; padding: 12px 16px 60px; }
    .mobile-menu-btn {
      display: inline-flex; align-items: center; gap: 5px;
      background: var(--bg-card); border: 1px solid var(--border); color: var(--color-ink);
      padding: 6px 10px; border-radius: 4px; font-size: 13px; font-weight: 500; cursor: pointer;
    }
    .kpi-grid { grid-template-columns: repeat(2, 1fr); }
    .quant-strip { grid-template-columns: 1fr; }
    .sidebar:not(.open) { visibility: hidden; }
    .sidebar.open { width: min(90vw, 320px); }
    .drawer-close { display: block; background: transparent; color: var(--text-muted); border: none; min-width: 44px; cursor: pointer; }
    .sidebar.open + .scrim { display: block; position: fixed; inset: 0; background: rgba(15, 15, 15, 0.25); z-index: 39; }
    body:has(.sidebar.open) { overflow: hidden; }
    .search-input { font-size: 16px; min-height: 44px; }
    .mobile-menu-btn { min-width: 60px; }
    .topbar { position: sticky; top: 0; background: var(--bg-canvas); z-index: 10; padding-block: 8px; }
    html { scroll-padding-top: 66px; }
    .snapshot { display: none; }
    .kpi-grid > :last-child { grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between; }
  }
  @media (max-width: 480px) {
    .main { padding: 0 12px 48px; }
    .card-header, .card-body { padding: 12px; }
    .teams-title { width: 100%; }
    .view-tab, .mobile-menu-btn, .c-tab { padding-inline: 6px; font-size: 12px; }
    .card-tabs { gap: 0; }
    .c-tab { flex: auto; }
    .odds td, .odds th { font-size: 12px; }
    .pick-btn { flex: auto; padding-inline: 4px; }
    .parlay-add-bar > span { width: 100%; }
  }
  @media (prefers-reduced-motion: reduce) {
    html { scroll-behavior: auto; }
    * { transition: none !important; }
  }
</style>
</head>
<body>
<div class="app-shell">
  <aside class="sidebar" id="sidebar">
    <div class="brand">
      <div class="brand-title">绿茵风向标 <button class="drawer-close" id="drawer-close">关闭</button></div>
      <div class="brand-sub" id="brand-sub">竞彩 × 欧亚 × 必发 × Polymarket</div>
    </div>
    <div class="sidebar-controls">
      <input class="search-input" id="search-input" aria-label="搜索赛事" placeholder="搜队名 / 联赛 / 编号..." />
      <div class="filter-pills">
        <button class="pill-btn active" data-filter="all">全部</button>
        <button class="pill-btn" data-filter="upset">冷门</button>
        <button class="pill-btn" data-filter="ev">正EV</button>
        <button class="pill-btn" data-filter="live">临场</button>
      </div>
    </div>
    <div class="nav-list" id="nav-list"></div>
    <div class="parlay-box">
      <div class="parlay-head">
        <span>串关计算器 (<span id="parlay-cnt">0</span>)</span>
        <button class="parlay-clear" id="parlay-clear">清空</button>
      </div>
      <div class="parlay-legs" id="parlay-legs"><div style="color:var(--text-muted);font-size: 12px;">点击比赛下方主胜、平局或客胜加入串关</div></div>
      <div class="parlay-stats" id="parlay-stats"></div>
    </div>
  </aside>

  <div class="scrim" aria-hidden="true"></div>
  <main class="main">
    <div class="topbar">
      <div style="display:flex;align-items:center;gap:8px;">
        <button class="mobile-menu-btn" id="mobile-menu-btn" aria-controls="sidebar" aria-expanded="false">☰ 赛事</button>
        <div class="view-tabs">
          <button class="view-tab active" data-view="live">今日赛前终端</button>
          <button class="view-tab" data-view="review">历史复盘 & CLV</button>
        </div>
      </div>
      <span class="snapshot">绿茵风向标　/　市场快照</span>
    </div>
    <details class="note"><summary id="source-title"></summary><div id="meta-line"></div></details>

    <section id="view-live">
      <div class="kpi-grid" id="kpi-grid"></div>
      <div id="matches-container"></div>
    </section>

    <section id="view-review" style="display:none;">
      <p class="note" id="review-note"></p>
      <div class="kpi-grid" id="review-kpi-grid"></div>
      <div style="background:var(--bg-card);border:1px solid var(--border);border-radius:10px;padding:14px;overflow-x:auto;">
        <div style="font-weight:800;margin-bottom:10px;font-size:14px;">历史结算明细（records.csv）</div>
        <div class="scroll" tabindex="0" role="region" aria-label="历史结算"><table class="term-table" id="review-table"></table></div>
      </div>
    </section>
  </main>
</div>

<script>
const DATA = __DASHBOARD_DATA__;
const state = { filter: 'all', query: '', parlay: [], panes: new Map() };

function fmtPct(v) { return (v !== null && v !== undefined) ? (v * 100).toFixed(1) + '%' : '-'; }
function fmtOdds(v) { return (v !== null && v !== undefined && v > 0) ? Number(v).toFixed(2) : '-'; }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }

function renderMetaAndKPI() {
  const m = DATA.meta || {};
  document.getElementById('brand-sub').textContent = `${m.target_wk || ''} · 快照 ${m.generated_at || ''}`;
  const stamp = `生成于 ${m.generated_at || '—'} 北京时间`;
  document.getElementById('source-title').textContent = `数据来源与引擎 · ${stamp}`;
  document.getElementById('meta-line').textContent = [m.ai_mode, m.bf_status, m.odds_note, m.ns_note].filter(Boolean).join(' ｜ ') || '暂无来源说明';

  const ms = DATA.matches || [];
  const hotCnt = ms.filter(x => x.is_hot).length;
  const upsetCnt = ms.filter(x => (x.quant?.upset_score || 0) >= 30).length;
  const evCnt = ms.filter(x => x.quant?.best_value_bet || (x.pin_factor?.best_ev || -99) > 0).length;
  const pmCnt = ms.filter(x => x.pm).length;

  document.getElementById('kpi-grid').innerHTML = `
    <div class="kpi-card"><div class="kpi-label">当期未开赛</div><div class="kpi-val">${ms.length} <span style="font-size:12px;color:var(--text-muted)">场</span></div></div>
    <div class="kpi-card"><div class="kpi-label">异动预警</div><div class="kpi-val" style="color:var(--accent-red)">${hotCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">量化防冷(≥30分)</div><div class="kpi-val" style="color:var(--accent-amber)">${upsetCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">正 EV 价值机会</div><div class="kpi-val" style="color:var(--accent-green)">${evCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">Polymarket 覆盖</div><div class="kpi-val" style="color:var(--accent-cyan)">${pmCnt}/${ms.length}</div></div>
  `;
}

function getFilteredMatches() {
  return (DATA.matches || []).filter(m => {
    if (state.filter === 'upset' && (m.quant?.upset_score || 0) < 30) return false;
    if (state.filter === 'ev' && !(m.quant?.best_value_bet || (m.pin_factor?.best_ev || -99) > 0)) return false;
    if (state.filter === 'live' && m.phase !== '临场') return false;
    if (state.query) {
      const hay = `${m.match_num} ${m.league} ${m.home} ${m.away}`.toLowerCase();
      if (!hay.includes(state.query.toLowerCase())) return false;
    }
    return true;
  });
}

function renderSidebar() {
  const list = getFilteredMatches();
  const nav = document.getElementById('nav-list');
  if (!list.length) {
    nav.innerHTML = `<div style="padding:16px;text-align:center;color:var(--text-muted);font-size:12px;">无匹配赛事</div>`;
    return;
  }
  nav.innerHTML = list.map(m => {
    const u = m.quant?.upset_score || 0;
    const tags = [];
    if (u >= 55) tags.push(`<span class="mini-tag tag-red">冷${u}</span>`);
    else if (u >= 30) tags.push(`<span class="mini-tag tag-amber">冷${u}</span>`);
    if (m.quant?.best_value_bet) tags.push(`<span class="mini-tag tag-green">EV+${(m.quant.best_value_bet.ev*100).toFixed(0)}%</span>`);
    else if ((m.pin_factor?.best_ev || -99) > 0) tags.push(`<span class="mini-tag tag-green">+EV</span>`);
    if (m.alert_level || m.is_hot) tags.push('<span class="mini-tag tag-amber">' + (['普通波动','值得关注','重大异动'].includes(m.alert_level) ? m.alert_level : '异动') + '</span>');
    return `
      <a class="nav-item" href="#${m.id}" data-target="${m.id}">
        <div class="nav-item-top"><span class="nav-num">${esc(m.match_num)}</span><span>${esc(m.league)} · ${esc(m.kickoff.slice(-5))}</span></div>
        <div class="nav-teams">${esc(m.home)} vs ${esc(m.away)}</div>
        ${tags.length ? `<div class="nav-badges">${tags.slice(0, 2).join('')}</div>` : ''}
      </a>`;
  }).join('');

  const selected = list.find(m => '#' + m.id === location.hash) || list[0];
  nav.querySelectorAll('.nav-item').forEach(el => {
    if (el.dataset.target === selected.id) {
      el.classList.add('active');
      el.setAttribute('aria-current', 'location');
    }
    el.addEventListener('click', event => {
      event.preventDefault();
      setDrawer(false);
      document.querySelector('[data-view="live"]').click();
      location.hash = el.dataset.target;
      focusMatch(el.dataset.target);
    });
  });
}

function renderQuantBox(m) {
  const q = m.quant || {};
  const b = q.probs?.blended_1x2;
  const f = q.probs?.fundamental_1x2;
  const g = q.goals;
  const u = q.upset_score || 0;
  const uColor = q.upset_score == null ? 'var(--text-muted)' : u >= 55 ? 'var(--accent-red)' : (u >= 30 ? 'var(--accent-amber)' : 'var(--accent-green)');
  const uText = q.upset_score == null ? "未评估" : u >= 55 ? `高危冷门 ${u}分` : (u >= 30 ? `中危防冷 ${u}分` : `低风险 ${u}分`);
  const vb = q.best_value_bet;
  const micro = (q.micro_highlights || []).join(' · ');

  return `
    <div class="quant-strip">
      <div class="q-box">
        <div class="q-box-title">模型1X2概率 [${esc(q.mode)}]</div>
        <div class="q-box-main">${b ? `主${fmtPct(b.home)} / 平${fmtPct(b.draw)} / 客${fmtPct(b.away)}` : '暂无'}</div>
        <div class="q-box-sub">${f ? `底模: ${fmtPct(f.home)} / ${fmtPct(f.draw)} / ${fmtPct(f.away)}` : '暂无底模概率'}</div>
      </div>
      <div class="q-box">
        <div class="q-box-title">预期进球 & 大小/亚盘</div>
        <div class="q-box-main">${g ? `${fixed(g.lambda_home)} - ${fixed(g.lambda_away)} (大${esc(g.over_under?.total_line ?? 2.5)} ${fmtPct(g.over_under?.over_prob)})` : '暂无'}</div>
        <div class="q-box-sub">${g?.asian_handicap ? `亚盘(${g.asian_handicap.home_handicap >= 0 ? '+' : ''}${esc(g.asian_handicap.home_handicap)}) 主赢${fmtPct(g.asian_handicap.home_win_prob)} / 客赢${fmtPct(g.asian_handicap.away_win_prob)}` : esc(m.asian || '无亚盘')}</div>
      </div>
      <div class="q-box">
        <div class="q-box-title">冷门模型 & 微观因子</div>
        <div class="q-box-main" style="color:${uColor};">${uText}</div>
        <div class="q-box-sub">${vb ? `${esc(vb.market)} ${esc(vb.selection)} EV ${(vb.ev*100).toFixed(1)}%` : esc(micro || '暂无微观摘要')}</div>
      </div>
    </div>`;
}

function money(v, rounded = false) {
  if (v == null || v === '' || !Number.isFinite(Number(v))) return '—';
  return '$' + (rounded ? Math.round(v) : Number(v)).toLocaleString();
}

function fixed(v) { return Number.isFinite(v) ? v.toFixed(2) : '—'; }

function renderOdds(m, had, evs) {
  const row = (name, values, format, cls = '') =>
    `<tr class="${cls}"><td>${name}</td>${[0,1,2].map(i =>
      `<td class="num">${format(values?.[i], i)}</td>`).join('')}</tr>`;
  const formatEV = v => Number.isFinite(v)
    ? `<span class="${v>=0?'pos':(v<=-18?'neg':'')}">${v>=0?'+':''}${v.toFixed(1)}%</span>` : '—';

  // The last history point includes the current collection. Compare adjacent points only.
  const history = m.history || [];
  const prev = history[history.length - 2];
  const last = history[history.length - 1];
  const comparable = prev?.had?.length === 3 && had.length === 3 &&
    last?.had?.length === 3 && had.every((v, i) => last.had[i] === v);
  function delta(v, i) {
    const before = prev.had[i];
    if (!(v > 0 && before > 0)) return '—';
    const change = Math.round((v - before) * 100);
    return change ? (change > 0 ? '↑ ' : '↓ ') + fixed(Math.abs(change) / 100) : '持平';
  }
  return `<table class="term-table odds" aria-label="主平客赔率及指标">
    <tr><th>来源 / 指标</th><th class="num">主胜</th><th class="num">平局</th><th class="num">客胜</th></tr>
    ${row('竞彩胜平负', had, fmtOdds, 'current')}
    ${comparable ? row('较上次 ' + esc(prev.t), had, delta) : ''}
    ${row('平博', m.euro_pin, fmtOdds)}
    ${row('平均欧赔', m.euro, fmtOdds)}
    ${row('竞彩 EV（' + esc(m.pin_factor?.source || '基准') + '）', evs, formatEV)}
    ${row('凯利方差', m.kelly_var, fixed)}
    ${m.hhad?.length === 3 ? row('竞彩让球（主 ' + esc(m.goal_line || '盘口未知') + '）', m.hhad, fmtOdds) : ''}
    </table>
    <p class="note">亚指与倾向　${esc(m.asian || m.ns_asian || '—')} ${m.asian_lean?.label ? `<strong>[${esc(m.asian_lean.label)}]</strong> ${esc(m.asian_lean.detail)}` : ''}</p>
    <p class="note">十进制赔率 · — 表示缺少可用数据${comparable ? ' · 箭头为竞彩赔率变化，非胜率变化' : ''}</p>`;
}

function renderMatches() {
  const list = getFilteredMatches();
  const container = document.getElementById('matches-container');
  queueMicrotask(watchTables);
  if (!list.length) {
    container.innerHTML = `<div style="padding:40px;text-align:center;color:var(--text-muted);background:var(--bg-card);border-radius:10px;">${DATA.matches?.length ? '没有符合筛选条件的比赛' : '本期暂无比赛'}</div>`;
    return;
  }

  container.innerHTML = list.map(m => {
    const had = m.had || [];
    const pinEv = m.pin_factor?.evs || [];
    const bfi = m.bfindex;
    const pm = m.pm;

    const parlayBtns = (had.length >= 3) ? `
      <div class="parlay-add-bar">
        <span style="font-size: 12px;color:var(--text-muted);">加入串关</span>
        ${['主胜', '平局', '客胜'].map((lbl, index) => {
          const od = had[index];
          const picked = state.parlay.some(p => p.id === m.id && p.pick === lbl);
          return `<button class="pick-btn ${picked ? 'picked' : ''}" aria-pressed="${picked}" data-pick="${lbl}" ${od > 0 ? '' : 'disabled'}>${lbl} @${fmtOdds(od)}</button>`;
        }).join('')}
      </div>` : '';

    const bfTable = bfi ? `
      <table class="term-table">
        <tr><th>方向</th><th class="num">买挂@价</th><th class="num">卖挂@价</th><th class="num">成交量(占比)</th><th class="num">指数</th><th class="num">来源盈亏</th></tr>
        ${(bfi.sides || []).map(s => `
          <tr>
            <td><strong>${esc(s.key)}(${esc(s.name)})</strong></td>
            <td class="num pos">${money(s.bid_vol)} @${fmtOdds(s.bid_price)}</td>
            <td class="num neg">${money(s.ask_vol)} @${fmtOdds(s.ask_price)}</td>
            <td class="num">${money(s.vol)} (${esc(s.prop)})</td>
            <td class="num cyan">${esc(s.index ?? '—')}</td>
            <td class="num ${(s.pnl||0)<0?'neg':'pos'}">${s.pnl !== null && s.pnl !== undefined ? (s.pnl>=0?'+':'')+s.pnl.toFixed(1) : '-'}</td>
          </tr>`).join('')}
      </table>
      ${bfi.big_trades?.length ? `<div style="margin-top:10px;"><div style="font-weight:700;color:var(--accent-red);margin-bottom:4px;">BFindex 大额交易 (${bfi.big_trades.length}笔)</div>` +
        bfi.big_trades.map(t => `<div class="big-trade-row"><span>[${esc(t.market)}] <b>${esc(t.option)}</b> <span class="${t.side==='买'?'cyan':(t.side==='卖'?'neg':'')}">${esc(t.side)}</span></span><span style="font-family:monospace;"><b>${money(t.amount)}</b> @${fmtOdds(t.price)} (${esc(t.pct_str)} · ${esc(t.record_time)})</span></div>`).join('') + `</div>` : ''}
    ` : `<div style="color:var(--text-muted);padding:8px;">暂无 BFindex 数据</div>`;

    const pmTable = pm ? `
      <div style="margin-bottom:6px;color:var(--accent-cyan);font-weight:700;">总成交量 ${money(pm.total_vol, true)}</div>
      <table class="term-table">
        <tr><th>方向</th><th class="num">隐含概率</th><th class="num">成交量</th><th class="num">订单簿 OBI</th></tr>
        ${pm['1x2'].map(r => `
          <tr>
            <td><strong>${esc(r.name)}</strong></td>
            <td class="num cyan">${r.prob == null ? '—' : esc(r.prob) + '%'}</td>
            <td class="num">${money(r.vol, true)}</td>
            <td class="num ${(r.obi||0)<=-0.25?'neg':((r.obi||0)>=0.25?'pos':'')}">${r.obi !== null && r.obi !== undefined ? (r.obi>=0?'+':'')+Number(r.obi).toFixed(2) : '-'}</td>
          </tr>`).join('')}
      </table>` : `<div style="color:var(--text-muted);padding:8px;">暂无 Polymarket 数据</div>`;

    const oddsTable = renderOdds(m, had, pinEv);
    const [lead, ...body] = (m.ai_text || '').trim().split('\n');
    const risk = [...(m.anomalies || []), ...(m.quant?.upset_reasons || [])].filter(x => typeof x === 'string');

    return `
      <article class="match-card ${m.is_hot ? 'hot' : ''}" id="${m.id}">
        <div class="card-header">
          <div class="match-title-row">
            <span class="num-badge">${esc(m.match_num)}</span>
            <span class="league-badge">${esc(m.league)}</span>
            <div class="teams-title" role="heading" aria-level="2" tabindex="-1">
              ${m.home_logo ? `<img class="team-logo" src="${esc(m.home_logo)}" alt="" />` : ''}
              <span>${esc(m.home)}</span>
              <span style="color:var(--text-muted);font-size:13px;font-weight:400;">vs</span>
              <span>${esc(m.away)}</span>
              ${m.away_logo ? `<img class="team-logo" src="${esc(m.away_logo)}" alt="" />` : ''}
            </div>
          </div>
          <div class="kickoff-info">
            <span>${esc(m.kickoff || "开赛时间未知")}</span>
            <span class="mini-tag ${m.phase==='临场'?'tag-green':'tag-amber'}">${esc(m.phase)}</span>
          </div>
        </div>
        <div class="card-body">
          ${renderQuantBox(m)}
          ${risk.length ? `<div class="risk">风险提示 · ${esc(risk.join(' · '))}</div>` : ''}
          <div class="analysis"><strong>AI 研判</strong>　${esc(lead || '暂无分析')}
            ${body.length ? `<details><summary>查看完整分析</summary><p>${esc(body.join('\n'))}</p></details>` : ''}
          </div>
          <div class="card-tabs" data-card="${m.id}">
            <button class="c-tab active" data-pane="odds">欧亚竞彩</button>
            <button class="c-tab" data-pane="bf">BFindex 必发</button>
            <button class="c-tab" data-pane="pm">Polymarket</button>
          </div>
          <div class="tab-pane active" data-card="${m.id}" data-pane="odds">${oddsTable}</div>
          <div class="tab-pane" data-card="${m.id}" data-pane="bf"><p class="note">撮合成交量不代表净买入 · 报价时间未提供</p><div class="scroll" tabindex="0" role="region" aria-label="必发明细">${bfTable}</div></div>
          <div class="tab-pane" data-card="${m.id}" data-pane="pm"><p class="note">市场隐含概率不代表参与人数占比 · 报价时间未提供</p><div class="scroll" tabindex="0" role="region" aria-label="Polymarket明细">${pmTable}</div></div>
          ${parlayBtns}
        </div>
      </article>`;
  }).join('');

  container.querySelectorAll('.match-card').forEach((card, index) => {
    const m = list[index];
    const tabs = card.querySelectorAll('.c-tab');
    const panes = card.querySelectorAll('.tab-pane');
    function select(key) {
      tabs.forEach(btn => mark(btn, btn.dataset.pane === key));
      panes.forEach(p => p.classList.toggle('active', p.dataset.pane === key));
    }
    tabs.forEach(btn => btn.addEventListener('click', () => {
      state.panes.set(card.id, btn.dataset.pane);
      select(btn.dataset.pane);
    }));
    select(state.panes.get(card.id) || 'odds');
    card.querySelectorAll('.pick-btn').forEach((btn, i) => {
      btn.addEventListener('click', () => {
        const probs = m.quant?.probs?.blended_1x2;
        toggleParlay(m.id, m.match_num, m.home, btn.dataset.pick, m.had[i],
          probs?.[['home','draw','away'][i]] || 0);
      });
    });
  });
}

function mark(btn, active) {
  btn.classList.toggle('active', active);
  btn.setAttribute('aria-pressed', String(active));
}

function syncPicks() {
  document.querySelectorAll('.pick-btn').forEach(btn => {
    const id = btn.closest('article').id;
    const picked = state.parlay.some(p => p.id === id && p.pick === btn.dataset.pick);
    btn.classList.toggle('picked', picked);
    btn.setAttribute('aria-pressed', String(picked));
  });
}

function toggleParlay(id, matchNum, home, pick, odds, prob) {
  const idx = state.parlay.findIndex(p => p.id === id);
  if (idx >= 0 && state.parlay[idx].pick === pick) {
    state.parlay.splice(idx, 1);
  } else if (idx >= 0) {
    state.parlay[idx] = { id, matchNum, home, pick, odds, prob };
  } else {
    state.parlay.push({ id, matchNum, home, pick, odds, prob });
  }
  renderParlay();
  syncPicks();
}

function renderParlay() {
  document.getElementById('parlay-cnt').textContent = state.parlay.length;
  const legsEl = document.getElementById('parlay-legs');
  const statsEl = document.getElementById('parlay-stats');
  if (!state.parlay.length) {
    legsEl.innerHTML = `<div style="color:var(--text-muted);font-size: 12px;">点击比赛下方主胜、平局或客胜加入串关</div>`;
    statsEl.innerHTML = '';
    return;
  }
  legsEl.innerHTML = state.parlay.map(p =>
    `<div class="parlay-leg"><span>${esc(p.matchNum)} ${esc(p.home.slice(0,4))} ${esc(p.pick)}</span><span class="cyan">@${fmtOdds(p.odds)}</span></div>`
  ).join('');
  const totOdds = state.parlay.reduce((acc, p) => acc * p.odds, 1);
  const hasProbs = state.parlay.every(p => p.prob > 0);
  const totProb = hasProbs ? state.parlay.reduce((acc, p) => acc * p.prob, 1) : 0;
  const ev = hasProbs ? (totProb * totOdds - 1) : null;
  statsEl.innerHTML = `<span>总赔 ${totOdds.toFixed(2)}</span><span class="${ev !== null && ev >= 0 ? 'pos' : 'neg'}">${ev !== null ? 'EV ' + (ev>=0?'+':'') + (ev*100).toFixed(1) + '%' : ''}</span>`;
}

function renderReview() {
  const rv = DATA.review || {};
  const ev = rv.eval || {};
  const tot = rv.settled_count || 0;
  const valid = rv.fav_hits + rv.upset_hits;
  const favR = valid ? ((rv.fav_hits / valid) * 100).toFixed(1) + '%' : '-';
  const upR = valid ? ((rv.upset_hits / valid) * 100).toFixed(1) + '%' : '-';
  document.getElementById('review-kpi-grid').innerHTML = `
    <div class="kpi-card"><div class="kpi-label">累计结算场次</div><div class="kpi-val">${tot}</div></div>
    <div class="kpi-card"><div class="kpi-label">正路命中率</div><div class="kpi-val pos">${favR}</div></div>
    <div class="kpi-card"><div class="kpi-label">冷门打出率</div><div class="kpi-val neg">${upR}</div></div>
    <div class="kpi-card"><div class="kpi-label">同场模型 / 欧赔 Brier</div><div class="kpi-val cyan">${ev.paired?.euro?.n ? [ev.paired.euro.model_brier, ev.paired.euro.market_brier].join(' / ') + ' (n=' + ev.paired.euro.n + ')' : '-'}</div></div>
    <div class="kpi-card"><div class="kpi-label">同场模型 / 欧赔 LogLoss</div><div class="kpi-val">${ev.paired?.euro?.n ? [ev.paired.euro.model_log_loss, ev.paired.euro.market_log_loss].join(' / ') + ' (n=' + ev.paired.euro.n + ')' : '-'}</div></div>
  `;
  const rows = rv.rows || [];
  const clv = ev.clv_n && Number.isFinite(ev.avg_clv) ? (ev.avg_clv * 100).toFixed(2) + '%' : '缺少可比收盘价';
  document.getElementById('review-note').textContent =
    `正路 ${rv.fav_hits ?? 0} / 冷门 ${rv.upset_hits ?? 0} · 有效样本 ${valid || 0} · 明细展示 ${rows.length} 场 ｜ 平均收盘线价值（CLV）${clv}（n=${ev.clv_n || 0}） · 入场赔率 × 同方向收盘去水概率 − 1`;
  document.getElementById('review-table').innerHTML = !rows.length ? '<caption>暂无已结算比赛</caption>' : `
    <tr><th>对阵</th><th>比分</th><th>赛果</th><th>赛前主选</th><th>冷热</th><th>竞彩赔率（主 / 平 / 客）</th><th>日期</th><th>联赛</th><th>赛前记录时间</th></tr>
    ${rows.map(r => `
      <tr>
        <td><b>${esc(r.home)}</b> vs <b>${esc(r.away)}</b></td>
        <td class="num">${esc(r.score || '—')}</td>
        <td>${esc(r.result || '—')}</td>
        <td>${esc(r.primary_1x2 || '—')}</td>
        <td>${r.upset_hit === '1' ? '<span class="mini-tag tag-red">冷门</span>' : r.favorite_hit === '1' ? '<span class="mini-tag tag-green">正路</span>' : '未判定'}</td>
        <td class="num">${[r.had_h,r.had_d,r.had_a].map(v => esc(v || '—')).join(' / ')}</td>
        <td>${esc(r.biz_date)}</td><td>${esc(r.league)}</td><td>${esc(r.predicted_at || '—')}</td>
      </tr>`).join('')}
  `;
}

// Event bindings
document.getElementById('search-input').addEventListener('input', e => { state.query = e.target.value.trim(); renderSidebar(); renderMatches(); });
document.querySelectorAll('.pill-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    state.filter = btn.dataset.filter;
    document.querySelectorAll('.pill-btn').forEach(b => mark(b, b === btn));
    renderSidebar(); renderMatches();
  });
});
document.querySelectorAll('.view-tab').forEach(tab => {
  tab.addEventListener('click', () => {
    const v = tab.dataset.view;
    document.querySelectorAll('.view-tab').forEach(t => mark(t, t === tab));
    document.getElementById('view-live').style.display = v === 'live' ? '' : 'none';
    document.getElementById('view-review').style.display = v === 'review' ? '' : 'none';
  });
});
document.getElementById('parlay-clear').addEventListener('click', () => { state.parlay = []; renderParlay(); syncPicks(); });
const drawer = document.getElementById('sidebar');
const menu = document.getElementById('mobile-menu-btn');
const narrow = matchMedia('(max-width: 920px)');
function setDrawer(open) {
  drawer.classList.toggle('open', open);
  menu.setAttribute('aria-expanded', String(open));
  document.querySelector('main').inert = open;
  if (open) document.getElementById('drawer-close').focus();
  else if (narrow.matches) menu.focus({preventScroll:true});
}
menu.addEventListener('click', () => setDrawer(true));
document.querySelector('.scrim').addEventListener('click', () => setDrawer(false));
document.getElementById('drawer-close').addEventListener('click', () => setDrawer(false));
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && drawer.classList.contains('open')) setDrawer(false);
});
narrow.addEventListener('change', () => setDrawer(false));

function focusMatch(id) {
  const card = document.getElementById(id);
  if (!card?.matches('.match-card')) return;
  document.querySelectorAll('.nav-item').forEach(link => {
    link.classList.toggle('active', link.dataset.target === id);
    if (link.dataset.target === id) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
  card.querySelector('.teams-title').focus({preventScroll:true});
  card.scrollIntoView({block:'start'});
}
function updateHints() {
  document.querySelectorAll('.scroll').forEach(region => {
    if (!region.clientWidth) return;
    let hint = region.previousElementSibling;
    if (!hint?.classList.contains('scroll-hint')) {
      hint = document.createElement('p');
      hint.className = 'note scroll-hint';
      hint.textContent = '左右滑动查看更多';
      region.before(hint);
    }
    hint.hidden = region.scrollWidth <= region.clientWidth;
  });
}
const sizes = new ResizeObserver(updateHints);
function watchTables() {
  sizes.disconnect();
  document.querySelectorAll('.scroll').forEach(region => sizes.observe(region));
}

// Init
renderMetaAndKPI();
renderSidebar();
renderMatches();
renderReview();
document.querySelectorAll('.pill-btn,.view-tab').forEach(btn => mark(btn, btn.classList.contains('active')));
window.addEventListener('hashchange', () => focusMatch(location.hash.slice(1)));
if (location.hash) focusMatch(location.hash.slice(1));
</script>
</body>
</html>
"""


if __name__ == "__main__":
    p = generate_preview_from_snapshot()
    print(f"Dashboard preview generated -> {p}")
