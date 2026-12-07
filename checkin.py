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


class FatalError(RuntimeError):
    """换域名也没用的错误（密码错、账号被锁、收不到验证码），直接停止。"""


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


def fetch_email_code(timeout: int = 240, max_age_seconds: int = 900) -> str:
    """从邮箱里捞 CordCloud 的 6 位验证码（扫全部文件夹，含垃圾箱）。"""
    import email
    import imaplib
    from email.header import decode_header
    from email.utils import parsedate_to_datetime

    host = os.environ.get("CC_IMAP_HOST", "imap.qq.com").strip() or "imap.qq.com"
    user = os.environ.get("CC_IMAP_USER", "").strip()
    password = os.environ.get("CC_IMAP_AUTH", "").strip()
    if not user or not password:
        raise FatalError("需要 CC_IMAP_USER / CC_IMAP_AUTH 才能自动读取邮箱验证码")

    def decode(value) -> str:
        if not value:
            return ""
        parts = decode_header(value)
        out = []
        for text, enc in parts:
            if isinstance(text, bytes):
                out.append(text.decode(enc or "utf-8", "replace"))
            else:
                out.append(text)
        return "".join(out)

    def folder_names(box) -> list:
        names = ["INBOX"]
        try:
            _, raw_list = box.list()
        except Exception as e:  # noqa: BLE001
            log(f"列出邮箱文件夹失败：{e}")
            return names
        for raw in raw_list or []:
            if not raw:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            m = re.search(r'"[^"]*"\s+"([^"]*)"\s*$', line) or re.search(r"\s(\S+)\s*$", line)
            if not m:
                continue
            name = m.group(1)
            if name and name not in names:
                names.append(name)
        return names

    def select(box, name: str):
        target = f'"{name}"' if " " in name else name
        return box.select(target, readonly=True)

    deadline = time.time() + timeout
    seen = set()
    folders = None
    box = None
    last_report = 0.0
    saw_cordcloud = False
    while time.time() < deadline:
        try:
            if box is None:
                box = imaplib.IMAP4_SSL(host, 993, timeout=30)
                box.login(user, password)
                try:
                    box.xatom("ID", '("name" "cc-checkin" "version" "1.0")')
                except Exception:  # noqa: BLE001
                    pass
                if folders is None:
                    folders = folder_names(box)
                    log(f"邮箱文件夹：{folders}")

            for folder in folders:
                try:
                    typ, _ = select(box, folder)
                    if typ != "OK":
                        continue
                    _, data = box.search(None, "ALL")
                    ids = (data[0] or b"").split()[-20:]
                except Exception as e:  # noqa: BLE001
                    log(f"读取文件夹 {folder} 失败：{e}")
                    continue
                for num in reversed(ids):
                    key = (folder, num)
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        _, msg_data = box.fetch(num, "(RFC822)")
                        if not msg_data or not isinstance(msg_data[0], tuple):
                            continue
                        raw = msg_data[0][1]
                        mail = email.message_from_bytes(raw)
                        when = mail.get("Date")
                        subject = decode(mail.get("Subject"))
                        sender = decode(mail.get("From"))
                        text = ""
                        for part in mail.walk():
                            if part.get_content_type() in ("text/plain", "text/html"):
                                payload = part.get_payload(decode=True) or b""
                                charset = part.get_content_charset() or "utf-8"
                                text += payload.decode(charset, "replace")
                        haystack = f"{subject}\n{sender}\n{text}"
                        low = haystack.lower()
                        if "cordcloud" not in low and "cordc" not in low:
                            continue
                        saw_cordcloud = True
                        if when:
                            try:
                                age = time.time() - parsedate_to_datetime(when).timestamp()
                                if age > max_age_seconds:
                                    log(
                                        f"发现 CordCloud 邮件但已过期"
                                        f"（{int(age / 60)} 分钟前）：{subject[:30]}"
                                    )
                                    continue
                            except Exception:  # noqa: BLE001
                                pass
                        codes = re.findall(r"(?<!\d)(\d{6})(?!\d)", f"{subject}\n{text}")
                        if not codes:
                            log(f"发现 CordCloud 邮件但没有 6 位验证码：{subject[:40]}")
                            continue
                        log(f"收到邮件：{subject[:40]} / {sender[:40]} / {folder}")
                        try:
                            box.logout()
                        except Exception:  # noqa: BLE001
                            pass
                        return codes[0]
                    except Exception as e:  # noqa: BLE001
                        log(f"读取邮件失败：{e}")
            box.noop()
        except Exception as e:  # noqa: BLE001
            log(f"IMAP 读取失败（稍后重试）：{e}")
            if box is not None:
                try:
                    box.logout()
                except Exception:  # noqa: BLE001
                    pass
                box = None
        now = time.time()
        if now - last_report >= 30:
            last_report = now
            log(
                f"邮箱检查中：已扫描 {len(seen)} 封，"
                f"{'发现' if saw_cordcloud else '暂未发现'} CordCloud 邮件"
            )
        time.sleep(5)
    raise FatalError(
        f"等邮件验证码超时（{timeout}s）：邮箱里没有新的 CordCloud 验证码邮件，"
        "检查垃圾箱 / QQ 邮箱收信记录 / IMAP 授权码"
    )


