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

## 关键前提：关掉「新设备登录验证」

实测这个账号登录时返回：

```
{"ret":2,"need_device_2fa":true,"methods":{"email":true},"msg":"检测到陌生设备，需要进行二步验证"}
```

也就是账号开的是**邮箱验证码**的新设备验证（不是验证器 TOTP）。
GitHub Actions 每次都是全新设备 + 新 IP，等于每天都要一次邮箱验证码，自动化没法跑。

**所以先去站内关掉它**：登录 CordCloud → 用户中心 → 设置 / 安全设置 →
关闭「新设备登录验证 / 登录保护」这类选项。关掉后登录直接返回 `ret:1`，脚本就能正常签到。

脚本里保留了 `ret=2` 的分支：如果以后又打开，日志会打印 `需要设备二次验证，可用方式：['email']`
并明确失败，不会静默跳过。

## 用法

1. 把这两个文件放进你 fork 的仓库（覆盖同名文件）：
   - `checkin.py`
   - `.github/workflows/cordcloud.yml`

2. Settings → Secrets and variables → Actions → New repository secret：

   | Name | Value |
   | --- | --- |
   | `CC_EMAIL` | CordCloud 登录邮箱 |
   | `CC_PASSWD` | CordCloud 登录密码 |

   可选：在 **Variables** 里加 `CC_HOST`（例如 `cordc.net`），脚本就只用这个域名；
   如果以后用验证器 TOTP，再加 `CC_SECRET`。

3. Actions → 左边点 **CordCloud** → `Run workflow` 手动跑一次。

4. 成功之后就不管了，每天 UTC 00:17（北京时间 08:17）自动跑。

## 本地跑

```powershell
pip install patchright pyotp
$env:CC_EMAIL="you@example.com"
$env:CC_PASSWD="***"
python checkin.py
```

本地会真的弹出 Chrome 窗口（headless 会被拦），跑完自动关。

## 排查

| 日志 | 含义 |
| --- | --- |
| `人机验证超时` | 被判定成自动化浏览器，或验证服务连不上；确认 `headless=False` 且 Linux 用了 `xvfb-run` |
| `登录失败：邮箱或密码错误` | 账号密码不对 |
| `需要设备二次验证，可用方式：['email']` | 站内「新设备登录验证」还开着，按上面那节关掉 |
| `签到接口没有返回 JSON` | 页面结构变了，或被风控 |

## 更省事的备选

`ANIIAN91/cordcloud-checkin` 用的是同一套思路（Patchright + Chrome + Xvfb），
Fork 后填 Secrets 即可，作者贴过一次成功的云端运行记录。站点改版后如果本仓库失效，
可以先去看那个仓库有没有更新。
