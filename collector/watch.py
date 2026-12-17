"""GitHub-side health check; never execute files from the heartbeat branch."""
import json
import os
import smtplib
import ssl
import subprocess
import time
from email.message import EmailMessage


def incident(state, now):
    age = now - int(state["time"])
    if age > 5400 or age < -300:
        return "offline-"+str(int(state["time"])), "超过90分钟未收到正常时间的服务器心跳，请检查网络、系统时钟、定时器及 Git 推送权限。"
    code = state["code"]
    if code == "ok":
        return None
    msg = {"paused":"采集已暂停，请检查登录状态或连续失败记录。",
           "failed":"上次定时采集失败，请检查服务器日志。"}[code]
    return code+"-"+str(int(state["incident"])),msg


def check():
    if os.environ.get("FAILED_RUN"):
        rid = int(os.environ["FAILED_RUN"])
        return f"run-{rid}", f"赛前工作流 {rid} 失败，请查看 GitHub Actions。"
    ref="refs/heads/bf43-health"
    def git(*args):
        return subprocess.check_output(["git",*args],text=True,timeout=35).strip()
    if not git("ls-remote","origin",ref):
        print("尚未收到首次云端心跳，离线监控未启用")
        return None
    git("fetch","--no-tags","--depth=1","origin",ref)
    try:
        return incident(json.loads(git("show","FETCH_HEAD:health.json")),time.time())
    except (ValueError,TypeError,KeyError,subprocess.CalledProcessError):
        return "invalid", "心跳格式异常，无法确认采集状态。"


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
