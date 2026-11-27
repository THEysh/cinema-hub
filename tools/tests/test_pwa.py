"""PWA 三件套的回归测试（静态检查为主，finder 在线时再做一次真请求）。

跑法：  python tools/tests/test_pwa.py

为什么需要这些断言：
  1. PWA 装不上/装上后效果不对，几乎全是「少了一行 meta」这种低级原因，
     而它在桌面上完全看不出来（桌面浏览器不读 apple-mobile-web-app-*）。
  2. Service Worker 一旦把 HTML 或 /api/* 缓存住，就会变成「改了前端不生效」，
     这个项目已经为这件事专门做了 /api/uiver 版本戳，不能被 SW 抵消掉。
  3. iOS 的 apple-touch-icon 必须是 PNG 且 180×180 —— 给 SVG 它直接不显示图标。

finder 不在线时（比如 CI 只有源码）后两组测试自动跳过，不算失败。
"""

import json
import os
import re
import socket
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)

ok = 0
fail = 0
skip = 0


def check(cond, name, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  \u2713 %s" % name)
    else:
        fail += 1
        print("  \u2717 %s" % name)
        if detail:
            for line in str(detail).splitlines():
                print("      " + line)


def note(name):
    global skip
    skip += 1
    print("  - %s（跳过）" % name)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def env_map():
    out = {}
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return out
    for line in read(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def http_get(port, path, timeout=20):
    url = "http://127.0.0.1:%d%s" % (port, path)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers=_auth_headers(port))
    with op.open(req, timeout=timeout) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()


_AUTH_CACHE = {}


def _auth_headers(port=None):
    """鉴权头：用 .env 的 FINDER_USER / FINDER_PASS 登录，换成 Cookie。

    ★ 登录方式只有账户密码（2026-11-11 砍掉了令牌兼容），所以这里只需要 POST /login。
    两个都没配时返回空 —— 测试会因为 401 变红，提醒「开了鉴权但没给凭据」。
    """
    if port is None:
        return {}
    if port in _AUTH_CACHE:
        return _AUTH_CACHE[port]
    env = env_map()
    user, pw = env.get("FINDER_USER", ""), env.get("FINDER_PASS", "")
    if not (user and pw):
        return {}
    body = urllib.parse.urlencode({"user": user, "pass": pw}).encode()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        op.open(urllib.request.Request(
            "http://127.0.0.1:%d/login" % port, data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=10)
        return {}
    except urllib.error.HTTPError as exc:
        set_cookie = exc.headers.get("Set-Cookie", "") if exc.code == 302 else ""
    except Exception:                       # noqa: BLE001
        return {}
    cookie = set_cookie.split(";")[0].strip()
    hdrs = {"Cookie": cookie} if cookie.startswith("mpj_token=") else {}
    _AUTH_CACHE[port] = hdrs
    return hdrs


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None



def port_open(port):
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def main():
    html = read(os.path.join(TOOLS, "web-dist", "index.html"))
    css = read(os.path.join(ROOT, "web", "src", "index.css"))
    main_ts = read(os.path.join(ROOT, "web", "src", "main.tsx"))

    print("[1] web-dist/index.html 的 PWA 头部")
    for meta in ("theme-color",
                 "apple-mobile-web-app-capable",
                 "mobile-web-app-capable",
                 "apple-mobile-web-app-status-bar-style",
                 "apple-mobile-web-app-title"):
        check('name="%s"' % meta in html, 'meta %s' % meta)
    check('rel="manifest"' in html, "link manifest")
    check('rel="apple-touch-icon"' in html, "link apple-touch-icon")
    check("viewport-fit=cover" in html,
          "viewport 带 viewport-fit=cover（否则 iOS 全屏会有白边）")
    check("env(safe-area-inset-top" in css, "CSS 用了 safe-area-inset-top")
    check("env(safe-area-inset-bottom" in css, "CSS 用了 safe-area-inset-bottom")
    check("serviceWorker" in main_ts, "入口注册了 service worker")

    print("\n[2] sw.js 不能碰 HTML 与接口")
    sw_path = os.path.join(TOOLS, "sw.js")
    check(os.path.exists(sw_path), "tools/sw.js 存在")
    if os.path.exists(sw_path):
        sw = read(sw_path)
        shell = re.search(r"const SHELL = \[(.*?)\];", sw, re.S)
        check(shell is not None, "能解析出 SHELL 清单")
        if shell:
            items = re.findall(r"'([^']+)'", shell.group(1))
            check(bool(items), "SHELL 非空（%d 项）" % len(items))
            bad = [i for i in items if i in ("/", "/index.html")
                   or i.startswith("/api")]
            check(not bad, "SHELL 里没有 HTML / 接口", "\n".join(bad))
            check("/manifest.webmanifest" in items, "SHELL 含 manifest")
            check("/icon-192.png" in items and "/icon-512.png" in items,
                  "SHELL 含两张主图标")
        check("caches.match(req).then((hit) => hit || fetch(req))" in sw,
              "缓存未命中时回落到网络")
        check("skipWaiting" in sw, "install 里 skipWaiting（改完立刻生效）")
        check("'/'" not in sw.replace("'/' ", "") or "pathname === '/'" not in sw,
              "没有把站点根当作缓存键")

    print("\n[3] server.py 的 manifest / 图标实现")
    srv = read(os.path.join(TOOLS, "server.py"))
    check("def icon_png(" in srv, "icon_png()")
    check("def manifest_json(" in srv, "manifest_json()")
    for route in ("/manifest.webmanifest", "/icon-192.png", "/icon-512.png",
                  "/icon-maskable-512.png", "/apple-touch-icon.png", "/sw.js"):
        check('"%s"' % route in srv, "路由 %s" % route)
    check("import zlib" in srv and "import struct" in srv,
          "用 zlib+struct 手写 PNG（不依赖 Pillow）")
    check("#090B10" in srv and "#090B10" in html,
          "theme_color/background_color 与页面背景同为 #090B10")

    print("\n[4] 真请求（finder 在线时才跑）")
    port = int(env_map().get("FINDER_PORT") or 8899)
    if not port_open(port):
        note("finder 未在 127.0.0.1:%d 监听，跳过真请求" % port)
    else:
        try:
            st, ct, body = http_get(port, "/manifest.webmanifest")
            check(st == 200, "manifest 200")
            check("manifest+json" in ct, "manifest Content-Type", ct)
            mf = json.loads(body.decode("utf-8"))
            check(mf.get("name") == "找片助手", "name = 找片助手", mf.get("name"))
            check(mf.get("display") == "standalone", "display = standalone")
            check(mf.get("start_url", "").startswith("/"), "start_url 以 / 开头")
            check(mf.get("scope") == "/", "scope = /")
            check(mf.get("theme_color") == "#090B10", "theme_color 与页面同色")
            icons = mf.get("icons") or []
            purposes = {i.get("purpose") for i in icons}
            check("maskable" in purposes, "有 maskable 图标（Android 自适应）")
            sizes = {i.get("sizes") for i in icons}
            check({"192x192", "512x512"} <= sizes, "192 与 512 都在", str(sizes))
        except Exception as exc:  # noqa: BLE001
            check(False, "manifest 拉取失败", "%s: %s" % (type(exc).__name__, exc))

        for path, want, maskable in (("/icon-192.png", 192, False),
                                     ("/icon-512.png", 512, False),
                                     ("/icon-maskable-512.png", 512, True),
                                     ("/apple-touch-icon.png", 180, False)):
            try:
                st, ct, body = http_get(port, path)
                check(st == 200 and body[:8] == b"\x89PNG\r\n\x1a\n",
                      "%s 是合法 PNG（%d 字节）" % (path, len(body)))
                check("image/png" in ct, "%s Content-Type" % path, ct)
                w, h = struct.unpack(">II", body[16:24])
                check(w == want and h == want,
                      "%s 尺寸 %dx%d" % (path, w, h))
            except Exception as exc:  # noqa: BLE001
                check(False, "%s 拉取失败" % path,
                      "%s: %s" % (type(exc).__name__, exc))

        try:
            st, ct, body = http_get(port, "/sw.js")
            check(st == 200 and b"addEventListener" in body, "sw.js 可访问")
            check("javascript" in ct, "sw.js Content-Type", ct)
        except Exception as exc:  # noqa: BLE001
            check(False, "sw.js 拉取失败", "%s: %s" % (type(exc).__name__, exc))

    print("\n[5] 边下边播播放页窄屏护栏")
    pcss = read(os.path.join(TOOLS, "static", "player.css"))
    check("@media (max-width:560px)" in pcss and ".vol{display:none}" in pcss,
          "播放页窄屏：藏掉没用的音量条、放大控件")
    check("aspect-ratio:16/9" in pcss,
          "播放页窄屏按 16:9 贴合")

    print("\n%s（通过 %d，失败 %d，跳过 %d）"
          % ("全部通过" if not fail else "有失败项", ok, fail, skip))
    return 1 if fail else 0


if __name__ == "__main__":
    # 导入侧有后台 daemon 线程（TMDB hosts 刷新等），直接 sys.exit 会在解释器
    # finalize 阶段和它抢 stdout 锁而 abort（见 test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
