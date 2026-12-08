# CordCloud 自动签到

[![CordCloud](https://github.com/youdation/cordcloud-action/actions/workflows/cordcloud.yml/badge.svg)](https://github.com/youdation/cordcloud-action/actions/workflows/cordcloud.yml)

GitHub Actions 每天登录 CordCloud 并签到，领当天流量，全程无人值守。

> 本仓库 Fork 自 `yanglbme/cordcloud-action`。上游那套纯 `requests` 的 Action 已经跑不动了
> （站点改了登录流程），本仓库换成了浏览器方案，见下文。

## 为什么不能简单 requests 一下

CordCloud 现在登录要三样东西：

| 字段 | 来源 |
| --- | --- |
| `csrf_token` | 登录页 HTML 里的隐藏字段，和 `PHPSESSID` 绑定 |
| `cap_token` | 人机验证（Cap，hashwx 工作量证明）算出来的令牌 |
| `device_fingerprint` | FingerprintJS 生成的设备指纹 |

登录成功后还会撞上站点级的「新设备验证」——注意**不是**账号里的「两步验证」设置
（那个是"未开启"），而是站点强制策略，用户端没有开关，只能收邮箱验证码：

```json
{"ret":2,"need_device_2fa":true,"methods":{"email":true},"msg":"检测到陌生设备，需要进行二步验证"}
```

各方案实测结果：

| 方式 | 结果 |
| --- | --- |
| `requests` 直接发 | ❌ `CSRF Token 验证失败` |
| Playwright（headless） | ❌ `/redeem` 403 `Instrumentation blocked (automated_browser)` |
| Playwright（有头浏览器） | ❌ 同样 403 |
| Patchright + 真实 Chrome + **有头** | ✅ 人机验证通过 |
| 复用浏览器 Cookie（本机） | ✅ 能签到 |
| 复用浏览器 Cookie（GitHub IP） | ❌ 会话绑 IP，被踢回登录页 |
| 完整登录 + IMAP 读邮箱验证码（GitHub IP） | ✅ 稳定跑通 |

结论：Actions 上只能走最后一条 —— **Patchright + 真实 Chrome（xvfb 虚拟屏）+ 自动收邮件验证码**。

## 工作流

```
打开登录页 → 人机验证(cap) 通过 → 提交账号密码
→ 站点要求「新设备验证」→ 连 IMAP 取验证码邮件
→ 提交验证码 → 进入 /user → POST /user/checkin → 打印流量
```

## 快速开始

1. Fork 本仓库（或直接用你已有的 fork），确保 Actions 已启用
2. Settings → Secrets and variables → Actions 添加下表 4 个 Secrets
3. Actions → 左侧 `CordCloud` → `Run workflow`，手动跑一次确认成功
4. 之后每天 UTC 00:17（北京时间 08:17）自动执行

## Secrets

| Name | 必填 | Value |
| --- | --- | --- |
| `CC_EMAIL` | ✅ | CordCloud 登录邮箱 |
| `CC_PASSWD` | ✅ | CordCloud 登录密码 |
| `CC_IMAP_USER` | ✅ | 收验证码的邮箱（QQ 邮箱填完整地址） |
| `CC_IMAP_AUTH` | ✅ | 邮箱的 **IMAP 授权码**，不是邮箱密码 |
| `CC_SECRET` | 可选 | 验证器 TOTP 密钥，配了就优先用 TOTP，不发邮件 |
| `CC_COOKIE` | 可选 | 仅本地用，见「Cookie 模式」 |

QQ 邮箱开 IMAP：设置 → 账户 → POP3/IMAP/SMTP 服务 → 开启 IMAP → 生成授权码。

Variables（可选）：`CC_HOST`，例如 `www.cordc.net`，脚本就只用这个域名。

> ⚠️ **改过 CordCloud 密码后，必须同步更新 `CC_PASSWD`**，否则第二天会报
> `登录失败：邮箱或密码错误`。

## 定时

`.github/workflows/cordcloud.yml`：

```yaml
schedule:
  - cron: "0 0 * * *"    # 北京 08:00（目标时间）
  - cron: "15 0 * * *"   # 北京 08:15
  - cron: "30 0 * * *"   # 北京 08:30
  - cron: "45 0 * * *"   # 北京 08:45
  - cron: "0 1 * * *"    # 北京 09:00
  - cron: "47 3 * * *"   # 北京 11:47
  - cron: "0 6 * * *"    # 北京 14:00
workflow_dispatch:        # 支持手动触发
```

GitHub 的 `schedule` **只支持 UTC**，北京时间 08:00 对应 `0 0 * * *`。

而且它是尽力而为的：高负载时会延迟几十分钟甚至几小时，偶尔直接丢任务
（2026-12-07 就延迟了 8～10 小时）。所以 8 点前后排了多个时段做兜底：

- 任意一次签到成功 → 当天后面的任务启动时发现已有成功记录，直接跳过，不会重复登录
- 前面的任务被延迟/丢弃 → 后面的任务补上

这样正常情况下 8 点签到，最晚也能在当天下午补上。

每次运行站点会发一封「登录验证码」邮件，一天一封。嫌烦就把账号改成验证器 TOTP
并配置 `CC_SECRET`，脚本会走 TOTP 不再发邮件。

## 本地运行

需要本机装好 Google Chrome。

```powershell
pip install patchright pyotp
$env:CC_EMAIL="you@example.com"
$env:CC_PASSWD="你的密码"
$env:CC_IMAP_USER="you@example.com"
$env:CC_IMAP_AUTH="邮箱IMAP授权码"
python checkin.py
```

Windows 上会真的弹出 Chrome 窗口（headless 会被拦），跑完自动关。

## Cookie 模式（仅本地应急）

用浏览器现成的会话 Cookie 直接签到，跳过登录和验证码。只在你自己的电脑 / 国内网络下有效，
GitHub 的 IP 会被踢回登录页。

```powershell
$env:CC_COOKIE="_ccid=...; email=...; expire_in=...; ip=...; key=...; PHPSESSID=...; uid=..."
python checkin.py
```

取法：F12 → Application → Cookies → `https://www.cordc.net`，把 `_ccid` / `email` /
`expire_in` / `ip` / `key` / `PHPSESSID` / `uid` 拼成 `名字=值; 名字=值`。

注意 `key` 等价于登录凭证；改密码后这组 Cookie 全部失效。

## 目录

| 文件 | 说明 |
| --- | --- |
| `checkin.py` | 主脚本：浏览器登录 / Cookie 模式 / IMAP 收码 / 签到 |
| `.github/workflows/cordcloud.yml` | 每天定时 + 手动触发 |
| `main.py`、`app/`、`action.yml`、`Dockerfile` | **上游残留**，本仓库已不再调用，可忽略 |

## 排查

| 日志 | 含义 |
| --- | --- |
| `登录失败：邮箱或密码错误` | 密码错了，或改密码后没更新 `CC_PASSWD` |
| `登录失败次数过多，账户已被锁定` | 密码错误次数太多导致临时锁定，等十几分钟再跑；先确认 `CC_PASSWD` 是最新密码 |
| `人机验证超时` | 被判定成自动化浏览器，或验证服务连不上；确认 `headless=False` 且 Linux 用了 `xvfb-run` |
| `IMAP 读取失败` | 授权码失效 / 没开 IMAP / 邮箱要求重新授权 |
| `等邮件验证码超时` | 邮件没到，或发件人不含 cordcloud / cordc。脚本会扫**所有文件夹**（含垃圾箱），看日志里「邮箱文件夹」「收到邮件」两行定位 |
| `Cookie 无效，被重定向到登录页` | Cookie 过期，或当前 IP 不被认（GitHub IP 必然如此） |
| `签到返回：{"ret":0,...已经签到}` | 今天已经签过了，不是失败 |
| `签到返回：{"ret":1,...}` | 正常签到成功 |

## 维护笔记

站点改动比较勤，留几条结论省得下次重新踩：

- 人机验证是 Cap（hashwx wasm PoW），它内置自动化检测：Playwright 无论有无头都会
  在 `/redeem` 被 403；`patchright` + 真实 Chrome + 有头（Linux 用 `xvfb-run`）才能过
- 站点在 Cloudflare 后面，`requests` / `curl` 带正确 Cookie 也会被 302 到登录页，
  必须用真实浏览器
- 会话与 IP/地区绑定：本机 Cookie 能签到，同样的 Cookie 拿到 GitHub runner 上就被踢
- 「新设备验证」每次运行都会触发（Chrome 是全新 profile），所以在 Actions 上必然要收邮件码
- 签到接口：`POST /user/checkin`，`ret:1` 成功，`ret:0` 且 msg 含"已经签到"也算成功
- 流量数值在 `/user` 页的 `<span class="user-badge ...">` 里（旧版是 `<code>`，已改）
- 密码错误会被计入失败次数，连续几次会临时锁定账号，所以脚本遇到
  `邮箱或密码错误` 会**立即停止**，不会再去试其它备用域名
- QQ 邮箱里可能设置了自动归档规则，把 CordCloud 的验证码邮件移到自定义文件夹
  （实测归档到了 `其他文件夹/cordCloud`），所以收码逻辑必须扫全部文件夹，只扫 INBOX 会一直超时
- 等验证码超时也是换域名解决不了的，脚本会直接停止，不再把 5 个域名挨个试一遍

## 参考

- `ANIIAN91/cordcloud-checkin`：同样思路（Patchright + Chrome + Xvfb），可对照排查
- 上游 `yanglbme/cordcloud-action`：纯 requests 版本，已失效
