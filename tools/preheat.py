"""Jellyfin 播放预热（在 **Windows 宿主机** 上运行，不是容器里）。

## 为什么需要它

2026-11-07 实测（同一块 USB 盘、同一个文件）：

| 读取路径 | 速度 |
|---|---|
| 宿主机直读（冷） | 15 ~ 173 MB/s |
| 宿主机先读过、容器再读 | 210 ~ 381 MB/s |
| **容器直接冷读（IO 空闲）** | **2.4 ~ 3 MB/s** |

慢的是 Docker Desktop on Windows 的文件共享层（WSL2 的 9p/drvfs）：它**没有预读**，
每次只发 1 MB 读请求。USB 桥接队列深度只有 1~2，qB 做种 + 字幕提取一起抢的时候，
一个读请求要排几十秒队 —— 所以体感不是「一直慢」，而是**偶发的几十秒卡死**。

实测证据（哥斯拉 1080p，拖到 34:13）：

| 状态 | 用户等待（首字节） |
|---|---|
| 冷态，IO 有争抢 | **62.4 秒** |
| 冷态，IO 空闲 | 3.4 秒 |
| **宿主机预热过这一段** | **1.66 秒** |

## 它怎么工作

播放在读哪一段，就在宿主机上把这一段**以及后面 512MB** 先读一遍喂进 Windows
缓存。宿主机读 15~170 MB/s、播放只消耗 1~2.5 MB/s，所以预热轻松跑在前面，
Jellyfin 的读全部变成缓存命中。

关键设计是**持续跟读**，不是「读一段就停」：

- 保持领先播放位置约 512MB（≈5 分钟）。用户往前拖几分钟，落在已预热区，瞬间出画。
- 用户大幅拖动 → 0.6 秒内发现位置跳变，立刻跳到新位置重读（旧位置放弃）。
- 领先太多就停下等，不浪费内存和 IO。

## 用法

    # 常驻：自动跟随 Jellyfin 的所有播放会话（推荐，开机启动一次就行）
    python tools/preheat.py --watch

    # 看它到底有没有在干活
    python tools/preheat.py --watch --verbose

    # 一次：手动把某个片子的前 N GB 读进缓存（默认整片）
    python tools/preheat.py --file "H:\\lib\\media\\movies\\沙丘 (2021)\\沙丘 (2021).mkv" --gb 2

## 跟容器绑定（推荐用法）

    python tools/preheat.py --watch --bind-container --log-file tools/preheat.log

`--bind-container` 让脚本跟着 jellyfin 容器的生命周期走：

- 容器没起（宿主机端口连不上）→ 完全不干活，每 5 秒探一次端口，几乎零开销；
- 容器起来 → 开始跟随播放会话；
- 容器停掉 → 立刻取消所有预热线程，并**还原 qB 的并发下载数**
  （否则 qB 会一直卡在 1 个下载）。

配合 `tools/install-preheat-task.ps1` 注册的计划任务，开机登录即自动在后台
运行（无窗口），平时静默，只有用 Jellyfin 时才真正读盘。

## 注意

- 必须在宿主机跑（Windows Python）。在容器里跑没用 —— 那还是 9p。
- 不写任何文件、不改媒体，只是顺序读一遍，让 Windows 缓存持有这份数据。
- 缓存会被挤掉：同时看几部 4K 会互相顶。单部 1080p 一般没问题。
- 端口从项目根 .env 的 JELLYFIN_PORT 读（端口已随机化，别再写死 8096）。
"""

import argparse
import atexit
import http.cookiejar
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

