#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TMDB 连接层 —— 绕过 DNS 污染，不依赖代理

为什么要有这一层：
    api.themoviedb.org 在国内被 DNS 投毒（实测解析到 face:b00c、
    104.244.x.x 这类 Facebook / Twitter 段），但 **IP 层并没有封锁** ——
    把域名指向真实 CloudFront 边缘 IP 直连，0.7~1.2 秒返回 200。
    所以要解决的不是「要不要代理」，而是「怎么拿到一个能连通的 IP，
    并且在它失效时自动换掉」。

三级 IP 来源（从便宜到贵，逐级兜底）：
    1. 本地缓存 data/.finder/tmdb_hosts.json —— 上次探测通过的，直接用
    2. CheckTMDB 每日生成的 hosts —— 国内直连 raw.githubusercontent
       会被 reset（实测），所以走 GitHub 镜像；镜像也不通就跳过
    3. AWS 官方 ip-ranges 的 CLOUDFRONT 段 —— **这条可直连**。
       CloudFront 是 anycast、按 SNI 路由，任意边缘 IP 都能服务
       api.themoviedb.org（实测随机 48 个 IP 有 10 个可用），
       所以前两级全挂时靠它把连接救回来。

实现方式：给 socket.getaddrinfo 打补丁，只拦白名单里的域名。
    上层 urllib / http.client 一行都不用改，SNI 与 Host 头仍是真域名，
    证书照常校验 —— 效果等价于改 hosts，但能在进程内自动换 IP。

三条红线：
    - 只影响 TMDB 域名，绝不改全局解析（馒头 / Prowlarr 走自己的路）
    - 全部 IP 都失败时退回原解析结果，让上层按原逻辑失败（识别回落
      other），不猜内容、不阻塞入库
    - 探测放在后台线程，请求路径上只做一次字典查找
