# CordCloud 自动签到（Patchright + 真实 Chrome）

## 为什么 `yanglbme/cordcloud-action` 跑不起来

CordCloud 的登录接口现在要求：

| 字段 | 来源 |
| --- | --- |
| `csrf_token` | 登录页 HTML 里的隐藏字段，和 `PHPSESSID` 绑定 |
| `cap_token` | 人机验证（Cap，hashwx PoW）算出来的令牌 |
| `device_fingerprint` | 页面 JS 生成的设备指纹 |

老的 Action 只发了 `email` / `passwd` / `code`，实测返回：

```
{"ret":0,"msg":"CSRF Token 验证失败, 请尝试刷新页面或更换浏览器"}
```

补上 csrf 但不带 cap_token，返回：

```
{"ret":0,"msg":"系统无法接受您的验证结果，请刷新页面后重试。"}
```

而且这个 Cap 验证带反自动化检测（实测）：

| 方式 | 结果 |
| --- | --- |
| requests | CSRF 失败 |
| Playwright（headless） | `/redeem` 返回 403，`Instrumentation blocked (automated_browser)` |
| Playwright（真有头 Edge） | 同样 403 |
| Patchright + 真实 Chrome + **有头** | ✅ 通过，拿到 cap token，走到真正的账号校验 |

所以：**必须用"像真人"的浏览器**，headless 一律被拦。GitHub Actions 上没有显示器，
就用 `xvfb-run` 造一块虚拟屏幕，让 Chrome 以有头模式跑。

## 文件

- `checkin.py`：登录 + 签到
- `.github/workflows/cordcloud.yml`：每天定时 + 手动触发

之前那个 `yanglbme/cordcloud-action` 的 workflow（`.github/workflows/cordcloud.yml` 里
只要 `uses: yanglbme/cordcloud-action@main`）直接覆盖或删掉即可。

## 卡点：站点强制的「新设备邮箱验证」

登录返回：

```
{"ret":2,"need_device_2fa":true,"methods":{"email":true},"msg":"检测到陌生设备，需要进行二步验证"}
```

注意这**不是**账号里的「两步验证」设置（那个是"未开启"），而是站点级的安全策略：
新设备/新 IP 登录时，强制用邮箱验证码确认，用户端没有开关可以关掉。

GitHub Actions 每次都是全新设备 + 新 IP，所以纯密码登录这条路走不通。

## 解决：用 Cookie 模式（推荐）

会话 Cookie 复用后完全跳过登录和验证码，每天只发一个 `/user/checkin`。

1. 浏览器登录 CordCloud 后按 F12 → Console，输入：

   ```js
   document.cookie
   ```

2. 复制其中 `PHPSESSID=...` 这一段（`PHPSESSID` 不是 HttpOnly，能直接看到）

3. 仓库 Settings → Secrets and variables → Actions → New repository secret：

   | Name | Value |
   | --- | --- |
   | `CC_COOKIE` | `PHPSESSID=你复制的值` |

4. Actions → `CordCloud` → `Run workflow`。

会话在站点的「会话管理」里能存活很久（实测一个月前的会话还在活跃），而且每天签到会刷新
"最后活跃"，理论上能一直用下去；哪天日志出现 `Cookie 已失效`，重新贴一次即可。

`CC_EMAIL` / `CC_PASSWD` 可以留着（Cookie 失效时脚本会退回到浏览器登录，但会撞上邮箱验证），
也可以删掉。

## 备选：浏览器登录模式

不带 `CC_COOKIE` 时走 patchright + 真实 Chrome 有头登录。这条路能过人机验证，
但会被「新设备邮箱验证」拦住，除非账号改成验证器 TOTP（脚本已支持 `CC_SECRET`）。

## 文件

- `checkin.py`：Cookie 模式 / 浏览器模式
- `.github/workflows/cordcloud.yml`：每天定时 + 手动触发

## 本地跑

```powershell
pip install patchright pyotp requests
$env:CC_COOKIE="PHPSESSID=xxx"     # Cookie 模式
# 或
$env:CC_EMAIL="you@example.com"; $env:CC_PASSWD="***"   # 浏览器模式
python checkin.py
```

浏览器模式会真的弹出 Chrome 窗口（headless 会被拦），跑完自动关。

## 排查

| 日志 | 含义 |
| --- | --- |
| `Cookie 已失效，被重定向到登录页` | 重新从浏览器复制 `PHPSESSID` |
| `人机验证超时` | 被判定成自动化浏览器，或验证服务连不上；确认 `headless=False` 且 Linux 用了 `xvfb-run` |
| `登录失败：邮箱或密码错误` | 账号密码不对 |
| `需要设备二次验证，可用方式：['email']` | 撞上新设备邮箱验证，改用 Cookie 模式 |
| `签到接口没有返回 JSON` | 页面结构变了，或被风控 |

## 更省事的备选

`ANIIAN91/cordcloud-checkin` 用的是同一套思路（Patchright + Chrome + Xvfb），
Fork 后填 Secrets 即可，作者贴过一次成功的云端运行记录。站点改版后如果本仓库失效，
可以先去看那个仓库有没有更新。
