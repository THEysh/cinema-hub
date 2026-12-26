# -*- coding: utf-8 -*-
"""streamerlib.sources —— 数据源：qB 会话、种子状态缓存、文件会话（Session）与顺序等待。

由 tools/streamer.py 拆出（P3）。只搬家，逻辑一字未改；
对外契约仍是 streamer 这个模块（薄壳 re-export）。
"""

import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from streamerlib.core import (
    DEAD_STATES, FOLLOW_SEC, IDLE_SEC, MEDIA_EXT, QB_PASS, QB_URL, QB_USER, STATE_TTL, log,
    sweep_subs,
)


class QB:
    def __init__(self):
        self.lock = threading.Lock()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.ok = False
        self._url = QB_URL
        self._user = QB_USER
        self._pass = QB_PASS
        self._cfg_mtime = -1.0
        self._sync_settings()
        # 启动时 qbittorrent 可能还在初始化 WebUI，短重试几次避免一开机就打连接失败。
        for attempt in range(3):
            self.login()
            if self.ok:
                break
            if attempt < 2:
                time.sleep(2.0)

    def _sync_settings(self):
        """从 finder 共享的 /state/settings.json 热加载 qB 凭据（免 .env 开机向导生效即同步）。"""
        st_dir = (os.environ.get("STATE_DIR") or "/state").strip()
        p = os.path.join(st_dir, "settings.json")
        try:
            mt = os.path.getmtime(p)
        except OSError:
            return False
        if mt == self._cfg_mtime:
            return False
        try:
            with open(p, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            vals = raw.get("values") if isinstance(raw, dict) and isinstance(raw.get("values"), dict) else {}
        except (OSError, ValueError):
            return False
        self._cfg_mtime = mt
        new_url = (str(vals.get("qb_url") or "").strip().rstrip("/") or QB_URL)
        new_user = (str(vals.get("qb_user") or "").strip() or QB_USER)
        new_pass = str(vals.get("qb_pass")) if "qb_pass" in vals and vals.get("qb_pass") is not None else QB_PASS
        changed = (new_url != self._url or new_user != self._user or new_pass != self._pass)
        if changed:
            self._url, self._user, self._pass = new_url, new_user, new_pass
            self.ok = False
            log("检测到 settings.json 变更，已热重载 qB 连接配置（%s）" % self._url)
        return changed

    def login(self):
        self._sync_settings()
        body = urllib.parse.urlencode({"username": self._user, "password": self._pass}).encode()
        try:
            r = self.op.open(urllib.request.Request(
                self._url + "/api/v2/auth/login", data=body), timeout=8)
            txt = r.read().decode("utf-8", "replace").strip()
            # qB 5.x 在「本机/白名单免登录」时回 204 空体；4.x 回 200 "Ok."。都不算失败。
            self.ok = r.status in (200, 204) and txt != "Fails."
            if txt and txt != "Ok.":
                log("qB 登录返回：%s" % txt)
        except Exception as e:                              # noqa: BLE001
            log("登录 qB 失败：%s" % e)
            self.ok = False
        log("qB 登录 %s（%s）" % ("成功" if self.ok else "失败", self._url))

    def _raw(self, path, data=None, timeout=8):
        req = urllib.request.Request(self._url + path, data=data)
        return self.op.open(req, timeout=timeout).read()

    def api(self, path, data=None, timeout=8):
        """GET/POST 都走这里；未登录或 401/403 自动重登一次。"""
        with self.lock:
            self._sync_settings()
            if not self.ok:
                self.login()
            try:
                return self._raw(path, data, timeout)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    self.login()
                    return self._raw(path, data, timeout)
                raise

    def japi(self, path, data=None):
        obj = json.loads(self.api(path, data).decode("utf-8", "replace") or "null")
        raw_map = (os.environ.get("QB_PATH_MAP") or "").strip()
        pairs = []
        if raw_map:
            for seg in re.split(r"[;,\n]+", raw_map):
                if "=" in seg:
                    c_r, h_r = seg.split("=", 1)
                    c_r = c_r.strip().replace("\\", "/").rstrip("/")
                    h_r = h_r.strip().replace("\\", "/").rstrip("/")
                    if c_r and h_r:
                        pairs.append((c_r, h_r))
        elif (os.environ.get("QB_PATH_MAP_AUTO") or "1").strip() != "0":
            d1 = (os.environ.get("D1_ROOT") or "").strip().replace("\\", "/").rstrip("/")
            qb_host = (urllib.parse.urlparse(self._url or "").hostname or "").lower()
            if qb_host != "qbittorrent" and d1 and d1 not in (".", "./data", "data", "/data") and (
                qb_host == "host.docker.internal" or re.match(r"^[A-Za-z]:/", d1)
            ):
                pairs.append(("/data", d1))
                d2 = (os.environ.get("D2_ROOT") or "").strip().replace("\\", "/").rstrip("/")
                if d2 and d2 not in (".", "./data", "data", "/data", "/data/d2"):
                    pairs.append(("/data/d2", d2))
        if pairs and isinstance(obj, (list, dict)):
            pairs.sort(key=lambda x: len(x[1]), reverse=True)
            if pairs:
                def _xlate(p):
                    if not isinstance(p, str) or not p:
                        return p
                    norm = p.replace("\\", "/")
                    low = norm.lower()
                    for c_r, h_r in pairs:
                        hl = h_r.lower()
                        if low == hl:
                            return c_r
                        if low.startswith(hl + "/"):
                            return c_r + norm[len(h_r):]
                    return p
                rows = obj if isinstance(obj, list) else [obj]
                for it in rows:
                    if isinstance(it, dict):
                        for pk in ("save_path", "content_path", "download_path"):
                            if pk in it and isinstance(it[pk], str):
                                it[pk] = _xlate(it[pk])
        return obj

    def torrent(self, h):
        lst = self.japi("/api/v2/torrents/info?hashes=" + h)
        if not lst:
            return None
        return lst[0]

    def files(self, h):
        return self.japi("/api/v2/torrents/files?hash=" + h) or []   # 5.x 叫 files，4.x 是 contents

    def piece_states(self, h):
        return self.japi("/api/v2/torrents/pieceStates?hash=" + h)

    def ensure_seq(self, t):
        """打开顺序下载 / 首尾片优先，让「往后看」有字节可读。这两个接口是 toggle 语义，
        必须先读当前值，否则会把已经开着的关掉。"""
        h = t["hash"]
        if not t.get("seq_dl"):
            self.api("/api/v2/torrents/toggleSequentialDownload",
                     urllib.parse.urlencode({"hashes": h}).encode())
        if not t.get("f_l_piece_prio"):
            self.api("/api/v2/torrents/toggleFirstLastPiecePrio",
                     urllib.parse.urlencode({"hashes": h}).encode())

    def file_prio(self, h, idx, prio):
        self.api("/api/v2/torrents/filePrio",
                 urllib.parse.urlencode({"hash": h, "id": idx, "priority": prio}).encode())


QB = QB()


class States:
    """pieceStates 缓存。整盘大种子（BDMV 129G / 4MiB 片 = 3 万多片）一次约 100KB，
    所以必须有 TTL，不然每个 512KB 块都拉一次会把 qB 打满。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.d = {}

    def get(self, h, force=False):
        with self.lock:
            cur = self.d.get(h)
            now = time.time()
            if cur and not force and now - cur[1] < STATE_TTL:
                return cur[0]
        st = QB.piece_states(h) or []
        with self.lock:
            self.d[h] = (st, time.time())
        return st


STATES = States()


FILES_CACHE = {}


FILES_TTL = 30


FILES_LOCK = threading.Lock()


def qb_files(h):
    now = time.time()
    with FILES_LOCK:
        c = FILES_CACHE.get(h)
        if c and now - c[1] < FILES_TTL:
            return c[0]
    lst = QB.files(h)
    with FILES_LOCK:
        if len(FILES_CACHE) > 500:
            FILES_CACHE.clear()
        FILES_CACHE[h] = (lst, now)
    return lst


def media_files(h):
    """这个种子里「浏览器能播、且不是 0 字节」的媒体文件，按文件名排序。

    连播（/api/next）和播放页的「其它集」列表用的是同一套判据：扩展名在
    MEDIA_EXT 里、体积大于 0。BDMV 包里 200 多个 .clpi/.mpls 不算。
    """
    try:
        files = QB.files(h)
    except Exception:                                       # noqa: BLE001
        return []
    out = [f for f in files
           if os.path.splitext(str(f.get("name") or ""))[1].lower() in MEDIA_EXT
           and int(f.get("size") or 0) > 0]
    out.sort(key=lambda x: str(x.get("name") or ""))
    return out


def next_media(h, idx):
    """同一个包里的下一个媒体文件 —— 「连播」用。到头了返回 None。"""
    media = media_files(h)
    want = int(idx)
    for i, f in enumerate(media):
        cur = f.get("index")
        # ★ 别写 `f.get("index") or -1`：0 号文件会被当成「没有 index」
        if cur is not None and int(cur) == want and i + 1 < len(media):
            n = media[i + 1]
            return {"hash": h, "index": int(n["index"]), "name": n.get("name") or ""}
    return None


def pick_main(media):
    """一个种子集合的「代表文件」：体积最大的那个视频。

    剧集包按集数拆开，列表页只能有一个标记；取最大的一集是因为清晰度最高的
    那一集最能代表「这个种子能不能看」—— 反过来用最小的一集会给出过于乐观的结论。
    """
    return max(media, key=lambda x: int(x.get("size") or 0)) if media else None


class Session:
    # ★ __slots__ 必须与 __init__ 里赋值的每个属性对齐：少写一个，构造时就
    #   AttributeError（2026-11-18 就漏了 cp_log，整条 /s/ 与 /api/head 全 500）。
    #   test_stream_split.py 里有静态检查盯着这件事。
    __slots__ = ("h", "idx", "path", "fd", "size", "piece_size", "file_start",
                 "nfiles", "name", "lock", "moved", "cp", "cp_log", "last_used", "kept")

    def __init__(self, h, idx):
        self.h = h
        self.idx = idx
        self.lock = threading.Lock()
        self.fd = -1
        self.path = None
        self.size = 0
        self.piece_size = 0
        self.file_start = 0
        self.nfiles = 1
        self.name = ""
        self.moved = 0          # 切换过几次路径（可见性用）
        self.cp = ""            # qB 最近一次报的 content_path，用来判断「搬了没有」
        # 「还没搬完」的日志节流：(old, new) → 上次打日志的时间。跨卷搬移可能
        # 持续好几分钟，而这里每个文件一个会话、每 5 秒一轮 —— 不过滤的话
        # 一个包就刷几十行同样的日志，把真正有用的行全埋了。
        self.cp_log = {"key": None, "at": 0.0}
        self.last_used = time.time()
        self.kept = False       # 已经提示过「路径失效但沿用旧句柄」
        self.refresh(initial=True)

    # ---- 路径解析：候选顺序覆盖「下载中 / 刚完成 / 做种中」三种状态
    def _candidates(self, t, f):
        cp = (t.get("content_path") or "").rstrip("/")
        name = f.get("name") or ""
        root = (t.get("name") or "").strip()
        is_partial = float(f.get("progress") or 0) < 0.9999
        out = []
        if cp:
            out.append(cp)                                  # 单文件种子：content_path 就是文件
            # 单文件种子的 content_path 本身就是文件路径，再拼 name 会触发 ENOTDIR
            if name and os.path.basename(cp) != os.path.basename(name):
                out.append(os.path.join(cp, name))           # 多文件种子：content_path 是根目录
        for base in (t.get("save_path"), t.get("download_path")):
            if not base:
                continue
            out.append(os.path.join(base, name))
            if root and root != name and os.path.basename(root) != os.path.basename(name):
                out.append(os.path.join(base, root, name))
        if is_partial:
            out.extend([c + ".!qB" for c in list(out) if c and not c.endswith(".!qB")])
        seen, uniq = set(), []
        for c in out:
            if c and c not in seen:
                seen.add(c)
                uniq.append(c)
        return uniq

    def resolve(self, t, files, f):
        expected = int(f.get("size") or 0)
        allow_partial = float(f.get("progress") or 0) < 0.9999
        cands = self._candidates(t, f)
        # 第一轮：优先精确匹配完整尺寸（已预分配或已下完）
        for c in cands:
            try:
                if os.path.isfile(c) and os.path.getsize(c) == expected:
                    return c
            except OSError:
                continue
        # 第二轮：qB 默认非预分配模式下，下载中的稀疏文件尺寸会随已落盘最高分片增长（0 < st_size <= expected）
        if allow_partial and expected > 0:
            for c in cands:
                try:
                    if os.path.isfile(c) and 0 < os.path.getsize(c) <= expected:
                        return c
                except OSError:
                    continue
        return None

    @staticmethod
    def _open_verified(path, size, allow_partial=False):
        """打开并核对尺寸。完整文件要求精确等于最终尺寸；下载中非预分配的稀疏文件允许 0 < st_size <= size。"""
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return -1
        try:
            st_size = os.fstat(fd).st_size
            ok = (0 < st_size <= size) if allow_partial else (st_size == size)
            if not ok:
                os.close(fd)
                return -1
        except OSError:
            os.close(fd)
            return -1
        return fd

    def _swap(self, path, size, allow_partial=False):
        """open-then-swap：新路径打不开就原地不动，旧 fd 继续服务。
        顺序反了（先 close 再 open）就是断流的根源。"""
        if path == self.path and self.fd >= 0:
            return True
        fd = self._open_verified(path, size, allow_partial=allow_partial)
        if fd < 0:
            return False
        old, oldpath = self.fd, self.path
        self.fd, self.path, self.size = fd, path, size
        self.kept = False
        if old >= 0:
            try:
                os.close(old)                               # 新句柄已就位才关旧的
            except OSError:
                pass
        if oldpath and path != oldpath:
            self.moved += 1
            log("%s/%d 文件已切换 -> %s" % (self.h[:8], self.idx, path))
        return True

    def _meta(self, t):
        files = QB.files(self.h)
        if not files or self.idx >= len(files):
            raise LookupError("种子内容里没有第 %d 个文件" % self.idx)
        f = files[self.idx]
        props = QB.japi("/api/v2/torrents/properties?hash=" + self.h)
        self.piece_size = int(props.get("piece_size") or 0) or (4 << 20)
        self.nfiles = len(files)
        self.name = f.get("name") or ""
        # 文件在整卷里的起始字节偏移 = 前面所有文件大小之和（qB 用连续存储，无对齐填充）
        self.file_start = sum(int(x.get("size") or 0) for x in files[: self.idx])
        return files, f

    def refresh(self, initial=False):
        """重新解析路径。注意语义：**解析失败不拆掉正在服务的句柄**。"""
        with self.lock:
            t = QB.torrent(self.h)
            if not t:
                if self.fd >= 0 and not initial:
                    return None, None          # 种子被删但句柄还活着，让它安静播完
                raise LookupError("qB 里找不到这个种子（可能已被删除）")
            files, f = self._meta(t)
            self.cp = (t.get("content_path") or "").rstrip("/")
            allow_partial = float(f.get("progress") or 0) < 0.9999
            path = self.resolve(t, files, f)
            if path:
                self._swap(path, int(f["size"]), allow_partial=allow_partial)
            elif self.fd < 0:
                raise FileNotFoundError(self._why_missing(t, f))
            elif not self.kept:
                self.kept = True
                log("%s/%d 新路径暂不可用，继续用已打开的句柄读" % (self.h[:8], self.idx))
            return t, f

    def _why_missing(self, t, f):
        """找不到文件时给人话：**没下** 和 **下完搬走了** 是两回事。

        原来一律说「可能已完成并被移动」，于是「没勾选下载」的文件也这么提示，
        用户根本不知道点一下优先级就能解决。
        """
        try:
            prog = float(f.get("progress") or 0)
        except (TypeError, ValueError):
            prog = 0.0
        try:
            prio = int(f.get("priority") or 0)
        except (TypeError, ValueError):
            prio = 0
        if prio == 0:
            return ("这个文件在 qB 里没被勾选下载（优先级 0，已下载 %.0f%%），"
                    "盘上没有可读的数据。先在 qB 种子详情里勾上它，"
                    "或者用任务行的「⤒ 优先」，它才会完整下来。" % (prog * 100))
        if prog <= 0:
            return ("这个文件还没下到（0%）：qB 还没轮到它。"
                    "让它开始下（任务行「⤒ 优先」）就能边下边播。")
        # ★ 先分清「文件不在」和「盘读不了」：9p/USB 挂载失联时所有路径都
        #   stat 不到（返回 I/O error），旧话术会说「正在搬运，稍等几秒」，
        #   用户会一直重试下去。EIO 必须单独说清；但 ENOTDIR（单文件拼子路径）不算盘故障。
        for _p in self._candidates(t, f)[:3]:
            try:
                os.stat(_p)
                continue
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                _err = getattr(exc, "errno", 0) or 0
                status_hint = "文件已经下完了" if prog >= 0.999 else ("文件正在下载中（%.0f%%）" % (prog * 100))
                return ("读这块盘出错（%s）。%s，是盘或挂载的问题："
                        "USB 盘掉线 / 9p 挂载失联都会这样。先重启一次 finder 与 "
                        "streamer 容器再看；一直这样要检查盘线和供电。"
                        % (getattr(exc, "strerror", "") or ("errno %d" % _err), status_hint))
        # 文件还没落盘：若已被勾选下载，主动替用户把该集提权 + 开顺序下载
        if prio > 0:
            try:
                QB.file_prio(self.h, self.idx, 7)
                QB.ensure_seq(t)
            except Exception:                               # noqa: BLE001
                pass
        return ("该集首片尚未落盘（当前进度 %.0f%%），已自动提权顺序下载，请稍候几秒后重试。"
                % (prog * 100))

    def follow(self, t):
        """qB 报了新的 content_path（下载完成 → 从 temp_dl 搬到 downloads），
        主动把句柄换过去。换失败就继续用旧句柄，不报错也不断流。"""
        with self.lock:
            try:
                files, f = self._meta(t)
            except Exception as e:                          # noqa: BLE001
                log("%s/%d 跟随失败：%r" % (self.h[:8], self.idx, e))
                return False
            allow_partial = float(f.get("progress") or 0) < 0.9999
            path = self.resolve(t, files, f)
            return bool(path) and self._swap(path, int(f["size"]), allow_partial=allow_partial)

    def pread(self, off, n):
        self.last_used = time.time()
        with self.lock:
            try:
                return os.pread(self.fd, n, off)
            except OSError:
                # 句柄真的坏了（文件被删且 inode 已回收）：交给 refresh 重开
                return None

    def close(self):
        with self.lock:
            if self.fd >= 0:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = -1

    def pieces(self, off, n):
        ps = self.piece_size
        g = self.file_start + off
        return range(g // ps, (g + n - 1) // ps + 1)


SESSIONS = {}


SESS_LOCK = threading.Lock()


_INIT_LOCKS = {}


def session(h, idx):
    key = (h, idx)
    with SESS_LOCK:
        s = SESSIONS.get(key)
        if s is not None:
            s.last_used = time.time()
            return s
        init = _INIT_LOCKS.get(key)
        if init is None:
            init = _INIT_LOCKS[key] = threading.Lock()
    with init:                    # 只有「同一个文件的第一个请求」会在这里等网络
        with SESS_LOCK:
            s = SESSIONS.get(key)
            if s is not None:
                s.last_used = time.time()
                return s
        try:
            s = Session(h, idx)   # ← 网络 IO 在全局锁之外
        except BaseException:
            with SESS_LOCK:
                _INIT_LOCKS.pop(key, None)
            raise
        with SESS_LOCK:
            # 竞态兜底：极端时序下（A 建好会话并 pop 了锁，B 却已经攥着**旧的**
            # 锁对象在等），B 会再造一份 Session —— 它会开一个 fd。不关掉就是
            # 每个撞上的文件漏一个句柄，最终 EMFILE 让整机都打不开文件。
            exist = SESSIONS.get(key)
            if exist is not None:
                exist.last_used = time.time()
                _INIT_LOCKS.pop(key, None)
                s.close()
                return exist
            SESSIONS[key] = s
            _INIT_LOCKS.pop(key, None)
        return s


class Follower(threading.Thread):
    """盯着 qB 的 content_path，发现文件搬了就主动切句柄。

    为什么不「等 pread 报错再切」：rename 只是改了目录项，inode 不变，已打开的句柄
    读起来毫无异常 —— 等报错等于永远不跟随。反过来，若 qB 是跨卷复制后删源，
    旧 inode 会一直占着空间直到我们关掉，主动切也能尽早释放。
    """

    daemon = True

    def __init__(self):
        threading.Thread.__init__(self, name="follower", daemon=True)

    def run(self):
        log("跟随线程启动：每 %.0f 秒核对一次文件位置，会话空闲 %.0f 分钟回收"
            % (FOLLOW_SEC, IDLE_SEC / 60))
        next_sweep = time.time() + 300      # 起服务 5 分钟后先扫一次，之后每小时
        while True:
            time.sleep(FOLLOW_SEC)
            try:
                self.tick()
            except Exception as e:                          # noqa: BLE001
                log("跟随线程异常：%r" % (e,))
            if time.time() >= next_sweep:
                next_sweep = time.time() + 3600
                try:
                    # 正在播的那几集的缓存一律不动（整片缓存/PGS 解帧目录都很旧）
                    sweep_subs(active=list(SESSIONS.keys()))
                except Exception as e:                      # noqa: BLE001
                    log("字幕缓存清理异常：%r" % (e,))

    def tick(self):
        now = time.time()
        with SESS_LOCK:
            items = list(SESSIONS.items())
        live = []
        for key, s in items:
            if now - s.last_used > IDLE_SEC:
                s.close()
                with SESS_LOCK:
                    SESSIONS.pop(key, None)
                log("%s/%d 空闲 %.0f 分钟，关闭会话" % (s.h[:8], s.idx, (now - s.last_used) / 60))
            else:
                live.append(s)
        if not live:
            return
        # 一次请求拿全部：hashes 用 | 分隔，比逐个查省一个数量级
        hs = "|".join(sorted({s.h for s in live}))
        try:
            ts = {x["hash"]: x
                  for x in (QB.japi("/api/v2/torrents/info?hashes="
                                    + urllib.parse.quote(hs, safe="")) or [])}
        except Exception as e:                              # noqa: BLE001
            log("查询种子位置失败：%r" % (e,))
            return
        for s in live:
            t = ts.get(s.h)
            if not t:
                continue
            cp = (t.get("content_path") or "").rstrip("/")
            if cp and cp != s.cp:
                old = s.cp
                ok = s.follow(t)
                if ok:
                    s.cp = cp
                # else：**不写** s.cp。qB 常常先报新 content_path、后完成实际搬移
                # （跨卷是 copy+delete，慢得多）。写进去就等于「已处理过」，之后
                # 每轮都因 cp == s.cp 跳过，旧 inode 的 fd 一直占着源文件到
                # IDLE_SEC，磁盘空间迟迟不回收。留着旧值，下一轮 FOLLOW 自动重试。
                # 同一个「旧路径 → 新路径 + 还没搬完」组合，60 秒内只记一行
                k = (old, cp, ok)
                quiet = (not ok and s.cp_log.get("key") == k
                         and now - (s.cp_log.get("at") or 0) < 60)
                if not quiet:
                    s.cp_log = {"key": k, "at": now}
                    log("%s/%d 位置变化：%s -> %s（%s）"
                        % (s.h[:8], s.idx, old or "?", cp,
                           "已切换" if ok else "还没搬完，下轮再试"))


def wait_ready(h, sess, off, n, t, timeout):
    """等 [off, off+n) 覆盖的所有分片变成 2（已完成）。中途发现种子停了就立刻放弃，
    不然播放器会一直转圈。"""
    deadline = time.time() + timeout
    last_check = 0.0
    while True:
        st = STATES.get(h)
        need = list(sess.pieces(off, n))
        if st and all(p < len(st) and st[p] == 2 for p in need):
            return True
        if time.time() > deadline:
            return False
        # 每 2 秒才问一次种子状态：等待期间 0.25 秒一轮，全问会把 qB 打成筛子
        if time.time() - last_check > 2:
            last_check = time.time()
            cur = QB.torrent(h) or t
            if cur.get("state") in DEAD_STATES:
                return False
            # ★ pieceStates 才是重的那一个：129G / 4MiB 的种子一次回 3 万多个 int、
            #   近 100KB，而且 qB 每次现拼这个数组。以前它在 0.25 秒的循环里
            #   force=True 强刷 —— 等于每个等待中的请求每秒打 qB 4 次、约 400KB/s。
            #   几个客户端一起等就把 qB 拖慢，反过来让所有流更慢（正反馈）。
            #   现在跟 torrents/info 同一个 2 秒节拍。
            STATES.get(h, force=True)
        time.sleep(0.25)


RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def parse_range(header, size):
    """返回 (start, end) 闭区间；None 表示没有 Range 头。
    注意：起止超出文件末尾时返回 "416" 字符串 —— 不能悄悄退回「从头读」，
    否则播放器以为拿到了要的那段，实际是头部数据，直接解码失败。"""
    if not header:
        return None
    m = RANGE_RE.search(header)
    if not m:
        return None
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return None
    if a == "":
        n = int(b)
        # bytes=-0 是非法 Range：旧代码会算出 (size, size-1)，然后发一个
        # Content-Range: bytes <size>-<size-1>/<size> 的 206（末尾比起始还小），
        # 且 first=0 会被 wait_ready 的空集合判断直接放行。
        if n <= 0 or size <= 0:
            return "416"
        return (max(0, size - n), size - 1)
    start = int(a)
    if start >= size:
        return "416"
    end = int(b) if b != "" else size - 1
    end = min(end, size - 1)
    if start > end:
        # bytes=100-50 这类倒序 Range：以前返回 None → 上层当成「没有 Range 头」
        # 回整个文件 200，正是上面注释明令禁止的「悄悄退回从头读」。
        return "416"
    return (start, end)


def head_contiguous(h, sess):
    """从文件开头起「连续已完成」的字节数 —— 播放器最多能连续播到这里。

    qB 乱序下载（或先乱序后开顺序）会在文件内部留下洞。洞之后的数据哪怕已经下完，
    播放器也读不过去：TS/MKV 都没有跨洞跳读的能力。与其让用户在黑屏前干等，
    不如先把「能播到哪」直接算出来。
    """
    st = STATES.get(h)
    if not st or sess.size <= 0:
        return None
    ps = sess.piece_size or (4 << 20)
    n = 0
    for p in sess.pieces(0, sess.size):
        if p < len(st) and st[p] == 2:
            n += 1
        else:
            break
    return min(n * ps, sess.size)