"""

import ipaddress
import json
import os
import random
import socket
import ssl
import threading
import sys
import atexit
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

# ---------------------------------------------------------------- 配置
_STATE_DIR = os.environ.get("STATE_DIR", "/data/.finder")
CACHE_FILE = os.path.join(_STATE_DIR, "tmdb_hosts.json")

REFRESH_SEC = int(os.environ.get("TMDB_IP_REFRESH", "21600"))   # 常规刷新间隔 6h
MIN_REFRESH_GAP = int(os.environ.get("TMDB_IP_MIN_GAP", "600"))  # 两次刷新最短间隔
PROBE_TIMEOUT = float(os.environ.get("TMDB_PROBE_TIMEOUT", "6"))
PROBE_WORKERS = int(os.environ.get("TMDB_PROBE_WORKERS", "10"))
MAX_PROBE_PER_HOST = int(os.environ.get("TMDB_PROBE_MAX", "48"))
ENABLED = os.environ.get("TMDB_DIRECT", "1").strip().lower() not in (
    "0", "false", "no", "off")

# 只拦这些域名。其余一切照旧走系统 DNS。
PATCH_HOSTS = frozenset({
    "api.themoviedb.org", "image.tmdb.org", "images.tmdb.org",
    "themoviedb.org", "www.themoviedb.org", "auth.themoviedb.org",
    "api.tmdb.org", "tmdb.org",
})

# 种子 IP：2026-10-31 实测可用（容器内 0.73~1.04s / HTTP 200）。
# 作用是「第一次启动、连镜像都拉不到」时也能立刻工作，不是长期方案。
_SEED = {
    "api.themoviedb.org": ("3.170.103.4", "13.32.205.113", "108.159.227.27"),
    "image.tmdb.org": ("169.150.236.99",),
}

# CheckTMDB 每日更新（https://github.com/cnwikee/CheckTMDB）。
# 直连 raw 在国内被 reset，所以镜像排前面；全部失败就只用缓存 + CloudFront。
_HOSTS_URLS = (
    "https://gh-proxy.com/https://raw.githubusercontent.com/cnwikee/"
    "CheckTMDB/refs/heads/main/Tmdb_host_ipv4",
    "https://ghfast.top/https://raw.githubusercontent.com/cnwikee/"
    "CheckTMDB/refs/heads/main/Tmdb_host_ipv4",
    "https://cdn.jsdelivr.net/gh/cnwikee/CheckTMDB@main/Tmdb_host_ipv4",
    "https://raw.githubusercontent.com/cnwikee/CheckTMDB/refs/heads/main/"
    "Tmdb_host_ipv4",
)
_AWS_RANGES_URL = "https://ip-ranges.amazonaws.com/ip-ranges.json"

_UA = "find-helper/1.0"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_SSL_CTX = ssl.create_default_context()

# ---------------------------------------------------------------- 状态
_lock = threading.RLock()
_ips = {}                 # host -> [{"ip","ok","ms"}]，按 (not ok, ms) 升序
_rr = {}                  # host -> 轮换游标（见 _pick）
_installed = False
_refreshing = False
_last_refresh = 0.0
_fail_streak = 0          # 连续多少轮「api 池为空」，决定重试退避（见 _loop）
_ORIG_GAI = None
_STOP = threading.Event()     # 解释器要退出了：后台线程和日志都该停手
_THREAD = None                # 后台刷新线程（atexit 里要 join 它，别让它撞上收尾）


def _shutdown():
    """解释器要走了：先叫停，再等后台线程真的退出（最多 3 秒）。

    ★ 这一段是必需的，不是保险：线程与解释器收尾赛跑时，只要线程在 stdout 开始
      flush 之后 print 一个字符，CPython 会直接 abort（Fatal Python error:
      _enter_buffered_busy），整个进程退出码变成 0xC0000409。
    """
    _STOP.set()
    t = _THREAD
    if t is not None and t.is_alive():
        t.join(3.0)


def log(msg):
    # ★ 2026-11-21（第六十八轮）：daemon 线程活到解释器收尾阶段时，`print` 要拿
    #   stdout 的 BufferedWriter 锁，而那时主线程正持锁 flush —— 抢不到就是
    #   `Fatal Python error: _enter_buffered_busy`，整个进程退出码变成 0xC0000409。
    #   症状：脚本本身全部 ✓，run_all 却把这个文件记成 FAIL（rc=3221226505）。
    if sys.is_finalizing() or _STOP.is_set():
        return
    try:
        print(f"[tmdb-net] {msg}", flush=True)
    except (ValueError, OSError):     # 已关闭的 stdout
        pass


# ---------------------------------------------------------------- 缓存读写
def _as_ms(v):
    """把缓存里的延迟字段收敛成 float 或 None（脏数据不许炸排序）。"""
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def _load_cache():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    hosts = d.get("hosts") if isinstance(d, dict) else None
    if not isinstance(hosts, dict):
        return {}
    out = {}
    for host, items in hosts.items():
        if host not in PATCH_HOSTS or not isinstance(items, list):
            continue
        clean = []
        for it in items:
            if not isinstance(it, dict):
                continue
            ip = it.get("ip")
            try:
                ipaddress.ip_address(str(ip))
            except ValueError:
                continue
            clean.append({"ip": ip, "ok": bool(it.get("ok")),
                          "ms": _as_ms(it.get("ms"))})
        if clean:
            # ★ 2026-11-25：ms 以前原样取出来再排序 —— 缓存文件里只要有一个非数值
            #   （手改过、旧版本写过 "1.2s"、磁盘半截写入），str 与 float 比较就是
            #   TypeError。它在 install() 里是**裸调用**（不在 try 里），于是整个
            #   finder 起不来；在 refresh() 里则被当成「刷新异常」，退到系统 DNS。
            #   现在脏数据只是不参与排序。
            clean.sort(key=lambda x: (not x["ok"],
                                      x["ms"] if x["ms"] is not None else 9e9))
            out[host] = clean
    return out


def _save_cache(hosts):
    tmp = CACHE_FILE + ".tmp"
    payload = {"updated": int(time.time()), "hosts": hosts}
    try:
        os.makedirs(os.path.dirname(CACHE_FILE) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, CACHE_FILE)
    except OSError as exc:
        log(f"缓存写入失败：{exc}")


# 第三方容器（Jellyfin）只用这三个域名：api 取元数据、
# image 拉海报、images 是老写法。其余（www / auth）是网页端用的，写进去只是脏。
SYNC_HOSTS = ("api.themoviedb.org", "image.tmdb.org", "images.tmdb.org")


def _save_hosts_list(hosts):
    """另存一份 `/etc/hosts` 格式的纯文本，给 Jellyfin 容器用。

    为什么单独落一个文件：Jellyfin 是 .NET 程序，没法像本模块这样在进程内
    替换 getaddrinfo，只能靠 /etc/hosts。它容器里没有 jq、没有 python，
    解析 json 不现实 —— 落成 `ip<TAB>域名` 的行，那边一个 sh 循环直接 cat
    出来拼进 hosts 就行。

    只写**探测通过**的。api 写 2 个就够（CloudFront 很稳）；image 写 4 个 ——
    Bunny CDN 会间歇性掐单个 IP（实测同一 IP 一次 200、一次 TLS EOF），
    /etc/hosts 里多列几个，客户端建立连接失败时会自动换下一个试。
    """
    path = os.path.join(_STATE_DIR, "tmdb_hosts.list")
    lines = ["# finder 探测通过的 TMDB IP（每 %d 分钟刷新，勿手改）"
             % max(1, REFRESH_SEC // 60)]
    for host in SYNC_HOSTS:
        cap = 4 if host.startswith("image") else 2
        items = hosts.get(host) or []
        ok = [x["ip"] for x in items if x.get("ok")]
        # 可用不足 2 个就用「探测失败」的补位：image 走 Bunny CDN，探测那一秒
        # 抖一下很常见（同一 IP 一次 200、一次 TLS EOF），真写死一个 IP 的话，
        # 赶上它抽风就整面海报墙转圈。多列一个，客户端连接失败会自动换。
        if len(ok) < 2:
            ok += [x["ip"] for x in items if not x.get("ok")]
        for ip in ok[:cap]:
            lines.append(f"{ip}\t{host}")
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except OSError as exc:
        log(f"hosts 列表写入失败：{exc}")


# ---------------------------------------------------------------- 拉取
def _http_get(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with _OPENER.open(req, timeout=timeout) as resp:
        return resp.read()


def _fetch_first(urls, timeout=12):
    """按顺序试，返回 (文本, 命中的 URL)。全失败返回 (None, None)。"""
    for url in urls:
        try:
            raw = _http_get(url, timeout=timeout)
        except Exception as exc:      # noqa: BLE001 —— 单个镜像失败继续下一个
            log(f"镜像不可用（{type(exc).__name__}）：{url[:56]}")
            continue
        text = raw.decode("utf-8", "replace")
        if "# Tmdb Hosts" in text or "tmdb" in text.lower():
            return text, url
        log(f"内容不像 hosts，跳过：{url[:56]}")
    return None, None


def _usable_ip(ip):
    """只认「公有」地址。

    ★ 2026-11-21（第 46 轮）：以前只校验「是不是合法 IP」，于是
      `0.0.0.0 / 127.0.0.1 / 10.x / 192.168.x / 169.254.x / 224.0.0.1 / ::1 / fe80::`
      全都照收。后果实测：`image.tmdb.org` 在「可用 IP 不足两个」时会拿这些去补位
      —— `169.254.1.1` 让每张海报先吃满一次超时；`127.0.0.1` 更糟：那等于把 TMDB
      请求发到本机（将来本机 443 上有任何服务，就成了一次意外自访问）。
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    for flag in ("is_multicast", "is_loopback", "is_link_local", "is_private",
                 "is_unspecified", "is_reserved"):
        if getattr(addr, flag, False):
            return False
    return bool(getattr(addr, "is_global", False))


