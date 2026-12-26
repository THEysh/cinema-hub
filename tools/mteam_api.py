# -*- coding: utf-8 -*-
"""M-Team API 传输层、多入口容灾、边缘 IP 竞速与指数退避限流（从 server.py 解耦抽离）。

通过 `bind_runtime(server_module)` 动态读取运行时配置（MTEAM_API_KEY / MTEAM_HOSTS /
STATE_DIR / EDGE_IP_HEALTH / OPENER 等），完全兼容系统设置热重载与单元测试。
"""

import collections
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
import json
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_rt = None
_mteam_gap_lock = threading.Lock()
_mteam_gap_at = 0.0


def bind_runtime(mod):
    global _rt
    _rt = mod
    _throttle_load()


# 最近发出的馒头请求（时间、路径、耗时、结果）。只保留最近 300 条，
# 供 /api/brush/status 算「过去 10 分钟发了几个请求」——排查限流时，
# 靠猜不如直接看数。防的是「一次逻辑调用被放大成 N 个请求」这类问题复发。
_MT_REQ = collections.deque(maxlen=300)
_MT_REQ_LOCK = threading.Lock()


def _mt_note(path, ms, ok):
    with _MT_REQ_LOCK:
        _MT_REQ.append((time.time(), str(path), int(ms), bool(ok)))


def mteam_req_stats(window=600.0):
    """过去 window 秒内真实发出的馒头请求：数量 + 最近几条。"""
    window = float(window or 0)
    now = time.time()
    with _MT_REQ_LOCK:
        rows = [r for r in _MT_REQ if now - r[0] <= window] if window > 0 else []
    per_min = round(len(rows) / (window / 60.0), 2) if window > 0 else 0.0
    return {
        "window_sec": window,
        "n": len(rows),
        "per_min": per_min,
        "last": [{"ago": round(now - r[0]), "path": r[1], "ms": r[2],
                  "ok": r[3]} for r in rows[-8:]],
    }


class MteamThrottled(RuntimeError):
    """馒头 API 限速。确定性失败：绝不重试，冷却期内连请求都不发。"""


# pageSize 被拒（`code=1 參數錯誤`）。200 是实测上限但不在官方文档里，哪天站方收紧
# 就会整源报错。单独识别出来，让调用方把 pageSize 降一档重试 —— 关键是不能走
# `tries` 的立即重试：同样的参数重试一次只是白烧一个配额。
MTEAM_BAD_PARAM_HINTS = ("參數", "参数", "param")


class MteamBadParam(RuntimeError):
    """馒头认为请求参数非法。确定性失败：不重试，改参数由调用方负责。"""


_mteam_throttle_until = 0.0          # epoch 秒；> now 表示还在本地冷却
_mteam_throttle_level = 0            # 连续命中次数，驱动指数退避（冷静期后清零）
_mteam_last_throttle_at = 0.0        # 最近一次真的撞上限流的时间


def _throttle_file():
    return os.path.join(_rt.STATE_DIR, "mteam_throttle.json")


def _throttle_load():
    """启动时恢复限速档位。容器重启不该让我们退回「可以打了」再去撞一次。"""
    global _mteam_throttle_until, _mteam_throttle_level, _mteam_last_throttle_at
    try:
        with open(_throttle_file(), encoding="utf-8") as f:
            d = json.load(f)
        until = float(d.get("until") or 0)
        level = int(d.get("level") or 0)
        last = float(d.get("at") or 0)
    except Exception:      # noqa: BLE001  没这个文件就是没被限过
        return
    _mteam_last_throttle_at = last
    if level > 0 and until > time.time():
        _mteam_throttle_until, _mteam_throttle_level = until, level


def _throttle_save():
    import atomic_io
    try:
        atomic_io.atomic_write_json(
            _throttle_file(),
            {
                "until": _mteam_throttle_until,
                "level": _mteam_throttle_level,
                "at": _mteam_last_throttle_at,
            },
            indent=None,
        )
    except Exception:      # noqa: BLE001  落盘失败不影响内存里的状态
        pass