# 容器内路径前缀 → 宿主机路径（顺序很重要：长的必须在前）
#   /media        ← <第 1 块盘>\lib\media      （d1）
#   /media/d2     ← <第 2 块盘>\lib\media      （d2）
#
# ★ 2026-11-08：原来这里是两张写死的表（H:\lib\media\ / I:\lib\media\）。
#   换机器盘符不同就整套失效，而失效的表现极其隐蔽 —— 预热「看起来在跑」，
#   实际一直在 open 不存在的路径，播放该卡还是卡，日志里只有一行打开失败。
#   现在按 .env 的 HOST_DISK_ROOTS（与 compose 里 finder 那份是同一个值）推导：
#   第 N 块盘 = /media/dN 的宿主前缀 + \media\，d1 是 /media/。
#   要完全自定义就用 PREHEAT_MAP="容器前缀=宿主前缀;容器前缀=宿主前缀"。
def _build_container_map():
    raw = (os.environ.get("PREHEAT_MAP") or ENV.get("PREHEAT_MAP") or "").strip()
    if raw:
        out = []
        for part in raw.split(";"):
            if "=" not in part:
                continue
            c, h = part.split("=", 1)
            c, h = c.strip(), h.strip()
            if c and h:
                out.append((c if c.endswith("/") else c + "/", h))
        if out:
            return out
    # ★ 2026-11-09：盘根的唯一真相是 .env 的 D1_ROOT / D2_ROOT（compose 的挂载
    #   也用它们）。HOST_DISK_ROOTS 只当覆盖项 —— 两个都空时**不要**再退回
    #   H:\lib 这种写死值：换台机器会「看起来在跑、其实一直 open 不存在的路径」。
    raw_roots = (os.environ.get("HOST_DISK_ROOTS") or ENV.get("HOST_DISK_ROOTS") or "").strip()
    if raw_roots:
        roots = [r.strip() for r in raw_roots.split(",") if r.strip()]
    else:
        roots = [r for r in ((os.environ.get(k) or ENV.get(k) or "").strip()
                             for k in ("D1_ROOT", "D2_ROOT")) if r]
    out = []
    for i in range(len(roots) - 1, -1, -1):     # 长的前缀必须排在前面
        host_media = roots[i].rstrip("\\/").replace("\\", "/") + "/media/"
        if i == 0:
            out.append(("/media/", host_media))
        else:
            # 同时支持新版平级挂载（/media2/）与旧版嵌套挂载（/media/d2/）
            out.append(("/media%d/" % (i + 1), host_media))
            out.append(("/media/d%d/" % (i + 1), host_media))
    return out


CONTAINER_MAP = []       # 由下方的 ENV 推导填充（必须先 load_env，见文件末尾的调用）

# ★ 这里以前写死了一个 Jellyfin API Key。它随代码进过 git 历史，等于已泄漏；
#   而且轮换密钥后写死的默认值会让脚本「看起来还能用」，实际全是 401。
#   现在只从环境变量 / 项目根 .env 取，取不到就明确报错退出。
CHUNK = 8 << 20          # 一次读 8MB（够大，Windows 缓存/prefetch 才跟得上）
THROTTLE_MBPS = 60       # 限速：别把 USB 队列占满，得给 ffmpeg 留路
                         #   USB 桥接队列深度只有 1~2，预热若全速读会把 ffmpeg 饿死
POLL_SEC = 0.6           # 会话轮询间隔（越短介入越早；本地 API，开销可忽略）
LOOKAHEAD_MB = 512       # 领先播放位置多少 MB（512MB ≈ 5 分钟 1080p）
JUMP_SEC = 20            # 位置跳变超过这么多秒 = 用户拖动，立刻重新对准
SKIP_AHEAD_MB = 0        # 起播/拖动时先让开开头多少 MB
#   ↑ 实测过 48：想让 ffmpeg 独占开头、避免两者抢 USB 队列。
#     结果反而更差 —— ffmpeg 要读的那几十 MB 被跳过了，用户拖到该位置仍然冷读
#     （实测 12.8 秒）；而且预热全速读会占满队列，把 ffmpeg 饿死。
#     所以现在从播放位置正上方开始读：两者读同一段，后读的那个直接吃缓存。


