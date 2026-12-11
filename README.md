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
4. 之后每天会自动尝试签到；GitHub 定时可能延迟，准点 08:00 见「方案 2」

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

`.github/workflows/cordcloud.yml` 里排了 7 个时段，早上优先，后面兜底：

```yaml
schedule:
  - cron: "0 0 * * *"    # 北京 08:00（目标）
  - cron: "30 0 * * *"   # 北京 08:30
  - cron: "0 1 * * *"    # 北京 09:00
  - cron: "47 3 * * *"   # 北京 11:47
  - cron: "0 6 * * *"    # 北京 14:00
  - cron: "0 10 * * *"   # 北京 18:00
  - cron: "0 14 * * *"   # 北京 22:00
workflow_dispatch:        # 支持手动触发
```

GitHub 的 `schedule` **只支持 UTC**，北京时间 08:00 对应 `0 0 * * *`。

### 实测：GitHub 定时并不准时

2026-12-08 ～ 12-10 的实际记录：

| 日期（北京） | GitHub 实际触发 | 结果 |
| --- | --- | --- |
| 12-08 | 00:00 的 cron 没有按时触发 | 09:14 手动补签，+34MB |
| 12-09 | 7 个 cron 全部延迟 9～14 小时，最早 17:08 才跑 | 17:08 签到成功，+435MB，其余跳过 |
| 12-10 | 到 18:18 一个 cron 都没触发 | 18:20 手动补签，+314MB |
| 12-11 | 02:58 / 05:46 两次兜底被 guard 误判跳过（已修复）；08:00 外部定时器未触发 | 12:38 手动 `force` 补签，+249MB |

结论：多排时段只能保证**当天最终会签上**，保证不了 08:00。guard 按
**北京时间**判断今天是否已经成功，晚到的任务会直接跳过，不会重复登录。

需要手动补签时，用 `force` 跳过 guard（Actions 页面勾选 `force` 也一样）：

```bash
gh workflow run cordcloud.yml -f force=true
```

> 如果 08:00 是硬要求，需要方案 2：用外部定时器准点调用 `workflow_dispatch`，
> 见下一节。GitHub 自己的 `schedule` 做不到准点。

## 方案 2：外部定时器（准点 08:00）

GitHub 的 `schedule` 延迟不可控。要让每天 08:00（北京时间）准点触发，可以用
[cron-job.org](https://cron-job.org) 这类外部定时服务，准点调用 GitHub 的
`workflow_dispatch` API。工作流本身不用改。

### 1. 创建只够用的 GitHub Token

1. GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token
2. Repository access 选 **Only select repositories**，只勾 `youdation/cordcloud-action`
3. Permissions → Repository permissions → **Actions: Read and write**（其余不用给）
4. 设置过期时间（例如 1 年），生成后复制 `github_pat_...`

> 这个 Token 只能触发本仓库的 Actions，权限很小；泄露后到同一页面 Revoke 即可。
> 不要把它写进仓库、Issue 或聊天记录。

### 2. 在 cron-job.org 建一个任务

1. 注册并登录，Create cronjob
2. URL：
   `https://api.github.com/repos/youdation/cordcloud-action/actions/workflows/cordcloud.yml/dispatches`
3. Schedule：每天 **08:00**，时区选 **Asia/Shanghai**
4. Request method：**POST**
5. Headers：

   ```
   Accept: application/vnd.github+json
   Authorization: Bearer github_pat_你的token
   X-GitHub-Api-Version: 2022-11-28
   Content-Type: application/json
   ```

6. Body：`{"ref":"main"}`
7. 保存后点 **Test run**，预期返回 `204 No Content`；再到 Actions 页面确认出现一次
   `workflow_dispatch` 运行

> cron-job.org 的调度时区可能是账号级设置。先确认时区是 **Asia/Shanghai**；
> 如果还是 UTC，08:00 会变成北京 16:00。

这样每天 08:00 由 cron-job.org 直接触发，不再依赖 GitHub 的调度队列。原来的
7 个 cron 保留作兜底：早上已经签过的话，guard 会让它们直接跳过。

> 不想把 Token 放在第三方服务？可以用 Cloudflare Worker 的 Cron Trigger +
> Secret，请求同一个 API，原理一样。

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
- GitHub 的 `schedule` 实测延迟 9～14 小时，还会整批丢失（12-10 到傍晚一个都没跑）；
  它只适合做兜底，准点必须用外部定时器调 `workflow_dispatch`（方案 2）
- 算北京时间零点不要写 `TZ=Asia/Shanghai date -u -d 'today 00:00'`：`-u` 会让
  `today` 按 UTC 解析，结果变成 UTC 零点。要先用 `+%s` 取 epoch，再 `date -u -d @...` 转换

## 参考

- `ANIIAN91/cordcloud-checkin`：同样思路（Patchright + Chrome + Xvfb），可对照排查
- 上游 `yanglbme/cordcloud-action`：纯 requests 版本，已失效