def _human_sec(sec):
    """秒数说人话：90 → 「1 分 30 秒」，1800 → 「30 分钟」。"""
    n = int(round(float(sec or 0)))
    if n < 60:
        return "%d 秒" % n
    m, s = divmod(n, 60)
    if m < 60:
        return "%d 分 %d 秒" % (m, s) if s and m < 10 else "%d 分钟" % m
    h, m = divmod(m, 60)
    return "%d 小时 %d 分" % (h, m) if m else "%d 小时" % h


def mteam_throttle_left():
    """距本地冷却结束还有几秒（0 = 没被限速）。前端据此显示「约 N 秒后恢复」。"""
    return max(0.0, _mteam_throttle_until - time.time())


def mteam_throttle_state():
    """(剩余秒数, 连续命中档位)。刷流页据此判断「是在限流，还是真出错」。"""
    return mteam_throttle_left(), _mteam_throttle_level


def _is_throttle_msg(msg):
    m = str(msg or "").lower()
    return any(h.lower() in m for h in _rt.MTEAM_THROTTLE_HINTS)


def _mteam_gap_wait(limit=10.0):
    """让两次**逻辑请求**至少隔 MTEAM_MIN_GAP 秒（并发调用会被串行化排队）。

    站方按请求数限速，刷流一轮要查两个分区、加种还要取种地址，不加间隔就会挤在
    同一秒里。这里用一把锁把「发出时间」串起来：第 N 个请求等够间隔再发。
    """
    global _mteam_gap_at
    gap = _rt.MTEAM_MIN_GAP
    if gap <= 0:
        return
    with _mteam_gap_lock:
        now = time.time()
        wait_s = gap - (now - _mteam_gap_at)
        if wait_s > 0:
            time.sleep(min(wait_s, limit))
        _mteam_gap_at = time.time()


def _is_bad_param_msg(msg):
    """站方在说「这个参数我不认」——降 pageSize 能救，重试同样参数救不了。"""
    m = str(msg or "")
    return any(h in m for h in MTEAM_BAD_PARAM_HINTS)


# M-Team 站内分类 id → (下载落点 key, 显示名, kind)。
# 分类号取自馒头（M-Team）的索引器定义（movie/tv/music 三组）再按 finder 的五类补齐：
#   405 动漫跟 Prowlarr 的 5070 TV/Anime 一样归 tv（剧场版也进剧集库，这是现状）；
#   404 纪录片跟 Prowlarr 的 5040 TV/Documentary 一样归 tv，两者保持一致；
#   403 综艺、410 电子书、其余（体育/软件/游戏/资料…）→ 各自大类或 other。
MTEAM_CATS = {
    "401": ("movies", "电影", "movie"),
    "419": ("movies", "电影", "movie"),
    "420": ("movies", "电影", "movie"),
    "421": ("movies", "电影", "movie"),
    "439": ("movies", "电影", "movie"),
    "402": ("tv", "剧集", "tv"),
    "403": ("tv", "剧集/综艺", "tv"),
    "435": ("tv", "剧集", "tv"),
    "438": ("tv", "剧集", "tv"),
    "404": ("tv", "纪录片", "tv"),
    "405": ("tv", "动漫", "anime"),
    "453": ("tv", "动漫", "anime"),
    "406": ("music", "音乐", "music"),
    "434": ("music", "无损音乐", "music"),
    "427": ("books", "电子书", "other"),
    "442": ("books", "有声书", "other"),
    "407": ("other", "体育", "other"),
    "422": ("other", "软件", "other"),
    "423": ("other", "PC游戏", "other"),
    "448": ("other", "TV游戏", "other"),
    "451": ("other", "教育影片", "other"),
    "409": ("other", "其他", "other"),
    "410": ("books", "电子书", "other"),
}

# 促销标签：私有站下载会算分享率，免费/半价是选种的重要依据
MTEAM_DISCOUNT = {
    "FREE": "免费",
    "_2X_FREE": "免费 2x",
    "PERCENT_50": "50%",
    "_2X_PERCENT_50": "50% 2x",
    "PERCENT_70": "30%",
    "_2X": "2x",
}