def load_env():
    d = {}
    try:
        with open(os.path.join(PROJECT, ".env"), "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    d[k.strip()] = v.strip()
    except OSError:
        pass
    return d


ENV = load_env()
# 容器路径 → 宿主路径的映射依赖 .env 里的 D1_ROOT / D2_ROOT（或 PREHEAT_MAP），
# 必须等 ENV 就绪再建
CONTAINER_MAP = _build_container_map()
PORT = int(ENV.get("JELLYFIN_PORT") or 8096)
BASE = "http://127.0.0.1:%d" % PORT
API_KEY = (os.environ.get("JELLYFIN_API_KEY") or ENV.get("JELLYFIN_API_KEY") or "")
if not API_KEY:
    sys.exit("缺少 JELLYFIN_API_KEY：请在项目根 .env 里配置"
             "（Jellyfin → 控制台 → API 密钥），或设成环境变量后再运行。")
# ★ 没有盘根 = 预热会把容器路径原样当成 Windows 路径去 open，全部失败而且只
#   在日志里留一行「打不开」。宁可起不来，也不要静默空转（2026-11-08 踩过）。
if not CONTAINER_MAP:
    sys.exit("无法推导媒体盘映射：请在项目根 .env 里配 D1_ROOT（例 D1_ROOT=H:/lib），"
             "或直接用 PREHEAT_MAP=\"容器前缀=宿主前缀;...\" 指定。")


# qB 联动：看片时把「同时下载数」压下来，把 USB 盘的 IO 让给播放。
#   实测（H 盘，同一文件、同一位置、容器内冷读）：
#     qB 跑 5 个下载时 1.5 MB/s，全部停止也只有 3.5 MB/s，H 盘队列长度从 11 掉到 0
#   结合预热一起用，才有「点播放不用等」的效果。
QB_BASE = "http://127.0.0.1:%d" % int(ENV.get("QB_WEBUI_PORT") or 8080)
QB_USER = os.environ.get("QB_USER") or ENV.get("QB_USER") or "admin"
# ★ 必须能读到 .env：本脚本在**宿主机**跑（计划任务里没有环境变量），
#   以前这里写死 "adminadmin"，等于换密码后「让路」功能静默失效。
QB_PASS = os.environ.get("QB_PASS") or ENV.get("QB_PASS") or ""
QB_YIELD_DOWNLOADS = 1     # 播放期间允许并发下载几个
QB_RESUME_DELAY = 10       # 播放会话消失后等这么久再恢复（避免暂停/恢复抖动）
QB_STATE_FILE = os.path.join(PROJECT, ".preheat_qb_orig.json")
#   ↑ 把「让路前的原值」落盘。预热被强杀（任务管理器结束、断电）时 finally 不执行，
#     qB 会一直停在 1 个并发下载。下次启动读到这个文件就自动还原。

VERBOSE = False
LOG_FILE = None          # 计划任务用 pythonw 跑时没有控制台，日志落这里
LOG_MAX = 2 << 20        # 超过 2MB 就滚动一份 .1
# 常驻模式的单实例名额：占一个本地回环端口（进程死即释放，不会留僵尸锁）
try:
    WATCH_LOCK_PORT = int(os.environ.get("PREHEAT_LOCK_PORT") or 41377)
except ValueError:
    WATCH_LOCK_PORT = 41377
_WATCH_SLOT = None


class QBYielder:
    """播放期间临时压低 qB 的并发下载数，结束后原样恢复。

    用「同时下载数」而不是「限速」：限速只削带宽，BT 的写入是大量小的随机块，
    队列照样被打满（实测限到 3MB/s 后冷读仍是 1.5MB/s）；减少并发任务数才真的降队列。
    """

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.op = None
        self.original = None
        self._fail_until = 0.0
        if enabled:
            self.recover()

    def recover(self):
        """上次被强杀可能留下 qB 停在低并发 —— 启动时先还原。"""
        try:
            with open(QB_STATE_FILE, "r", encoding="utf-8") as fh:
                orig = json.load(fh)
        except (OSError, ValueError):
            return
        if not orig:
            return
        if not self._ensure():
            # ★ 2026-11-25：qB 还没起来（compose 一起启动时几乎必然）也要留着这份记录。
            #   以前不管还原成没成都把文件删掉 —— 一次启动顺序的偶然就把「原本是多少」
            #   永久弄丢了，qB 从此停在 1 个并发下载，而且没有任何地方再提这件事。
            log("qB 暂时连不上，上次的并发记录先留着（下次启动再还原）")
            return
        try:
            self._set(orig)
            log("发现上次异常退出遗留：qB 同时下载已恢复为 %s"
                % orig.get("max_active_downloads"))
        except Exception as e:  # noqa: BLE001
            log("还原 qB 失败：%s（记录留着，下次启动再试）" % e)
            return
        try:
            os.remove(QB_STATE_FILE)
        except OSError:
            pass

    def _ensure(self):
        if self.op is not None:
            return True
        try:
            jar = http.cookiejar.CookieJar()
            self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            data = urllib.parse.urlencode({"username": QB_USER, "password": QB_PASS}).encode()
            resp = self.op.open(QB_BASE + "/api/v2/auth/login", data, timeout=5)
            body = (resp.read() or b"")
            code = getattr(resp, "status", 200)
            # ★ 2026-11-25：qB 5.3.0 登录成功回 **204 + 空 body**（只有 4.x 才回 "Ok."）。
            #   以前只认 body 里有 "Ok"，于是新版本上每轮都被判成「登录被拒」：
            #   预热照跑、qB 从不让路，日志还给出一个错误结论（说凭据不一致）。
            if not self._login_ok(code, body):
                log("qB 登录被拒（.env 的 QB_USER/QB_PASS 与 qB 设置不一致？）：HTTP %s %r；"
                    "预热照常，只是不让路" % (code, body[:20]))
                self.op = None
                return False
            return True
        except urllib.error.HTTPError as e:
            # 401 是凭据不对（qB 4.x/5.x 都这样回），别混成「连接不上」
            log("qB 登录被拒（HTTP %s）：.env 的 QB_USER/QB_PASS 与 qB 设置不一致？"
                "预热照常，只是不让路" % e.code)
            self.op = None
            return False
        except Exception as e:  # noqa: BLE001
            log("qB 连接不上（预热照常，只是不让路）：%s" % e)
            self.op = None
            return False

    @staticmethod
    def _login_ok(code, body: bytes) -> bool:
        """qB 登录成功的判据：2xx 且（空 body 或 "Ok"）。

        4.x 回 200 "Ok."，5.x 回 204 空 body；凭据错时 4.x 回 200 "Fails."、
        5.x 回 401。两个版本都得认，否则「预热在跑、qB 不让路」又会静默复发。
        """
        body = body or b""
        if code not in (200, 204):
            return False
        return (not body.strip()) or (b"Ok" in body)

    def _prefs(self):
        with self.op.open(QB_BASE + "/api/v2/app/preferences", timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def _set(self, d):
        body = urllib.parse.urlencode({"json": json.dumps(d)}).encode()
        self.op.open(urllib.request.Request(
            QB_BASE + "/api/v2/app/setPreferences", data=body,
            headers={"Referer": QB_BASE}, method="POST"), timeout=8).read()

    def _with_relogin(self, fn):
        """调用 qB 接口；若因 qB 重启导致 cookie 失效（401/403），重登一次再试。"""
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self.op = None
                if self._ensure():
                    return fn()
            raise

    def yield_io(self):
        if not self.enabled or self.original is not None:
            return
        if time.time() < self._fail_until:
            return
        if not self._ensure():
            self._fail_until = time.time() + 30.0
            return
        try:
            cur = self._with_relogin(self._prefs).get("max_active_downloads")
            if cur is not None and cur > QB_YIELD_DOWNLOADS:
                self.original = {"max_active_downloads": cur}
                try:
                    with open(QB_STATE_FILE, "w", encoding="utf-8") as fh:
                        json.dump(self.original, fh)
                except OSError:
                    pass
                self._with_relogin(lambda: self._set({"max_active_downloads": QB_YIELD_DOWNLOADS}))
                log("播放中：qB 同时下载 %s → %d，把磁盘 IO 让给播放"
                    % (cur, QB_YIELD_DOWNLOADS))
        except Exception as e:  # noqa: BLE001
            self._fail_until = time.time() + 30.0
            log("调整 qB 失败（30s 后再试）：%s" % e)

    def restore(self):
        if self.original is None:
            return
        try:
            self._with_relogin(lambda: self._set(self.original))
            log("播放结束：qB 同时下载恢复为 %s" % self.original["max_active_downloads"])
        except Exception as e:  # noqa: BLE001
            # ★ 2026-11-25：失败时不能把 original 扔掉。扔掉之后下一轮 yield_io 读到的
            #   「当前值」已经是被压低的那份，会被当成原值记下来 —— 一次网络抖动就能把
            #   qB 的并发下载数永久降级（而且是「看起来恢复成功」的那种降级）。
            #   记录留在盘上，下一次 restore（或下次启动的 recover）接着试。
            log("恢复 qB 失败（记录留在 %s，稍后再试）：%s" % (QB_STATE_FILE, e))
            return
        try:
            os.remove(QB_STATE_FILE)
        except OSError:
            pass
        self.original = None


def api(path):
    req = urllib.request.Request(BASE + path,
                                 headers={"Authorization": "MediaBrowser Token=" + API_KEY})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def to_host_path(p):
    """容器路径 /media/xxx → Windows 路径 H:\\lib\\media\\xxx。"""
    if not p:
        return None
    p = p.replace("\\", "/")
    for pre, root in CONTAINER_MAP:
        if p.startswith(pre):
            rest = p[len(pre):]
            return root + rest.replace("/", "\\")
    return None


def log(msg):
    line = "%s  %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg)
    try:
        if sys.stdout is not None:          # pythonw 下是 None
            sys.stdout.write(line)
            sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    if not LOG_FILE:
        return
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX:
            try:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            except OSError:
                open(LOG_FILE, "w").close()
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def port_alive(host="127.0.0.1", port=None, timeout=1.0):
    """jellyfin 的宿主机端口是否可连 —— 这就是「容器在不在跑」的判据。

    容器一停，Docker 的端口映射就没了，本地连接被直接拒绝；比 `docker inspect`
    便宜得多（毫秒级，不拉起 docker.exe）。
    """
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port or PORT))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


