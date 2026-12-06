# CordCloud 自动签到

GitHub Actions 每天登录 CordCloud 并签到，拿到当天流量。

## 这个站点现在的登录有多难

CordCloud 的登录接口现在要求：

| 字段 | 来源 |
| --- | --- |
| `csrf_token` | 登录页 HTML 里的隐藏字段，和 `PHPSESSID` 绑定 |
| `cap_token` | 人机验证（Cap，hashwx PoW）算出来的令牌 |
| `device_fingerprint` | FingerprintJS 生成的设备指纹 |

而且登录后还会撞上站点级的「新设备验证」：

```json
{"ret":2,"need_device_2fa":true,"methods":{"email":true},"msg":"检测到陌生设备，需要进行二步验证"}
```

注意这**不是**账号里的「两步验证」设置（那个是"未开启"），而是站点强制策略，
用户端没有开关可以关掉，只能给邮箱发验证码。

各方案实测结果：

| 方式 | 结果 |
| --- | --- |
| `requests` 直接发 | `CSRF Token 验证失败` |
| Playwright（headless） | `/redeem` 403 `Instrumentation blocked (automated_browser)` |
| Playwright（真有头浏览器） | 同样 403 |
| Patchright + 真实 Chrome + **有头** | ✅ 人机验证通过 |
| 复用浏览器 Cookie（本机） | ✅ 能签到 |
| 复用浏览器 Cookie（GitHub IP） | ❌ 会话绑定 IP，被踢回登录页 |
| 完整登录 + IMAP 读邮箱验证码（GitHub IP） | ✅ 已跑通 |

所以 Actions 上走的是最后一条：**Patchright + Chrome（xvfb 虚拟屏幕）+ 自动收邮件验证码**。

## 工作流

```
打开登录页 → 人机验证(cap) 通过 → 提交账号密码
→ 站点要求「新设备验证」→ 连 IMAP 取验证码邮件
→ 提交验证码 → 进入 /user → POST /user/checkin
```

## Secrets

Settings → Secrets and variables → Actions → New repository secret：

| Name | Value |
| --- | --- |
| `CC_EMAIL` | CordCloud 登录邮箱 |
| `CC_PASSWD` | CordCloud 登录密码 |
| `CC_IMAP_USER` | 收验证码的邮箱（QQ 邮箱填完整地址） |
| `CC_IMAP_AUTH` | QQ 邮箱的 **IMAP 授权码**（不是 QQ 密码） |

QQ 邮箱开 IMAP：设置 → 账户 → POP3/IMAP/SMTP 服务 → 开启 IMAP → 生成授权码。

可选：

- Variables 里加 `CC_HOST`（例如 `www.cordc.net`），脚本就只用这个域名
- 如果以后改用验证器 TOTP，再加 `CC_SECRET`（脚本优先用 TOTP，省掉每天那封邮件）

## 定时

`.github/workflows/cordcloud.yml`：每天 UTC 00:17（北京时间 08:17），也支持手动
`workflow_dispatch`。GitHub 的定时任务常有几分钟到半小时延迟，属正常。

每次运行站点都会发一封「登录验证码」邮件，一天一封。

## 本地跑

```powershell
pip install patchright pyotp
$env:CC_EMAIL="you@example.com"
$env:CC_PASSWD="***"
$env:CC_IMAP_USER="you@example.com"
$env:CC_IMAP_AUTH="QQ邮箱IMAP授权码"
python checkin.py
```

Windows 上会真的弹出 Chrome 窗口（headless 会被拦），跑完自动关。

也可以改用 Cookie 模式（只适合本地/国内 IP，GitHub IP 会被踢）：

```powershell
$env:CC_COOKIE="_ccid=...; email=...; expire_in=...; ip=...; key=...; PHPSESSID=...; uid=..."
python checkin.py
```

## 排查

| 日志 | 含义 |
| --- | --- |
| `人机验证超时` | 被判定成自动化浏览器，或验证服务连不上；确认 `headless=False` 且 Linux 用了 `xvfb-run` |
| `登录失败：邮箱或密码错误` | 账号密码不对 |
| `IMAP 读取失败` | 授权码失效 / 没开 IMAP / QQ 邮箱要求重新授权 |
| `等邮件验证码超时` | 邮件没到，或发件人不含 cordcloud/cordc，看日志里的「收到邮件」那行 |
| `Cookie 无效，被重定向到登录页` | Cookie 过期，或当前 IP 不被认（GitHub IP 必然如此） |
| `签到返回：{"ret":0,...已经签到}` | 今天已经签过了，不是失败 |

## 参考

`ANIIAN91/cordcloud-checkin` 用的是同一套思路（Patchright + Chrome + Xvfb），
可以对照排查。