# ---------------------------------------------------------------- 馒头成人分区
# 馒头站的「综合」和「成人」是两个**独立分区**，分类号也是**两套独立命名空间**
# （实测交集为空：综合区 401~453，成人区 410/425/429/432/433）。同一个 410 在两区
# 指完全不同的东西，所以绝不能拿 MTEAM_CATS 去查成人区的行。
#
# 开关在请求体：`"mode": "normal"` = 综合（缺省就是这个），`"mode": "adult"` = 成人。
# 实测 `mode` 取值非法时接口直接回「參數錯誤或媒體類型不匹配」，不会静默当综合，
# 所以传错会立刻暴露，不用担心「以为搜了成人其实搜的是综合」。
#
# 成人一律进 media/adult（独立库根），不细分题材：成人区的分类号在站内有自己的
# 含义，但没有对应的叶子分类可对齐，细分只会让落点猜错。
# 未登记的分类号也归 adult —— 宁可粗，也不能落 other（Jellyfin 看不见）或 movies
# （和正常电影混排）。
MTEAM_ADULT_CAT = ("adult", "成人", "adult")
MTEAM_ADULT_CATS = {cid: MTEAM_ADULT_CAT for cid in ("410", "411", "412", "413", "424", "425", "426", "429", "430", "431", "432", "433", "436", "437", "440")}
# 馒头成人区官方细分标签（与站点前端徽标一致：有码 / 无码 / 动漫 / 写真等）
MTEAM_ADULT_SUBLABELS = {
    "410": "有码", "424": "有码", "431": "有码", "437": "有码",
    "429": "无码", "430": "无码", "432": "无码", "426": "无码",
    "436": "0Day", "425": "写真影集", "433": "写真图集",
    "411": "H-游戏", "412": "H-动漫", "413": "H-漫画", "440": "Gay",
}


def _mteam_call(path, payload=None, form=None, timeout=12, tries=1, budget=None):
    """调馒头官方 API，返回 data；失败抛 RuntimeError（消息可直接给用户看）。

    form 给定时按表单提交（取种接口只认表单），否则按 JSON 提交（搜索接口）。

    `tries>1` 只对**没拿到 HTTP 响应**的失败重试（握手被掐 / 读超时 / 连不上）；
    接口本身报错（code!=0，如密钥失效、触发限速）重试没有意义，直接抛。

    ★ 限速（`MteamThrottled`）是**绝对不能重试**的一类：重试会延长冷却窗口。
    命中后本地记 120 秒静默期，期间连请求都不发，直接抛给调用方去显示原因。

    `budget` 是这条请求的**总时间预算**：api.m-team.cc 单次耗时实测 3~12 秒随机
    （落在 Cloudflare 后面，TCP+TLS 就要 3 秒），固定每轮 12 秒会把慢但正常的请求
    误判失败。所以按预算派，每轮用「剩余时间」当 timeout，剩余不足就放弃——
    源列表里的搜索因此有一个可预期的上界，不会因为重试把整次搜索拖到半分钟。
    """
    left_cool = mteam_throttle_left()
    if left_cool > 0:
        # 冷却期内不发请求：发了也是「請求過於頻繁」，只会把窗口再推后。
        raise MteamThrottled(f"馒头接口限流中，本地暂停请求，约 {_human_sec(left_cool)}后自动恢复")
    tries = max(1, int(tries))
    deadline = time.time() + float(budget if budget else timeout * tries)
    last = None
    for attempt in range(tries):
        left = deadline - time.time()
        if left < 3:
            break
        try:
            return _mteam_call_once(path, payload, form, min(timeout, left))
        except MteamThrottled:
            raise                      # 限速：不重试、不 sleep，直接交出去
        except MteamBadParam:
            raise                      # 参数错：同样的参数再打一次也是错
        except _rt.MteamBizError:
            # ★ 站方明确的业务错误（密钥失效 / 资源下架 / 账号受限）：确定性失败，
            #   重试只会把「同一 tid 每天 10 次」的额度继续烧掉，还可能把限速窗口推后。
            #   以前这类错误是普通 RuntimeError，被当成网络抖动重试 tries-1 次。
            raise
        except RuntimeError as exc:
            # 带「HTTP xxx」的属于确定性失败，不重试
            if str(exc).startswith("HTTP ") or attempt + 1 >= tries:
                raise
            last = exc
        except Exception as exc:  # noqa: BLE001  网络层抖动，重试
            if attempt + 1 >= tries:
                raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
            last = exc
        time.sleep(min(0.8 + attempt * 0.4, max(0.0, deadline - time.time() - 1)))
    raise RuntimeError(str(last or "请求超时"))


