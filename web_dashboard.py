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
        "is_hot": bool(it.get("anomalies")),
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
            "evs": pin.get("evs"),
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
            "mode": quant.get("model_mode", "none"),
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
<title>JC × Betfair × Polymarket 量化金融终端</title>
<style>
  :root {
    --bg-canvas: #070b14;
    --bg-panel: #0f1624;
    --bg-card: #131c2e;
    --bg-elevated: #1a263d;
    --border: #23324d;
    --border-hot: #ef4444;
    --text-main: #e2e8f0;
    --text-muted: #8b9bb4;
    --accent-cyan: #38bdf8;
    --accent-blue: #3b82f6;
    --accent-green: #10b981;
    --accent-red: #f43f5e;
    --accent-amber: #f59e0b;
    --sidebar-w: 276px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html { scroll-behavior: smooth; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg-canvas);
    color: var(--text-main);
    font-size: 13.5px;
    line-height: 1.55;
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
    padding: 14px 16px;
    border-bottom: 1px solid var(--border);
    background: linear-gradient(135deg, #0f172a 0%, #162238 100%);
  }
  .brand-title { font-size: 15px; font-weight: 800; color: #f8fafc; letter-spacing: 0.4px; display: flex; align-items: center; gap: 6px; }
  .brand-sub { font-size: 11px; color: var(--accent-cyan); margin-top: 3px; font-family: ui-monospace, monospace; }

  .sidebar-controls { padding: 10px 12px; border-bottom: 1px solid var(--border); }
  .search-input {
    width: 100%; background: var(--bg-canvas); border: 1px solid var(--border);
    color: var(--text-main); border-radius: 6px; padding: 6px 10px; font-size: 12.5px; outline: none;
  }
  .search-input:focus { border-color: var(--accent-cyan); }
  .filter-pills { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
  .pill-btn {
    background: var(--bg-card); border: 1px solid var(--border); color: var(--text-muted);
    border-radius: 5px; padding: 3px 8px; font-size: 11.5px; cursor: pointer; transition: all .15s;
  }
  .pill-btn.active, .pill-btn:hover { background: var(--accent-blue); color: #fff; border-color: var(--accent-blue); }

  .nav-list { flex: 1; overflow-y: auto; padding: 8px; }
  .nav-list::-webkit-scrollbar { width: 5px; }
  .nav-list::-webkit-scrollbar-thumb { background: #293a58; border-radius: 4px; }
  .nav-item {
    display: block; text-decoration: none; color: var(--text-main);
    padding: 8px 10px; border-radius: 7px; margin-bottom: 5px;
    border: 1px solid transparent; background: rgba(255,255,255,0.02);
    transition: all .15s;
  }
  .nav-item:hover { background: var(--bg-elevated); border-color: var(--border); }
  .nav-item.active { background: rgba(56,189,248,0.12); border-color: var(--accent-cyan); }
  .nav-item-top { display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--text-muted); }
  .nav-num { color: var(--accent-cyan); font-weight: 700; font-family: ui-monospace, monospace; }
  .nav-teams { font-size: 12.5px; font-weight: 700; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nav-badges { display: flex; gap: 4px; margin-top: 4px; flex-wrap: wrap; }
  .mini-tag { font-size: 10px; padding: 1px 5px; border-radius: 3px; font-weight: 700; }
  .tag-red { background: rgba(244,63,94,0.18); color: #fda4af; }
  .tag-amber { background: rgba(245,158,11,0.18); color: #fcd34d; }
  .tag-green { background: rgba(16,185,129,0.18); color: #6ee7b7; }
  .tag-cyan { background: rgba(56,189,248,0.15); color: #7dd3fc; }

  /* Parlay Calculator Box in Sidebar */
  .parlay-box {
    border-top: 1px solid var(--border);
    padding: 10px 12px;
    background: #0b1120;
    font-size: 12px;
  }
  .parlay-head { display: flex; justify-content: space-between; align-items: center; font-weight: 700; color: var(--accent-amber); margin-bottom: 6px; }
  .parlay-clear { background: none; border: none; color: var(--text-muted); font-size: 11px; cursor: pointer; }
  .parlay-clear:hover { color: #fff; }
  .parlay-legs { max-height: 110px; overflow-y: auto; margin-bottom: 6px; }
  .parlay-leg { display: flex; justify-content: space-between; align-items: center; padding: 2px 0; border-bottom: 1px dashed #1e293b; font-size: 11.5px; }
  .parlay-stats { display: flex; justify-content: space-between; font-family: ui-monospace, monospace; font-weight: 700; color: #f8fafc; padding-top: 4px; }

  /* ===== Main Content ===== */
  .main { margin-left: var(--sidebar-w); flex: 1; padding: 18px 24px 60px; max-width: 1180px; }

  .topbar {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid var(--border);
  }
  .view-tabs { display: flex; gap: 8px; }
  .view-tab {
    background: var(--bg-card); border: 1px solid var(--border); color: var(--text-muted);
    padding: 7px 14px; border-radius: 7px; font-weight: 700; font-size: 13px; cursor: pointer;
  }
  .view-tab.active { background: var(--accent-blue); color: #fff; border-color: var(--accent-blue); }
  .meta-line { font-size: 12px; color: var(--text-muted); font-family: ui-monospace, monospace; }

  .kpi-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-bottom: 16px; }
  .kpi-card {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
  }
  .kpi-label { font-size: 11.5px; color: var(--text-muted); }
  .kpi-val { font-size: 20px; font-weight: 800; margin-top: 2px; font-family: ui-monospace, monospace; }

  .strategy-banner {
    background: linear-gradient(90deg, rgba(245,158,11,0.12), rgba(15,22,36,0.9));
    border: 1px solid rgba(245,158,11,0.35); border-left: 4px solid var(--accent-amber);
    border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; font-size: 13px;
  }

  /* Match Card */
  .match-card {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 10px;
    margin-bottom: 18px; overflow: hidden; scroll-margin-top: 16px;
  }
  .match-card.hot { border-color: rgba(244,63,94,0.55); }
  .card-header {
    background: var(--bg-elevated); padding: 12px 16px; border-bottom: 1px solid var(--border);
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
  }
  .match-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .num-badge { background: var(--accent-blue); color: #fff; font-weight: 800; font-size: 12px; padding: 2px 8px; border-radius: 5px; font-family: ui-monospace, monospace; }
  .league-badge { background: #0f172a; border: 1px solid var(--border); color: var(--text-main); font-size: 12px; padding: 2px 8px; border-radius: 5px; font-weight: 600; }
  .teams-title { font-size: 17px; font-weight: 800; color: #f8fafc; display: flex; align-items: center; gap: 6px; }
  .team-logo { width: 22px; height: 22px; object-fit: contain; }
  .kickoff-info { font-size: 12px; color: var(--text-muted); font-family: ui-monospace, monospace; display: flex; align-items: center; gap: 8px; }

  .card-body { padding: 14px 16px; }
  .quant-strip {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 12px;
  }
  .q-box {
    background: #0b1220; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
  }
  .q-box-title { font-size: 11.5px; color: var(--text-muted); margin-bottom: 4px; font-weight: 700; }
  .q-box-main { font-size: 14px; font-weight: 800; color: #f8fafc; }
  .q-box-sub { font-size: 12px; color: var(--text-muted); margin-top: 3px; }

  .ai-panel {
    background: rgba(245,158,11,0.06); border: 1px solid rgba(245,158,11,0.28);
    border-left: 3px solid var(--accent-amber); border-radius: 7px; padding: 10px 14px;
    margin-bottom: 12px; font-size: 13px; line-height: 1.7; color: #f1f5f9; white-space: pre-line;
  }
  .ai-panel-title { font-weight: 800; color: var(--accent-amber); margin-bottom: 4px; font-size: 13px; }

  .card-tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--border); margin-bottom: 10px; flex-wrap: wrap; }
  .c-tab {
    background: transparent; border: none; border-bottom: 2px solid transparent;
    color: var(--text-muted); padding: 6px 12px; font-size: 12.5px; font-weight: 700; cursor: pointer;
  }
  .c-tab.active { color: var(--accent-cyan); border-bottom-color: var(--accent-cyan); }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }

  table.term-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.term-table th {
    text-align: left; padding: 6px 8px; background: #0b1220; color: var(--text-muted);
    border-bottom: 1px solid var(--border); font-weight: 600; font-size: 12px;
  }
  table.term-table td { padding: 6px 8px; border-bottom: 1px solid #1a253a; }
  .num { text-align: right; font-family: ui-monospace, monospace; }
  .pos { color: var(--accent-green); font-weight: 700; }
  .neg { color: var(--accent-red); font-weight: 700; }
  .cyan { color: var(--accent-cyan); font-weight: 700; }

  .parlay-add-bar { display: flex; gap: 6px; margin-top: 8px; flex-wrap: wrap; align-items: center; }
  .pick-btn {
    background: #0b1220; border: 1px solid var(--border); color: var(--text-main);
    border-radius: 5px; padding: 4px 10px; font-size: 12px; cursor: pointer; font-family: ui-monospace, monospace;
  }
  .pick-btn:hover, .pick-btn.picked { background: var(--accent-green); color: #052e16; border-color: var(--accent-green); font-weight: 700; }

  .big-trade-row { padding: 4px 0; border-bottom: 1px dashed #1e293b; font-size: 12.5px; display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }

  /* Mobile Responsive */
  .mobile-menu-btn { display: none; }
  @media (max-width: 920px) {
    .sidebar { transform: translateX(-100%); transition: transform .2s; width: 270px; }
    .sidebar.open { transform: translateX(0); box-shadow: 4px 0 24px rgba(0,0,0,0.6); }
    .main { margin-left: 0; padding: 12px 10px 60px; }
    .mobile-menu-btn {
      display: inline-flex; align-items: center; gap: 5px;
      background: var(--bg-elevated); border: 1px solid var(--accent-cyan); color: var(--accent-cyan);
      padding: 6px 10px; border-radius: 6px; font-size: 12.5px; font-weight: 700; cursor: pointer;
    }
    .kpi-grid { grid-template-columns: repeat(2, 1fr); }
    .quant-strip { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>
<div class="app-shell">
  <aside class="sidebar" id="sidebar">
    <div class="brand">
      <div class="brand-title">⚡ 绿茵风向标 <span style="font-size:10px;color:#10b981;border:1px solid #10b981;padding:0 4px;border-radius:3px;">LIVE</span></div>
      <div class="brand-sub" id="brand-sub">竞彩 × 欧亚 × 必发 × Polymarket</div>
    </div>
    <div class="sidebar-controls">
      <input class="search-input" id="search-input" placeholder="🔍 搜队名 / 联赛 / 编号..." />
      <div class="filter-pills">
        <button class="pill-btn active" data-filter="all">全部</button>
        <button class="pill-btn" data-filter="upset">🔴冷门</button>
        <button class="pill-btn" data-filter="ev">💎正EV</button>
        <button class="pill-btn" data-filter="live">🔥临场</button>
      </div>
    </div>
    <div class="nav-list" id="nav-list"></div>
    <div class="parlay-box">
      <div class="parlay-head">
        <span>🧮 串关计算器 (<span id="parlay-cnt">0</span>)</span>
        <button class="parlay-clear" id="parlay-clear">清空</button>
      </div>
      <div class="parlay-legs" id="parlay-legs"><div style="color:#64748b;font-size:11px;">在右侧赛事点击主/平/客赔率加入串关</div></div>
      <div class="parlay-stats" id="parlay-stats"></div>
    </div>
  </aside>

  <main class="main">
    <div class="topbar">
      <div style="display:flex;align-items:center;gap:8px;">
        <button class="mobile-menu-btn" id="mobile-menu-btn">☰ 赛事目录</button>
        <div class="view-tabs">
          <button class="view-tab active" data-view="live">⚽ 今日赛前终端</button>
          <button class="view-tab" data-view="review">📊 历史复盘 & CLV</button>
        </div>
      </div>
      <div class="meta-line" id="meta-line"></div>
    </div>

    <section id="view-live">
      <div class="kpi-grid" id="kpi-grid"></div>
      <div id="strategy-box"></div>
      <div id="matches-container"></div>
    </section>

    <section id="view-review" style="display:none;">
      <div class="kpi-grid" id="review-kpi-grid"></div>
      <div style="background:var(--bg-card);border:1px solid var(--border);border-radius:10px;padding:14px;overflow-x:auto;">
        <div style="font-weight:800;margin-bottom:10px;font-size:14px;">📜 历史结算明细（records.csv）</div>
        <table class="term-table" id="review-table"></table>
      </div>
    </section>
  </main>
</div>

<script>
const DATA = __DASHBOARD_DATA__;
const state = { filter: 'all', query: '', parlay: [] };

function fmtPct(v) { return (v !== null && v !== undefined) ? (v * 100).toFixed(1) + '%' : '-'; }
function fmtOdds(v) { return (v !== null && v !== undefined && v > 0) ? Number(v).toFixed(2) : '-'; }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }

function renderMetaAndKPI() {
  const m = DATA.meta || {};
  document.getElementById('brand-sub').textContent = `${m.target_wk || ''} · 更新 ${m.generated_at || ''}`;
  document.getElementById('meta-line').textContent = `引擎: ${m.ai_mode || '-'} | ${m.bf_status || ''}`;

  const ms = DATA.matches || [];
  const hotCnt = ms.filter(x => x.is_hot).length;
  const upsetCnt = ms.filter(x => (x.quant?.upset_score || 0) >= 30).length;
  const evCnt = ms.filter(x => x.quant?.best_value_bet || (x.pin_factor?.best_ev || -99) > 0).length;
  const pmCnt = ms.filter(x => x.pm).length;

  document.getElementById('kpi-grid').innerHTML = `
    <div class="kpi-card"><div class="kpi-label">当期未开赛</div><div class="kpi-val">${ms.length} <span style="font-size:12px;color:var(--text-muted)">场</span></div></div>
    <div class="kpi-card"><div class="kpi-label">🔥 异动预警</div><div class="kpi-val" style="color:var(--accent-red)">${hotCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">⚠ 量化防冷(≥30分)</div><div class="kpi-val" style="color:var(--accent-amber)">${upsetCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">💎 正 EV 价值机会</div><div class="kpi-val" style="color:var(--accent-green)">${evCnt}</div></div>
    <div class="kpi-card"><div class="kpi-label">Polymarket 覆盖</div><div class="kpi-val" style="color:var(--accent-cyan)">${pmCnt}/${ms.length}</div></div>
  `;

  const st = m.strategies;
  const stBox = document.getElementById('strategy-box');
  if (st && Object.keys(st).length) {
    const lines = Object.entries(st).map(([k, v]) => {
      const txt = typeof v === 'string' ? v : (v?.legs ? v.legs.map(l => `${l.match_num}[${l.pick}]`).join(' × ') + ' — ' + (v.reason || '') : JSON.stringify(v));
      return `<div style="margin-top:4px;"><strong style="color:var(--accent-amber);">【${esc(k)}】</strong> ${esc(txt)}</div>`;
    }).join('');
    stBox.innerHTML = `<div class="strategy-banner"><div style="font-weight:800;color:#fcd34d;margin-bottom:4px;">🎯 策略组合与风险提示</div>${lines}</div>`;
  }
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
    if (u >= 55) tags.push(`<span class="mini-tag tag-red">🔴冷${u}</span>`);
    else if (u >= 30) tags.push(`<span class="mini-tag tag-amber">🟡冷${u}</span>`);
    if (m.quant?.best_value_bet) tags.push(`<span class="mini-tag tag-green">EV+${(m.quant.best_value_bet.ev*100).toFixed(0)}%</span>`);
    else if ((m.pin_factor?.best_ev || -99) > 0) tags.push(`<span class="mini-tag tag-green">+EV</span>`);
    if (m.bfindex?.big_trades?.length) tags.push(`<span class="mini-tag tag-cyan">大单${m.bfindex.big_trades.length}</span>`);
    return `
      <a class="nav-item" href="#${m.id}" data-target="${m.id}">
        <div class="nav-item-top"><span class="nav-num">${esc(m.match_num)}</span><span>${esc(m.league)} · ${esc(m.kickoff.slice(-5))}</span></div>
        <div class="nav-teams">${esc(m.home)} vs ${esc(m.away)}</div>
        ${tags.length ? `<div class="nav-badges">${tags.join('')}</div>` : ''}
      </a>`;
  }).join('');

  nav.querySelectorAll('.nav-item').forEach(el => {
    el.addEventListener('click', () => document.getElementById('sidebar').classList.remove('open'));
  });
}

function renderQuantBox(m) {
  const q = m.quant || {};
  const b = q.probs?.blended_1x2;
  const f = q.probs?.fundamental_1x2;
  const g = q.goals;
  const u = q.upset_score || 0;
  const uColor = u >= 55 ? 'var(--accent-red)' : (u >= 30 ? 'var(--accent-amber)' : 'var(--accent-green)');
  const uText = q.upset_score == null ? "未评估" : u >= 55 ? `🔴 高危冷门 ${u}分` : (u >= 30 ? `🟡 中危防冷 ${u}分` : `🟢 低危正路 ${u}分`);
  const vb = q.best_value_bet;
  const micro = (q.micro_highlights || []).join(' · ');

  return `
    <div class="quant-strip">
      <div class="q-box">
        <div class="q-box-title">📐 融合1X2概率 [${esc(q.mode)}]</div>
        <div class="q-box-main">${b ? `主${fmtPct(b.home)} / 平${fmtPct(b.draw)} / 客${fmtPct(b.away)}` : '暂无'}</div>
        <div class="q-box-sub">${f ? `底模: ${fmtPct(f.home)} / ${fmtPct(f.draw)} / ${fmtPct(f.away)}` : '仅欧赔基准'}</div>
      </div>
      <div class="q-box">
        <div class="q-box-title">⚽ 预期进球 & 大小/亚盘</div>
        <div class="q-box-main">${g ? `${g.lambda_home.toFixed(2)} - ${g.lambda_away.toFixed(2)} (大2.5 ${fmtPct(g.over_under?.over_prob)})` : '暂无'}</div>
        <div class="q-box-sub">${g?.asian_handicap ? `亚盘(${g.asian_handicap.home_handicap >= 0 ? '+' : ''}${g.asian_handicap.home_handicap}) 主赢${fmtPct(g.asian_handicap.home_win_prob)} / 客赢${fmtPct(g.asian_handicap.away_win_prob)}` : (m.asian || '无亚盘')}</div>
      </div>
      <div class="q-box">
        <div class="q-box-title">🚨 冷门模型 & 微观因子</div>
        <div class="q-box-main" style="color:${uColor};">${uText}</div>
        <div class="q-box-sub">${vb ? `💎 ${esc(vb.market)} ${esc(vb.selection)} EV ${(vb.ev*100).toFixed(1)}%` : (micro || '无显著背离')}</div>
      </div>
    </div>`;
}

function renderMatches() {
  const list = getFilteredMatches();
  const container = document.getElementById('matches-container');
  if (!list.length) {
    container.innerHTML = `<div style="padding:40px;text-align:center;color:var(--text-muted);background:var(--bg-card);border-radius:10px;">当前筛选条件下暂无赛事</div>`;
    return;
  }

  container.innerHTML = list.map(m => {
    const had = m.had || [];
    const pinEv = m.pin_factor?.evs || [];
    const bfi = m.bfindex;
    const pm = m.pm;
    const b = m.quant?.probs?.blended_1x2 || {};

    const parlayBtns = (had.length >= 3) ? `
      <div class="parlay-add-bar">
        <span style="font-size:11.5px;color:var(--text-muted);">加入串关:</span>
        ${[['主胜', had[0], b.home], ['平局', had[1], b.draw], ['客胜', had[2], b.away]].map(([lbl, od, pr]) => {
          const picked = state.parlay.some(p => p.id === m.id && p.pick === lbl);
          return `<button class="pick-btn ${picked ? 'picked' : ''}" onclick="toggleParlay('${m.id}','${esc(m.match_num)}','${esc(m.home)}','${lbl}',${od},${pr || 0})">${lbl} @${fmtOdds(od)}</button>`;
        }).join('')}
      </div>` : '';

    const bfTable = bfi ? `
      <table class="term-table">
        <tr><th>方向</th><th class="num">买挂@价</th><th class="num">卖挂@价</th><th class="num">成交量(占比)</th><th class="num">指数</th><th class="num">庄家盈亏</th></tr>
        ${(bfi.sides || []).map(s => `
          <tr>
            <td><strong>${esc(s.key)}(${esc(s.name)})</strong></td>
            <td class="num pos">$${(s.bid_vol||0).toLocaleString()} @${fmtOdds(s.bid_price)}</td>
            <td class="num neg">$${(s.ask_vol||0).toLocaleString()} @${fmtOdds(s.ask_price)}</td>
            <td class="num">$${(s.vol||0).toLocaleString()} (${esc(s.prop)})</td>
            <td class="num cyan">${s.index ?? '-'}</td>
            <td class="num ${(s.pnl||0)<0?'neg':'pos'}">${s.pnl !== null && s.pnl !== undefined ? (s.pnl>=0?'+':'')+s.pnl.toFixed(1) : '-'}</td>
          </tr>`).join('')}
      </table>
      ${bfi.big_trades?.length ? `<div style="margin-top:10px;"><div style="font-weight:700;color:var(--accent-red);margin-bottom:4px;">🔥 BFindex 大额交易 (${bfi.big_trades.length}笔)</div>` +
        bfi.big_trades.map(t => `<div class="big-trade-row"><span>[${esc(t.market)}] <b>${esc(t.option)}</b> <span class="${t.side==='买'?'cyan':(t.side==='卖'?'neg':'')}">${esc(t.side)}</span></span><span style="font-family:monospace;"><b>$${(t.amount||0).toLocaleString()}</b> @${fmtOdds(t.price)} (${esc(t.pct_str)} · ${esc(t.record_time)})</span></div>`).join('') + `</div>` : ''}
    ` : `<div style="color:var(--text-muted);padding:8px;">暂无 BFindex 数据</div>`;

    const pmTable = pm ? `
      <div style="margin-bottom:6px;color:var(--accent-cyan);font-weight:700;">总成交量 $${Math.round(pm.total_vol).toLocaleString()}</div>
      <table class="term-table">
        <tr><th>方向</th><th class="num">隐含概率</th><th class="num">成交量</th><th class="num">订单簿 OBI</th></tr>
        ${pm['1x2'].map(r => `
          <tr>
            <td><strong>${esc(r.name)}</strong></td>
            <td class="num cyan">${r.prob ?? '-'}%</td>
            <td class="num">$${Math.round(r.vol||0).toLocaleString()}</td>
            <td class="num ${(r.obi||0)<=-0.25?'neg':((r.obi||0)>=0.25?'pos':'')}">${r.obi !== null && r.obi !== undefined ? (r.obi>=0?'+':'')+Number(r.obi).toFixed(2) : '-'}</td>
          </tr>`).join('')}
      </table>` : `<div style="color:var(--text-muted);padding:8px;">暂无 Polymarket 数据</div>`;

    const oddsTable = `
      <table class="term-table">
        <tr><td style="width:110px;color:var(--text-muted);">竞彩胜平负</td><td>${had.length>=3 ? `胜 <b>${fmtOdds(had[0])}</b> | 平 <b>${fmtOdds(had[1])}</b> | 负 <b>${fmtOdds(had[2])}</b>` : '-'}</td></tr>
        <tr><td style="color:var(--text-muted);">平博/平均欧赔</td><td>${m.euro_pin ? `平博 ${m.euro_pin.map(fmtOdds).join(' / ')}` : ''} ${m.euro ? `（均欧 ${m.euro.map(fmtOdds).join(' / ')}）` : ''}</td></tr>
        <tr><td style="color:var(--text-muted);">竞彩 EV (vs平博)</td><td>${pinEv.length>=3 ? pinEv.map((e,i)=>`${['主','平','客'][i]} <span class="${e>=0?'pos':(e<=-18?'neg':'')}">${e>=0?'+':''}${e.toFixed(1)}%</span>`).join(' | ') : '-'}</td></tr>
        <tr><td style="color:var(--text-muted);">亚指与倾向</td><td>${esc(m.asian || m.ns_asian || '-')} ${m.asian_lean?.label ? `<span style="color:var(--accent-amber);font-weight:700;">[${esc(m.asian_lean.label)}]</span> ${esc(m.asian_lean.detail)}` : ''}</td></tr>
        <tr><td style="color:var(--text-muted);">凯利方差</td><td>${m.kelly_var ? m.kelly_var.map((v,i)=>`${['胜','平','负'][i]} <b>${Number(v).toFixed(2)}</b>`).join(' | ') : '-'}</td></tr>
      </table>`;

    return `
      <article class="match-card ${m.is_hot ? 'hot' : ''}" id="${m.id}">
        <div class="card-header">
          <div class="match-title-row">
            <span class="num-badge">${esc(m.match_num)}</span>
            <span class="league-badge">${esc(m.league)}</span>
            <div class="teams-title">
              ${m.home_logo ? `<img class="team-logo" src="${esc(m.home_logo)}" alt="" />` : ''}
              <span>${esc(m.home)}</span>
              <span style="color:var(--text-muted);font-size:13px;font-weight:400;">vs</span>
              <span>${esc(m.away)}</span>
              ${m.away_logo ? `<img class="team-logo" src="${esc(m.away_logo)}" alt="" />` : ''}
            </div>
          </div>
          <div class="kickoff-info">
            <span>${esc(m.kickoff)}</span>
            <span class="mini-tag ${m.phase==='临场'?'tag-green':'tag-amber'}">${esc(m.phase)}</span>
          </div>
        </div>
        <div class="card-body">
          ${renderQuantBox(m)}
          ${m.ai_text ? `<div class="ai-panel"><div class="ai-panel-title">🤖 AI 智能体深度研判</div>${esc(m.ai_text)}</div>` : ''}
          <div class="card-tabs" data-card="${m.id}">
            <button class="c-tab active" data-pane="odds">📋 欧亚竞彩</button>
            <button class="c-tab" data-pane="bf">🏦 BFindex必发${bfi?.big_trades?.length ? ` (大单${bfi.big_trades.length})` : ''}</button>
            <button class="c-tab" data-pane="pm">💎 Polymarket</button>
          </div>
          <div class="tab-pane active" data-card="${m.id}" data-pane="odds">${oddsTable}</div>
          <div class="tab-pane" data-card="${m.id}" data-pane="bf">${bfTable}</div>
          <div class="tab-pane" data-card="${m.id}" data-pane="pm">${pmTable}</div>
          ${parlayBtns}
        </div>
      </article>`;
  }).join('');

  // Bind card sub-tabs
  container.querySelectorAll('.c-tab').forEach(btn => {
    btn.addEventListener('click', () => {
      const cardId = btn.parentElement.dataset.card;
      const pane = btn.dataset.pane;
      btn.parentElement.querySelectorAll('.c-tab').forEach(b => b.classList.toggle('active', b === btn));
      container.querySelectorAll(`.tab-pane[data-card="${cardId}"]`).forEach(p => p.classList.toggle('active', p.dataset.pane === pane));
    });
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
  renderMatches();
}

function renderParlay() {
  document.getElementById('parlay-cnt').textContent = state.parlay.length;
  const legsEl = document.getElementById('parlay-legs');
  const statsEl = document.getElementById('parlay-stats');
  if (!state.parlay.length) {
    legsEl.innerHTML = `<div style="color:#64748b;font-size:11px;">在右侧赛事点击主/平/客赔率加入串关</div>`;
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
  document.getElementById('review-table').innerHTML = `
    <tr><th>日期</th><th>联赛</th><th>对阵</th><th>竞彩赔率</th><th>比分</th><th>赛果</th><th>冷热</th></tr>
    ${rows.map(r => `
      <tr>
        <td style="font-family:monospace;color:var(--text-muted);">${esc(r.biz_date)}</td>
        <td>${esc(r.league)}</td>
        <td><b>${esc(r.home)}</b> vs <b>${esc(r.away)}</b></td>
        <td style="font-family:monospace;">${esc(r.had_h)}/${esc(r.had_d)}/${esc(r.had_a)}</td>
        <td style="font-family:monospace;font-weight:700;">${esc(r.score)}</td>
        <td>${esc(r.result)}</td>
        <td>${!r.upset_hit ? '未判定' : r.upset_hit === '1' ? '<span class="mini-tag tag-red">冷门</span>' : '<span class="mini-tag tag-green">正路</span>'}</td>
      </tr>`).join('')}
  `;
}

// Event bindings
document.getElementById('search-input').addEventListener('input', e => { state.query = e.target.value.trim(); renderSidebar(); renderMatches(); });
document.querySelectorAll('.pill-btn').forEach(btn => {
  btn.addEventListener('click', () => {
    state.filter = btn.dataset.filter;
    document.querySelectorAll('.pill-btn').forEach(b => b.classList.toggle('active', b === btn));
    renderSidebar(); renderMatches();
  });
});
document.querySelectorAll('.view-tab').forEach(tab => {
  tab.addEventListener('click', () => {
    const v = tab.dataset.view;
    document.querySelectorAll('.view-tab').forEach(t => t.classList.toggle('active', t === tab));
    document.getElementById('view-live').style.display = v === 'live' ? '' : 'none';
    document.getElementById('view-review').style.display = v === 'review' ? '' : 'none';
  });
});
document.getElementById('parlay-clear').addEventListener('click', () => { state.parlay = []; renderParlay(); renderMatches(); });
document.getElementById('mobile-menu-btn').addEventListener('click', () => { document.getElementById('sidebar').classList.toggle('open'); });

// Init
renderMetaAndKPI();
renderSidebar();
renderMatches();
renderReview();
if (window.location.hash) {
  const targetEl = document.querySelector(window.location.hash);
  if (targetEl) setTimeout(() => targetEl.scrollIntoView({ behavior: 'smooth', block: 'start' }), 80);
}
</script>
</body>
</html>
"""


if __name__ == "__main__":
    p = generate_preview_from_snapshot()
    print(f"Dashboard preview generated -> {p}")
