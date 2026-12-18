"""Publish only a timestamp and fixed state codes to an isolated orphan branch."""
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REF = "refs/heads/bf43-health"


def report(folder, code, detail="", run=""):
    now = int(time.time())
    path = folder/"heartbeat.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    same = old.get("code")==code and old.get("detail","")==detail
    if same and not run and 0 <= now-old["time"] < 2400:
        return
    incident = old.get("incident") if same else now
    data = json.dumps(dict(code=code,time=now,incident=incident,detail=detail,run=run))
    def git(*args, data=None):
        return subprocess.run(["git",*args],cwd=ROOT,env=dict(os.environ,GIT_TERMINAL_PROMPT="0"),
                              input=data,text=True,check=True,capture_output=True,timeout=18).stdout.strip()
    if git("remote","get-url","--push","origin") not in (
        "git@github.com:2017liuzp/jc-polymarket-monitor.git",
        "https://github.com/2017liuzp/jc-polymarket-monitor.git"):
        raise ValueError("unexpected remote")
    parent = []
    if git("ls-remote","origin",REF):
        git("fetch","--no-tags","origin",REF)
        parent = ["-p",git("rev-parse","FETCH_HEAD")]
    blob = git("hash-object","-w","--stdin",data=data)
    tree = git("mktree",data=f"100644 blob {blob}\thealth.json\n")
    rev = git("-c","user.name=Collector","-c","user.email=bf43@users.noreply.github.com",
              "commit-tree",tree,*parent,"-m","collector health")
    git("push","origin",rev+":"+REF)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(data)
    tmp.replace(path)
