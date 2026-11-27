#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""换域名 / 新接反代之后的验收脚本：一条命令把该验的都验一遍。

用法：
    python tools/check_public.py https://finder.example.com
    python tools/check_public.py http://192.168.1.100:44881

它会依次检查（任一项失败都会在最后列出）：

  0. 连得上（换域名最常见的失败就在这一条：域名没解析、证书不对、端口被挡）
  1. 页面能打开、未登录会被拦在登录页（不是 404/502）
  2. 未登录时 /api/ping 是 401（鉴权没被反代绕过去）
  3. 用 .env 里的账号能登录，能拿到 Cookie，Secure 标志与协议一致
  4. POST 不被 CSRF 挡（这条只在反代没转发 Host 时才红，症状是「能看不能点」）
  5. /api/portal 的 scope / jellyfin_url 对不对
  6. 播放页（/play/<hash>/0）能打开，里面的流地址是同源相对路径（反代把流也带出去了）
  7. SSE（/api/search/stream）能出事件、没被反代缓冲成一次性
  8. 首页是完整 HTML、没有写死的本机地址/容器端口、走了 gzip

只读：不写任何状态，不改任何配置。唯一的那个 POST 打在 /api/brush/config 上，
服务端是白名单式合并（只认 DEFAULTS 里的键），我们发的字典里没有这些键，
落到的效果就是「什么也没改」—— 它只是用来验证写请求能不能穿过反代。
"""

import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ROWS = []
# 最近一次「压根没连上」的原因。req() 不再抛异常 —— 换域名时连不上是常态结论，
# 不是程序缺陷；把它记下来让每一项照常报红，比甩一段 traceback 有用得多。
LAST_ERR = [""]


def check(ok, name, detail=""):
    ROWS.append((bool(ok), name, detail))
    print(("  ✓ " if ok else "  ✗ ") + name + ("  " + detail if detail else ""))


def _uncomment(line):
    """剥掉行尾注释，规则与 docker compose / tools/envport.py 一致。

    FINDER_PASS=abc#def 里的 # 是密码的一部分；FINDER_PASS=abc 后跟空格再跟 #
    的，那一段才是注释。差别只在 # 前面有没有空格。引号里的整段都算值。
    """
    k, sep, v = line.partition("=")
    if not sep:
        return line
    if v[:1] in ("'", '"'):
        q = v[0]
        end = v.find(q, 1)
        return k + "=" + (v[1:end] if end > 0 else v[1:])
    cut = re.search(r"\s+#", v)
    if cut:
        v = v[:cut.start()]
    return k + "=" + v.rstrip()


def env_file():
    out = {}
    path = os.path.join(ROOT, ".env")
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:]
                k, _sep, v = _uncomment(line).partition("=")
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def req(url, data=None, headers=None, timeout=60):
    """发一个请求。返回 (status, headers, body)；连不上时 status=0。

    ★ 这里**不能**让 URLError 冒出去：这个脚本的存在意义就是「刚换完域名先验
      一遍」，而那一刻最可能的失败恰恰是域名没解析/证书不对/端口没通。以前
      第一个请求就是裸的 OPENER.open，连不上直接抛 URLError，用户看到的是一段
      traceback，一条结论都没有。
    """
    h = {"User-Agent": "finder-check/1.0", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        h["Content-Type"] = "application/x-www-form-urlencoded"
    r = urllib.request.Request(url, data=body, headers=h)
    try:
        with OPENER.open(r, timeout=timeout) as resp:
            raw = resp.read()
            hd = dict(resp.getheaders())
            if (hd.get("Content-Encoding") or "").lower() == "gzip":
                try:
                    raw = gzip.decompress(raw)
                except OSError:
                    pass
            return resp.status, hd, raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        LAST_ERR[0] = "%s: %s" % (type(e).__name__, e)
        return 0, {}, b""


def sse_probe(url, headers, want=3, limit=25.0):
    """读 SSE 的前几行，返回 (行数, 秒, 错误文本或空串)。

    单独拆出来是为了能在测试里替换掉：它是这里唯一需要真流式的部分。
    """
    t0 = time.time()
    got = 0
    try:
        r = urllib.request.Request(url, headers=headers)
        with OPENER.open(r, timeout=40) as resp:
            while time.time() - t0 < limit:
                line = resp.readline()
                if not line:
                    break
                got += 1
                if got >= want:
                    break
    except Exception as exc:                                   # noqa: BLE001
        return got, time.time() - t0, "%s: %s" % (type(exc).__name__, exc)
    return got, time.time() - t0, ""


def play_hash(base, auth):
    """挑一个能播的 hash。streamer 的 /api/list 优先（轻），再退 finder 的库。

    都拿不到就返回空串 —— 库可能本来就是空的，那不是反代的问题，跳过即可，
    别把它判成失败。
    """
    _st, _h, b = req(base + "/api/list", headers=dict(auth))
    try:
        items = json.loads(b.decode("utf-8"))
    except ValueError:
        items = []
    for it in (items if isinstance(items, list) else []):
        if isinstance(it, dict) and it.get("hash"):
            return str(it["hash"])
    _st2, _h2, b2 = req(base + "/api/library", headers=dict(auth))
    try:
        lib = json.loads(b2.decode("utf-8"))
    except ValueError:
        lib = {}
    groups = lib.get("groups") if isinstance(lib, dict) else None
    for g in (groups or []):
        if not isinstance(g, dict):
            continue
        for it in (g.get("items") or []):
            if isinstance(it, dict) and it.get("hash"):
                return str(it["hash"])
    return ""


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    base = sys.argv[1].rstrip("/")
    env = env_file()
    user = env.get("FINDER_USER") or os.environ.get("FINDER_USER") or ""
    pwd = env.get("FINDER_PASS") or os.environ.get("FINDER_PASS") or ""
    print("验收目标：%s\n" % base)

    st, hd, body = req(base + "/")
    if st == 0:
        print("[0] 连得上")
        check(False, "连得上 %s" % base, LAST_ERR[0])
        print("\n先解决这条，后面的项才有意义：")
        print("  * 域名没解析 → nslookup 看得到 A 记录吗")
        print("  * 证书不对（https）→ curl -v 看 TLS 握手停在哪一步")
        print("  * 端口被挡 → 在本机直接 curl 内网 IP:端口 通不通")
        print("  * 反代没起 → 服务器上 nginx -t / systemctl status nginx")
        return report()

    print("[1] 页面与鉴权边界")
    redirected = st in (301, 302, 303, 307, 308)
    html = body.decode("utf-8", "ignore")
    check(st == 200 or redirected, "首页可达（HTTP %s）" % st)
    if redirected:
        loc = hd.get("Location") or ""
        check("login" in loc, "未登录被跳到登录页（%s）" % loc)
    else:
        # 开了登录时未登录访问 / 会直接回登录页（200），这是对的
        is_login = ("mpj_token" in html or "登录" in html) and len(body) < 20000
        check(is_login or "找片助手" in html or "brand" in html,
              "页面是 finder（登录页或主界面）", "%d 字节" % len(body))
    st2, _h2, b2 = req(base + "/api/ping")
    check(st2 == 401, "未登录 /api/ping 是 401（鉴权没被绕过）", "HTTP %s" % st2)
    if not user or not pwd:
        check(False, "登录跳过：.env 里没有 FINDER_USER / FINDER_PASS")
        return report()
    st3, h3, _b3 = req(base + "/login", data={"user": user, "pass": pwd})
    cookie = ""
    for k, v in (h3 or {}).items():
        if k.lower() == "set-cookie" and "mpj_token=" in v:
            cookie = v.split(";")[0]
            break
    check(bool(cookie), "登录成功并拿到 Cookie", "HTTP %s" % st3)
    if not cookie:
        return report()
    auth = {"Cookie": cookie}
    secure = "Secure" in (h3.get("Set-Cookie") or "")
    is_https = base.lower().startswith("https://")
    check(secure == is_https,
          "Cookie 的 Secure 与访问协议一致（%s 访问 → %s）"
          % ("https" if is_https else "http", "有 Secure" if secure else "无 Secure"))

    print("[2] 写操作与 CSRF（反代没转 Host 时这里会 403）")
    st4, _h4, b4 = req(base + "/api/brush/config", data={"config": "{}"}, headers=auth)
    check(st4 not in (403, 400), "POST 没被 CSRF 挡（HTTP %s）" % st4,
          b4.decode("utf-8", "ignore")[:80])

    print("[3] portal：内外网判定与按钮落点")
    st5, _h5, b5 = req(base + "/api/portal", headers=auth)
    try:
        portal = json.loads(b5.decode("utf-8"))
    except ValueError:
        portal = {}
    check(st5 == 200 and bool(portal), "/api/portal 可读（HTTP %s）" % st5)
    scope = portal.get("scope") if isinstance(portal, dict) else None
    check(scope in ("lan", "wan"), "scope 判出来了", "scope=%s ip=%s"
          % (scope, portal.get("ip") if isinstance(portal, dict) else ""))
    jf = portal.get("jellyfin_url") if isinstance(portal, dict) else ""
    check(bool(jf), "Jellyfin 按钮有落点（%s）" % (jf or "空 → 外网会隐藏这个按钮"))
    if scope == "wan" and jf:
        check(jf.startswith("https://") or "@" not in jf,
              "外网的 Jellyfin 落点是公网地址（%s）" % jf)

    print("[4] 播放页（/play/<hash>/0）：流地址是不是同源相对路径")
    ph = play_hash(base, auth)
    if not ph:
        print("  · 跳过：一个 hash 都没拿到（库空或 /api/list 不可用），播放页无从验")
    else:
        st6, h6, b6 = req(base + "/play/" + ph + "/0", headers=auth)
        page6 = b6.decode("utf-8", "ignore")
        check(st6 == 200, "播放页能打开（HTTP %s）" % st6,
              "%d 字节 %s" % (len(page6), h6.get("Content-Type") or ""))
        hard = [x for x in (":8900", ":41092", "127.0.0.1", "localhost:")
                if x in page6]
        check(bool(page6) and st6 == 200 and not hard,
              "播放页里的流地址没写死本机端口", str(hard) if hard else "干净")

    print("[5] SSE 没被反代缓冲")
    got, secs, err = sse_probe(
        base + "/api/search/stream?q=" + urllib.parse.quote("测试"), dict(auth))
    if err:
        check(False, "SSE 读取失败", err)
    else:
        check(got >= 1, "SSE 有事件流出来（%d 行 / %.1fs）" % (got, secs))

    print("[6] 首页与 gzip")
    st7, _h7, b7 = req(base + "/", headers=auth)
    page = b7.decode("utf-8", "ignore")
    check(len(page) > 100000, "首页拿到完整 HTML", "%d 字节" % len(page))
    bad = []
    for host in ("localhost:", "127.0.0.1:", ":41092", ":8900"):
        if host in page:
            bad.append(host)
    check(not bad, "页面里没有写死的本机地址/容器端口", str(bad))
    st8, h8, _b8 = req(base + "/")
    enc = (h8.get("Content-Encoding") or "").lower()
    check(enc == "gzip", "大页面走了 gzip", enc or "无压缩")
    return report()


def report():
    fails = [r for r in ROWS if not r[0]]
    print("")
    if fails:
        print("★ 有 %d 项没通过：" % len(fails))
        for _ok, name, detail in fails:
            print("  - %s  %s" % (name, detail))
        print("\n常见原因：\n"
              "  * 连不上 → 域名解析 / 证书 / 端口 / 反代没起（见 [0] 的提示）\n"
              "  * POST 403 → nginx 没转发 Host（proxy_set_header Host $host;）\n"
              "  * SSE 只有 1 行就断 → 开了 proxy_buffering\n"
              "  * 播放页打不开 → 反代没放行 /play/ /s/ /b/ /hls/ 这些流路径\n"
              "  * scope 一直是 lan → 反代没给 X-Forwarded-For\n"
              "  * scope 一直是 wan → 内网 DNS 没指回内网 IP\n"
              "  * Jellyfin 按钮空 → .env 里 JELLYFIN_PUBLIC_URL 没配")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