def device_2fa(page, host: str, result: dict) -> dict:
    """登录返回 ret=2 时过设备二次验证：优先 TOTP，其次邮箱验证码。"""
    methods = result.get("methods") or {}
    supported = [k for k, v in methods.items() if v]
    log(f"需要设备二次验证，可用方式：{supported or '未知'}")

    use_totp = bool(SECRET) and (not methods or methods.get("ga"))
    use_email = not use_totp and (not methods or methods.get("email"))

    token = str(result.get("token") or "").strip()
    url = str(result.get("redirect") or "").strip() or f"/auth/login/2fa?token={token}"
    if not url.startswith("http"):
        url = f"https://{host}{url}"

    page.goto(url, wait_until="domcontentloaded", timeout=90_000)
    if "验证会话已过期或无效" in page.content():
        raise RuntimeError("二次验证会话已过期")
    try:
        snippet = page.inner_text("body")[:120].replace("\n", " ")
    except Exception:  # noqa: BLE001
        snippet = ""
    log(f"二次验证页：{page.title()} / {snippet}")

    if use_totp:
        import pyotp

        code, method = pyotp.TOTP(SECRET).now(), "ga"
    elif use_email:
        # 页面上可能有「获取验证码」按钮，先点一下确保邮件发出
        for label in ("获取验证码", "发送验证码"):
            try:
                btn = page.get_by_text(label, exact=False).first
                if btn.count():
                    btn.click(timeout=5_000)
                    log(f"已点击「{label}」")
                    break
            except Exception:  # noqa: BLE001
                pass
        code, method = fetch_email_code(), "email"
    else:
        raise RuntimeError(f"不支持的二次验证方式：{supported}")

    body = page.evaluate(
        """async ({code, method}) => {
            const data = new URLSearchParams();
            document.querySelectorAll('input[name]').forEach(i => data.set(i.name, i.value));
            data.set('code', code);
            data.set('method', method);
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
        {"code": code, "method": method},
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
        m = re.search(
            label + r'</span>\s*<span class="user-badge[^"]*"[^>]*>(.*?)</span>', html, re.S
        )
        if m:
            log(f"{label}：{m.group(1).strip()}")


def cookie_checkin(host: str) -> bool:
    """把浏览器里的 Cookies 注入真实 Chrome，再发签到请求。

    注意：不要用 requests 直接发 —— 实测同样的 Cookie 用 requests 会被 302 到
    登录页（Cloudflare 后面的站点对非浏览器请求有额外校验），换成真实浏览器就正常。
    """
    pairs = []
    if "=" not in COOKIE:
        pairs.append(("PHPSESSID", COOKIE))
    else:
        for part in COOKIE.split(";"):
            name, _, value = part.strip().partition("=")
            if name:
                pairs.append((name.strip(), value.strip()))

    log(f"Cookie 项：{[name for name, _ in pairs]}")
    log(f"PHPSESSID 长度：{len(dict(pairs).get('PHPSESSID', ''))}")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=tempfile.mkdtemp(prefix="cc-cookie-"),
            channel="chrome",
            headless=False,   # 同登录：headless 会被 Cloudflare / cap 拦
            no_viewport=True,
        )
        try:
            ctx.add_cookies(
                [{"name": n, "value": v, "domain": host, "path": "/"} for n, v in pairs]
                + [{"name": n, "value": v, "domain": "." + host.split(".", 1)[-1], "path": "/"} for n, v in pairs]
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"https://{host}/user", wait_until="domcontentloaded", timeout=90_000)
            if "/auth/login" in page.url:
                log(f"{host}：Cookie 无效，被重定向到登录页")
                return False
            checkin(page, host)
            return True
        finally:
            ctx.close()


def is_credential_error(msg: str) -> bool:
    return any(k in str(msg) for k in ("密码", "邮箱", "锁定", "次数过多"))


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
            if data.get("ret") != 1 and is_credential_error(data.get("msg", "")):
                # 密码错 / 被锁：再试其它域名只会增加失败次数，直接放弃
                raise FatalError(str(data.get("msg")))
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
        except FatalError as e:
            log(f"停止：{e}")
            return 1
        except Exception as e:  # noqa: BLE001
            log(f"域名 {host} 失败：{e}")
            errors.append(f"{host}: {e}")
    log("全部失败：" + " | ".join(errors))
    return 1


if __name__ == "__main__":
    sys.exit(main())
