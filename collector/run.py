"""Single-session BFindex exporter. Only the explicit login command submits credentials."""
import unicodedata
import argparse
import csv
try:
    import fcntl
except ImportError:
    fcntl = None
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import warnings
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bfindex_csv_parser as bf
from collector import window

STATE = Path.home() / ".local/state/bf43"
MARKETS = ("亚盘", "大小", "标盘", "足球")
ALIASES = {"亚盘": ["亚盘","亚指","亞盤","亞指"], "大小":["大小","大小球"], "标盘":["标盘","標盤"]}
FILES = {m:f"bfindex_data/{m}_竞彩赛事_latest.csv" for m in MARKETS}
BOOKMAKER_FILE = "bfindex_data/bookmakers_latest.json"
MAX_BOOKMAKER_FETCH = int(os.getenv("BF43_MAX_BOOKMAKER", "8"))


class Stop(Exception):
    pass


class LoginRequired(Stop):
    pass


def save(name, data):
    tmp = STATE / (name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(STATE / name)


class InvalidCSV(Stop):
    pass


def validate_export(file, m, now):
    if not file.is_file() or not 0 < file.stat().st_size <= 12_000_000:
        raise InvalidCSV(m + " 文件缺失或大小异常")
    with file.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.reader(f, strict=True) if any(c.strip() for c in r)]
    if not rows or len(rows[0]) != (11 if m=="足球" else 12) or any(len(r) != len(rows[0]) for r in rows):
        raise InvalidCSV(m + " 空文件或列数错误")
    if m != "足球":
        header = rows[0]
        if not {"开赛时间","主队","客队","市场","大额","纪录时间","属性","选项","价位"} <= set(header):
            raise InvalidCSV(m + " 缺少交易列")
        idx = {col: i for i, col in enumerate(header)}
        kept_rows = [header]
        dropped_inplay = 0
        bad_reasons = []
        for r in rows[1:]:
            mkt = str(r[idx["市场"]] or "").strip()
            home = str(r[idx["主队"]] or "").strip()
            away = str(r[idx["客队"]] or "").strip()
            opt = str(r[idx["选项"]] or "").strip()
            ko_ts = bf._parse_bt_datetime(r[idx["开赛时间"]] or "")
            rec_ts = bf._parse_bt_datetime(r[idx["纪录时间"]] or "")
            price = bf._parse_float(r[idx["价位"]] or "")
            amt = bf._parse_int(r[idx["大额"]] or "")
            if (mkt != m or not home or not away or not opt
                    or not ko_ts or not rec_ts or rec_ts > now + 300 or price is None):
                bad_reasons.append(f"mkt={mkt!r},opt={opt!r},price={price},ko={r[idx['开赛时间']]!r},rec={r[idx['纪录时间']]!r}")
                continue
            if rec_ts > ko_ts or price <= 1.0 or amt <= 0:
                dropped_inplay += 1
                continue
            kept_rows.append(r)
        if bad_reasons:
            print(f"{m} CSV 异常行明细: {bad_reasons[:3]}", flush=True)
            raise InvalidCSV(m + " 交易市场、记录或时间异常")
        if dropped_inplay:
            with file.open("w", encoding="utf-8-sig", newline="") as out_f:
                csv.writer(out_f).writerows(kept_rows)
            print(f"{m} 已过滤 {dropped_inplay} 笔开赛后(滚球)/无效价位记录，保留 {len(kept_rows)-1} 笔赛前记录", flush=True)
        trades = bf.parse_bfindex_big_trades_csv(str(file))
        if len(trades) != len(kept_rows) - 1:
            raise InvalidCSV(m + " 交易市场、记录或时间异常")
        if trades:
            stamps = [t["record_ts"] for t in trades]
            order = ("仅一个时间点，无法判序" if len(set(stamps)) < 2 else
                     "文件时间降序" if stamps == sorted(stamps,reverse=True) else "文件未按时间降序")
            print(m, order, f"近60分钟{sum(0 <= now-t <= 3600 for t in stamps)}笔")
            def stamp(ts):
                return datetime.fromtimestamp(ts,bf.BJ_TZ).strftime("%m-%d %H:%M")
            print(m, len(trades), "笔，北京时间", stamp(min(stamps)), "至", stamp(max(stamps)))
        else:
            print(m, "0 笔")
        return trades
    return rows


def validate(folder, now, issue=None):
    for m in MARKETS:
        rows = validate_export(folder/(m+".csv"), m, now)
        if m != "足球":
            continue
        data = bf.parse_bfindex_csv(str(folder/"足球.csv"))
        blocks = sum(len(r)>5 and "买家挂牌" in r[1] and "成交量" in r[5] for r in rows)
        bad_items = [
            (k, round(((v.get("kickoff_ts") or 0) - now) / 3600, 1))
            for k, v in data.items()
            if (not re.fullmatch(r"周[一二三四五六日]\d{3}", k)
                or not v["home"] or not v["away"] or not v["kickoff_ts"]
                or not now - 3*3600 <= v["kickoff_ts"] <= now + 96*3600)
        ]
        if not data or "买家挂牌" not in rows[0][1] or len(data) < max(1, blocks - 2) or bad_items:
            print(f"足球 CSV 校验明细: parsed={len(data)} blocks={blocks} bad={bad_items[:5]}")
            raise InvalidCSV("未开赛竞彩编号、球队或时间异常")
        if len(data) != blocks:
            print(f"足球 CSV 提示: 解析 {len(data)}/{blocks} 场（已忽略重复或截断块）")
        print("足球 CSV 解析",len(data),"场")
        future = [v["kickoff_ts"] for k,v in data.items()
                  if (not issue or k.startswith(issue)) and v["kickoff_ts"] > now+600]
        if not future:
            return []
        return sorted(future)


