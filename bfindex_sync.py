"""
BFindex 导出文件自动同步器

用法（在项目目录下）：
    python bfindex_sync.py            # 常驻监听：每次在 BFindex 点「导出数据」，自动同步到 GitHub 并触发云端分析
    python bfindex_sync.py --once     # 只处理下载目录里最新的一份导出，然后退出
    python bfindex_sync.py --local    # 不推送 GitHub，改为在本机直接运行 jc_polymarket_monitor.py 出报告
    python bfindex_sync.py --no-push  # 只复制到 bfindex_data/，不提交不推送

流程：检测到 Downloads 下新的 足球_*赛事_*.csv → 校验能解析出场次
     → 覆盖保存为 bfindex_data/足球_竞彩赛事_latest.csv → git commit + push
     → GitHub Actions（hourly_monitor.yml 监听 bfindex_data/ 的推送）自动重跑并发邮件
"""
import argparse
import glob
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from bfindex_csv_parser import (
    BIG_TRADE_PATTERNS,
    CSV_PATTERNS,
    filter_fresh_matches,
    parse_bfindex_big_trades_csv,
    parse_bfindex_csv,
)

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "bfindex_data"
TARGET_NAME = "足球_竞彩赛事_latest.csv"
BIG_TARGET_NAMES = {
    "标盘": "标盘_竞彩赛事_latest.csv",
    "大小": "大小_竞彩赛事_latest.csv",
    "亚盘": "亚盘_竞彩赛事_latest.csv",
}
DOWNLOADS = Path(os.getenv("BFINDEX_DOWNLOAD_DIR", str(Path.home() / "Downloads")))
POLL_SECONDS = 3