def _parse_hosts(text):
    """解析 CheckTMDB 的 hosts 格式：`ip<空格>域名`，忽略 # 注释。

    只留 `PATCH_HOSTS` 里的域名 —— 别把别人文件里的任意解析结果搬进我们的表。
    """
    out = {}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        ip = parts[0]
        if not _usable_ip(ip):
            continue
        # ★ 2026-11-25：hosts 语法本来允许一行多个域名（1.2.3.4 a.com b.com），
        #   原来只取 parts[1]，其余域名等于没解析到 —— 而 CheckTMDB 的某些镜像
        #   正是这么写的。
        for host in {p.lower() for p in parts[1:]}:
            if host in PATCH_HOSTS:
                out.setdefault(host, set()).add(ip)
    return out


def _cloudfront_sample(segments=24, per_seg=2):
    """从 AWS 官方 IP 段里抽一批 CloudFront 边缘 IP。

    CloudFront anycast 按 SNI 路由，任意边缘节点都能服务 TMDB，
    所以这里不需要「TMDB 专属 IP」，只需要能连通的那批。
    """
    try:
        raw = _http_get(_AWS_RANGES_URL, timeout=25)
        data = json.loads(raw)
    except Exception as exc:          # noqa: BLE001
        log(f"AWS IP 段拉取失败（{type(exc).__name__}）：{exc}")
        return []
    cfx = [p["ip_prefix"] for p in data.get("prefixes", [])
           if p.get("service") == "CLOUDFRONT"]
    if not cfx:
        log("AWS IP 段里没有 CLOUDFRONT 记录")
        return []
    pick = random.sample(cfx, min(segments, len(cfx)))
    ips = []
    for prefix in pick:
        try:
            net = ipaddress.ip_network(prefix)
        except ValueError:
            continue
        base = int(net.network_address)
        ips.append(str(ipaddress.ip_address(base + 1)))
        if per_seg > 1 and net.num_addresses > 2:
            ips.append(str(ipaddress.ip_address(base + net.num_addresses // 2)))
    log(f"AWS CLOUDFRONT 段 {len(cfx)} 个，抽样 {len(ips)} 个 IP 待探测")
    return ips


# ---------------------------------------------------------------- 探测
def _probe(host, ip, timeout=None):
    """TLS 握手 + 一个最小请求。有 HTTP 状态行就算通（401 也算）。"""
    timeout = timeout or PROBE_TIMEOUT
    t0 = time.time()
    sock = None
    try:
        sock = socket.create_connection((ip, 443), timeout=timeout)
        ss = _SSL_CTX.wrap_socket(sock, server_hostname=host)
        sock = None
        # api 没 key 会回 401，同样证明通道是通的；
        # image 用一个确实存在的 poster（w92 尺寸才几 KB），避免 404 干扰判断
        path = ("/3/configuration" if host.startswith("api.")
                else "/t/p/w92/rqODzehgQ8Hl0tcUd7qIcy8Pc9Z.jpg")
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
               f"User-Agent: {_UA}\r\nConnection: close\r\n\r\n")
        ss.sendall(req.encode())
        head = ss.recv(256)
        ss.close()
        return (b"HTTP/1." in head), round((time.time() - t0) * 1000, 1)
    except Exception:                  # noqa: BLE001 —— 探测失败是常态
        return False, None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _run_probes(jobs):
    """jobs = [(host, ip)]，并发探测。"""
    out = {}
    if not jobs:
        return out
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
        futs = {pool.submit(_probe, host, ip): (host, ip) for host, ip in jobs}
        for fut in as_completed(futs):
            host, ip = futs[fut]
            try:
                ok, ms = fut.result()
            except Exception:          # noqa: BLE001
                ok, ms = False, None
            out.setdefault(host, []).append({"ip": ip, "ok": ok, "ms": ms})
    return out


def _probe_round(cand):
    """cand = {host: set(ips)}，并发探测后返回按可用+延迟排序的结果。"""
    jobs = []
    for host, ips in cand.items():
        for ip in list(ips)[:MAX_PROBE_PER_HOST]:
            jobs.append((host, ip))
    if not jobs:
        return {}
    out = _run_probes(jobs)

    # 失败的再试一次。image.tmdb.org 走 Bunny CDN，会被间歇性干扰 ——
    # 实测同一个 IP 两次结果会反过来（一次 EOF、一次 200），
    # 所以「一次失败」不足以判定这个 IP 不可用。
    retry = [(h, x["ip"]) for h, items in out.items() for x in items if not x["ok"]]
    if retry:
        again = _run_probes(retry)
        for host, items in again.items():
            merged = {x["ip"]: x for x in out.get(host, [])}
            for it in items:
                if it["ok"]:
                    merged[it["ip"]] = it
            out[host] = list(merged.values())

    for host in out:
        out[host].sort(key=lambda x: (not x["ok"],
                                      x["ms"] if x["ms"] is not None else 9e9))
    return out


# ---------------------------------------------------------------- 刷新
def refresh(force=False):
    """拉取候选 IP 并探测。返回 True 表示本轮真的跑了一次。"""
    global _refreshing, _last_refresh
    with _lock:
        if _refreshing:
            return False
        if not force and time.time() - _last_refresh < MIN_REFRESH_GAP:
            return False
        _refreshing = True

    t0 = time.time()
    try:
        cand = {host: set(ips) for host, ips in _SEED.items()}

        # ① 缓存里上次探通过的
        for host, items in _load_cache().items():
            cand.setdefault(host, set()).update(it["ip"] for it in items)

        # ② CheckTMDB 每日 hosts（走镜像）
        # ★ 第 46 轮：来源函数万一返回 None（被替身/未来改动），这里 unpack 会抛
        #   TypeError，整轮刷新（连 CloudFront 兜底）都会被跳过，日志只有一句
        #   「刷新异常」。形参归一，坏返回就等于「这轮没数据」。
        text, src = _fetch_first(_HOSTS_URLS) or (None, None)
        got_hosts = 0
        if text:
            parsed = _parse_hosts(text)
            got_hosts = len(parsed)
            for host, ips in parsed.items():
                if host in PATCH_HOSTS:
                    cand.setdefault(host, set()).update(ips)
            log(f"CheckTMDB 拉到了 {got_hosts} 个域名（{src.split('/')[2]}）")

        result = _probe_round(cand)
        alive = {h: [x for x in v if x["ok"]] for h, v in result.items()}
        alive = {h: v for h, v in alive.items() if v}

        # ③ api 一个可用的都没有 → 上 CloudFront 兜底
        if not alive.get("api.themoviedb.org"):
            extra = _cloudfront_sample()
            if extra:
                r2 = _probe_round({"api.themoviedb.org": set(extra)})
                again = r2.get("api.themoviedb.org") or []
                merged = {x["ip"]: x for x in result.get("api.themoviedb.org", [])}
                for it in again:
                    merged[it["ip"]] = it
                result["api.themoviedb.org"] = sorted(
                    merged.values(),
                    key=lambda x: (not x["ok"],
                                   x["ms"] if x["ms"] is not None else 9e9))
                alive = {h: [x for x in v if x["ok"]] for h, v in result.items()}
                alive = {h: v for h, v in alive.items() if v}

        with _lock:
            _ips.clear()
            _ips.update(result)
        _save_cache(result)
        _save_hosts_list(result)
        _last_refresh = time.time()

        # 日志：每个域名报「可用/候选 + 最快延迟」
        parts = []
        for host in sorted(result):
            items = result[host]
            ok = [x for x in items if x["ok"]]
            best = f"{ok[0]['ms']:.0f}ms" if ok else "-"
            parts.append(f"{host} {len(ok)}/{len(items)} {best}")
        log(f"探测完成 {round(time.time() - t0, 1)}s：{'；'.join(parts)}")
        if not alive.get("api.themoviedb.org"):
            log("★ api.themoviedb.org 全部 IP 不可用 —— 识别将回落 other，"
                "不会阻塞入库")
        return True
    except Exception as exc:           # noqa: BLE001 —— 后台线程不能死
        log(f"刷新异常：{type(exc).__name__}: {exc}")
        return False
    finally:
        _refreshing = False


def _api_alive():
    """池子里还有没有能用的 api IP。判 api 就够 —— 它挂了才是致命的
    （识别全归 other）；image 挂了只是没海报，下一轮自己会补。"""
    with _lock:
        return any(x.get("ok") for x in (_ips.get("api.themoviedb.org") or []))


def _loop():
    """后台刷新循环。

    正常情况 6 小时一轮。**但池子空了必须马上重试** —— 一轮探测本身就可能
    撞上网络抖动（TLS 全被丢包、镜像临时 502），失败一次就睡 6 小时，
    等于「一整天的识别全部回落 other」，而用户只能看到文件进了 other 目录。
    所以失败后按 5 / 10 / 15 分钟退避重试，池子一恢复就回到 6 小时。
    15 分钟是上限：AWS 那份 ip-ranges 有 2.7MB，刷太勤没意义。
    """
    global _fail_streak
    if _STOP.wait(0.5):
        return
    while not _STOP.is_set():
        # 失败重试用 force：refresh() 里有 MIN_REFRESH_GAP 防抖，
        # 不 force 的话 5 分钟后那次会被直接拒掉（返回 False，等于没重试）
        if _STOP.is_set():
            return
        refresh(force=_fail_streak > 0)
        if _api_alive():
            _fail_streak = 0
            _STOP.wait(max(60, REFRESH_SEC))
        else:
            _fail_streak += 1
            wait = min(max(60, REFRESH_SEC), 300 * min(3, _fail_streak))
            log(f"api 池为空，{wait} 秒后重试（连续第 {_fail_streak} 次）")
            _STOP.wait(wait)


# ---------------------------------------------------------------- DNS 补丁
def _pick(host):
    """返回该域名这次要连的 IP。

    在**可用的前几个**里轮换，而不是钉死最快那个：image.tmdb.org 走 Bunny
    CDN，单个 IP 会被间歇性干扰，钉死一个就会「偶尔整页海报转圈」。
    轮换之后，这次失败下次自动换到另一个，代价只是延迟差几十毫秒。
    """
    with _lock:
        items = _ips.get(host) or []
        if not items:
            return None
        ok = [x["ip"] for x in items if x.get("ok")]
        if host == "api.themoviedb.org":
            # ★ 识别/详情全靠这个名字，池子一个可用都没有时必须**返回 None**
            #   让 _patched_gai 回落到系统解析 —— 这是模块头承诺的红线。
            #   旧逻辑把它和 image 一样用 items[:3] 补位，于是把「已确认连不通」
            #   的 IP 交给 gai，_ORIG_GAI 永远不触发：最坏 5 分钟里每一次 TMDB
            #   请求都挂在一个死 IP 上吃满连接超时，而不是快速失败或走系统 DNS。
            if not ok:
                return None
            pool = ok[:3]
        elif len(ok) >= 2:
            pool = ok[:3]
        else:
            # 可用 IP 不足两个（image.tmdb.org 常见：Bunny CDN 两个边缘节点
            # 会轮流抽风，探测时总有一个被判失败）。这时把「探测失败」的也
            # 纳入轮换 —— 那些失败多半只是当时抖动，单押一个才更容易整页转圈。
            # ★ 但坏 IP 补位要过一遍 `_usable_ip`：缓存文件可能是旧版本写的
            #   （里面还留着 0.0.0.0 / 127.0.0.1 这类），别把本机地址当 CDN。
            pool = [x["ip"] for x in items[:3] if _usable_ip(x.get("ip") or "")]
            if not pool:
                return None
        idx = _rr.get(host, 0)
        _rr[host] = idx + 1
        return pool[idx % len(pool)]


def _patched_gai(host, port, family=0, type=0, proto=0, flags=0):
    name = host
    if isinstance(name, bytes):
        try:
            name = name.decode("idna")
        except (UnicodeError, ValueError):
            name = None
    if name in PATCH_HOSTS:
        ip = _pick(name)
        if ip:
            try:
                return _ORIG_GAI(ip, port, family, type, proto, flags)
            except OSError:
                pass                   # 落到原解析，让上层看到真实错误
    return _ORIG_GAI(host, port, family, type, proto, flags)


def install():
    """打补丁 + 起后台刷新线程。幂等，多模块各调一次也没事。"""
    global _installed, _ORIG_GAI
    if not ENABLED:
        log("TMDB_DIRECT=0，保持系统 DNS（不启用绕过）")
        return False
    with _lock:
        if _installed:
            return False
        _installed = True
        cached = _load_cache()
        _ips.update(cached)
        if _ORIG_GAI is None:
            _ORIG_GAI = socket.getaddrinfo
        socket.getaddrinfo = _patched_gai

    n = sum(len(v) for v in cached.values())
    log(f"已启用 DNS 绕过（缓存 {n} 个 IP），后台探测中")
    if not getattr(install, "_hooked", False):
        # ★ 只 set 停止标志不够：标志置位到线程真正退出之间还有一段窗口，这段时间
        #   解释器可能已经开始收尾（stdout 的 BufferedWriter 正在被 flush），
        #   线程这时哪怕只 print 一个字符，就是 `_enter_buffered_busy` → 进程 abort
        #   （整套回归里表现为 rc=3221226505）。所以 atexit 里**等它真的退出**。
        atexit.register(_shutdown)
        install._hooked = True
    global _THREAD
    _THREAD = threading.Thread(target=_loop, name="tmdb-net", daemon=True)
    _THREAD.start()
    return True


def status():
    with _lock:
        out = {}
        for host, items in _ips.items():
            ok = [x for x in items if isinstance(x, dict) and x.get("ok")]
            out[host] = {
                "ok": len(ok),
                "total": len(items),
                "best_ms": ok[0].get("ms") if ok else None,
                "current": ok[0].get("ip") if ok else (items[0].get("ip") if items and isinstance(items[0], dict) else None),
            }
    return {"enabled": _installed, "refreshed_at": int(_last_refresh), "hosts": out}