def publish(folder):
    # Private temporary index: never stage the working tree or credentials.
    env = dict(os.environ, GIT_INDEX_FILE=str(folder/"index"), GIT_TERMINAL_PROMPT="0")
    def git(*args, data=None):
        return subprocess.run(["git",*args], cwd=ROOT, env=env, input=data, check=True,
                              capture_output=True, timeout=75).stdout.decode().strip()
    remote = git("remote","get-url","--push","origin")
    if remote not in ("git@github.com:2017liuzp/jc-polymarket-monitor.git",
                      "https://github.com/2017liuzp/jc-polymarket-monitor.git"):
        raise Stop("仓库地址不符")
    git("fetch","--no-tags","origin","main")
    head = git("rev-parse","FETCH_HEAD")
    git("read-tree",head)
    for m,path in FILES.items():
        blob = git("hash-object","-w","--stdin",data=(folder/(m+".csv")).read_bytes())
        git("update-index","--add","--cacheinfo","100644",blob,path)
    bm_path = folder / "bookmakers.json"
    if bm_path.is_file() and 0 < bm_path.stat().st_size <= 2_000_000:
        blob = git("hash-object","-w","--stdin",data=bm_path.read_bytes())
        git("update-index","--add","--cacheinfo","100644",blob,BOOKMAKER_FILE)
    tree = git("write-tree")
    if tree == git("rev-parse",head+"^{tree}"):
        return "数据未变化，跳过推送"
    commit = git("-c","user.name=BFindex Collector","-c","user.email=bf43@users.noreply.github.com",
                 "commit-tree",tree,"-p",head,"-m","data: BFindex complete snapshot")
    git("push","origin",commit+":refs/heads/main")
    return "已提交四类数据 " + commit[:10]


def trusted(page):
    u = urlsplit(page.url)
    if u.scheme != "https" or u.netloc != "www.tycpzs.com":
        raise Stop("跳转域名与指定入口不符，已停止")


def find(page, labels):
    for label in labels:
        loc = page.get_by_text(label, exact=True)
        for el in loc.all():
            if el.is_visible():
                return el
    return None


def trade_control(page, labels):
    # Query buttons directly, never text descendants or rows of the trade table.
    bar = page.locator(".breadcrumb-actions-flex-container:visible")
    custom = bar.count() > 0
    if custom:
        groups = bar
        for names in ALIASES.values():
            pattern = re.compile(r"^\s*(?:"+"|".join(map(re.escape,names))+r")\s*$")
            groups = groups.filter(has=page.locator("button.customBtn:visible").filter(has_text=pattern))
        buttons = groups.locator("button.customBtn:visible")
    else:
        # Legacy markup without the BFindex toolbar.
        buttons = page.locator("button:visible, [role=tab]:visible")
    for label in dict.fromkeys(labels):
        match = buttons.filter(has_text=re.compile(r"^\s*"+re.escape(label)+r"\s*$"))
        count = match.count()
        if count > 1:
            raise ExportMismatch(f"{labels[0]} 同名按钮 {count} 个，市场栏模式 {custom}")
        if count == 1:
            if custom:
                state = match.evaluate("el => String(el.classList.contains('active'))")
            else:
                state = match.evaluate("el => el.getAttribute('aria-selected') ?? el.getAttribute('aria-pressed')")
            return match,state
    return None,None


def click(page, labels):
    for attempt in range(24):
        trusted(page)
        if labels in ALIASES.values():
            try:
                el, selected = trade_control(page,labels)
            except ExportMismatch:
                if attempt == 23:
                    raise
                page.wait_for_timeout(250)
                continue
            if el and selected == "true":
                return
        else:
            el = find(page,labels)
        if el:
            step("点击"+str(labels[0]),el.click)
            return
        if page.locator('input[type=password]:visible').count() or find(page,["重新登录","重新登入"]):
            raise LoginRequired("登录已失效")
        page.wait_for_timeout(250)
    raise Stop("未找到控件 " + labels[0])


def step(label, operation, *args, **kwargs):
    from playwright.sync_api import TimeoutError as BrowserTimeout
    try:
        return operation(*args, **kwargs)
    except BrowserTimeout:
        raise Stop(label + "超时") from None


def open_site(page):
    for attempt in range(2):
        try:
            response = step("打开登录页（45秒）", page.goto, "https://www.tycpzs.com/",
                            wait_until="domcontentloaded", timeout=45000)
            trusted(page)
            if response and response.status >= 400:
                raise Stop(f"入口 HTTP {response.status}")
            return
        except Stop as exc:
            if attempt == 0 and ("超时" in str(exc) or "HTTP 5" in str(exc)):
                print(f"打开入口失败({exc})，3秒后重试", flush=True)
                page.wait_for_timeout(3000)
                continue
            raise


def enter(page, login):
    open_site(page)
    buttons = [re.compile(r"^(?:会员|會員)?\s*(?:登\s*[录錄入])$")]
    pc_labels = [re.compile(r"PC\s*精[细細]版|Professional Desktop Experience")]
    ready = False
    opened_form = False
    submitted = False
    deadline = time.monotonic()+30
    restore_until = time.monotonic()+5
    while time.monotonic() < deadline:
        trusted(page)
        if find(page,pc_labels) or (find(page,["大额交易","大額交易"]) and not find(page,buttons)
                and not page.locator("input[type=password]:visible").count()):
            ready = True
            break
        if submitted or (not login and time.monotonic() < restore_until):
            page.wait_for_timeout(300)
            continue
        pwd = page.locator("input[type=password]:visible")
        if not pwd.count() and not opened_form:
            entry = find(page,buttons)
            if entry and not pwd.count():
                if not login:
                    raise LoginRequired("需要手动登录")
                step("点击登录入口",entry.click)
                opened_form = True
                continue
        if pwd.count():
            if not login:
                raise LoginRequired("需要手动登录")
            trusted(page)
            user = page.locator('input[type=text]:visible,input[type=email]:visible,input[type=tel]:visible,input:not([type]):visible')
            if user.count()!=1 or pwd.count()!=1:
                raise Stop("请核对登录表单")
            account = input("BFindex 用户名：").strip()
            trusted(page)
            step("填写用户名",user.fill,account)
            trusted(page)
            secret = getpass.getpass("BFindex 密码（不保存）：")
            trusted(page)
            if not account or not secret:
                raise Stop("用户名或密码为空，未提交")
            step("填写密码",pwd.fill,secret)
            del secret
            trusted(page)
            submit = page.locator('button:visible,[role=button]:visible').filter(
                has_text=re.compile(r"立即\s*登[录錄入]|AUTH\.LOGIN_NOW|^\s*login\s*$",re.I))
            if not submit.count():
                submit = page.locator('button[type=submit]:visible,input[type=submit]:visible')
            if submit.count()!=1:
                raise Stop("无法唯一定位立即登录按钮，未提交")
            trusted(page)
            step("点击立即登录",submit.click,timeout=15000)
            submitted = True
            deadline = time.monotonic()+30
            continue
        page.wait_for_timeout(250)
    if not ready and submitted:
        if page.locator("input[type=password]:visible").count():
            raise Stop("点击立即登录后30秒仍显示密码框，未重复提交")
        raise Stop("登录后未识别 PC 精细版或交易导航")
    if not ready:
        raise Stop("未识别登录表单、版本选择或交易导航，请运行 probe")
    pc = find(page,pc_labels)
    if pc:
        step("选择 PC 精细版",pc.click)
    click(page,["足球"])
    click(page,["大额交易","大額交易"])


