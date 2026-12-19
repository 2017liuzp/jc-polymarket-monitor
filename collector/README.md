# 绿茵风向标 V4.3 · BFindex 云端导出（试运行）

仅在账号允许自动导出和上传至本仓库时使用。确认仓库可见范围适合存储会员数据。单设备账号请先退出手机。仅 login 命令提交密码，服务器保留会话。真实页面可能需要适配，不要为测试关闭浏览器沙箱或放宽域名检查。无需 Docker、开放端口或调整已有代理。

## 1. 阿里云普通用户终端准备专用密钥

```bash
(
set -e
umask 077
mkdir -p ~/.ssh
test -f ~/.ssh/bf43 || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/bf43 -C bf43
cat ~/.ssh/bf43.pub
)
```

只复制 ssh-ed25519 开头的公钥，前往 [Deploy keys](https://github.com/2017liuzp/jc-polymarket-monitor/settings/keys) → Add deploy key，Title 填 bf43，粘贴公钥。正式上传需要 Allow write access，会授予整个仓库写权限，无法限定 CSV 目录。仅试下载时可先用只读公钥。私钥和会话不能分享。

## 2. 合并后安装

下方固定了 [GitHub 官网的主机公钥](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)。网络失败先停下核对，保留原目录。

```bash
(
set -e
umask 077
sudo apt-get update
sudo apt-get install -y git openssh-client
echo 'github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl' > ~/.ssh/bf43_hosts
git clone -b main -c core.sshCommand="ssh -i $HOME/.ssh/bf43 -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$HOME/.ssh/bf43_hosts" git@github.com:2017liuzp/jc-polymarket-monitor.git ~/bf43
bash ~/bf43/collector/install.sh
)
```

安装会下载 Chromium 并跑模拟页面测试。失败请只反馈错误类型。重试安装用 `bash ~/bf43/collector/install.sh`。

## 3. 逐条运行

先执行登录，看到提示再输入账号、密码，密码不回显。

```bash
~/.bf43-venv/bin/python ~/bf43/collector/run.py login
```

再试下载，四份 CSV 只在临时目录校验，不提交、不发信。

```bash
~/.bf43-venv/bin/python ~/bf43/collector/run.py test
```

只有看到“校验通过”且确认有写权限后，再单独执行正式提交。四份数据有变化会生成一个提交，触发原赛前工作流，可能产生 AI 费用。请在 Actions 核对结果并检查收件箱。内容相同不会重发。分支保护或并发冲突会使提交失败，不会强推。

```bash
~/.bf43-venv/bin/python ~/bf43/collector/run.py once
```

## 4. 验收后按需开启定时

```bash
sudo loginctl enable-linger "$USER"
systemctl --user enable --now bf43.timer
```

每 5 分钟检查一次是否到期。北京时间 11:00 开始自动采集，23:00 起停止，次日 11:00 恢复。夜间保留心跳和显式手动请求。自动分析只取当日竞彩期号（含跨午夜开赛），不回退至下期。按最近一场距开赛超过 30 分钟的比赛安排下轮，超过 12 小时间隔 120 分钟，6–12 小时 60 分钟，3–6 小时 30 分钟，1–3 小时 15 分钟，最后 30–60 分钟 10 分钟。保留原始整批 CSV，单场进入最后 30 分钟不再驱动刷新，但仍可能随其他场次导出。没有可刷新场次不提交。大单允许只有表头。一次失败等待约 30 分钟，识别到掉线立即暂停，其他连续三次失败暂停。仅本机记录错误，不发送掉线邮件。

查看状态用 `~/.bf43-venv/bin/python ~/bf43/collector/run.py status`，查看日志用 `journalctl --user -u bf43.service -n 15`。手机要登录前先运行 `systemctl --user disable --now bf43.timer`，等正在运行的任务结束。恢复时先退出手机，再重复第 3、4 步。不要分享 ~/.local/state/bf43 下的登录文件。停用后可从 GitHub 移除专用部署密钥。