def log(msg: str):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def find_git() -> str | None:
    exe = shutil.which("git")
    if exe:
        return exe
    for p in (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe",
              str(Path.home() / "AppData/Local/Programs/Git/cmd/git.exe")):
        if os.path.isfile(p):
            return p
    return None


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    exe = find_git()
    if not exe:
        raise RuntimeError("未找到 git，请先安装 Git for Windows")
    cmd = [exe]
    # 本机未配置 git 身份时，沿用仓库最近一次非机器人提交的作者
    name = subprocess.run([exe, "config", "user.name"], cwd=PROJECT_DIR, capture_output=True, text=True).stdout.strip()
    if not name:
        authors = subprocess.run([exe, "log", "-n", "50", "--format=%an|%ae"], cwd=PROJECT_DIR,
                                 capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
        human = next((a for a in authors if "[bot]" not in a and "|" in a), None)
        if human:
            an, ae = human.split("|", 1)
            cmd += ["-c", f"user.name={an}", "-c", f"user.email={ae}"]
    cmd += list(args)
    res = subprocess.run(cmd, cwd=PROJECT_DIR, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {(res.stderr or res.stdout).strip()}")
    return res


def list_exports() -> dict[str, float]:
    found = {}
    all_pats = list(CSV_PATTERNS)
    for pats in BIG_TRADE_PATTERNS.values():
        all_pats.extend(pats)
    for pat in all_pats:
        for fp in glob.glob(str(DOWNLOADS / pat)):
            try:
                found[fp] = os.path.getmtime(fp)
            except OSError:
                pass
    return found


def _sync_single_big_trade_file(fp: str) -> str | None:
    """只同步当前新导出的这一份大额交易 CSV 到 bfindex_data/。"""
    name = os.path.basename(fp)
    mkt = next((k for k in BIG_TARGET_NAMES if name.startswith(f"{k}_")), None)
    if not mkt:
        return None
    rows = parse_bfindex_big_trades_csv(fp)
    if not rows:
        log(f"⚠ {name} 未解析出大额交易记录，跳过")
        return None
    DATA_DIR.mkdir(exist_ok=True)
    target = DATA_DIR / BIG_TARGET_NAMES[mkt]
    shutil.copyfile(fp, target)
    try:
        mt_str = datetime.fromtimestamp(os.path.getmtime(fp)).strftime("%m-%d %H:%M")
    except OSError:
        mt_str = datetime.now().strftime("%m-%d %H:%M")
    log(f"✔ 已暂存大额交易 [{mkt}] {name} ({mt_str} · {len(rows)} 笔) -> {target.relative_to(PROJECT_DIR)}")
    return f"bfindex_data/{BIG_TARGET_NAMES[mkt]}"


def _sync_big_trades_to_data_dir() -> list[str]:
    """扫描 Downloads 中【今天导出】的最新 标盘/大小/亚盘 大额交易 CSV 并复制到 bfindex_data/（不抓取昨天旧文件）。"""
    today = datetime.now().date()
    synced_rels: list[str] = []
    DATA_DIR.mkdir(exist_ok=True)
    for mkt, pats in BIG_TRADE_PATTERNS.items():
        cands = []
        for pat in pats:
            for fp in glob.glob(str(DOWNLOADS / pat)):
                try:
                    mt = os.path.getmtime(fp)
                    if datetime.fromtimestamp(mt).date() == today:
                        cands.append((mt, fp))
                except OSError:
                    continue
        if not cands:
            continue
        cands.sort(key=lambda x: x[0], reverse=True)
        latest_fp = cands[0][1]
        if not wait_stable(latest_fp, timeout=8.0):
            continue
        rows = parse_bfindex_big_trades_csv(latest_fp)
        if not rows:
            continue
        target = DATA_DIR / BIG_TARGET_NAMES[mkt]
        shutil.copyfile(latest_fp, target)
        mt_str = datetime.fromtimestamp(cands[0][0]).strftime("%m-%d %H:%M")
        log(f"✔ 已打包今日大额交易 [{mkt}] {os.path.basename(latest_fp)} ({mt_str} · {len(rows)} 笔) -> {target.relative_to(PROJECT_DIR)}")
        synced_rels.append(f"bfindex_data/{BIG_TARGET_NAMES[mkt]}")
    return synced_rels


def wait_stable(fp: str, timeout: float = 15.0) -> bool:
    """等浏览器写完文件（大小连续两次不变）"""
    last, deadline = -1, time.time() + timeout
    while time.time() < deadline:
        try:
            size = os.path.getsize(fp)
        except OSError:
            return False
        if size > 0 and size == last:
            return True
        last = size
        time.sleep(1)
    return last > 0


def process_file(fp: str, mode: str, allow_big_only_push: bool = False) -> bool:
    name = os.path.basename(fp)
    if not wait_stable(fp):
        log(f"⚠ {name} 未写入完成，跳过")
        return False

    DATA_DIR.mkdir(exist_ok=True)
    rels_to_commit: list[str] = []
    summary_parts: list[str] = []

    is_main_football = name.startswith("足球_")
    if is_main_football:
        raw = parse_bfindex_csv(fp)
        fresh = filter_fresh_matches(raw)
        if not raw:
            log(f"⚠ {name} 无法解析出场次（是否导出了正确的页面？），跳过")
            return False
        with_num = sum(1 for v in fresh.values() if v.get("match_num"))
        log(f"✔ 检测到新导出 {name}：共 {len(raw)} 场，未过期 {len(fresh)} 场（带竞彩编号 {with_num} 场）")
        if not fresh:
            log("⚠ 场次全部已开赛/过期，未同步")
            return False
        if with_num == 0:
            log("提示：建议在 BFindex 左上角下拉框选「竞彩赛事」后再导出，按 周X00N 编号匹配最准确")

        for old in glob.glob(str(DATA_DIR / "足球_*.csv")):
            if os.path.basename(old) != TARGET_NAME:
                os.remove(old)
        target = DATA_DIR / TARGET_NAME
        shutil.copyfile(fp, target)
        log(f"已保存到 {target.relative_to(PROJECT_DIR)}")
        rels_to_commit.append(f"bfindex_data/{TARGET_NAME}")
        summary_parts.append(f"{len(fresh)} matches")

    # 导出 标盘/大小/亚盘 时：只同步当前刚导出的这一份（不扫昨天旧文件）
    if not is_main_football:
        rel_one = _sync_single_big_trade_file(fp)
        if rel_one:
            rels_to_commit.append(rel_one)
            summary_parts.append("1 big-trade feed")
    else:
        # 导出「足球」主文件时：顺带打包【今天导出】的最新 标盘/大小/亚盘 大额交易 CSV
        big_rels = _sync_big_trades_to_data_dir()
        rels_to_commit.extend(big_rels)
        if big_rels:
            summary_parts.append(f"{len(big_rels)} big-trade feeds")

    if not rels_to_commit:
        log(f"⚠ {name} 未匹配到有效 BFindex 数据，跳过")
        return False

    # 监听模式下：导出 标盘/大小/亚盘 时只静默本地暂存，等最后导出「足球」时一次性打包推送分析
    if not is_main_football and not allow_big_only_push:
        log("⏳ 大额交易已静默暂存本地，请继续导出其他大单或去「足球」页点「导出数据」一次性打包推送分析")
        return True

    if mode == "local":
        log("开始本机运行 jc_polymarket_monitor.py ...")
        env = dict(os.environ)
        main_target = DATA_DIR / TARGET_NAME
        if main_target.is_file():
            env["BFINDEX_CSV_PATH"] = str(main_target)
        rc = subprocess.run([sys.executable, "jc_polymarket_monitor.py"], cwd=PROJECT_DIR, env=env).returncode
        log("✅ 本机分析完成，请查收邮件" if rc == 0 else f"❌ 本机运行失败（退出码 {rc}）")
        return rc == 0
    if mode == "no-push":
        return True

    for rel in rels_to_commit:
        git("add", "-f", rel)
    if git("diff", "--cached", "--quiet", "--", *rels_to_commit, check=False).returncode == 0:
        log("文件内容与上次一致，无需推送")
        return True
    git("commit", "-m", f"data: BFindex export {datetime.now().strftime('%m-%d %H:%M')} ({', '.join(summary_parts)})", "--", *rels_to_commit)
    for attempt in range(3):
        git("pull", "--rebase", "--autostash", "origin", "main", check=False)
        res = git("push", "origin", "HEAD:main", check=False)
        if res.returncode == 0:
            log("✅ 已推送到 GitHub，云端分析已自动触发（约 3~5 分钟后收到邮件）")
            return True
        log(f"推送失败，重试 {attempt + 1}/3：{(res.stderr or '').strip()[:160]}")
        time.sleep(3)
    log("❌ 推送失败，请检查网络后重新运行 python bfindex_sync.py --once")
    return False


def main():
    ap = argparse.ArgumentParser(description="BFindex 导出文件自动同步")
    ap.add_argument("--once", action="store_true", help="只处理最新一份导出后退出")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--local", action="store_true", help="不推送，本机直接运行分析脚本")
    g.add_argument("--no-push", action="store_true", help="只复制到 bfindex_data，不提交")
    args = ap.parse_args()
    mode = "local" if args.local else ("no-push" if args.no_push else "push")

    if not DOWNLOADS.is_dir():
        log(f"❌ 下载目录不存在：{DOWNLOADS}（可用环境变量 BFINDEX_DOWNLOAD_DIR 指定）")
        sys.exit(1)

    if args.once:
        files = list_exports()
        if not files:
            log(f"下载目录 {DOWNLOADS} 中没有找到 BFindex 导出 CSV")
            sys.exit(1)
        # --once 优先处理最新一份「足球_*」主文件（并顺带打包最新大单）；若没有主文件则推送大单
        fb_files = {fp: mt for fp, mt in files.items() if os.path.basename(fp).startswith("足球_")}
        latest = max(fb_files, key=fb_files.get) if fb_files else max(files, key=files.get)
        sys.exit(0 if process_file(latest, mode, allow_big_only_push=True) else 1)

    seen = list_exports()
    log(f"👀 正在监听 {DOWNLOADS}（模式：{ {'push': '推送GitHub触发云端', 'local': '本机直接分析', 'no-push': '仅复制'}[mode] }）")
    log("建议顺序：先导出大额交易(标盘/大小/亚盘，自动静默暂存最新文件) → 最后导出「足球」触发一次性打包推送，按 Ctrl+C 退出")
    try:
        while True:
            time.sleep(POLL_SECONDS)
            cur = list_exports()
            changed = [fp for fp, mt in cur.items() if seen.get(fp) != mt]
            if changed:
                latest = max(changed, key=cur.get)
                try:
                    process_file(latest, mode)
                except Exception as e:
                    log(f"❌ 处理失败：{type(e).__name__}: {e}")
                cur = list_exports()
            seen = cur
    except KeyboardInterrupt:
        log("已退出监听")


if __name__ == "__main__":
    main()
