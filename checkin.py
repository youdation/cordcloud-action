"""CordCloud 自动签到（Patchright + 真实 Chrome）

背景：CordCloud 登录接口现在是  csrf_token + 人机验证(cap) + device_fingerprint。
- 纯 requests 会返回 "CSRF Token 验证失败"
- 普通 Playwright（含 headless）会被人机验证服务识别为自动化，
  /redeem 返回 403，日志里能看到 "Instrumentation blocked (automated_browser)"
- 实测可用组合：patchright + channel="chrome" + headless=False
  （Linux 上用 xvfb-run 提供虚拟屏幕）

环境变量：
  CC_EMAIL   邮箱
  CC_PASSWD  密码
  CC_HOST    可选，默认依次尝试下面 HOSTS 里的域名
"""

import json
import os
import re
import sys
import tempfile
import time

from patchright.sync_api import sync_playwright

HOSTS = ["cordc.net", "cordcloud.us", "cordcloud.one", "cordcloud.biz"]
EMAIL = os.environ.get("CC_EMAIL", "").strip()
PASSWD = os.environ.get("CC_PASSWD", "").strip()
SECRET = os.environ.get("CC_SECRET", "").strip().replace(" ", "")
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
    html = page.content()
    for label in ("今日已用", "过去已用", "剩余流量"):
        m = re.search(label + r"</span>.*?<code[^>]*>(.*?)</code>", html, re.S)
        if m:
            log(f"{label}：{m.group(1).strip()}")


def run(host: str) -> bool:
    log(f"=== 使用域名 {host} ===")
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
    if not EMAIL or not PASSWD:
        log("缺少 CC_EMAIL / CC_PASSWD")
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