def trade_notice(text):
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if not ch.isspace() and unicodedata.category(ch) != "Cf")
    if "最早" in text:
        # Match the limit and the requested action independently of the marketing copy.
        compact = re.sub(r"[^a-zA-Z0-9一-鿿]", "", text)
        body = compact.removesuffix("取消确认")
        if not body.endswith("是否继续导出当前数据"):
            return False
        if body.count("是否") != 1 or "只能导出最早10笔数据" not in body:
            return False
        # Only passive contact information may mention an upgrade.
        body = body.replace("请联系客服申请升级", "", 1)
        return not re.search(
            "升级|付费|支付|收费|费用|扣|购买|充值|续费|订阅|授权|协议|条款|开通|绑定|同意|确认|删除|转账|付款|下单|立即|自动续|pay|subscribe",
            body, re.I)
    return bool(re.search("会籍|會籍|会员|會員", text)
                and re.search(r"(?<!\d)(?:10|十)笔|(?<!\d)(?:10|十)筆", text)
                and "交易" in text
                and not re.search("付费|付費|支付|扣|购买|購買|充值|续费|續費|订阅|訂閱|授权|授權|协议|協議|条款|條款|开通|開通", text))


def export_notice(market, notice):
    # Football uses the same HTML quota dialog, never the legacy trade prompt.
    if market == "足球" and "最早" not in notice:
        return False
    return trade_notice(notice)


def download_market(page, market):
    downloads = []
    confirmed = False
    rejected = False

    def handle_dialog(dialog):
        nonlocal confirmed, rejected
        if (market != "足球" and not confirmed and dialog.type == "confirm"
                and urlsplit(page.url).netloc == "www.tycpzs.com"
                and page.url.startswith("https://") and trade_notice(dialog.message)):
            confirmed = True
            dialog.accept()
        else:
            rejected = True
            dialog.dismiss()

    receive = downloads.append
    page.on("download", receive)
    page.on("dialog", handle_dialog)
    try:
        labels = ["导出数据","導出數據","匯出資料"]

        def _trigger_export():
            tab_panels = page.locator('[role=tabpanel]:visible,.q-tab-panel:visible')
            dock = page.locator('.filter-actions-dock .filter-btn:visible')
            controls = 'button:visible,[role=button]:visible,a:visible'
            for group in (dock, tab_panels.locator(controls), page.locator(controls)):
                buttons = group.filter(
                    has_text=re.compile("导出数据|導出數據|匯出資料"))
                if buttons.count()==1:
                    trusted(page)
                    step("点击导出数据",buttons.click,timeout=6000)
                    return
                if buttons.count()>1:
                    raise ExportMismatch(market+" 多个导出按钮无法区分")
            click(page,labels)

        _trigger_export()
        started = time.monotonic()
        retry_at = started + 12
        retried = False
        deadline = started + 40
        while time.monotonic()<deadline:
            trusted(page)
            if rejected:
                raise Stop(market+" 未知或重复弹窗，已停止")
            if downloads:
                print(market, "已确认会籍限量导出提示" if confirmed else "直接下载")
                return downloads[0]
            if not confirmed:
                panels = page.locator(
                    '[role=dialog]:visible,[role=alertdialog]:visible,dialog:visible,'
                    '.q-dialog:visible,.swal2-popup:visible,.el-message-box:visible,'
                    '.v-dialog:visible,.modal-content:visible,.mat-mdc-dialog-container:visible')
                if panels.count():
                    panel = panels.last
                    notice = panel.inner_text()
                    if not export_notice(market, notice):
                        raise Stop(market+" 未识别导出弹窗，未确认")
                    button = panel.locator('button:visible,[role=button]:visible').filter(
                        has_text=re.compile(r"^\s*(?:继续|繼續|同意|确定|確定|确认|確認|OK|Continue)(?:采集|採集|下载|下載|导出|導出)?\s*$",re.I))
                    if "最早" in notice:
                        button = panel.get_by_role("button",name="确认",exact=True)
                        if panel.get_by_role("button",name="取消",exact=True).count()!=1:
                            raise Stop(market+" 未识别取消按钮，未确认")
                    if button.count()!=1:
                        raise Stop(market+" 会籍限量导出提示中未找到唯一确认按钮")
                    if "最早" in notice:
                        print(market, "会籍限制：仅导出最早10笔数据")
                    confirmed = True
                    step(market+" 确认会籍限量导出",button.click)
                elif not retried and time.monotonic() >= retry_at:
                    retried = True
                    print(market, "12秒未见导出弹窗，补点一次导出数据", flush=True)
                    _trigger_export()
            page.wait_for_timeout(200)
        raise Stop(market+(" 已确认会籍限量导出但下载超时" if confirmed else " 未检测到已知弹窗或下载"))
    finally:
        page.remove_listener("dialog", handle_dialog)
        page.remove_listener("download", receive)


class MidnightChange(Stop):
    pass


class ExportMismatch(Stop):
    pass


