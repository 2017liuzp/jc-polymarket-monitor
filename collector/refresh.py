"""One-shot Git mailbox. No inbound port, remote shell or checkout on ECS."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from collector.run import FILES, validate

PREFIX = "refs/heads/bf45-request-"
TTL = 720
BOOKMAKERS_PATH = "bfindex_data/bookmakers_latest.json"


def git(*args, data=None, index=None):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True,
                          timeout=30, env=env).stdout.decode().strip()


def remote(ref):
    rows = git("ls-remote","--heads","origin",ref).splitlines()
    return {r.split()[1]:r.split()[0] for r in rows}


def pending(now):
    for ref, sha in sorted(remote(PREFIX+"*").items(), reverse=True):
        match = re.fullmatch(PREFIX+r"(\d{10})-(\d+)-(\d+)-([0-9a-f]{40})",ref)
        if match and sha == match[4] and 0 <= now-int(match[1]) < TTL-90:
            return ref,sha
    return None


def respond(request, folder=None, reason="failed"):
    ref, parent = request
    git("fetch","--no-tags","origin",ref)
    if git("rev-parse","FETCH_HEAD") != parent:
        raise RuntimeError("刷新任务已结束")
    with tempfile.TemporaryDirectory() as work:
        index = Path(work)/"index"
        git("read-tree",parent,index=index)
        if folder:
            for market,path in FILES.items():
                blob = git("hash-object","-w","--stdin",data=(folder/(market+".csv")).read_bytes())
                git("update-index","--add","--cacheinfo","100644",blob,path,index=index)
            bm_file = folder/"bookmakers.json"
            if bm_file.is_file() and 0 < bm_file.stat().st_size <= 4000000:
                blob = git("hash-object","-w","--stdin",data=bm_file.read_bytes())
                git("update-index","--add","--cacheinfo","100644",blob,BOOKMAKERS_PATH,index=index)
        tree = git("write-tree",index=index)
        code = "ok" if folder else reason
        msg = f"bf45 {ref} {code} {int(time.time())}"
        rev = git("-c","user.name=BFindex Collector","-c","user.email=bf43@users.noreply.github.com",
                  "commit-tree",tree,"-p",parent,"-m",msg)
        # Reject expired, deleted or already answered requests.
        git("push","--force-with-lease="+ref+":"+parent,"origin",rev+":"+ref)


def verify_snapshot(rev,folder):
    for m,path in FILES.items():
        spec=rev+":"+path
        if not 0 < int(git("cat-file","-s",spec)) <= 12000000:
            raise SystemExit("文件大小异常")
        (folder/(m+".csv")).write_bytes(subprocess.check_output(["git","show",spec],timeout=20))
    bm_spec = rev + ":" + BOOKMAKERS_PATH
    has_bm = subprocess.run(
        ["git", "cat-file", "-e", bm_spec],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    ).returncode == 0
    if has_bm:
        bm_size = int(git("cat-file", "-s", bm_spec))
        if 0 < bm_size <= 4000000:
            (folder/"bookmakers.json").write_bytes(subprocess.check_output(["git","show",bm_spec],timeout=20))
    if not validate(folder,time.time()):
        raise SystemExit("比赛已进入截止窗口")


def scheduled_handoff(base):
    """Only yield to an independent, validated automatic push on main."""
    git("fetch","--no-tags","origin","main")
    head = git("rev-parse","FETCH_HEAD")
    if head == base or not git("diff","--name-only",base,head,"--","bfindex_data"):
        return False
    meta = git("show","-s","--format=%ae%n%s",head).splitlines()
    if (meta != ["bf43@users.noreply.github.com","data: BFindex complete snapshot"]
            or git("rev-parse",head+"^") != base
            or git("diff","--name-only",base,head,"--",".",*(":(exclude)"+p for p in (*FILES.values(), BOOKMAKERS_PATH)))):
        raise SystemExit("主分支数据有其他变更，未确认定时采集，停止写入")
    with tempfile.TemporaryDirectory() as tmp:
        verify_snapshot(head,Path(tmp))
    note = f"定时采集 {head[:10]} 已提交并校验四份数据。由自动工作流负责分析，本次避免重复运行。"
    with open(os.environ["GITHUB_OUTPUT"],"a") as env:
        print("handoff=1",file=env)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as summary:
            print(note,file=summary)
    print(note)
    return True


def receive(ref, base, started):
    git("fetch","--no-tags","origin",ref)
    rev = git("rev-parse","FETCH_HEAD")
    fields = git("show","-s","--format=%s",rev).split()
    if (len(fields)!=4 or fields[:2]!=["bf45",ref] or git("rev-parse",rev+"^")!=base
            or not started <= int(fields[3]) <= min(started+TTL,time.time()+60)):
        raise SystemExit("响应与请求不匹配，停止分析")
    if fields[2]!="ok":
        raise SystemExit({"midnight":"跨日批次已丢弃，请重新采集","filter":"竞彩筛选或导出文件名不符","csv":"CSV校验失败",
                          "timeout":"采集超时","git":"Git 同步失败",
                          "paused":"采集已暂停，请查看服务器 status","empty":"没有符合时间窗口的比赛",
                          "login":"登录已失效，请在服务器登录"}.get(fields[2],"采集失败，请查看服务器日志"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        verify_snapshot(rev,folder)
        if scheduled_handoff(base):
            return
        for m,path in FILES.items():
            Path(path).parent.mkdir(exist_ok=True)
            Path(path).write_bytes((folder/(m+".csv")).read_bytes())
        staged = list(FILES.values())
        bm_file = folder/"bookmakers.json"
        if bm_file.is_file() and 0 < bm_file.stat().st_size <= 4000000:
            Path(BOOKMAKERS_PATH).parent.mkdir(exist_ok=True)
            Path(BOOKMAKERS_PATH).write_bytes(bm_file.read_bytes())
            staged.append(BOOKMAKERS_PATH)
    git("add","--",*staged)
    if git("diff","--cached","--name-only"):
        git("-c","user.name=github-actions[bot]","-c","user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit","-m","data: mobile BFindex refresh")
        try:
            git("push","origin","HEAD:refs/heads/main")
        except subprocess.CalledProcessError:
            if scheduled_handoff(base):
                return
            raise
    with open(os.environ["GITHUB_ENV"],"a") as env:
        print("BF45_CAPTURED="+fields[3],file=env)


def request_refresh():
    started=int(time.time())
    base=git("rev-parse","HEAD")
    ref=f"{PREFIX}{started}-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}-{base}"
    git("push","origin",base+":"+ref)
    try:
        print("等待阿里云采集本次四份数据",flush=True)
        while time.time()<started+TTL:
            time.sleep(12)
            if remote(ref).get(ref)!=base:
                return receive(ref,base,started)
        raise SystemExit("12分钟未收到本次采集，未使用旧文件。请检查云端程序和定时器")
    finally:
        try:
            git("push","origin",":"+ref)
        except subprocess.SubprocessError:
            print("临时分支清理失败，过期后服务器将自动忽略")


if __name__=="__main__":
    request_refresh()
