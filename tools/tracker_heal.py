"""qBittorrent tracker 会话自愈。

★ 这个模块只解决 tracker 层的故障，别往里塞别的东西。

两类故障、两级修法：

【会话类】现象：某个种下到一半突然 0 字节/秒，进度再也不动，看着像「下载中途停止」。
馒头（M-Team，NexusPHP）的 tracker 会回：

    You already are downloading the same torrent.
    You may only leech from one location at a time.

意思是「这个种在同一账号下已经有另一个下载会话」，于是它**拒绝下发 peer**
（`status=5`，`peers=-1`）。私有种又禁用了 DHT/PeX/LSD，所以拿不到任何 peer，
速度恒 0。

真因不是「真的在别处下载」，而是 **qB 重启**：进程重启后 peer_id 变了，旧 peer_id
的会话还挂在 tracker 的 peer 表里（Docker 停容器时 qB 常常来不及 announce
`event=stopped`），新会话就被判成「第二个下载位置」。实测 2026-10-31：qB 16:48
重启后，15:52 添加的《宝莲灯》卡在 17.3% 一个半小时；手动 stop→start 一次，
tracker 立刻变 `status=2 / peers=121`，速度从 0 升到 13~20 MB/s。

修法就是「stop 一下再 start」——`stop` 会让 qB 对**当前** peer_id 发 `stopped`，
把会话从 tracker 里摘掉，`start` 重新 announce 就正常了。已验证。

【网络类】现象：tracker `status=4`，msg 是 Connection refused / timed out 一类，
种的进度卡死、全局 0 速。两种真因：
  a. tracker 域名解析到的 Cloudflare 边缘 IP 被墙（2026-11-06 实测整批被墙过，
     靠 compose `extra_hosts` 钉可用 IP 解决）——这时重试一百次也没用，
     **必须人工换 IP**（重测 188.114.x / 104.21.x / 104.16.x，见 README）。
  b. IP 其实是通的，但 qB 的 announce 失败一次后陷入**指数退避**，旧错误状态
     挂在 tracker 上不再重试（2026-11-06 上午实测：6 个刷流种全部 st4 卡死，
     容器内 curl 一切正常，`/torrents/reannounce` 一次全部复活）。
区别靠探测：finder 侧对 `TRACKER_EDGE_IPS`（应与 compose 里 qB 的 extra_hosts
钉的 IP 保持一致）做 TCP 443 探测。通 → 情况 b → 先 reannounce（无损），
`REANN_WAIT` 秒后还坏再 stop→start；不通 → 情况 a → 只报警不动手。

保守三原则（都必要）：
  1. 只处理**当前速度 0** 的种 —— 在动的种 stop 一次会白丢 peer 连接，
     重新连回来要几十秒，得不偿失。
  2. 只处理 msg 命中 `HINTS`/`NET_HINTS` 的 —— 别的 tracker 错误（unregistered、
     审核中、"torrent not found"）重启一百次也没用，那是种子/账号的问题。
  3. 每个种 30 分钟内只修一次 —— 修不好说明不是这个原因，别反复打 tracker。
"""

import json
import os
import socket
import threading
import time

HEAL_SEC = float(os.environ.get("TRACKER_HEAL_SEC", "180"))    # 每轮间隔
COOLDOWN = float(os.environ.get("TRACKER_HEAL_COOL", "1800"))  # 同一种的冷却

# tracker 返回的原文（英文，大小写归一后再匹配）
HINTS = (
    "already are downloading the same torrent",
    "may only leech from one location",
    "you already are downloading",
)

# 网络类 tracker 错误（status=4 时命中才算）
NET_HINTS = (
    "connection refused",
    "timed out",
    "connection timed out",
    "host not found",
    "no route to host",
    "network is unreachable",
    "connection reset",
)

# compose 里 qB extra_hosts 钉的 CF 边缘 IP（默认不钉 —— 需要时由
# docker-compose.mteam.yml 那一层把它设进 env）。留空 = 这台机器没钉 IP，
# 走正常 DNS，此时**不能**把「探不到」当成「被墙」，否则自愈逻辑会整段失效。
EDGE_IPS = [ip for ip in (os.environ.get(
    "TRACKER_EDGE_IPS", "") or "").replace(" ", "").split(",") if ip]
EDGE_PINNED = bool(EDGE_IPS)
EDGE_PORT = 443

# reannounce 后等多久再复查；仍坏才升级到 stop→start
REANN_WAIT = float(os.environ.get("TRACKER_HEAL_REANN_WAIT", "240"))

