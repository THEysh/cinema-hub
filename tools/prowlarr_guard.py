"""Prowlarr 代理守卫：代理在/不在，自动调整 Prowlarr 与索引器状态。

## 为什么需要它

Prowlarr 的 `proxyEnabled` 是**全局**开关，而且现在 23 个索引器全走它。
实测（2026-10-31）：代理端口没监听时不是超时，而是 **0.1 秒被拒绝**
（`Connection refused` / `Network unreachable`）。也就是说：

- 一次搜索 → 23 个站全部在 0.1 秒内失败一次；
- `IndexerStatus` 的 escalation 一路涨到 7~9，`DisabledTill` 被推到 **4.5~22.5 小时**后；
- 更糟的是**本来能直连的 11 个站也被拖下水**（它们同样走那个不存在的代理）。

实测无代理直连：11 通 / 12 不通。所以正确姿势不是「全站走代理」，而是
「代理在 → 全开；代理不在 → 只留直连能通的那 11 个」。

## 做法

1. 每 `PROWLARR_GUARD_SEC`（默认 30s）探一次代理：先 TCP（0.06s），
   再通过它打一次真实站点。连续 2 次失败才判 DOWN（防抖）。
2. 状态变化时才写配置（实测 `PUT /api/v1/config/host` **即时生效，不用重启**）：
   - DOWN → `proxyEnabled=false`，然后实测各站直连可达性，把不可达的 `enable=false`；
   - UP   → `proxyEnabled=true`，恢复自己关掉的站，并对还卡在 `DisabledTill`
            的站跑一次 test 自愈（否则最坏等 22 小时才解禁）。
3. 只恢复**自己关的**站（记在 `data/.finder/prowlarr_paused.json`），
   不碰用户手动关的；finder 重启后靠这个文件接着管。

## 几条硬约束

- **降级顺序不能反**：先关总开关（直连站立刻可用），再逐个探测停用。
  反过来会先有几十秒全站失败。
- 探测只在状态翻转时做，DOWN 状态下每 10 分钟复扫一次（站可能自己好了）。
- `PROWLARR_GUARD=0` 可整体关掉；本模块任何异常都不会冒到主流程。
"""

import io
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

PROWLARR_URL = os.environ.get("PROWLARR_URL", "http://prowlarr:9696").rstrip("/")
PROWLARR_KEY = os.environ.get("PROWLARR_API_KEY", "")

# 探测时用的默认代理地址。★ 以 Prowlarr 配置里的值为准，这里只是兜底
# （用户换了端口只改 Prowlarr，不用改这里）。
PROXY_HOST = os.environ.get("PROWLARR_PROXY_HOST", "host.docker.internal")
PROXY_PORT = int(os.environ.get("PROWLARR_PROXY_PORT", "10808"))

GUARD_ON = os.environ.get("PROWLARR_GUARD", "1").strip().lower() not in (
    "0", "false", "no", "off", "")
PROBE_SEC = max(15, int(os.environ.get("PROWLARR_GUARD_SEC", "30")))
# 探针目标：必须是一个「直连不通、经代理才通」的站，否则测不出代理真假。
PROBE_URL = os.environ.get("PROWLARR_PROBE_URL", "https://nyaa.si/")
PROBE_TIMEOUT = float(os.environ.get("PROWLARR_PROBE_TIMEOUT", "8"))
SITE_TIMEOUT = float(os.environ.get("PROWLARR_SITE_TIMEOUT", "8"))
# DOWN 状态下复扫站点的间隔（站换域名 / 自己恢复）
RESCAN_SEC = int(os.environ.get("PROWLARR_RESCAN_SEC", "600"))
# 自愈（对 DisabledTill 的站跑 test）的最小间隔
HEAL_SEC = int(os.environ.get("PROWLARR_HEAL_SEC", "600"))
# 「索引器全被关掉」的定期体检间隔。代理一直正常、状态从不翻转时，
# 没有这条就永远不会发现站被批量关了（2026-11-05 事故）。
CHECK_SEC = int(os.environ.get("PROWLARR_CHECK_SEC", "600"))

STATE_DIR = os.environ.get("STATE_DIR", "/data/.finder")
STATE_FILE = os.path.join(STATE_DIR, "prowlarr_paused.json")
# Prowlarr 的索引器定义目录（只读挂进来）。域名没在 fields 里显式覆盖时，
# 只能从这里取默认 baseUrl —— API 的 schema 也返回 null。
DEFS_DIR = os.environ.get("PROWLARR_DEFS_DIR", "/prowlarr-defs")