def export_name_ok(name, market):
    # Keep the market and competition scope mandatory, including after midnight.
    name = unicodedata.normalize("NFKC", name).strip()
    name = name.translate(str.maketrans("亞盤標競賽", "亚盘标竞赛"))
    if re.search(r"[/\\\x00-\x1f]|(?:全部|今日|昨日|明日|非竞彩)赛事", name):
        return False
    markets = {"亚盘":"亚盘|亚指", "大小":"大小球?", "标盘":"标盘", "足球":"足球"}
    return bool(re.fullmatch(
        rf"(?:{markets[market]})[ _-]+竞彩赛事(?:[ _-]+[^.]+(?:\.[0-9]+)?)?\.[cC][sS][vV]", name))


def select_competition(page, retry):
    labels = ["竞彩赛事","競彩賽事"]
    exact = re.compile(r"^\s*(竞彩赛事|競彩賽事)\s*$")
    drop = page.locator("select:visible").filter(has=page.locator("option",has_text=exact))
    if drop.count() > 1:
        raise ExportMismatch("多个竞彩筛选框，未导出")
    if drop.count():
        label = drop.locator("option",has_text=exact).first.text_content().strip()
        drop.select_option(label=label, timeout=5000)
        page.wait_for_timeout(1600)
        if drop.locator("option:checked").first.text_content(timeout=3000).strip() not in labels:
            raise ExportMismatch("竞彩筛选未生效")
        return
    other = ["今日赛事","今日賽事","全部赛事","全部賽事","昨日赛事","昨日賽事","明日赛事","明日賽事"]
    if not find(page,labels):
        click(page,other)
        click(page,labels)
    elif retry:
        # A custom dropdown can retain the label while its data resets at midnight.
        click(page,labels)
        if find(page,other):
            click(page,labels)
    page.wait_for_timeout(3000 if retry else 1600)


def business_day():
    return datetime.fromtimestamp(time.time(),bf.BJ_TZ).date()


def confirm_trade(page, market):
    labels = ALIASES[market]
    for attempt in range(2):
        for _ in range(6):
            try:
                el,state = trade_control(page,labels)
            except ExportMismatch:
                if attempt and _ == 5:
                    raise
                page.wait_for_timeout(250)
                continue
            if el and state != "false":
                return
            page.wait_for_timeout(250)
        if not attempt:
            click(page,labels)
            page.wait_for_timeout(800)
    raise ExportMismatch(market+" 选择竞彩后市场未激活")


def check_football_name(download, folder, market):
    # Some exports may use a common football filename. Never trust the name alone.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        candidate = Path(tmp)/"candidate.csv"
        download.save_as(candidate)
        try:
            trades = validate_export(candidate,market,time.time())
        except (InvalidCSV,csv.Error,UnicodeError,ValueError) as exc:
            print(market,"足球文件未通过交易校验",str(exc) if isinstance(exc,InvalidCSV) else type(exc).__name__)
            return False
        if not trades:
            print(market,"无交易行，无法确定文件市场")
            return False
        candidate.replace(folder/(market+".csv"))
        print(market,"足球文件名，已逐行核实交易市场")
        return True


_RECORD_HEADER = re.compile(r"^\s*[纪记紀記][录錄][时時][间間]\s*[↑↓▲▼]?\s*$")
_CELL_TIME = re.compile(r"^\s*\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2}\s*$")


def visible_records(page):
    header = page.get_by_text(_RECORD_HEADER).and_(page.locator(":visible"))
    if header.count()!=1:
        return None, []
    box = header.bounding_box()
    if not box or not 0 < box["width"] < 300:
        return None, []
    # Independent custom divs: distinguish kickoff (left) from record time (right).
    raw = page.get_by_text(_CELL_TIME).evaluate_all("""(cells,h) => {
        const x = h.x + h.width/2, y = h.y + h.height;
        const rows = [];
        for (const e of cells) {
            const b = e.getBoundingClientRect();
            const cx = b.left+b.width/2, cy = b.top+b.height/2;
            if (!b.width || !b.height || b.width>240 || cy<=y || cy>=innerHeight ||
                Math.abs(cx-x)>Math.max(40,h.width/2) ||
                !e.contains(document.elementFromPoint(cx,cy))) continue;
            rows.push([cy,e.innerText.trim()]);
        }
        return rows.sort((a,b)=>a[0]-b[0]).map(r=>r[1]);
    }""",box)
    now = datetime.fromtimestamp(time.time(),bf.BJ_TZ)
    stamps = []
    for value in raw:
        candidates = []
        for year in (now.year-1,now.year,now.year+1):
            try:
                dt = datetime.strptime(f"{year}/{value}","%Y/%m/%d %H:%M").replace(tzinfo=bf.BJ_TZ)
                candidates.append(dt.timestamp())
            except ValueError:
                continue
        if not candidates:
            return None, []
        stamps.append(min(candidates,key=lambda t:abs(t-now.timestamp())))
    return header, stamps


def sort_record_column(page):
    for attempt in range(3):
        header, stamps = visible_records(page)
        if not header or len(stamps)<2:
            return False
        if len(set(stamps))>1 and stamps==sorted(stamps,reverse=True):
            return True
        if attempt==2:
            break
        trusted(page)
        step("点击纪录时间表头",header.click,timeout=3000)
        page.wait_for_timeout(1200)
    return False