_MT_GOOD = [""]          # 上次成功的馒头入口（进程内记忆，重启后重新探）


def _mteam_post(hosts, path, body, headers, budget_left):
    """按域名列表**串行**试探；每个域名内部再**并发**试它的所有边缘 IP。

    两层策略是分开的，别合并：
      · 域名之间串行 —— 主域名正常时只打主域名（实测 1.2~1.4s 回来），
        不能把 3 个域名同时打，那等于把一个请求变成三个，白白三倍消耗配额。
      · 同一域名下的 IP 并发 —— 单个边缘 IP 的 TLS 握手成功率只有约一半，
        并发才能保证总耗时 = 最快的那个 IP，而不是最慢的那个（串行实测被
        一个 15 秒的慢 IP 吃光 45 秒预算）。
    """
    if isinstance(hosts, str):
        hosts = [hosts]
    # ★ 上次成功的入口排到最前面（2026-11-17）：api2 现在对本机出口回 403 地区拦截，
    #   每次调用都先撞一次 403 再换下一个 = 白付一次超时（实测 0.3~2s）。
    good = _MT_GOOD[0]
    if good and good in hosts:
        hosts = [good] + [h for h in hosts if h != good]
    last = None
    left = float(budget_left)
    for i, host in enumerate(hosts):
        # 末位域名吃掉全部剩余预算；前面的按份分，避免一个死域名把预算耗光。
        share = left if i == len(hosts) - 1 else max(6.0, left * 0.55)
        try:
            raw = _mteam_post_one(host, path, body, headers, share)
            if _MT_GOOD[0] != host:      # 记住这个入口，下次直接用它
                _MT_GOOD[0] = host
            return raw
        except Exception as exc:  # noqa: BLE001  这个域名不可用，换下一个
            last = exc
            left -= share * 0.9
            print(f"[find-helper] 馒头入口 {host} 不可用（{type(exc).__name__}: "
                  f"{str(exc)[:80]}），换下一个", flush=True)
            if left < 5:
                break
    raise RuntimeError(str(last or "馒头连接失败（所有入口都不可用）"))


def _mteam_resolve(host):
    """域名 → 去重后的 A 记录；解析失败退回域名本身（交给 socket 再试一次）。"""
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return [host]
    ips = []
    for i in infos:
        if i[4][0] not in ips:
            ips.append(i[4][0])
    return ips or [host]


def _mteam_connect(ip, host, ctx, per):
    """只做 TCP → TLS 握手，**不发请求**。

    ★ 为什么把「握手」和「发请求」拆开（2026-11-10）：以前是每个 IP 都跑完整的
      POST，4 个边缘 IP 并发 = 站方收到 4 份一模一样的请求。而馒头按**请求数**
      限速（第三方站点定义 1 req/s、突发 3），刷流每轮拉 2 个分区就是 8 个请求，
      必然触发「請求過於頻繁」，然后进入「静默 120s → 再撞」的死循环。
      现在只赛握手（慢的确实是握手：单 IP 成功率约一半），请求只发一次。
    """
    sock = socket.create_connection((ip, 443), timeout=per)
    try:
        sock.settimeout(max(10.0, per * 2))
        return ctx.wrap_socket(sock, server_hostname=host)
    except (ssl.SSLError, OSError):
        try:
            sock.close()
        except OSError:
            pass
        raise