class Reader:
    """一个播放会话的缓存预热任务：持续领先播放位置，保持 LOOKAHEAD_MB 的余量。

    和「读一段就退出」的做法不同，它常驻 —— 因为 ffmpeg 会一直往下读，
    只预读一段的话后面照样要冷读。
    """

    def __init__(self, path, start_bytes, label):
        self.path = path
        self.label = label
        self.lookahead = LOOKAHEAD_MB << 20
        self.target = max(0, start_bytes)   # 播放位置（字节），由 watch 更新
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.pos = 0                        # 当前读到的位置
        self.pending = None                 # 需要立刻跳到的位置（拖动时用）
        self.done = 0                       # 累计读了多少
        self.thread = threading.Thread(target=self._run, daemon=True)

    def retarget(self, byte_pos, skip_mb=0):
        """播放位置变了（尤其是拖动），立刻改目标。

        skip_mb > 0 时，先跳到目标之后这么多 MB 再读 —— 把开头让给 ffmpeg，
        避免两个进程抢同一段 USB 队列。
        """
        byte_pos = max(0, byte_pos)
        self.target = byte_pos
        # 只有「让开开头」时才主动设跳转点；顺序播放时不动 pos，
        # 否则每次轮询都会把已经领先的读指针拉回播放位置，预读白做。
        if skip_mb:
            self.pending = byte_pos + (skip_mb << 20)
            self.wake.set()

    def _run(self):
        try:
            size = os.path.getsize(self.path)
        except OSError as e:
            log("跳过（打不开）%s: %s" % (self.label, e))
            return

        self.pos = min(self.target, size)
        try:
            fh = open(self.path, "rb", buffering=0)
        except OSError as e:
            log("跳过（打不开）%s: %s" % (self.label, e))
            return

        with fh:
            # 先把「文件头 + 文件尾」各读一遍。
            # mkv 的 Cues 索引默认放在文件**尾**，ffmpeg 每次 -ss 都要读它来定位；
            # 这一块不预热的话，每次拖动都会多一次远距离随机 IO（冷读 2MB/s ≈ 十几秒）。
            # 72MB 一次读完不到 1 秒，却是「拖动不卡」的关键之一。
            try:
                fh.seek(0)
                fh.read(8 << 20)
                fh.seek(max(0, size - (64 << 20)))
                fh.read(64 << 20)
            except OSError:
                pass
            fh.seek(self.pos)
            t0 = time.time()
            while not self.stop.is_set():
                # 拖动/起播留下的「跳到某处」请求优先处理
                if self.pending is not None:
                    self.pos = min(self.pending, size)
                    fh.seek(self.pos)
                    self.pending = None

                t = self.target

                # 落后目标（首次启动 / 用户大幅拖动）→ 直接跳过去。
                # 跳过去之前那段已经被 ffmpeg 读完或者用户不会再看了，不补。
                if self.pos < t:
                    self.pos = t
                    fh.seek(t)

                # 领先太多（拖动到前面回来）→ 退回目标，别白读
                elif self.pos > t + self.lookahead:
                    self.pos = t
                    fh.seek(t)

                # 已经领先够了 → 等播放位置推进
                if self.pos >= t + self.lookahead or self.pos >= size:
                    self.wake.wait(0.25)
                    self.wake.clear()
                    continue

                try:
                    buf = fh.read(CHUNK)
                except OSError as e:
                    log("预热读出错 %s: %s" % (self.label, e))
                    return
                if not buf:
                    self.wake.wait(0.25)
                    self.wake.clear()
                    continue
                self.pos += len(buf)
                self.done += len(buf)

                # 限速：避免把 qB 下载/入库的 IO 抢干
                want = self.done / (THROTTLE_MBPS * 2 ** 20)
                el = time.time() - t0
                if want > el:
                    remain = want - el
                    while remain > 0 and not self.stop.is_set():
                        time.sleep(min(0.2, remain))
                        remain -= 0.2

    def start_async(self):
        self.thread.start()

    def cancel(self):
        self.stop.set()
        self.wake.set()