# stop 与 start 之间的间隔：太短 qB 可能还没把 stopped 发出去
BOUNCE_GAP = 5.0

# 这些状态绝不碰：用户手动停的不能被自愈顺手 resume，报错的更不能动
_FROZEN_STATES = ("stoppedDL", "stoppedUP", "pausedDL", "pausedUP",
                  "error", "missingFiles", "moving")


def _edge_ok():
    """finder 侧探测钉住的边缘 IP 是否可达；返回首个通的 IP，全挂返回空串。"""
    for ip in EDGE_IPS:
        try:
            s = socket.create_connection((ip, EDGE_PORT), timeout=4)
            s.close()
            return ip
        except OSError:
            continue
    return ""


def _is_announce_url(url):
    """这条 tracker 是不是**真的 announce 端点**。

    ★ 为什么需要这一层：qB 的种里常带一堆「伪 tracker」——最常见的是
      `https://cf.trackerslist.com/nohttp.txt` 这类**订阅清单链接**（有人做种时
      把 tracker 列表当 tracker 塞进了种子）。它们永远不会成功，qB 对它们报
      Connection refused / Host not found，而下面的判定是「任意一条 status=4 且
      命中网络关键词就算故障」，于是**好种被误判**：reannounce → 240 秒后仍坏 →
      stop/start。每次 stop 期间都不在上传，日志还被刷满。
      2026-11-09 实测：两个种因为这种伪 tracker 每小时被 bounce 多轮，
      60 分钟 64 行 tracker-heal 日志，而它们真实的 tracker 状态是 1/2（正常）。

    判定只看「有没有 announce 路径」：http(s)/udp + 路径里含 `/announce`
    （`/announce`、`/announce.php`、`/announce?credential=…` 都算）。
    """
    u = (url or "").strip().lower()
    if not u or u.startswith("**"):        # 空 / [DHT]、[PeX]、[LSD] 占位
        return False
    if not (u.startswith("http://") or u.startswith("https://")
            or u.startswith("udp://")):
        return False
    path = u.split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    return "/announce" in path


def _bad_msg(qb_call, hash_):
    """该种是否处于可自愈的 tracker 故障。

    返回 (kind, msg, junk)：kind ∈ ''|'session'|'net'；junk 是「不是 announce 地址、
    已被忽略」的条目 URL 列表（只用于打一次日志，不参与判定）。

    ★ 判定口径（2026-11-09 收紧）：**只要还有一条 announce tracker 是好的（status
      2/3），就不算故障**。以前是「任意一条 status=4 且命中网络关键词就算」，
      而公开种普遍带几条早就死掉的 UDP tracker（+ 订阅清单伪 tracker），结果
      永远有「坏的那一条」，好种被无限 reannounce / stop-start。实测 3 个种
      全是「部分坏」（ok=3~7 条、bad=1~13 条），没有一个是全坏。
      私有站（馒头）通常只有一条 tracker，坏了就是全坏 —— 那种情况照旧自愈。
    """
    try:
        tr = json.loads(qb_call("/api/v2/torrents/trackers?hash=" + hash_))
    except Exception:  # noqa: BLE001  qB 抖动就当没毛病，下一轮再看
        return "", "", []
    if not isinstance(tr, list):   # qB 出错时可能回一个 dict（{"error": ...}）
        return "", "", []
    kind, msg, junk = "", "", []
    working = 0            # status 2=工作中 / 3=正在更新
    net_msg = ""           # 第一条「网络类故障」的原文（仅在全部坏时才采信）
    for x in tr or []:
        url = x.get("url") or ""
        if not _is_announce_url(url):
            # ★ 伪 tracker 一律不参与判定。它们（订阅清单 .txt 之类）永远失败，
            #   拿它们当依据会把好好的种反复 stop/start。
            if url and not url.startswith("**") and url not in junk:
                junk.append(url)
            continue
        st = x.get("status")
        if st in (2, 3):
            working += 1
        m = (x.get("msg") or "").lower()
        if not m:
            continue
        if not kind and any(h in m for h in HINTS):
            # 「同一账号已有下载会话」是确定性的，不用等全坏
            kind, msg = "session", x.get("msg") or ""
        if (not net_msg and st == 4
                and any(h in m for h in NET_HINTS)):
            net_msg = x.get("msg") or ""
    if not kind and net_msg and working == 0:
        kind, msg = "net", net_msg
    return kind, msg, junk


