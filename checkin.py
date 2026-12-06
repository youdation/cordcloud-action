"""CordCloud 自动签到

两种模式：
1) Cookie 模式（CC_COOKIE）：直接拿浏览器里的 PHPSESSID 发 /user/checkin，
   完全跳过登录和验证码，最省事。会话过期后重新贴一次即可。
2) 浏览器模式（CC_EMAIL + CC_PASSWD）：patchright + 真实 Chrome 有头登录。
   背景：登录接口要 csrf_token + 人机验证(cap) + device_fingerprint
   - 纯 requests 会返回 "CSRF Token 验证失败"
   - 普通 Playwright（含 headless）会被人机验证服务识别为自动化，
     /redeem 返回 403 "Instrumentation blocked (automated_browser)"
   - 新设备还会触发邮箱验证码二次验证（站点强制，账号里没有开关）

环境变量：
  CC_COOKIE  可选，形如 PHPSESSID=xxxx
  CC_EMAIL   邮箱
  CC_PASSWD  密码
  CC_SECRET  可选，验证器 TOTP 密钥（accounts 用 ga 时）
  CC_HOST    可选，默认依次尝试下面 HOSTS 里的域名
"""

import json
import os
import re
import sys
import tempfile
import time

from patchright.sync_api import sync_playwright

HOSTS = ["www.cordc.net", "cordc.net", "cordcloud.us", "cordcloud.one", "cordcloud.biz"]
EMAIL = os.environ.get("CC_EMAIL", "").strip()
PASSWD = os.environ.get("CC_PASSWD", "").strip()
SECRET = os.environ.get("CC_SECRET", "").strip().replace(" ", "")
COOKIE = os.environ.get("CC_COOKIE", "").strip()
HOST_ENV = (os.environ.get("CC_HOST") or "").strip().strip("/")


try:  # Windows 控制台默认不是 UTF-8，避免中文日志乱码
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def log(msg: str) -> None:
    print(msg, flush=True)