def _mteam_exchange(tls, host, path, body, headers, ip=""):
    """在已握手的连接上发一次 POST 并读完响应（Connection: close）。

    使用 pt_sites.http_client.read_http_response：
      - 按 Content-Length / chunked 结束块提前收尾，不等对端 close_notify；
      - 若触发 OpenSSL 3.x SSLEOFError 但响应体已收齐，经 _parse_http 严格校验通过后直接成功返回。
    """
    head = [f"POST {path} HTTP/1.1", f"Host: {host}",
            f"Content-Length: {len(body)}", "Connection: close",
            "Accept-Encoding: identity"]
    for k, v in headers.items():
        if k.lower() in ("host", "content-length", "connection",
                         "accept-encoding"):
            continue
        head.append(f"{k}: {v}")
    t0 = time.time()
    try:
        tls.sendall(("\r\n".join(head) + "\r\n\r\n").encode() + body)
        buf = _rt.pt_read_http_response(tls)
        out = _parse_http(buf, ip)
    except Exception:
        _mt_note(path, (time.time() - t0) * 1000, False)
        raise
    _mt_note(path, (time.time() - t0) * 1000, True)
    return out


def _close_quietly(sock):
    try:
        sock.close()
    except OSError:
        pass


def _reap_late(futs):
    """把「我们走了之后才握手完成」的连接关掉 —— 否则每次调用泄漏几个 fd。"""
    for f in futs:
        try:
            tls = f.result(timeout=30)
        except Exception:      # noqa: BLE001  握手失败/取消：没有连接要关
            continue
        _close_quietly(tls)


def _mteam_post_one(host, path, body, headers, budget_left):
    """单个域名：多个边缘 IP **并发握手**，谁先握上就用谁发请求。

    为什么不用 urllib：馒头在 Cloudflare 后面，实测单个 IP 的 TLS 握手成功率只有
    约一半（1.7s 成功 / 6s 卡死交替出现），串行时一个慢 IP 会把预算吃光。urllib 只在
    TCP 阶段换地址，握手被丢包就直接抛 `_ssl.c:1015`——用户看到的就是「馒头搜不到了」。

    ★ 必须并发（否则慢 IP 吃光预算），但**只能并发到握手为止**：请求只发一次。
      这是 2026-11-10 那轮「馒头限流」的主因 —— 之前 4 个 IP 各发一份 POST，
      一次逻辑调用在站方那边算 4 次。
    """
    ips = _rt.EDGE_IP_HEALTH.sort_ips(host, _mteam_resolve(host))
    ctx = _rt.pt_create_tls_context()
    per = min(9.0, max(5.0, budget_left / 2))     # 每个 IP 的 TCP 握手窗口
    deadline = time.time() + max(10.0, budget_left)
    pool = ThreadPoolExecutor(max_workers=len(ips), thread_name_prefix="mteam")
    futs = {pool.submit(_mteam_connect, ip, host, ctx, per): ip for ip in ips}
    pending = set(futs)
    conns = []                  # [(ip, tls)] 已握手的连接，按完成先后
    last = None
    try:
        for _attempt in range(2):      # 第一条连接发请求失败才换第二条
            # 取一条已握手的连接；还没有就等（只等到下一条握手完成，不等全部）
            while not conns and pending:
                left = deadline - time.time()
                if left <= 0:
                    break
                done, pending = wait(pending, timeout=left,
                                     return_when=FIRST_COMPLETED)
                for f in done:
                    ip = futs[f]
                    try:
                        conns.append((ip, f.result()))
                    except Exception as exc:  # noqa: BLE001 单个 IP 失败不影响其他
                        _rt.EDGE_IP_HEALTH.mark_bad(host, ip)
                        last = exc
            if not conns:
                break
            ip, tls = conns.pop(0)
            try:
                res = _mteam_exchange(tls, host, path, body, headers, ip)
                _rt.EDGE_IP_HEALTH.mark_good(host, ip)
                return res
            except Exception as exc:  # noqa: BLE001 响应被掐断：换下一条连接重发一次
                _rt.EDGE_IP_HEALTH.mark_bad(host, ip)
                last = exc
            finally:
                _close_quietly(tls)
        raise RuntimeError(f"{type(last).__name__}: {last}" if last
                           else "馒头连接失败（所有边缘 IP 都握手失败）")
    finally:
        pool.shutdown(wait=False)
        for _ip, tls in conns:     # 没用上的握手连接必须关掉，别泄漏 fd
            _close_quietly(tls)
        if pending:                # 还在握手中的：完成后由回收线程关掉
            threading.Thread(target=_reap_late, args=(list(pending),),
                             name="mteam-reap", daemon=True).start()