def compare_latest(folder,market,latest,visible=()):
    file = folder/(market+".csv")
    if not file.is_file() or not 0 < file.stat().st_size <= 12_000_000:
        return
    trades = bf.parse_bfindex_big_trades_csv(str(file))
    last = max((t.get("record_ts") or 0 for t in trades),default=0)
    display = datetime.fromtimestamp(latest,bf.BJ_TZ).strftime("%m/%d %H:%M")
    if not last:
        result = "CSV无可比时间"
    elif latest//60 > last//60:
        result = f"CSV落后网页{int(latest//60-last//60)}分钟"
    else:
        result = "CSV最新时间不早于网页可见记录"
    print(market,"网页可见最新",display,result)
    if visible and last:
        from collections import Counter
        # Compare counts within the same time range, including same-minute trades.
        csv_minutes = Counter(int(t["record_ts"]//60) for t in trades if t.get("record_ts"))
        page_minutes = Counter(int(ts//60) for ts in visible if ts//60 >= min(csv_minutes))
        missing = sum((page_minutes-csv_minutes).values())
        if missing:
            print(market,f"疑似漏单：重叠时段网页可见记录按分钟比CSV多{missing}笔，可能受会籍截断或刷新影响")
        else:
            print(market,"按分钟比对未发现缺口，仅核对可见时段笔数")


def newest_first(page):
    """Use only an explicit, unique record-time sorter. Do not alter export limits."""
    direction = "aria-sort"
    header = page.locator('[aria-sort]:visible').filter(
        has_text=re.compile(r"^\s*(?:[纪记紀記][录錄]|成交|交易)[时時][间間]\s*[↑↓▲▼]?\s*$"))
    count = header.count()
    if count == 0:
        # A custom grid may use an icon with an accessible label.
        header = page.locator(",".join(f'[aria-sort][aria-label="{name}"]:visible'
                                      for name in ("纪录时间","记录时间","成交时间","交易时间")))
        count = header.count()
    if count == 0:
        direction = "data-sort-direction"
        header = page.locator('button[data-sort-direction]:visible,'
                              '[role=button][data-sort-direction]:visible').filter(
            has_text=re.compile(r"^\s*(?:[纪记紀記][录錄]|成交|交易)[时時][间間]\s*[↑↓▲▼]?\s*$"))
        count = header.count()
    if count == 0:
        return sort_record_column(page)
    if count!=1:
        print("可识别的时间排序控件数量",count)
        return False
    def state():
        raw = header.get_attribute(direction,timeout=2500)
        return {"asc":"ascending","desc":"descending"}.get(raw,raw)
    for _ in range(2):
        before = state()
        if before=="descending":
            return True
        if before not in ("none","ascending"):
            return False
        trusted(page)
        step("按记录时间排序",header.click,timeout=3000)
        page.wait_for_timeout(1200)
        if state()==before:
            break
    return state()=="descending"


def parse_bookmaker_table_rows(raw_rows):
    """Parse BFindex #/bookmaker/<id> 13-column table into structured company odds."""
    def _num(val):
        s = str(val or "").replace(",", "").strip()
        if not s or s == "-":
            return None
        try:
            return float(s)
        except ValueError:
            return None

    companies = []
    for row in raw_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 12:
            continue
        name = str(row[0] or "").strip()
        if not name or name in ("公司", "机构"):
            continue
        ah_h, ah_l, ah_a = _num(row[1]), _num(row[2]), _num(row[3])
        eu_h, eu_d, eu_a = _num(row[5]), _num(row[6]), _num(row[7])
        ou_o, ou_l, ou_u = _num(row[9]), _num(row[10]), _num(row[11])
        ah = {"home_water": ah_h, "line": ah_l, "away_water": ah_a} if (ah_h is not None and ah_l is not None and ah_a is not None) else None
        euro = [eu_h, eu_d, eu_a] if (eu_h and eu_d and eu_a and eu_h > 1 and eu_d > 1 and eu_a > 1) else None
        ou = {"over_water": ou_o, "line": ou_l, "under_water": ou_u} if (ou_o is not None and ou_l is not None and ou_u is not None) else None
        if ah or euro or ou:
            companies.append({"name": name, "ah": ah, "euro": euro, "ou": ou})
    return companies


def extract_bookmaker_links(page):
    """Extract {match_num, bf_id} pairs from the visible 足球→未开赛→竞彩赛事 DOM without clicking."""
    js = r"""() => {
      const rxNum = /周[一二三四五六日]\d{3}/;
      const out = [];
      const seen = new Set();
      let curNum = "";
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        if (node.nodeType === Node.TEXT_NODE) {
          const mn = (node.nodeValue || '').match(rxNum);
          if (mn) curNum = mn[0];
        } else if (node.tagName === 'A') {
          const href = node.getAttribute('href') || '';
          const m = href.match(/#\/bookmaker\/(\d+)/);
          if (m && !seen.has(m[1])) {
            seen.add(m[1]);
            out.push({ match_num: curNum, bf_id: m[1] });
          }
        }
      }
      return out;
    }"""
    try:
        items = page.evaluate(js)
        return items if isinstance(items, list) else []
    except Exception:
        return []


def parse_history_table_rows(raw_rows):
    """Parse table.history-inner-table rows [date, v1, mid, v3] (newest first -> oldest last)."""
    def _num(val):
        s = str(val or "").replace(",", "").strip()
        if not s or s == "-":
            return None
        try:
            return float(s)
        except ValueError:
            return None

    pts = []
    for row in raw_rows or []:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        dt = str(row[0] or "").strip()
        if not dt or dt in ("日期", "时间"):
            continue
        v1, mid, v3 = _num(row[1]), _num(row[2]), _num(row[3])
        if v1 is None or mid is None or v3 is None:
            continue
        pts.append({"time": dt, "v1": v1, "line": mid, "v3": v3})
    if not pts:
        return None
    return {
        "live": pts[0],
        "init": pts[-1],
        "changes": len(pts),
        "recent": pts[:4],
    }


def scrape_anchor_history(page, companies):
    """Click AH (+) and O/U (+) popovers for ONE benchmark bookmaker (Crown/365/Macau) to capture true opening odds."""
    pref = ("皇*", "36*", "澳*", "馬*", "韋*")
    names = [c.get("name", "") for c in (companies or [])]
    target = next((p for p in pref if p in names), names[0] if names else None)
    if not target:
        return None

    rows_loc = page.locator("table.odds-data-table tr")
    if rows_loc.count() == 0:
        rows_loc = page.locator("table tr")
    target_row = None
    for i in range(rows_loc.count()):
        r = rows_loc.nth(i)
        first_cell = r.locator("td").first
        if first_cell.count() == 0:
            continue
        if first_cell.inner_text().strip() == target:
            target_row = r
            break
    if target_row is None:
        return None

    triggers = target_row.locator("button.odds-popup-trigger")
    if triggers.count() < 3:
        return None

    hist = {"company": target}
    for mkt_key, btn_idx in (("ah", 0), ("ou", 2)):
        try:
            triggers.nth(btn_idx).click(timeout=3000)
            page.wait_for_selector("table.history-inner-table tr", timeout=4000)
            page.wait_for_timeout(350)
            raw = page.evaluate(
                "() => [...document.querySelectorAll('table.history-inner-table tr')].map(r => [...r.children].map(c => c.innerText.trim()))"
            )
            parsed = parse_history_table_rows(raw)
            if parsed:
                hist[mkt_key] = parsed
        except Exception:
            pass
        finally:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
            except Exception:
                pass
    return hist if ("ah" in hist or "ou" in hist) else None


def parse_top10_rows(raw_rows, market):
    """Parse pre-match 十大成交 [role='row'] items from 标盘走势/大小走势 top10 pages."""
    sec_map = (
        {"主胜": "home", "主勝": "home", "平局": "draw", "和局": "draw", "客胜": "away", "客勝": "away"}
        if market == "std"
        else {"大球": "over", "大": "over", "小球": "under", "小": "under"}
    )
    side_norm = {"买": "买", "買": "买", "B": "买", "卖": "卖", "賣": "卖", "S": "卖", "中": "中", "M": "中", "平": "平", "E": "平"}
    result = {}
    seen_sections = set()
    cur_sec = None

    for row in raw_rows or []:
        cells = [str(c or "").strip() for c in (row if isinstance(row, (list, tuple)) else [row]) if str(c or "").strip()]
        if not cells:
            continue
        joined = " ".join(cells)
        if "比赛中10大成交" in joined or "比賽中10大成交" in joined:
            break
        first = cells[0]
        if len(cells) == 1 and first in sec_map:
            sec = sec_map[first]
            if sec in seen_sections:
                break
            seen_sections.add(sec)
            cur_sec = sec
            result.setdefault(sec, [])
            continue
        if cur_sec is None:
            continue
        if any(skip in joined for skip in ("成交量", "成交价位", "成交價位", "暂无数据", "暫無數據")):
            continue
        tokens = cells if len(cells) >= 3 else joined.split()
        if len(tokens) < 3:
            continue
        amt_s = tokens[0].replace(",", "").replace("$", "").strip()
        if not amt_s.isdigit():
            continue
        amt = int(amt_s)
        if amt <= 0:
            continue
        try:
            price = round(float(tokens[1].replace(",", "").strip()), 2)
        except ValueError:
            continue
        if price <= 1.0:
            continue
        side = side_norm.get(tokens[2].strip(), tokens[2].strip())
        tm = " ".join(tokens[3:]).strip()
        if len(result[cur_sec]) < 10:
            result[cur_sec].append({"amount": amt, "price": price, "side": side, "time": tm})

    cleaned = {k: v for k, v in result.items() if v}
    return cleaned or None


def scrape_match_top10(page, bf_id, market):
    """Fail-safe scrape of per-match pre-match 十大成交 (std 1X2 or ou 2.5) via normal UI route."""
    route = (
        f"#/standard-odds-grid/{bf_id}/cmp/top10"
        if market == "std"
        else f"#/over-under-grid/{bf_id}/cmp/top10"
    )
    js_read = r"""() => {
      const fullTxt = document.body.innerText || '';
      const preIdx = fullTxt.search(/赛前10大成交|賽前10大成交/);
      const liveIdx = fullTxt.search(/比赛中10大成交|比賽中10大成交/);
      const preSlice = preIdx >= 0 ? (liveIdx > preIdx ? fullTxt.slice(preIdx, liveIdx) : fullTxt.slice(preIdx)) : '';
      const noData = (preSlice.match(/暂无数据|暫無數據/g) || []).length;
      const rows = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
      let el;
      while ((el = walker.nextNode())) {
        if (el.childElementCount === 0) {
          const leaf = (el.textContent || '').trim();
          if (leaf.includes('比赛中10大成交') || leaf.includes('比賽中10大成交')) break;
        }
        if (el.getAttribute && el.getAttribute('role') === 'row') {
          let cells = [...el.querySelectorAll('[role="gridcell"],[role="cell"],[role="columnheader"],td,th')]
            .map(c => (c.innerText || '').trim().replace(/\s+/g, ' '))
            .filter(Boolean);
          if (!cells.length) {
            const t = (el.innerText || '').trim().replace(/\s+/g, ' ');
            if (t) cells = [t];
          }
          if (cells.length) rows.push(cells);
        }
      }
      return { has_pre: preIdx >= 0, no_data: noData, rows };
    }"""
    expected_empty = 3 if market == "std" else 2
    try:
        trusted(page)
        page.evaluate("h => { location.hash = h; }", route)
        for attempt in range(20):
            page.wait_for_timeout(400)
            snap = page.evaluate(js_read)
            if not isinstance(snap, dict) or not snap.get("has_pre"):
                continue
            parsed = parse_top10_rows(snap.get("rows") or [], market)
            if parsed:
                page.wait_for_timeout(450)
                snap2 = page.evaluate(js_read)
                parsed2 = parse_top10_rows((snap2 or {}).get("rows") or [], market)
                return parsed2 or parsed
            # Angular lazy-loads the grid module on first match and mounts empty placeholders before XHR finishes
            if attempt >= 10 and int(snap.get("no_data") or 0) >= expected_empty:
                return None
    except Exception:
        return None
    return None


def scrape_bookmaker_odds(page, folder):
    """Rate-limited, fail-safe supplementary scrape of BFindex #/bookmaker/<id> & per-match top10 pages."""
    if MAX_BOOKMAKER_FETCH <= 0:
        return 0
    links = extract_bookmaker_links(page)
    if not links:
        return 0
    football_csv = folder / "足球.csv"
    parsed_fb = bf.parse_bfindex_csv(str(football_csv)) if football_csv.is_file() else {}
    now_ts = time.time()
    candidates = []
    for lk in links:
        bf_id = str(lk.get("bf_id") or "").strip()
        mnum = str(lk.get("match_num") or "").strip()
        if not bf_id.isdigit():
            continue
        meta = parsed_fb.get(mnum) or {}
        ko = meta.get("kickoff_ts")
        if ko is not None and ko <= now_ts + 600:
            continue
        near = 0 if (ko is not None and ko - now_ts <= 8 * 3600) else 1
        candidates.append((near, ko or (now_ts + 999999), mnum, bf_id, meta))
    candidates.sort(key=lambda x: (x[0], x[1]))
    selected = candidates[:MAX_BOOKMAKER_FETCH]
    if not selected:
        return 0

    results = {}
    prev_header_sig = ""
    for idx, (_near, ko, mnum, bf_id, meta) in enumerate(selected):
        try:
            trusted(page)
            page.goto(f"https://www.tycpzs.com/#/bookmaker/{bf_id}", wait_until="domcontentloaded", timeout=12000)
            # Angular hash-route reuse: wait until table loads and header changes from previous match
            for _ in range(16):
                page.wait_for_timeout(400)
                snap = page.evaluate(
                    "() => { const t = document.querySelector('table.odds-data-table') || document.querySelector('table'); "
                    "const hdr = (document.body.innerText || '').slice(0, 180); "
                    "const rows = t ? [...t.querySelectorAll('tr')].map(r => [...r.children].map(c => c.innerText.trim())) : []; "
                    "return { hdr, rows }; }"
                )
                hdr = snap.get("hdr", "") if isinstance(snap, dict) else ""
                raw_rows = snap.get("rows", []) if isinstance(snap, dict) else []
                companies = parse_bookmaker_table_rows(raw_rows)
                if companies and (idx == 0 or hdr != prev_header_sig):
                    prev_header_sig = hdr
                    break
            else:
                companies = []
            if companies:
                anchor_hist = None
                try:
                    anchor_hist = scrape_anchor_history(page, companies)
                except Exception:
                    anchor_hist = None
                page.wait_for_timeout(500)
                top10_std = scrape_match_top10(page, bf_id, "std")
                page.wait_for_timeout(500)
                top10_ou = scrape_match_top10(page, bf_id, "ou")
                key = mnum if (mnum and mnum not in results) else f"bf:{bf_id}"
                results[key] = {
                    "match_num": mnum,
                    "bf_id": bf_id,
                    "home": meta.get("home", ""),
                    "away": meta.get("away", ""),
                    "kickoff_ts": meta.get("kickoff_ts"),
                    "fetched_at": int(time.time()),
                    "companies": companies,
                    "anchor_history": anchor_hist,
                    "top10_std": top10_std,
                    "top10_ou": top10_ou,
                }
                h_tag = f" +{anchor_hist['company']}真初" if anchor_hist else ""
                s_cnt = sum(len(v) for v in (top10_std or {}).values())
                o_cnt = sum(len(v) for v in (top10_ou or {}).values())
                t_tag = f" +十大(标{s_cnt}/大小{o_cnt})" if (s_cnt or o_cnt) else ""
                print(f"机构指数 {key}({meta.get('home','')}vs{meta.get('away','')}) {len(companies)}家{h_tag}{t_tag}", flush=True)
            else:
                print(f"机构指数 {mnum or bf_id} 无有效表格数据", flush=True)
        except Exception as err:
            print(f"机构指数 {mnum or bf_id} 跳过: {type(err).__name__}", flush=True)
        if idx < len(selected) - 1:
            page.wait_for_timeout(1400)

    if results:
        payload = {"updated_at": int(time.time()), "matches": results}
        (folder / "bookmakers.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        print(f"机构指数采集完成 {len(results)}/{len(selected)} 场", flush=True)
    return len(results)


def export(page, folder):
    started = business_day()
    for market in MARKETS:
        for attempt in range(2):
            if market=="足球":
                click(page,["足球"])
                click(page,["未开赛","未開賽"])
            else:
                if attempt:
                    click(page,["足球"])
                    click(page,["大额交易","大額交易"])
                    page.wait_for_timeout(1200)
                click(page,ALIASES[market])
                page.wait_for_timeout(800)
            latest = None
            visible = []
            select_competition(page,attempt)
            if market!="足球":
                confirm_trade(page,market)
                try:
                    ordered = newest_first(page)
                    _, visible = visible_records(page)
                    if visible:
                        latest = max(visible)
                        ordered = len(set(visible))>1 and visible==sorted(visible,reverse=True)
                except Exception as err:
                    trusted(page)
                    if failure_code(err) != "timeout":
                        raise
                    ordered = False
                    print(market,"排序超时，重新核对市场")
                    confirm_trade(page,market)
                print(market,"页面记录时间降序，导出以文件为准" if ordered else "页面未确认时间降序，按文件逐笔核对时间")
                confirm_trade(page,market)
            download = download_market(page,market)
            name = download.suggested_filename
            if business_day() != started:
                raise MidnightChange("导出期间跨北京时间零点，丢弃混合批次")
            if export_name_ok(name,market):
                download.save_as(folder/(market+".csv"))
                break
            print(f"{market} 文件名不符，第{attempt+1}次，实际文件名 {name[:120]!r}",flush=True)
            if market!="足球" and export_name_ok(name,"足球") and check_football_name(download,folder,market):
                break
            if attempt:
                raise ExportMismatch(market+" 导出文件名或筛选条件不符，已重选一次")
        if latest is not None:
            compare_latest(folder,market,latest,visible)
    try:
        scrape_bookmaker_odds(page, folder)
    except Exception as err:
        print(f"机构指数附加采集跳过({type(err).__name__}: {err})", flush=True)


def collect(mode,folder):
    from playwright.sync_api import sync_playwright
    auth = STATE/"session.json"
    login = mode in ("login","probe")
    if not login and not auth.exists():
        raise LoginRequired("请先手动登录")
    with sync_playwright() as pw:
        browser = step("启动浏览器",pw.chromium.launch,headless=True, chromium_sandbox=True, args=["--disable-gpu"])
        ctx = browser.new_context(storage_state=None if login else str(auth), timezone_id="Asia/Shanghai",
                                  locale="zh-CN",accept_downloads=True, viewport={"width":1440,"height":960})
        page = ctx.new_page()
        page.set_default_timeout(15000)
        if mode=="probe":
            open_site(page)
            page.wait_for_timeout(5000)
            print("域名",urlsplit(page.url).hostname)
            trusted(page)
            print("可见输入框类型",page.locator("input:visible").evaluate_all("els=>els.map(e=>e.type)"))
            print("按钮", [t.strip()[:24] for t in page.locator("button:visible,[role=button]:visible").all_inner_texts()][:12])
            print("框架数量",len(page.frames))
            browser.close()
            return
        step("识别登录页面",enter,page,login)
        trusted(page)
        save("session.json",ctx.storage_state(indexed_db=True))
        if not login:
            export(page,folder)
            trusted(page)
            save("session.json",ctx.storage_state(indexed_db=True))
        browser.close()


def interval(minutes):
    return 30 if minutes<=60 else 45 if minutes<=180 else 60 if minutes<=360 else 90 if minutes<=720 else 120


def main():
    os.umask(0o077)
    warnings.simplefilter("error",getpass.GetPassWarning)
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["probe","login","test","once","timer","pause","status"])
    mode=parser.parse_args().mode
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (STATE/"lock").open("a") as lock:
        run_locked(mode,lock)


def run_locked(mode,lock):
    if fcntl is not None:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print("正在采集，本次跳过")
            return
    pause=STATE/"paused"
    status=STATE/"status"
    if mode=="status":
        print("暂停" if pause.exists() else "未暂停",status.read_text() if status.exists() else "未运行")
        return
    if mode=="pause":
        pause.write_text("manual")
        return
    if mode=="login" and not sys.stdin.isatty():
        raise SystemExit("请使用交互终端登录")
    if mode=="probe":
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            collect(mode,Path(tmp))
        return
    if mode == "timer":
        from collector.heartbeat import report
        code = "failed"
        request = None
        try:
            from collector import refresh
            try:
                request = refresh.pending(int(time.time()))
            except subprocess.SubprocessError:
                print("读取手机请求失败，保留原定时采集")
                request = None
            run_job(mode,pause,status,request)
            code = "ok"
        finally:
            try:
                state = json.loads(status.read_text()) if status.exists() else {}
                if pause.exists():
                    code = "paused"
                elif state.get("failures"):
                    code = "failed"
                detail = state.get("detail","") if code!="ok" else ""
                if pause.exists() and pause.read_text().strip()=="manual":
                    detail = "manual"
                report(STATE,code,detail,request[0].split("-")[-3] if request else "")
            except Exception as err:
                print("心跳未送达",type(err).__name__)
        return
    run_job(mode,pause,status)


def failure_code(exc):
    if isinstance(exc,LoginRequired):
        return "login"
    if isinstance(exc,MidnightChange):
        return "midnight"
    if isinstance(exc,ExportMismatch):
        for market, key in zip(MARKETS,("asian","total","standard","football")):
            if str(exc).startswith(market+" "):
                return "filter_"+key
        return "filter"
    if isinstance(exc,(InvalidCSV,csv.Error,UnicodeError)):
        return "csv"
    if ("超时" in str(exc) or isinstance(exc,(TimeoutError,subprocess.TimeoutExpired))
            or type(exc).__name__=="TimeoutError"):
        return "timeout"
    if isinstance(exc,subprocess.SubprocessError):
        return "git"
    return "failed"


def run_job(mode,pause,status,request=None):
    if request:
        from collector.refresh import respond
    if pause.exists() and mode!="login":
        if request:
            respond(request,reason="paused")
        print("已暂停，请运行 status 查看原因")
        return
    now=time.time()
    bj=datetime.fromtimestamp(now,bf.BJ_TZ)
    previous = json.loads(status.read_text()) if status.exists() else {}
    automatic = mode == "timer" and not request
    if automatic and not window.is_open(bj):
        return
    if automatic and previous.get("next",0)>now and not (bj.hour==11 and bj.minute<5):
        return
    try:
        with tempfile.TemporaryDirectory(dir=STATE) as tmp:
            folder=Path(tmp)
            collect(mode,folder)
            if mode=="login":
                pause.unlink(missing_ok=True)
                save("status",dict(time=str(bj),message="已登录",next=0))
                print("已进入大额交易，登录状态已保存")
                return
            if automatic and not window.is_open(datetime.fromtimestamp(time.time(),bf.BJ_TZ)):
                print("已到北京时间23:00，跳过自动推送")
                return
            if automatic:
                issue = "周" + "一二三四五六日"[bj.weekday()]
                future = validate(folder,time.time(),issue)
            else:
                future = validate(folder,time.time())
            if not future:
                if request:
                    respond(request,reason="empty")
                print("没有距开赛超过30分钟的场次，不推送")
                save("status",dict(time=str(bj),message="无可更新场次",next=window.next_check(bj,now+3600) if automatic else now+3600))
                return
            if request:
                respond(request,folder)
                message = "已回传本次手机请求的四份数据"
                request = None
            else:
                message="校验通过，未推送" if mode=="test" else publish(folder)
            delay=interval((future[0]-time.time())/60)
            due = now + delay*60 - 30
            if due >= future[-1]-600:
                # Rest until the next 11:00 Beijing collection window.
                start = bj.replace(hour=11,minute=0,second=0,microsecond=0).timestamp()
                due = start if bj.hour < 11 else start+86400
            if automatic:
                due = window.next_check(bj,due)
            print(message,len(future),"场")
            save("status",dict(time=str(bj),message=message,next=0 if mode=="test" else due))
    except Exception as exc:
        detail = failure_code(exc)
        if request:
            try:
                respond(request,reason="filter" if detail.startswith("filter_") else detail)
            except Exception:
                print("手机请求回执失败")
        failures = previous.get("failures",0)+1
        if isinstance(exc,LoginRequired):
            pause.write_text("login")
        delay = (10, 20, 30, 60)[min(failures-1,3)] * 60
        reason=str(exc) if isinstance(exc,Stop) else type(exc).__name__
        save("status",dict(time=str(bj),message=reason,detail=detail,failures=failures,next=time.time()+delay))
        print("采集未完成",reason,"已暂停" if pause.exists() else
              f"未暂停，{delay//60}分钟后在采集时段重试",flush=True)
        raise SystemExit(1)


if __name__=="__main__":
    main()