def wait_ready(page, timeout: float = 120) -> dict:
    """等 cap-widget 自己算完 PoW，同时拿 csrf / 指纹。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = page.evaluate(
            """() => ({
                cap: document.querySelector('cap-widget')?.tokenValue || '',
                csrf: document.querySelector('input[name=csrf_token]')?.value || '',
                fp: typeof deviceFingerprint !== 'undefined' ? deviceFingerprint : '',
                ua: navigator.userAgent
            })""",
            isolated_context=False,
        )
        if data["cap"] and data["csrf"]:
            return data
        page.wait_for_timeout(500)
    raise RuntimeError("人机验证超时：120 秒内没拿到 cap token（多半被判定成自动化浏览器）")


def login(page, host: str) -> dict:
    page.goto(f"https://{host}/auth/login", wait_until="domcontentloaded", timeout=90_000)
    log(f"打开登录页：{page.url}")
    info = wait_ready(page)
    log(f"人机验证通过（token {len(info['cap'])} 字符）")

    page.fill("#email", EMAIL)
    page.fill("#passwd", PASSWD)

    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.rstrip("/").endswith("/auth/login"),
        timeout=60_000,
    ) as resp_info:
        page.click("#login")
    resp = resp_info.value
    try:
        return resp.json()
    except Exception:  # noqa: BLE001
        raise RuntimeError(f"登录接口没有返回 JSON（HTTP {resp.status}）")


def device_2fa(page, host: str, result: dict) -> dict:
    """登录返回 ret=2 时，用验证器 TOTP 过设备二次验证。"""
    methods = result.get("methods") or {}
    supported = [k for k, v in methods.items() if v]
    log(f"需要设备二次验证，可用方式：{supported or '未知'}")
    if not SECRET:
        hint = "CC_SECRET（验证器 TOTP 密钥）"
        raise RuntimeError(f"账号开启了二次验证，需要设置 {hint}")
    if methods and not methods.get("ga"):
        raise RuntimeError("账号没有开启验证器(ga)二次验证，只能用邮箱验证码，无法无人值守")

    import pyotp

    token = str(result.get("token") or "").strip()
    url = str(result.get("redirect") or "").strip() or f"/auth/login/2fa?token={token}"
    if not url.startswith("http"):
        url = f"https://{host}{url}"

    page.goto(url, wait_until="domcontentloaded", timeout=90_000)
    if "验证会话已过期或无效" in page.content():
        raise RuntimeError("二次验证会话已过期")

    body = page.evaluate(
        """async ({code}) => {
            const data = new URLSearchParams();
            document.querySelectorAll('input[name]').forEach(i => data.set(i.name, i.value));
            data.set('code', code);
            data.set('method', 'ga');
            data.set('trust_device', '1');
            const r = await fetch('/auth/login/2fa/verify', {
                method: 'POST',
                headers: {
                    'X-Requested-With': 'XMLHttpRequest',
                    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'
                },
                body: data.toString(),
                credentials: 'same-origin'
            });
            return await r.text();
        }""",
        {"code": pyotp.TOTP(SECRET).now()},
    )
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError(f"二次验证接口没有返回 JSON：{body[:200]}")
    log(f"二次验证结果：{data.get('msg')}")
    return data


def checkin(page, host: str) -> None:
    page.goto(f"https://{host}/user", wait_until="domcontentloaded", timeout=90_000)
    if "/auth/login" in page.url:
        raise RuntimeError("登录没有生效，被重定向回登录页")

    body = page.evaluate(
        """async () => {
            const r = await fetch('/user/checkin', {
                method: 'POST',
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
                credentials: 'same-origin'
            });
            return await r.text();
        }"""
    )
    log(f"签到返回：{body}")

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError("签到接口没有返回 JSON，页面结构可能变了")

    msg = str(data.get("msg", ""))
    if data.get("ret") != 1 and "已经签到" not in msg and "已签到" not in msg:
        raise RuntimeError(f"签到失败：{msg}")

    page.wait_for_timeout(1500)
    print_traffic(page.content())


def print_traffic(html: str) -> None:
    for label in ("今日已用", "过去已用", "剩余流量"):
        m = re.search(label + r"</span>.*?<code[^>]*>(.*?)</code>", html, re.S)
        if m:
            log(f"{label}：{m.group(1).strip()}")


def cookie_checkin(host: str) -> bool:
    """直接用浏览器里的会话 Cookie 签到，跳过登录和人机验证。"""
    import requests

    pairs = []
    if "=" not in COOKIE:
        # 只粘了值也行，默认当 PHPSESSID
        pairs.append(("PHPSESSID", COOKIE))
    else:
        for part in COOKIE.split(";"):
            name, _, value = part.strip().partition("=")
            if name:
                pairs.append((name.strip(), value.strip()))

    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
        }
    )
    for name, value in pairs:
        s.cookies.set(name, value)

    log(f"Cookie 项：{[name for name, _ in pairs]}")
    log(f"PHPSESSID 长度：{len(dict(pairs).get('PHPSESSID', ''))}")

    page = s.get(f"https://{host}/user", timeout=20)
    try:
        set_cookies = [c.split("=")[0] for c in page.raw.headers.getlist("Set-Cookie")]
    except Exception:  # noqa: BLE001
        set_cookies = []
    log(f"GET /user -> HTTP {page.status_code}  {page.url}")
    if set_cookies:
        log(f"服务端下发的 Set-Cookie：{set_cookies}")
    if "/auth/login" in page.url or 'id="login-form"' in page.text:
        log(f"{host}：登录态无效（被重定向到登录页）")
        return False

    resp = s.post(f"https://{host}/user/checkin", timeout=30, headers={"Referer": f"https://{host}/user"})
    body = resp.text
    log(f"签到返回：{body[:300]}")
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise RuntimeError("Cookie 模式下签到接口没有返回 JSON")
    msg = str(data.get("msg", ""))
    if data.get("ret") != 1 and "已经签到" not in msg and "已签到" not in msg:
        raise RuntimeError(f"签到失败：{msg}")
    print_traffic(s.get(f"https://{host}/user", timeout=20).text)
    return True


def run(host: str) -> bool:
    log(f"=== 使用域名 {host} ===")
    if COOKIE:
        return cookie_checkin(host)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=tempfile.mkdtemp(prefix="cc-profile-"),
            channel="chrome",   # 用本机 / runner 上的真实 Chrome
            headless=False,     # 关键：headless 会被人机验证拦掉，Linux 上靠 xvfb-run
            no_viewport=True,
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            data = login(page, host)
            log(f"登录结果：{data.get('msg')}")
            if data.get("ret") == 2 and data.get("need_device_2fa"):
                data = device_2fa(page, host, data)
                if data.get("ret") != 1:
                    return False
            elif data.get("ret") != 1:
                return False
            checkin(page, host)
            return True
        finally:
            ctx.close()


def main() -> int:
    if not COOKIE and (not EMAIL or not PASSWD):
        log("缺少 CC_COOKIE，或 CC_EMAIL + CC_PASSWD")
        return 1
    hosts = [HOST_ENV] if HOST_ENV else HOSTS
    errors = []
    for host in hosts:
        try:
            if run(host):
                return 0
        except Exception as e:  # noqa: BLE001
            log(f"域名 {host} 失败：{e}")
            errors.append(f"{host}: {e}")
    log("全部失败：" + " | ".join(errors))
    return 1


if __name__ == "__main__":
    sys.exit(main())