def _http_parts(buf, ip):
    """把裸 HTTP 响应拆成 (status, headers, body)。

    Connection: close，所以读到 EOF 就是全部。3xx 不在这里抛错——取种那头要
    拿 Location 跟着跳（馒头 dlv2 会 302 到文件源），抛掉就没法跳了。
    """
    sep = buf.find(b"\r\n\r\n")
    if sep < 0:
        raise RuntimeError(f"响应头不完整（{ip}）")
    head = buf[:sep].decode("iso-8859-1", "ignore").split("\r\n")
    if not head or " " not in head[0]:
        raise RuntimeError(f"响应状态行异常（{ip}）")
    try:
        status = int(head[0].split(" ")[1])
    except (IndexError, ValueError):
        raise RuntimeError(f"响应状态码异常（{ip}）")
    hdrs = {}
    for ln in head[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()
    body = buf[sep + 4:]
    # ★ 用 in 判断：「gzip, chunked」这种组合值用 == 会掉进 else 分支，把 chunk
    #   帧原样当 body 返回。chunked 分支同样要做截断检测——以前这里三个 break
    #   出口都不区分「正常结束」和「数据被掐断」，只剩 Content-Length 那边有校验，
    #   于是半截 JSON / 半截 bencode 会以「解析失败」的形式冒出去，看不出是网络问题，
    #   并发层还会把它当成功、不再换 IP 重试。
    if "chunked" in hdrs.get("transfer-encoding", "").lower():
        out, rest = b"", body
        while True:
            i = rest.find(b"\r\n")
            if i < 0:
                raise RuntimeError(f"响应被截断（{ip}：chunked 缺长度行）")
            try:
                size = int(rest[:i].split(b";")[0], 16)
            except ValueError:
                raise RuntimeError(f"chunked 长度行异常（{ip}）")
            if size == 0:
                break
            end = i + 2 + size
            if len(rest) < end + 2:
                raise RuntimeError(
                    f"响应被截断（{ip}：chunk 还差 {end + 2 - len(rest)} 字节）")
            out += rest[i + 2:end]
            rest = rest[end + 2:]
        body = out
    else:
        # ★ 截断检测：`UNEXPECTED_EOF_WHILE_READING` 的常见形态就是「头发了、
        #   正文没发完连接就断」。裸 socket 读到 EOF 会静默返回半截，若不校验，
        #   半截 bencode 会以「解析失败」的形式冒出去，看不出是网络问题，
        #   而且并发层会误把这条当成功、不再换 IP 重试。
        cl = hdrs.get("content-length", "")
        if cl.isdigit() and len(body) != int(cl):
            raise RuntimeError(f"响应被截断（{ip}：{len(body)}/{cl} 字节）")
    return status, hdrs, body


def _parse_http(buf, ip):
    """解析裸 HTTP 响应，只要 body；>=400 当失败。

    ★ 403 要把站方原文带出来（2026-11-17）：`api2.m-team.cc` 对本机出口回的是
      `403 Forbidden / The region has been denied.`（CDN 地区拦截），不是限流、
      也不是密钥问题。只报「HTTP 403」时人会以为是风控，然后在错的方向上查半天。
    """
    status, _hdrs, body = _http_parts(buf, ip)
    if status >= 400:
        text = body.decode("utf-8", "replace")[:400].lower() if body else ""
        if status == 403 and ("region has been denied" in text
                             or "the region" in text):
            raise RuntimeError(f"HTTP 403 地区被拒（{ip} 这个出口被馒头 CDN 拦了）")
        raise RuntimeError(f"HTTP {status}")
    return body


# ---- 取种（dlv2）的 GET：必须多 IP 并发 ------------------------------------
# 和搜索接口同一个坑，但更疼：`OPENER.open()`（urllib）只在 **TCP** 阶段换地址，
# TLS 握手/读响应被 Cloudflare 掐了就一路抛到底。用户看到的就是
#   取种失败：<urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF ...>
# 实测 api2.m-team.cc 解析出 4 个边缘 IP，其中个别 IP 会「握手成功但响应读到一半
# 直接 EOF」；urllib 只用第一个，运气不好就是必失败。改成 4 个 IP 并发、谁先
# 拿到完整响应用谁，总耗时还是最快那个（实测 2~3 秒）。
def _mteam_get_ip(ip, host, path, ctx, per, abort=None):
    """对单个 IP 发一次 GET，返回 (status, headers, body)。失败抛异常由并发层挑赢家。"""
    sock = socket.create_connection((ip, 443), timeout=per)
    try:
        sock.settimeout(max(10.0, per * 2))
        tls = ctx.wrap_socket(sock, server_hostname=host)
    except (ssl.SSLError, OSError):
        try:
            sock.close()
        except OSError:
            pass
        raise
    try:
        # 别的 IP 已经拿到响应了就别再发：这一次 GET 会真的占用馒头当天的下载额度
        if abort is not None and abort.is_set():
            raise RuntimeError(f"{ip} 已被更快的 IP 抢先，未发请求")
        head = [f"GET {path} HTTP/1.1", f"Host: {host}",
                f"User-Agent: {_rt.UA}", "Accept: */*",
                "Accept-Encoding: identity", "Connection: close"]
        tls.sendall(("\r\n".join(head) + "\r\n\r\n").encode())
        buf = _rt.pt_read_http_response(tls, max_bytes=64 * 1024 * 1024)
    finally:
        try:
            tls.close()
        except OSError:
            pass
    return _http_parts(buf, ip)


def _mteam_get(url, per=8.0):
    """对 url 的 host 并发试所有边缘 IP，返回 (status, headers, body)。不跟跳转。"""
    p = urllib.parse.urlparse(url)
    host = p.hostname or ""
    if not host:
        raise RuntimeError("下载地址无效")
    path = (p.path or "/") + (("?" + p.query) if p.query else "")
    if p.scheme != "https":       # 馒头走 https；万一不是就退回 urllib 一次
        with _rt.OPENER.open(urllib.request.Request(url, headers={"User-Agent": _rt.UA}),
                         timeout=per) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = []
        for i in infos:
            if i[4][0] not in ips:
                ips.append(i[4][0])
    except OSError:
        ips = []
    ips = _rt.EDGE_IP_HEALTH.sort_ips(host, ips or [host])
    ctx = _rt.pt_create_tls_context()
    pool = ThreadPoolExecutor(max_workers=len(ips), thread_name_prefix="mtget")
    # ★ f.cancel() 在这里是空操作：max_workers == len(ips)，提交即启动，
    #   只能取消「还没开始」的 future。于是「已经有赢家了」之后，其余 IP 仍会
    #   把同一份 GET 发给馒头 —— 而 dlv2 的每一次成功都计入「同种子当天 10 次」。
    #   用 Event 在发送前拦一道，能拦掉还没发出请求的那几个。
    abort = threading.Event()
    futs = [pool.submit(_mteam_get_ip, ip, host, path, ctx, per, abort)
            for ip in ips]
    last = None
    try:
        for f in as_completed(futs, timeout=max(per * 2, 10.0)):
            try:
                return f.result()
            except Exception as exc:  # noqa: BLE001  单个 IP 失败不影响其他
                last = exc
    except TimeoutError:
        pass
    finally:
        abort.set()
        for f in futs:      # 已经有赢家了，剩下的别再白等 10 秒，直接叫停
            f.cancel()
        pool.shutdown(wait=False)
    raise RuntimeError(f"{type(last).__name__}: {last}" if last
                       else "所有边缘 IP 都没取到")


def _mteam_dl_fetch(url, timeout=10, hops=3):
    """取 .torrent 字节，跟着 302 走（dlv2 会跳到文件源，域名可能不同）。"""
    for _ in range(hops):
        status, hdrs, body = _mteam_get(url, per=min(8.0, max(5.0, timeout / 2)))
        if status in (301, 302, 303, 307, 308) and hdrs.get("location"):
            nxt = urllib.parse.urljoin(url, hdrs["location"])
            if nxt == url:
                raise RuntimeError(f"跳转成环（{status}）")
            url = nxt
            continue
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")
        return body
    raise RuntimeError("跳转次数过多")


def _mteam_call_once(path, payload=None, form=None, timeout=12):
    """单次请求（不重试），供 _mteam_call 包一层重试。"""
    global _mteam_throttle_until, _mteam_throttle_level, _mteam_last_throttle_at
    if not _rt.MTEAM_API_KEY:
        raise RuntimeError("未配置馒头 API 密钥")
    headers = {
        "x-api-key": _rt.MTEAM_API_KEY,
        "User-Agent": _rt.UA,
        "Accept": "application/json, text/plain, */*",
    }
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    else:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    # 传域名列表而不是单个 host：主入口挂了自动轮到备用（见 MTEAM_HOSTS）
    _mteam_gap_wait(limit=max(1.0, min(10.0, timeout)))
    raw = _mteam_post(_rt.MTEAM_HOSTS, path, body, headers, timeout)
    try:
        d = json.loads(raw.decode("utf-8", "ignore"))
    except ValueError as exc:
        raise RuntimeError("接口返回不是 JSON") from exc
    if not isinstance(d, dict):
        raise RuntimeError("接口返回格式异常")
    if str(d.get("code")) != "0":
        msg = str(d.get("message") or f"code={d.get('code')}")
        if _is_throttle_msg(msg):
            # ★ 指数退避，不能是固定时长：固定 120 秒 + 页面上有 90 秒轮询，
            #   等于每 180 秒必然在「冷却刚过」时真发一次请求、必然再被限，
            #   站方窗口被我们自己无限续期（实测 90 分钟不恢复，间隔精确 180.0 秒）。
            #   档位只在「真的又撞上了」时才 +1，成功一次立刻清零。
            _mteam_throttle_level += 1
            _mteam_last_throttle_at = time.time()
            cool = min(_rt.MTEAM_THROTTLE_COOLDOWN * (2 ** (_mteam_throttle_level - 1)),
                       _rt.MTEAM_THROTTLE_MAX)
            _mteam_throttle_until = time.time() + cool
            _throttle_save()
            print(f"[find-helper] 馒头限流第 {_mteam_throttle_level} 次命中，"
                  f"本地静默 {int(cool)}s（站方原文：{msg}）", flush=True)
            try:
                import notifier
                notifier.send(
                    "throttle",
                    "馒头接口触发限流",
                    f"连续第 {_mteam_throttle_level} 次命中限流，本地已静默 {_human_sec(cool)}。\n站方提示：{msg}",
                    cooldown=1800,
                )
            except Exception:      # noqa: BLE001
                pass
            raise MteamThrottled(
                f"馒头接口限流（连续第 {_mteam_throttle_level} 次），"
                f"本地暂停请求 {_human_sec(cool)}")
        if _is_bad_param_msg(msg):
            raise MteamBadParam(msg)
        # 其余 code!=0 都是站方给出的确定性结论（密钥失效、资源下架、账号受限…），
        # 用专门的类型抛出去，_mteam_call 才不会再拿它去重试。
        raise _rt.MteamBizError(msg)
    # 成功一次就把冷却解除；但**档位只在冷静期之后才清零**（见 MTEAM_THROTTLE_RESET）：
    # 否则两个分区里任意一个查成功，退避就永远停在 120 秒，升不到 240/480。
    _mteam_throttle_until = 0.0
    if _mteam_throttle_level and (
            time.time() - _mteam_last_throttle_at >= _rt.MTEAM_THROTTLE_RESET):
        _mteam_throttle_level = 0
        _mteam_last_throttle_at = 0.0
        _throttle_save()
    return d.get("data")