_lock = threading.Lock()
_started = False
_state = {
    "proxy_ok": None,        # None=还没探过
    "detail": "未开始",
    "checked": 0,
    "since": 0,
    "paused": [],            # [{"id","name"}] 本模块关掉的
    "last_scan": 0,
    "last_heal": 0,
    "last_check": 0,         # 上次「索引器是否全被关掉」体检
}
_last_msg = {}
_yml_cache = {}


def log(msg):
    print(f"[prowlarr-guard] {msg}", flush=True)


def log_once(msg, gap=300):
    """同一个错误别刷屏（代理不在时代码路径会每 30 秒走一次）。"""
    now = time.time()
    if now - _last_msg.get(msg, 0) < gap:
        return
    _last_msg[msg] = now
    log(msg)


# ------------------------------------------------------------------ HTTP

def _api(path, method="GET", body=None, timeout=20):
    if not PROWLARR_KEY:
        raise RuntimeError("PROWLARR_API_KEY 未设置")
    headers = {"X-Api-Key": PROWLARR_KEY, "User-Agent": "finder-guard/1.0"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(PROWLARR_URL + path, data=data,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw.strip() else None


# 不带任何代理的 opener（环境里就算有 http_proxy 也不走）
_PLAIN = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 探测站点可达性时的 UA。★ 不能省：Python 默认 UA 会被 CloudFlare 判 403，
# 那不是网络不通，是「被当爬虫拒了」。
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不让 urllib 跟 3xx：跟过去可能落到别的域名上，测出来的是假象。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_PLAIN_NR = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _proxied_opener(host, port):
    url = f"http://{host}:{port}"
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": url, "https": url}))


def _tcp_ok(host, port, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------ 探测

def _proxy_target():
    """探测目标以 Prowlarr 现配的为准，返回 (host, port)。"""
    try:
        cfg = _api("/api/v1/config/host", timeout=10) or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    host = (cfg.get("proxyHostname") or "").strip() or PROXY_HOST
    try:
        port = int(cfg.get("proxyPort") or PROXY_PORT)
    except (TypeError, ValueError):
        port = PROXY_PORT
    return host, port


def probe_proxy():
    """返回 (ok, detail)。两步：先 TCP（0.06s，立刻能排除"软件没开"），
    再经代理打一个必然被墙的站（排除"端口开着但节点坏了"）。"""
    host, port = _proxy_target()
    if not _tcp_ok(host, port):
        return False, f"{host}:{port} 端口未监听"
    opener = _proxied_opener(host, port)
    for _ in range(2):
        try:
            with opener.open(PROBE_URL, timeout=PROBE_TIMEOUT) as resp:
                resp.read(2048)
            return True, "ok"
        except urllib.error.HTTPError:
            return True, "ok"          # 有 HTTP 响应就说明通道是通的
        except Exception:  # noqa: BLE001
            continue                   # 节点抖动，再来一次
    return False, f"{host}:{port} 端口在但请求失败（节点不通）"


def _base_from_definition(defn):
    """从 Prowlarr 自带的索引器定义里抠默认 baseUrl。

    ★ 不能改成读 API 的 schema：那份响应 6MB，而且 baseUrl 一样是 null。
    """
    if not defn:
        return ""
    for ext in (".yml", ".yaml"):
        path = os.path.join(DEFS_DIR, defn + ext)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        key = (path, mtime)
        if key in _yml_cache:
            return _yml_cache[key]
        try:
            txt = io.open(path, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        hit = ""
        m = re.search(r"baseUrl[^\n]*\n(?:[^\n]*\n){0,5}", txt)
        seg = m.group(0) if m else txt[:6000]
        for u in re.findall(r"https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", seg):
            hit = u.rstrip(",)]\"'")
            break
        _yml_cache[key] = hit
        return hit
    return ""


def _site_url(item):
    """索引器的站点地址：fields 里显式覆盖的优先，否则从定义文件取。"""
    for f in (item.get("fields") or []):
        if f.get("name") == "baseUrl" and f.get("value"):
            return str(f["value"]).strip()
    return _base_from_definition(item.get("definitionName") or "")


def site_reachable(url):
    """无代理时这个站能不能连上。2xx/3xx = 通，4xx/5xx = 不通。

    ★ **必须带浏览器 UA**：urllib 默认发 `Python-urllib/3.x`，CloudFlare 直接
      回 403 —— 第一次实测就栽在这里，19 个站里 7 个「能直连」的被误判成不通
      （Anime Tosho / comicat / LimeTorrents / nekoBT / SubsPlease /
      TorrentKitty / YTS）。403 本身不是网络问题。
    ★ 4xx 仍算不通是**故意的**：带 UA 后还被挡（如 EZTV 的 451 地区限制），
      说明无代理时这个站确实搜不出东西，留着只会一搜一失败。

    ★ 取不到站点地址时返回 True（=「未知，别动它」），不是 False。以前返回
      False 会被当成「直连不通」→ PUT enable=false 永久停用。API 类型的索引器、
      definitionName 大小写不一致、prowlarr-defs 挂载漏了新站，都会走到这里 ——
      一次「探测不到地址」就被固化成「这个站不能用」，代理恢复后 _resume_sites
      也救不回来（Prowlarr 对不可达站回 400，直接摘出清单）。
    """
    if not url:
        return True
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    try:
        with _PLAIN_NR.open(req, timeout=SITE_TIMEOUT) as resp:
            resp.read(2048)
        return True
    except urllib.error.HTTPError as exc:
        return 200 <= int(exc.code or 0) < 400
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ 状态写入

def _set_proxy_enabled(enabled, timeout=15):
    """切换全局代理开关。实测即时生效（不用重启 Prowlarr）。"""
    cfg = _api("/api/v1/config/host", timeout=timeout) or {}
    if bool(cfg.get("proxyEnabled")) == bool(enabled):
        return False
    cfg["proxyEnabled"] = bool(enabled)
    _api("/api/v1/config/host", "PUT", cfg, timeout=timeout)
    return True


def _save_state():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        payload = {"paused": _state["paused"], "updated": int(time.time())}
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
    except (OSError, TypeError, ValueError) as exc:
        log_once(f"暂停清单写入失败：{exc}")


def _load_state():
    """读「本模块关掉的站」清单。

    ★ 第 48 轮：这个函数在 `start()` 里被直接调用，而 `start()` 是
      `server.main()` 里裸调的一句 —— 文件形状一坏（JSON 是数组/字符串/null，
      或 `paused` 里混进数字）`.get` 就抛 `AttributeError`，而下面的 except 里
      没有它，于是**整个找片助手起不来**。同类事故此前在 brush 出现过一次
      （F-09），这里的 except 清单也没覆盖 AttributeError。
      现在形状一律先判类型，认不出就当空清单；调用方还加了兜底 try。
    """
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        log_once("暂停清单形状不对（不是对象），按空清单处理", 600)
        return []
    items = data.get("paused")
    if not isinstance(items, list):
        return []
    out = []
    for x in items:
        if not isinstance(x, dict) or x.get("id") is None:
            continue
        try:
            out.append({"id": int(x["id"]), "name": str(x.get("name") or "")})
        except (TypeError, ValueError):
            continue
    return out


def _resume_sites(indexers=None):
    """只恢复本模块关掉的，用户手动关的一概不碰。

    ★ 用 `/api/v1/indexer` 列表里的完整对象直接 PUT，不要逐个 GET —— 19 个站
      一次 GET+PUT 要 100 秒，慢到「代理回来半天源还没回来」。
    ★ Prowlarr 在 **enable 时会做可达性校验**：站真的连不上会回 400
      （如 TorrentKitty 被 CloudFlare 挡，走代理也进不去）。这种就恢复不了，
      如实记日志并从清单里摘掉，别每轮重试。
    """
    paused = list(_state["paused"])
    if not paused:
        return 0
    if not indexers:
        try:
            indexers = _api("/api/v1/indexer", timeout=20) or []
        except Exception as exc:  # noqa: BLE001
            log_once(f"读取索引器失败（{type(exc).__name__}）：{exc}", 600)
            return 0
    by_id = {i["id"]: i for i in indexers if isinstance(i, dict)}
    done, blocked = 0, []
    ok_ids, drop_ids = set(), set()
    for rec in paused:
        item = by_id.get(rec["id"])
        if not item:
            drop_ids.add(rec["id"])          # 站已被删掉，清单留着没意义
            continue
        if item.get("enable"):
            ok_ids.add(rec["id"])            # 已经是启用状态，算恢复成功
            continue
        item = dict(item)
        item["enable"] = True
        try:
            # ★ 超时给 45s：enable 时 Prowlarr 会真去站上做一次可达性校验，
            #   慢站（实测 SubsPlease 第一次 90s 超时、第二次 16s 才成功）
            #   20s 根本不够，超时了就会被误判成「恢复不了」。
            _api(f"/api/v1/indexer/{rec['id']}", "PUT", item, timeout=45)
            done += 1
            ok_ids.add(rec["id"])
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                pass
            msg = re.sub(r"\s+", " ", re.sub(r"[\[\]{}\"]", " ", body)).strip()
            blocked.append(f"{rec.get('name')}(HTTP{exc.code} {msg[:70]})")
            # ★ 400 = Prowlarr 校验后判定「站真的不可达」，重试无意义 → 摘掉
            if exc.code in (400, 404):
                drop_ids.add(rec["id"])
        except Exception as exc:  # noqa: BLE001
            # ★ 超时 / 连接异常只是「这一次没成」，站本身可能是好的，
            #   必须留在清单里等下一轮 —— 这里以前也当失败处理，但清单
            #   无论如何都被清空，等于永久放弃。
            log_once(f"恢复 {rec.get('name')} 超时/异常（{type(exc).__name__}）"
                     f"：{exc}（留在清单里下轮重试）", 600)
    # ★ 只摘掉「恢复成功」和「站不可达(400)」的，其余留在清单里。
    #   原来这里是无条件 `_state["paused"] = []`：PUT 超时的站没恢复成功、
    #   清单却没了，之后再也不会被重试 —— 25 个站全丢的另一半原因。
    gone = ok_ids | drop_ids
    with _lock:
        _state["paused"] = [r for r in _state["paused"] if r.get("id") not in gone]
        left = len(_state["paused"])
    _save_state()
    if blocked:
        log(f"有 {len(blocked)} 个站恢复不了（站自身不可达，与代理无关）："
            f"{'、'.join(blocked)}")
    if left:
        log(f"还有 {left} 个站这轮没恢复（超时/异常），下轮继续重试")
    return done


def _pause_sites(indexers):
    """无代理时：实测每个站直连可达性，把不通的停用并记账。"""
    urls = {i["id"]: _site_url(i) for i in indexers if i.get("enable")}
    if not urls:
        return 0

    def check(pair):
        iid, url = pair
        return iid, url, site_reachable(url)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(check, urls.items()))

    dead = [(iid, url) for iid, url, ok in results if not ok]
    if not dead:
        log(f"无代理复扫：{len(urls)} 个站全部可直连，保持全开")
        with _lock:
            _state["last_scan"] = time.time()
        return 0

    name_of = {i["id"]: i["name"] for i in indexers}
    by_id = {i["id"]: i for i in indexers if isinstance(i, dict)}
    paused, failed = [], []
    for iid, _url in dead:
        item = by_id.get(iid)
        if not item or not item.get("enable"):
            continue
        item = dict(item)
        item["enable"] = False
        try:
            _api(f"/api/v1/indexer/{iid}", "PUT", item, timeout=20)
            paused.append({"id": iid, "name": item.get("name") or name_of.get(iid, "")})
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{name_of.get(iid, iid)}({type(exc).__name__})")
    with _lock:
        # ★ 必须「合并」而不是「覆盖」。本函数只探**当前 enable** 的站，
        #   前几轮已经关掉的站根本不在 urls 里。整体覆盖会把它们的记录冲掉：
        #   实际关了 18 个、清单只剩最后这轮的 3 个，代理回来后只恢复 3 个，
        #   剩下 15 个永久失联 —— 2026-11-05 全站丢掉就是这么来的
        #   （代理抖动 → 每轮各关一批 → 每轮清单被冲 → 最后一轮可能一个都没关，
        #   清单直接变空，而站已经全关了）。
        merged = {rec.get("id"): rec for rec in _state["paused"]}
        for rec in paused:
            merged[rec["id"]] = rec
        _state["paused"] = list(merged.values())
        _state["last_scan"] = time.time()
    _save_state()
    names = "、".join(p["name"] for p in paused)
    log(f"无代理：停用 {len(paused)} 个直连不通的站 → {names}"
        + (f"；{len(failed)} 个停用失败：{'、'.join(failed)}" if failed else ""))
    return len(paused)


def _heal_disabled():
    """代理恢复后，把还卡在 DisabledTill 的站拉一把。

    `POST /api/v1/indexer/test` 成功会触发 RecordSuccess → 清 DisabledTill。
    Prowlarr 自己是「到期自动重试」，escalation 到 9 时最坏要等 22.5 小时，
    用户只会觉得「明明代理回来了还是一堆源没结果」。
    """
    try:
        items = _api("/api/v1/indexer", timeout=20) or []
    except Exception as exc:  # noqa: BLE001
        log_once(f"自愈读取索引器失败（{type(exc).__name__}）：{exc}", 900)
        return 0
    stuck = [i for i in items
             if i.get("enable") and (i.get("status") or {}).get("disabledTill")]
    if not stuck:
        return 0

    def one(item):
        try:
            _api("/api/v1/indexer/test", "POST", item, timeout=60)
            return item.get("name"), True
        except Exception:  # noqa: BLE001
            return item.get("name"), False

    with ThreadPoolExecutor(max_workers=4) as pool:
        out = list(pool.map(one, stuck))
    ok = [n for n, good in out if good]
    log(f"自愈：{len(stuck)} 个站被禁用，test 后恢复 {len(ok)} 个"
        + (f"（{'、'.join(str(x) for x in ok)}）" if ok else ""))
    return len(ok)


# ------------------------------------------------------------------ 主状态机

def _revive_all_if_empty():
    """兜底保险丝：**一个索引器都没启用时整批拉起**。

    ★ 「0 个启用」不是任何正常状态 —— Prowlarr 自己的 health 都把
      「No indexers enabled, Prowlarr will not return search results」
      列为 error 级。这时候 finder 搜索只剩馒头一个源，用户看到的就是
      「Prowlarr 坏了」。
    ★ 只在代理可用时调：没代理时全开 = 让 23 个站一起失败，DisabledTill
      会被推到几小时，正是守卫存在要避免的事。
    ★ 400 的站（Prowlarr 校验判定站本身不可达）跳过，不在这一轮反复重试。
    """
    try:
        items = _api("/api/v1/indexer", timeout=20) or []
    except Exception as exc:  # noqa: BLE001
        log_once(f"体检读取索引器失败（{type(exc).__name__}）：{exc}", 600)
        return 0
    if not items or any(i.get("enable") for i in items):
        return 0

    ok, bad = [], []
    for it in items:
        body = dict(it)
        body["enable"] = True
        try:
            _api("/api/v1/indexer/%d" % it["id"], "PUT", body, timeout=45)
            ok.append(it.get("name") or str(it["id"]))
        except urllib.error.HTTPError as exc:
            bad.append("%s(HTTP%d)" % (it.get("name") or it["id"], exc.code))
        except Exception as exc:  # noqa: BLE001
            bad.append("%s(%s)" % (it.get("name") or it["id"], type(exc).__name__))
    if ok:
        log(f"⚠ 检测到 0 个索引器启用（Prowlarr 会查不出任何结果），"
            f"已自动恢复 {len(ok)} 个：{'、'.join(ok)}")
    if bad:
        log(f"⚠ 其中 {len(bad)} 个没能恢复：{'、'.join(bad)}")
    return len(ok)


def _apply(proxy_ok, detail):
    """状态翻转时的动作。顺序有讲究，见模块头部说明。"""
    with _lock:
        _state["proxy_ok"] = proxy_ok
        _state["detail"] = detail
        _state["since"] = time.time()

    indexers = []
    try:
        indexers = _api("/api/v1/indexer", timeout=20) or []
    except Exception as exc:  # noqa: BLE001
        log_once(f"读取索引器列表失败（{type(exc).__name__}）：{exc}", 600)

    if proxy_ok:
        try:
            if _set_proxy_enabled(True):
                log("代理可用 → proxyEnabled=true")
        except Exception as exc:  # noqa: BLE001
            log_once(f"开启代理开关失败（{type(exc).__name__}）：{exc}", 600)
        n = _resume_sites(indexers)
        if n:
            log(f"代理恢复：重新启用 {n} 个站")
        # 保险丝：万一清单丢了 / 被外部批量关掉，这里整批拉起
        try:
            _revive_all_if_empty()
        except Exception as exc:  # noqa: BLE001
            log_once(f"全站恢复检查失败（{type(exc).__name__}）：{exc}", 600)
        if time.time() - _state.get("last_heal", 0) >= HEAL_SEC:
            _state["last_heal"] = time.time()
            threading.Thread(target=_heal_disabled, name="pl-heal", daemon=True).start()
    else:
        # ① 先关总开关 —— 直连的 11 个站立刻恢复可用
        try:
            if _set_proxy_enabled(False):
                log(f"代理不可用（{detail}）→ proxyEnabled=false，改走直连")
        except Exception as exc:  # noqa: BLE001
            log_once(f"关闭代理开关失败（{type(exc).__name__}）：{exc}", 600)
        # ② 再逐个探测，把注定失败的站停掉（否则失败次数照旧累积）
        if indexers:
            _pause_sites(indexers)
    notify()


_on_change = None


def set_change_hook(fn):
    """server.py 用它注册「索引器列表变了，清缓存」的回调。"""
    global _on_change
    _on_change = fn


def notify():
    fn = _on_change
    if not fn:
        return
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


def _rescan_down():
    """DOWN 状态下的定期复扫：站可能换域名/自己恢复，也可能代理换了端口。

    ★ 判「代理回来了」必须用 probe_proxy()（TCP + 真打一次被墙站），
      不能只判 TCP。端口开着但节点不通太常见（v2ray 在跑、上游断了），
      只判 TCP 会翻回 UP → proxyEnabled=true、23 个站全开，一次搜索就把
      DisabledTill 推到几小时 —— 正是这个守卫存在的目的的反面。
      2026-11-25 测试实测：端口在、请求全失败时，旧代码照样翻 UP。
    """
    ok, detail = probe_proxy()
    if ok:
        _apply(True, detail or "ok")
        return True
    try:
        indexers = _api("/api/v1/indexer", timeout=20) or []
        _pause_sites(indexers)
    except Exception as exc:  # noqa: BLE001
        log_once(f"复扫失败（{type(exc).__name__}）：{exc}", 900)
    return False


def _loop():
    ok_streak = fail_streak = 0
    first = True
    while True:
        try:
            ok, detail = probe_proxy()
            if ok:
                ok_streak, fail_streak = ok_streak + 1, 0
            else:
                fail_streak, ok_streak = fail_streak + 1, 0
            cur = _state["proxy_ok"]
            _state["checked"] = _state.get("checked", 0) + 1

            if first:
                # 首轮不防抖：代理不在就立刻降级。晚 30 秒可能就多几百条
                # 失败记录，而误判的代价只是多等一轮（下一轮就恢复了）。
                first = False
                _apply(ok, detail)
            elif ok and cur is False and ok_streak >= 2:
                _apply(True, detail)
            elif (not ok) and cur is True and fail_streak >= 2:
                _apply(False, detail)
            elif cur is False and time.time() - _state.get("last_scan", 0) >= RESCAN_SEC:
                # 一直没代理：定期复扫（判据必须是 probe_proxy，见 _rescan_down）
                _rescan_down()
            elif time.time() - _state.get("last_check", 0) >= CHECK_SEC:
                # 代理一直正常、状态从不翻转时，也要定期确认索引器没被批量关掉
                _state["last_check"] = time.time()
                if cur is True:
                    try:
                        _revive_all_if_empty()
                    except Exception as exc:  # noqa: BLE001
                        log_once(f"定期体检失败（{type(exc).__name__}）：{exc}", 900)
                with _lock:
                    _state["detail"] = detail
            else:
                with _lock:
                    _state["detail"] = detail
        except Exception as exc:  # noqa: BLE001
            log_once(f"循环异常（{type(exc).__name__}）：{exc}", 300)
        time.sleep(PROBE_SEC)


def start():
    """由 server.py 调一次；重复调用无副作用。"""
    global _started
    if not GUARD_ON or _started:
        return False
    if not PROWLARR_KEY:
        log("未配置 PROWLARR_API_KEY，守卫生效跳过")
        return False
    _started = True
    try:
        paused = _load_state()
    except Exception as exc:  # noqa: BLE001  守则：这个模块不许把主流程带崩
        log_once(f"暂停清单读取失败（{type(exc).__name__}）：{exc}", 600)
        paused = []
    with _lock:
        _state["paused"] = paused
    if _state["paused"]:
        log(f"接手上次的暂停清单：{len(_state['paused'])} 个站")
    t = threading.Thread(target=_loop, name="prowlarr-guard", daemon=True)
    t.start()
    log(f"已启动（每 {PROBE_SEC}s 探一次代理；探针 {PROBE_URL}）")
    return True


def status():
    with _lock:
        snap = dict(_state)
        snap["paused"] = list(_state["paused"])
    snap["enabled"] = GUARD_ON and _started
    snap["probe_url"] = PROBE_URL
    snap["probe_sec"] = PROBE_SEC
    return snap
