"""GitHub-side health check; never execute files from the heartbeat branch."""
import json
import os
import smtplib
import ssl
import subprocess
import time
from email.message import EmailMessage


REASONS = {
    "midnight":"采集跨北京时间零点，已丢弃跨日混合批次。",
    "manual":"服务器已手动暂停。",
    "login":"网站要求重新登录，请在服务器执行 login。",
    "filter":"导出文件名或竞彩筛选不符，未采用该批数据。请检查服务器日志中的筛选和文件名。",
    "timeout":"采集或数据传输超时。",
    "git":"Git 数据同步失败，请检查网络与仓库权限。",
    "csv":"CSV 文件结构、交易市场或比赛时间校验失败。",
}

for key, market in (("asian","亚盘"),("total","大小"),("standard","标盘"),("football","足球")):
    REASONS["filter_"+key] = market + REASONS["filter"]


def incident(state, now):
    age = now - int(state["time"])
    if age > 5400 or age < -300:
        return "offline-"+str(int(state["time"])), "超过90分钟未收到正常时间的服务器心跳，请检查网络、系统时钟、定时器及 Git 推送权限。"
    code = state["code"]
    if code == "ok":
        return None
    msg = {"paused":"采集已暂停，请检查登录状态或连续失败记录。",
           "failed":"上次定时采集失败，请检查服务器日志。"}[code]
    msg = REASONS.get(state.get("detail"),msg)
    if code=="failed":
        msg += " 未暂停，采集时段内将自动重试。"
    return code+"-"+str(int(state["incident"])),msg


def heartbeat_status():
    ref="refs/heads/bf43-health"
    def git(*args):
        return subprocess.check_output(["git",*args],text=True,timeout=35).strip()
    if not git("ls-remote","origin",ref):
        print("尚未收到首次云端心跳，离线监控未启用")
        return None
    git("fetch","--no-tags","--depth=1","origin",ref)
    try:
        state = json.loads(git("show","FETCH_HEAD:health.json"))
        if os.getenv("FAILED_RUN") and state.get("run") != os.environ["FAILED_RUN"]:
            return None
        return incident(state,time.time())
    except (ValueError,TypeError,KeyError,subprocess.CalledProcessError):
        return "invalid", "心跳格式异常，无法确认采集状态。"


def check():
    if not os.getenv("FAILED_RUN"):
        return heartbeat_status()
    rid = int(os.environ["FAILED_RUN"])
    try:
        result = heartbeat_status()
    except (subprocess.SubprocessError,OSError):
        result = None
    note = result[1] if result else "请查看 GitHub Actions 失败步骤。"
    return f"run-{rid}", f"赛前工作流 {rid} 失败。{note}"


def send():
    addr = os.environ["QQ_EMAIL"].strip()
    msg = EmailMessage()
    msg["From"] = addr
    msg["To"] = os.getenv("TO_EMAIL","").strip() or addr
    msg["Subject"] = "【绿茵风向标】采集故障提醒"
    msg.set_content(os.environ["NOTICE"]+"\n服务器查看日志命令\njournalctl --user -u bf43.service -n 20 --no-pager")
    with smtplib.SMTP_SSL("smtp.qq.com",465,timeout=25,context=ssl.create_default_context()) as smtp:
        smtp.login(addr,os.environ["QQ_AUTH_CODE"])
        smtp.send_message(msg)


if __name__=="__main__":
    if os.getenv("NOTICE"):
        send()
        with open(".alert-sent","w") as mark:
            mark.write("sent")
    else:
        result = check()
        if result:
            with open(os.environ["GITHUB_OUTPUT"],"a") as out:
                print("key="+result[0],"notice="+result[1],sep="\n",file=out)