def _start_bytes(session, item):
    """播放位置 → 起始字节。"""
    ms = ((session.get("PlayState") or {}).get("PositionTicks") or 0) // 10_000
    bitrate = (item.get("MediaSources") or [{}])[0].get("Bitrate") or 0
    if bitrate:
        return int(ms / 1000 * bitrate / 8)
    return 0


def _maybe_reload_env(last_mtime):
    """若项目根 .env 被修改（例如换盘改了 D1_ROOT/D2_ROOT），热更新映射表。"""
    global ENV, CONTAINER_MAP
    env_path = os.path.join(PROJECT, ".env")
    try:
        mt = os.path.getmtime(env_path)
    except OSError:
        return last_mtime
    if last_mtime and mt <= last_mtime:
        return last_mtime
    if last_mtime:
        ENV = load_env()
        new_map = _build_container_map()
        if new_map:
            CONTAINER_MAP = new_map
            log("检测到 .env 变更，已更新盘映射：%s" % CONTAINER_MAP)
    return mt


def watch(qb_yield=True, bind_container=False):
    log("监听 Jellyfin %s（.env 的 JELLYFIN_PORT），每 %.1f 秒查一次会话；"
        "领先播放位置 %d MB，位置跳变 >%d 秒即重新对准"
        % (BASE, POLL_SEC, LOOKAHEAD_MB, JUMP_SEC))
    if bind_container:
        log("已绑定 jellyfin 容器：容器不在跑时静默等待，停止时自动还原 qB")
    yielder = QBYielder(qb_yield)
    atexit.register(yielder.restore)
    active = {}          # sid -> {"path","reader","pos_ms"}
    last_active = 0.0
    container_up = True  # bind_container 时代表「上一轮容器是否可用」
    env_mtime = _maybe_reload_env(0.0)
    last_env_chk = time.time()

    def drop_all(reason):
        for sid in list(active):
            active.pop(sid)["reader"].cancel()
        yielder.restore()
        log(reason)

    try:
        while True:
            if time.time() - last_env_chk >= 30.0:
                last_env_chk = time.time()
                env_mtime = _maybe_reload_env(env_mtime)
            # ---- 容器门控：没容器就什么都不做（不读盘、不连 API） ----
            if bind_container and not container_up:
                if not port_alive():
                    time.sleep(5)
                    continue
                container_up = True
                log("jellyfin 容器已启动（端口 %d 可连），开始跟随播放会话" % PORT)

            try:
                sessions = api("/Sessions")
            except Exception as e:  # noqa: BLE001
                # 容器被停掉 / Docker Desktop 重启 → 立刻收工，别让 qB 卡在低并发
                if bind_container and not port_alive():
                    container_up = False
                    if active or yielder.original is not None:
                        drop_all("jellyfin 容器已停止：取消预热、还原 qB，空闲等待")
                    else:
                        log("jellyfin 容器未运行，空闲等待（每 5 秒探一次端口）")
                    time.sleep(1)
                    continue
                if VERBOSE:
                    log("查询会话失败：%s" % e)
                time.sleep(POLL_SEC * 2)
                continue

            seeing = set()
            for s in sessions:
                item = s.get("NowPlayingItem") or {}
                path = item.get("Path")
                if not path:
                    continue
                sid = s.get("Id")
                seeing.add(sid)

                host = to_host_path(path)
                if not host or not os.path.exists(host):
                    if VERBOSE:
                        log("路径映射不到或不存在：%s" % path)
                    continue

                label = (item.get("Name") or os.path.basename(host))[:32]
                ms = ((s.get("PlayState") or {}).get("PositionTicks") or 0) // 10_000
                start = _start_bytes(s, item)
                cur = active.get(sid)

                if cur is None or cur["path"] != host:
                    if cur:
                        cur["reader"].cancel()
                    r = Reader(host, start, label)
                    r.retarget(start, SKIP_AHEAD_MB)
                    active[sid] = {"path": host, "reader": r, "pos_ms": ms}
                    r.start_async()
                    log("开始预热 %s（从 %d:%02d 起）"
                        % (label, ms // 60000, (ms // 1000) % 60))
                elif abs(ms - cur["pos_ms"]) > JUMP_SEC * 1000:
                    # 用户拖动（或正常播放累积超过阈值）→ 重新对准。
                    # 这是「拖动顺滑」的关键：不跟过去的话缓存永远落后在旧位置。
                    cur["reader"].retarget(start, SKIP_AHEAD_MB)
                    cur["pos_ms"] = ms
                    if VERBOSE:
                        log("重新对准 %s → %d:%02d"
                            % (label, ms // 60000, (ms // 1000) % 60))
                else:
                    cur["pos_ms"] = ms
                    cur["reader"].retarget(start)

            for sid in list(active):
                if sid not in seeing:
                    r = active.pop(sid)
                    r["reader"].cancel()
                    if VERBOSE:
                        log("播放结束，停止预热 %s" % os.path.basename(r["path"]))

            # 有人在看 → 让 qB 少占 IO；都走了 → 延迟一会儿再恢复，避免抖动
            if active:
                last_active = time.time()
                yielder.yield_io()
            elif yielder.original is not None and time.time() - last_active > QB_RESUME_DELAY:
                yielder.restore()

            time.sleep(POLL_SEC)
    finally:
        yielder.restore()


def preheat_file(path, gb=0.0):
    if not os.path.exists(path):
        log("文件不存在：%s" % path)
        return 1
    size = os.path.getsize(path)
    limit = min(size, int(gb * 2 ** 30)) if gb else size
    pos = 0
    t0 = time.time()
    with open(path, "rb", buffering=0) as fh:
        while pos < limit:
            buf = fh.read(min(CHUNK, limit - pos))
            if not buf:
                break
            pos += len(buf)
    log("已读 %.0f MB / %.1f 秒 → Windows 缓存已持有，Jellyfin 现在读它会快几十倍"
        % (pos / 2 ** 20, time.time() - t0))
    return 0


def _claim_watch_slot():
    """常驻模式下占一个本地回环端口，占不到就说明已经有一个在跑。

    ★ 为什么要判重：两个 `--watch` 会跟同一批 Jellyfin 会话、把同一段数据
      读两遍。H:/I: 都是 USB 外接盘，**瓶颈是 IOPS 不是带宽**（队列深度
      1~2），重复预热带宽直接砍半，还会跟 qB 写盘抢同一条通道。
      用端口而不是 pid 文件：进程一死端口立刻释放，不会留下「被强杀后
      僵尸锁挡住正常启动」的坑。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", WATCH_LOCK_PORT))
        s.listen(1)
    except OSError:
        s.close()
        return None
    return s


def main():
    global VERBOSE, LOG_FILE, _WATCH_SLOT
    ap = argparse.ArgumentParser(
        description="Jellyfin 播放预热（解决 Windows 容器冷读 2~3MB/s 导致的拖动卡死）")
    ap.add_argument("--watch", action="store_true", help="常驻：自动跟随 Jellyfin 播放会话")
    ap.add_argument("--file", help="手动预热一个文件（宿主机 Windows 路径）")
    ap.add_argument("--gb", type=float, default=0.0, help="只热前 N GB（默认整片）")
    ap.add_argument("--no-qb-yield", action="store_true",
                    help="看片时不动 qB 的并发下载数（默认会临时压到 1 个，把 IO 让给播放）")
    ap.add_argument("--bind-container", action="store_true",
                    help="跟 jellyfin 容器的生命周期绑定：容器没跑就静默等待，停止时自动还原 qB")
    ap.add_argument("--log-file", help="日志追加到这个文件（pythonw 无控制台时用）")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    VERBOSE = a.verbose
    LOG_FILE = a.log_file
    if a.file:
        return preheat_file(a.file, a.gb)
    if a.watch:
        slot = _claim_watch_slot()
        if slot is None:
            log("已有预热进程在跑（127.0.0.1:%d 被占），本次退出。"
                "重复预热会把 USB 盘的预热带宽砍半。" % WATCH_LOCK_PORT)
            return 0
        _WATCH_SLOT = slot      # 持有引用，别让 GC 关掉 socket 把名额放走
        log("预热进程启动 pid=%d" % os.getpid())
        try:
            watch(not a.no_qb_yield, a.bind_container)
        except KeyboardInterrupt:
            log("退出")
            return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