def _bounce(qb_call, hash_):
    """stop → 等几秒 → start。qB 5.x 是 stop/start，pause/resume 已 404。

    ★ 2026-11-25：这里以前是两句直白的调用，于是 qB 抖一下（重启/超时）就可能
      让 start 失败 —— 那个种就永久停在 stoppedDL。而 stoppedDL 在 _FROZEN_STATES
      里（那是为了保护「用户手动停的种」，理由充分），**下一轮直接被跳过**，
      再没有任何代码会去启动它：下载停在半路，日志只有一行「处置失败」。
      现在 stop 失败也照常尝试 start；start 失败重试一次，两次都失败就抛一条
      写明「它还停着」的错误，让日志里的人知道要手动 start。
    """
    try:
        qb_call("/api/v2/torrents/stop", {"hashes": hash_})
    except Exception:  # noqa: BLE001  stop 没成功也要继续 start（可能本来就没在跑）
        pass
    time.sleep(BOUNCE_GAP)
    last_exc = None
    for attempt in (1, 2):
        try:
            qb_call("/api/v2/torrents/start", {"hashes": hash_})
            return True
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == 1:
                time.sleep(2.0)
    raise RuntimeError(
        "stop 成功但 start 连续失败，这个种现在停着，需要手动 resume："
        "%s: %s" % (hash_[:8], last_exc))


def _loop(qb_call, log):
    last = {}          # hash -> 上次处置时间（bounce/reannounce 共用冷却）
    reann = {}         # hash -> 上次 reannounce 时间
    stage = {}         # hash -> "reann"：已 reannounce 过，下一步该升级 stop/start
    junk_seen = set()  # 已经提示过「种里有伪 tracker」的 hash（每个种只说一次）
    edge_down = False  # 边缘 IP 状态标记：只在状态翻转时打日志，不刷屏
    need_start = {}    # hash -> 我们 stop 过、但还没能启动回来的时间

    def _bounce_tracked(h, name):
        """stop/start 一次；启动失败就把这个种记进 need_start，下一轮再救。

        ★ 2026-11-25：自愈自己把种停掉之后必须负责把它启动回来。失败一次的种
          会停在 stoppedDL —— 而 stoppedDL 属于 _FROZEN_STATES（保护用户手动停的种），
          下一轮直接被跳过，等于自愈把用户正在下的东西停死了。
        """
        try:
            _bounce(qb_call, h)
            need_start.pop(h, None)
            return True
        except Exception as exc:  # noqa: BLE001
            need_start[h] = time.time()
            log(f"[tracker-heal] 「{name}」停止后启动失败（{str(exc)[:80]}），"
                f"下一轮再试；它现在停着")
            return False

    while True:
        try:
            tor = json.loads(qb_call("/api/v2/torrents/info"))
        except Exception as exc:  # noqa: BLE001  qB 不可达：整轮跳过
            log(f"[tracker-heal] 读种子列表失败（{type(exc).__name__}: {str(exc)[:60]}），跳过本轮")
            tor = []
        if not isinstance(tor, list):
            # ★ qB 出错时可能回一个 dict（{"error": ...}）。以前这里直接 for t in tor
            #   去取 t.get(...)，AttributeError 会把整个 tracker-heal 线程打死，
            #   而线程死了没有任何人会发现（自愈从此静默停摆）。
            log(f"[tracker-heal] 种子列表不是列表（{type(tor).__name__}），跳过本轮")
            tor = []
        now = time.time()
        for t in tor or []:
            h = t.get("hash") or ""
            if not h:
                continue
            if h in need_start and t.get("state") in ("stoppedDL", "stoppedUP"):
                # 我们自己停的种，先救回来（不救就永远停在「用户手动停」那一档里）
                nm = (t.get("name") or h)[:40]
                try:
                    qb_call("/api/v2/torrents/start", {"hashes": h})
                    need_start.pop(h, None)
                    log(f"[tracker-heal] 「{nm}」上一轮停掉后没能启动，本轮已重新启动")
                except Exception as exc:  # noqa: BLE001
                    if time.time() - need_start.get(h, 0) > 900:
                        log(f"[tracker-heal] 「{nm}」仍然启动不了（{str(exc)[:60]}），"
                            f"需要手动 resume")
                continue
            if h in need_start and t.get("state") in ("pausedDL", "pausedUP"):
                # 我们停掉之后**用户自己按了暂停**：这是明确的意思表示，别再替他启动
                need_start.pop(h, None)
                log(f"[tracker-heal] 「{(t.get('name') or h)[:40]}」被手动暂停，不再自动启动")
                continue
            if t.get("state") in _FROZEN_STATES:
                continue
            speed = max(t.get("dlspeed", 0), t.get("upspeed", 0))
            if speed > 0:                      # 在动就别碰
                continue
            # ★ 冷却必须按阶段区分：reannounce 之后要**尽快**（REANN_WAIT 秒）复查
            #   才能决定是否升级 stop/start。若这里一律等 COOLDOWN(1800)，
            #   那么复查时 `now - reann[h]` 必然 ≥ REANN_WAIT，又走回 reannounce
            #   分支 —— 承诺的「仍坏再 stop/start」是死代码，st4 卡死的种子只会
            #   每 30 分钟被温柔地 reannounce 一次、永远不复活，日志还反复宣称
            #   下次就 stop/start。
            wait = REANN_WAIT if stage.get(h) == "reann" else COOLDOWN
            if now - last.get(h, 0) < wait:
                continue
            kind, msg, junk = _bad_msg(qb_call, h)
            if junk and h not in junk_seen:
                if len(junk_seen) > 500:
                    junk_seen.clear()
                junk_seen.add(h)
                nm = (t.get("name") or h)[:40]
                log(f"[tracker-heal] 「{nm}」[{h[:8]}] 的 tracker 里有 {len(junk)} 条不是"
                    f" announce 地址（{junk[0][:70]}），已忽略 —— 它们永远不会成功，"
                    f"qB 里可以手动删掉，别再让它们影响自愈判定")
            if not kind:
                stage.pop(h, None)     # 已经自己好了：下次再来从 reannounce 重新开始
                reann.pop(h, None)
                continue
            name = (t.get("name") or h)[:40]
            try:
                if kind == "session":
                    log(f"[tracker-heal] 「{name}」被 tracker 判成重复下载（{msg[:60]}）"
                        f" → stop/start 重建会话")
                    ok = _bounce_tracked(h, name)
                    last[h] = now
                    if ok:
                        log(f"[tracker-heal] 「{name}」已重建会话，{BOUNCE_GAP + 10:.0f} 秒后复查 tracker 状态")
                else:  # net
                    # ★ 没配 TRACKER_EDGE_IPS = 这台机器没钉 IP（默认走正常 DNS）。
                    #   此时探不到 IP 属正常，绝不能当成"被墙"——否则全新部署上
                    #   announce 一旦失败就直接跳过自愈，种子永远卡在 0 速。
                    ip = _edge_ok() if EDGE_PINNED else ""
                    if EDGE_PINNED and not ip:
                        if not edge_down:
                            log(f"[tracker-heal] ⚠ 边缘 IP {EDGE_IPS} 全部不可达——"
                                f"tracker IP 可能被墙，请人工换 .env 里 MTEAM_TRACKER_IP1/2"
                                f"（方法见 README「tracker.m-team.cc 也要钉 hosts」），本次跳过")
                            edge_down = True
                        continue
                    if EDGE_PINNED and edge_down:
                        log(f"[tracker-heal] 边缘 IP {ip} 恢复可达，继续自愈")
                        edge_down = False
                    if stage.get(h) != "reann":
                        qb_call("/api/v2/torrents/reannounce", {"hashes": h})
                        reann[h] = now
                        stage[h] = "reann"
                        last[h] = now
                        log(f"[tracker-heal] 「{name}」tracker 报网络错误（{msg[:40]}），"
                            f"边缘 IP {ip or 'DNS'} 可达 → 已 reannounce，"
                            f"{REANN_WAIT:.0f} 秒后仍坏再 stop/start")
                    else:
                        # 已 reannounce 过、REANN_WAIT 秒后还坏：升级 stop→start
                        log(f"[tracker-heal] 「{name}」reannounce 后仍坏（{msg[:40]}）"
                            f" → stop/start 重建会话")
                        ok = _bounce_tracked(h, name)
                        if ok:                 # 没启动回来就保留 stage，下一轮接着救
                            stage.pop(h, None)
                        reann.pop(h, None)
                        last[h] = now
                        if ok:
                            log(f"[tracker-heal] 「{name}」已重建会话，稍后复查")
            except Exception as exc:  # noqa: BLE001
                log(f"[tracker-heal] 「{name}」处置失败：{type(exc).__name__}: {str(exc)[:60]}")
            time.sleep(1)                      # 别在同一个循环里连着打 qB
        time.sleep(HEAL_SEC)


def start(qb_call, log=print):
    """启动自愈线程。TRACKER_HEAL=0 关掉。返回是否已启动。"""
    if str(os.environ.get("TRACKER_HEAL", "1")).lower() in ("0", "false", "no", "off"):
        return False
    threading.Thread(target=_loop, args=(qb_call, log),
                     name="tracker-heal", daemon=True).start()
    return True
