"""种子守护：种子仓库 / 入库保留原名硬链 / 体检补链。

为什么需要它（2026-11-25 事故复盘，用户 m01008 批准）：

① **改名脱钩** organizer 入库时按刮削结果改名（Blades...-WiKi.mkv →
   「镖人：风起大漠 (2026).mkv」），qB 里的种子仍认发布名。种子一旦被删、
   再加回来，qB 对着残缺副本校验，永远 0% —— 跟视频好坏无关。
② **temp_dl 孤岛** finder 加种时 downloadPath 指向 <盘>/temp_dl（避免跨盘搬运），
   没下完的种内容就住在那里；而 temp_dl 不在 organizer 的扫描范围
   （server.py 的 _GAP_SKIP），fastresume 一丢就是永久死文件。
③ **删种即失忆** qB 删种时 .torrent 一起没了，要重加只能回馒头重下（烧额度）。

三件事严格分开，互不调用：

  bank_sync()      每 SEEDBANK_SEC 秒一次：qB 的 .torrent + tracker 凭据进仓库
  keep_originals() 入库成功后调用：媒体文件按**原名**再硬链一份到 .seed/<hash>/
  check_all()      手动「种子体检」：按字节数把盘上文件硬链回 qB 认的路径，
                   再让 qB 重新校验 —— 0% 的由此自愈，不动任何真实数据

★ 补链只建硬链，绝不复制、绝不删除；匹配不上的一律如实报「盘上没有」。
"""

import json
import os
import threading
import time

# 仓库同步间隔。0 = 不跑后台线程（手动按钮仍可用）。
SYNC_SEC = int(os.environ.get("SEEDBANK_SEC", "600") or 0)
SEED_DIRNAME = ".seed"          # <盘根>/downloads/.seed/<hash>/<原名>

_lock = threading.Lock()
_job = {"running": False, "started": 0.0, "finished": 0.0, "phase": "",
        "done": 0, "total": 0, "rows": [], "error": "", "linked": 0,
        "recheck": 0, "queued": 0, "skipped": 0}
_bank = {"at": 0.0, "count": 0, "updated": 0, "error": ""}
_qb = None


def configure(qb):
    """server.py 启动时注入 qB 客户端（它自己有登录/重试，别在这再写一套）。"""
    global _qb
    _qb = qb


def _client():
    if _qb is None:
        raise RuntimeError("qB 客户端还没配置")
    return _qb


# server.py 注入一个「带缓存的种子文件清单」：同一次检查里
# _qb_missing_files / _qb_total_files / 这里三处要的是同一份东西，别再各问一遍。
_files_provider = [None]


def set_files_provider(fn):
    _files_provider[0] = fn


def _files_of(qb, h):
    fn = _files_provider[0]
    if fn is not None:
        try:
            rows = fn(h)
        except Exception:                          # noqa: BLE001
            rows = None
        if isinstance(rows, list):
            return rows
    try:
        return json.loads(qb.call("/api/v2/torrents/files?hash=" + h) or "[]")
    except Exception:                              # noqa: BLE001
        return []


# ------------------------------------- 重校验要等盘空闲（2026-11-25 实测教训）
# 本机 /data 是 Docker Desktop 把 Windows 盘 bind 进容器：闲着时顺序读 164 MB/s，
# 一旦有下载在写（实测 22–28 MB/s）就塌到 6.4 MB/s，qB 的哈希线程直接饿死 ——
# 5 个种同时卡在 checking 0%、pieces_have 十几分钟纹丝不动，就是这么来的。
# 所以「补链 / 入库即对齐」不再立刻 recheck，而是盘忙先记账，等下载停下来
# 再一个一个补（qB 侧 max_active_checking_torrents=1，一次只能跑一个校验）。
IDLE_BPS = int(os.environ.get("SEED_IDLE_BPS", str(512 * 1024)) or 0)
IDLE_WAIT_SEC = 6 * 3600
# 同一时刻允许几个种子在 qB 里做自校验。默认 1 —— 一块 USB 盘上并发校验是纯亏
# （2026-11-27 实测：5 个 148/100/31 GB 的种同时 check，整个 9P 被打满）。
RECHECK_MAX = max(1, int(os.environ.get("RECHECK_MAX_CONCURRENT") or "1"))
# 排队等多久之后就不再等「盘空」了：一直有下载在跑时，队列里的种会永远轮不到，
# 而它们本来是在做种的（被停下来排队）—— 半天不做种比校验慢更亏。
RECHECK_STARVE_SEC = int(os.environ.get("RECHECK_STARVE_SEC") or str(1800))
_pending = {}                     # hash -> (登记时间, 名字)
_pending_lock = threading.Lock()
_worker_on = [False]


def _dl_speed(qb):
    try:
        tr = json.loads(qb.call("/api/v2/transfer/info") or "{}")
        return int(tr.get("dl_info_speed") or 0)
    except Exception:                              # noqa: BLE001
        return 0                                   # 问不到就按空闲处理（保持老行为）


def disk_idle(qb):
    """下载速度低于阈值就算盘空着 —— 只有这时候重校验才跑得动。"""
    return _dl_speed(qb) <= IDLE_BPS


def pending_rechecks():
    with _pending_lock:
        now = time.time()
        for h in [k for k, (ts, _n) in _pending.items() if now - ts > IDLE_WAIT_SEC]:
            _pending.pop(h, None)
        return [{"hash": h, "name": n, "since": ts}
                for h, (ts, n) in _pending.items()]


def request_recheck(qb, h, name=""):
    """让 qB 重校验一个种：盘在忙就排队等空闲（返回 True = 已经发出去了）。"""
    if not disk_idle(qb):
        with _pending_lock:
            _pending[h] = (time.time(), name)
        print("[seedguard] 盘在忙（下载 %d KB/s），重校验先排队：%s"
              % (_dl_speed(qb) // 1024, (name or h)[:24]), flush=True)
        _start_worker()
        return False
    # 2026-11-27：qB 自己不会给校验排队 —— 同时三五个种在 check，一块 USB 盘被
    # 拆成几份随机读，谁都慢十倍（实测 5 个并发 check 时全量测试从 6 分钟拖到 28 分钟）。
    # 所以「已经有一个在 check」时不再往下发，登记进队列等它跑完。
    try:
        busy = check_state(qb)
    except Exception:                          # noqa: BLE001
        busy = []
    if len(busy) >= RECHECK_MAX:
        with _pending_lock:
            _pending[h] = (time.time(), name)
        print("[seedguard] 已有 %d 个种子在校验，重校验排队：%s"
              % (len(busy), (name or h)[:24]), flush=True)
        _start_worker()
        return False
    qb.call("/api/v2/torrents/stop", {"hashes": h}, retry=False)
    qb.call("/api/v2/torrents/recheck", {"hashes": h}, retry=False)
    # ★ 校验完必须能回到做种：qB 对「停着的种子」校验完仍然停着，以前补完链点
    #   重校验，校验过了却再也回不到做种。但**只对已经下完的种**补 start：
    #   没下完的种 start 会把整包重新拉起来（体检/补链专门把它设成 priority 0
    #   就是为了不下载），这条红线在 test_seedguard 里钉着。
    if _is_complete(qb, h):
        qb.call("/api/v2/torrents/start", {"hashes": h}, retry=False)
    return True


def _is_complete(qb, h):
    """这个种是不是已经下完了（progress ≈ 1）。

    只对下完的种「校验后重新做种」；没下完的种绝不能 start —— 补链时它被设成
    priority 0 就是为了不下载，一 start 会把整包拉回来（红线见 test_seedguard）。
    """
    try:
        raw = qb.call("/api/v2/torrents/info") or "[]"
        for t in json.loads(raw):
            if not isinstance(t, dict):
                continue
            if str(t.get("hash") or t.get("info_hash") or "") == h:
                return float(t.get("progress") or 0.0) > 0.999
    except Exception:                          # noqa: BLE001
        return False
    return False


def _resume_complete(qb, hashes):
    """排队等校验期间，已经下完的种先开起来做种（校验晚点再说，别停着白等）。

    只在队列入口/入队后调用 —— 没下完的种绝不动（红线见 `_is_complete`）。
    """
    done = []
    for h in (hashes or []):
        if _is_complete(qb, h):
            try:
                qb.call("/api/v2/torrents/start", {"hashes": h}, retry=False)
                done.append(h)
            except Exception:                  # noqa: BLE001
                pass
    return done


def enqueue_recheck(qb, hashes, names=None):
    """把一批种子登记进重校验队列（不管盘忙不忙都排队，由 worker 串行放行）。

    给脚本和运维用：批量补链之后要重校验十几个种，直接发 `torrents/recheck`
    会让它们同时开跑，把盘抢成筛子。
    """
    names = names or {}
    queued = []
    for h in (hashes or []):
        h = str(h or "").strip()
        if not h or h in queued:
            continue
        with _pending_lock:
            _pending[h] = (time.time(), names.get(h) or _pending.get(h, (0, ""))[1])
        queued.append(h)
    if queued:
        _start_worker()
        # 排队不等于停着：文件齐的种立刻开起来做种，校验排到谁算谁。
        resumed = _resume_complete(qb, queued)
    else:
        resumed = []
    return {"ok": True, "queued": queued, "count": len(queued),
            "resumed": resumed}


def check_state(qb=None):
    """当前正在 qB 里校验的种子（qB 自校验很吃盘，同时跑多个等于互相拖死）。"""
    qb = qb if qb is not None else _qb
    if qb is None:
        return []
    out = []
    try:
        raw = qb.call("/api/v2/torrents/info") or "[]"
        rows = json.loads(raw)
    except Exception:                          # noqa: BLE001
        return []
    if not isinstance(rows, list):
        return []
    for t in rows:
        if not isinstance(t, dict):
            continue
        st = str(t.get("state") or "")
        if st in CHECK_SKIP_STATES:
            out.append({"hash": t.get("hash") or t.get("info_hash") or "",
                        "name": str(t.get("name") or "")[:48],
                        "state": st,
                        "progress": round(float(t.get("progress") or 0.0), 4)})
    return out


def recheck_queue(qb=None):
    """给界面/脚本看：谁在跑、谁在排队、盘空不空。"""
    qb = qb if qb is not None else _qb
    act = check_state(qb)
    return {"ok": True, "max": RECHECK_MAX, "active": act,
            "active_n": len(act), "pending": pending_rechecks(),
            "disk_idle": (disk_idle(qb) if qb is not None else None)}


_check_lost = {}      # hash -> (发出时间, 名字)：发出去了但没进 checking 的


def _watch_lost(qb, wait_sec=120):
    """把「发了 recheck 却没进校验」的种子重新排队（qB 偶尔会吞掉这次请求）。

    只在一轮 worker 里调用：超时没进 checking 就退回 `_pending`，
    下一轮再试；真的在检查了就把它从观察表里摘掉。
    """
    if not _check_lost:
        return 0
    states = {}
    try:
        raw = qb.call("/api/v2/torrents/info") or "[]"
        for t in json.loads(raw):
            if isinstance(t, dict):
                states[str(t.get("hash") or t.get("info_hash") or "")] = str(
                    t.get("state") or "")
    except Exception:                          # noqa: BLE001
        return 0
    requeued = 0
    now = time.time()
    with _pending_lock:
        for h, (ts, name) in list(_check_lost.items()):
            st = states.get(h, "")
            if st in CHECK_SKIP_STATES:
                _check_lost.pop(h, None)
                continue
            if not st:
                _check_lost.pop(h, None)       # 种子已经不在 qB 里了
                continue
            if now - ts < wait_sec:
                continue
            _check_lost.pop(h, None)
            _pending[h] = (now, name)
            requeued += 1
    if requeued:
        print("[seedguard] %d 个种子发了 recheck 却没进校验，重新排队" % requeued,
              flush=True)
    return requeued


def _idle_worker():
    while True:
        time.sleep(60)
        try:
            rows = pending_rechecks()
            qb = _qb
            if qb is not None:
                _watch_lost(qb)
            if not rows or qb is None:
                continue
            if not disk_idle(qb):
                # 饿太久的先跑：见 RECHECK_STARVE_SEC 的注释
                now = time.time()
                starved = [r for r in rows if now - float(r.get("since") or 0)
                           >= RECHECK_STARVE_SEC]
                if not starved:
                    continue
                rows = starved + [r for r in rows if r not in starved]
            # 同时只放行 RECHECK_MAX 个（默认 1）：qB 不会给校验排队，两个大种
            # 一起 check 就是互相拖死（2026-11-27 实测过）。
            active = check_state(qb)
            while len(active) < RECHECK_MAX and rows:
                row = rows.pop(0)
                h, name = row["hash"], row["name"]
                with _pending_lock:
                    _pending.pop(h, None)
                qb.call("/api/v2/torrents/stop", {"hashes": h}, retry=False)
                qb.call("/api/v2/torrents/recheck", {"hashes": h}, retry=False)
                # 队列里的项**总是**要 start：这类种子是「数据其实在盘上、只是
                # qB 不认」，校验完必须回到做种；而它们的 progress 常常被 qB
                # 归零，不能拿 progress 当判据（实测：停在校验中途的种 progress=0）。
                # 体检/补链那条路径（request_recheck）仍然只对下完的种 start，
                # 因为那时候文件可能还没设成「不下载」（红线见 test_seedguard）。
                qb.call("/api/v2/torrents/start", {"hashes": h}, retry=False)
                active.append({"hash": h, "name": name})
                # ★ 发出去不等于 qB 真的开始校验：刚停下来的种子偶尔会吞掉这次
                #   recheck（实测 2026-11-27，4 个种发完仍停在 stoppedDL，队列
                #   却已经把它们从登记表里删了 —— 等于永久丢单）。这里记一笔，
                #   下一轮如果还是没进 checking 就重新排队。
                with _pending_lock:
                    _check_lost[h] = (time.time(), name)
                with _lock:
                    _health_cache.update(at=0.0, data=None)
                print("[seedguard] 盘空了，补上排队中的重校验：%s" % (name or h)[:24],
                      flush=True)
        except Exception as exc:                   # noqa: BLE001
            print("[seedguard] 排队重校验失败：%s: %s"
                  % (type(exc).__name__, exc), flush=True)


def _start_worker():
    with _lock:
        if _worker_on[0]:
            return
        _worker_on[0] = True
    threading.Thread(target=_idle_worker, name="seed-recheck", daemon=True).start()


def _org():
    import organizer
    return organizer


def bank_dir():
    return os.path.join(_org().STATE_DIR, "seedbank")


# 刷流的临时落点是 <盘根>/brush（tools/brush.py:BRUSH_DIRNAME，与 media/downloads
# 平级），刷完连种带文件一起删 —— 那是**设计如此**，不是「种子丢了」。
# 所以这些种不进仓库；已经进了的老条目也不算 gone（见 bank_status）。
BRUSH_DIRNAME = "brush"


def brush_roots():
    """刷流落点集合。判据只认路径，和 tools/brush.py 是同一口径。"""
    out = set()
    for d in (getattr(_org(), "DISKS", None) or []):
        r = (d.get("root") or "").replace("\\", "/").rstrip("/")
        if r:
            out.add(r + "/" + BRUSH_DIRNAME)
    return out


def _on_brush(*paths):
    """任一给定路径落在刷流根下（含根本身）就为真。"""
    roots = brush_roots()
    for p in paths:
        p = (p or "").replace("\\", "/").rstrip("/")
        if not p:
            continue
        for r in roots:
            if p == r or p.startswith(r + "/"):
                return True
    return False


# 预览临时种走另一条临时落点：<盘根>/temp_dl/preview/<hash>（server.py 建预览时定的，
# 里面只放一小段占位文件供抽帧）。看完就删 —— 同样**不是**「种子丢了」。
# ★ 2026-11-25 现场：用户「三项删除」掉一条预览种后，仓库里那份 json + torrent 留着，
#   检查页就一直开出一行「种子丢了 · 重加」，看着像该重下整个 199 GB 的包。
PREVIEW_SUBDIR = "preview"


def preview_roots():
    """预览临时种落点集合（跟 organizer.disk_temp_root 是同一口径）。"""
    out = set()
    for d in (getattr(_org(), "DISKS", None) or []):
        try:
            r = _org().disk_temp_root(d.get("id")).replace("\\", "/").rstrip("/")
        except Exception:                         # noqa: BLE001
            r = ""
        if r:
            out.add(r + "/" + PREVIEW_SUBDIR)
    return out


def _under(roots, *paths):
    """任一给定路径落在这些根下（含根本身）就为真。"""
    for p in paths:
        p = (p or "").replace("\\", "/").rstrip("/")
        if not p:
            continue
        for r in roots:
            if p == r or p.startswith(r + "/"):
                return True
    return False


def _on_preview(*paths):
    return _under(preview_roots(), *paths)


def _on_transient(*paths):
    """刷流 / 预览这类「设计上会被删掉」的临时种。"""
    return _on_brush(*paths) or _on_preview(*paths)


# ------------------------------------------------------------------ 种子仓库
def _torrents():
    raw = _client().call("/api/v2/torrents/info") or "[]"
    try:
        return json.loads(raw)
    except ValueError:
        return []


def bank_sync():
    """把 qB 里每个种子的 .torrent 与 tracker 凭据落进仓库。

    ★ 走 torrents/export 而不是读 qB 的 BT_backup 目录：finder 容器没挂 qB 的
      配置卷，而 export 拿到的就是 qB 正在用的那份字节，内容完全等价。
    """
    qb = _client()
    d = bank_dir()
    os.makedirs(d, exist_ok=True)
    items = _torrents()
    touched = set()          # 「更新了几个种子」，不是写了几个文件
    err = ""
    brush = 0
    for t in items:
        h = (t.get("hash") or "").lower()
        if not h:
            continue
        if _on_transient(t.get("save_path"), t.get("content_path")):
            brush += 1        # 刷流 / 预览的临时种：用完就删，别存（存了会永远留在 gone 清单里）
            continue
        tf = os.path.join(d, h + ".torrent")
        jf = os.path.join(d, h + ".json")
        try:
            if not os.path.isfile(tf) or os.path.getsize(tf) < 100:
                raw = qb.get_bytes("/api/v2/torrents/export?hash=" + h)
                if raw and raw[:1] == b"d":       # bencode dict 才算真种子
                    with open(tf, "wb") as f:
                        f.write(raw)
                    touched.add(h)
            # 元信息不是「写一次就定稿」：种子被移动/换分类/改名后，旧 json 里的
            # save_path 会一直骗人 —— 那不是历史记录，是过期数据（我们靠它判
            # 「是不是刷流的临时种」，也靠它决定重加时落到哪）。
            old = {}
            if os.path.isfile(jf):
                try:
                    with open(jf, encoding="utf-8") as f:
                        old = json.load(f)
                except Exception:                 # noqa: BLE001 半个文件按没有算
                    old = {}
            meta = {"hash": h, "name": t.get("name") or "",
                    "save_path": t.get("save_path") or "",
                    "category": t.get("category") or "",
                    "size": t.get("size") or 0,
                    "trackers": old.get("trackers") or [],
                    "at": old.get("at") or time.time()}
            stale = (not old or old.get("save_path") != meta["save_path"]
                     or old.get("category") != meta["category"]
                     or old.get("name") != meta["name"]
                     or (old.get("size") or 0) != meta["size"])
            if stale or not meta["trackers"]:
                trs = []
                try:
                    for x in json.loads(
                            qb.call("/api/v2/torrents/trackers?hash=" + h) or "[]"):
                        u = x.get("url") or ""
                        if u.startswith("http"):
                            trs.append(u)
                except Exception:                 # noqa: BLE001 凭据拿不到也要存种
                    pass
                meta["trackers"] = trs or meta["trackers"]
            if stale or not os.path.isfile(jf):
                with open(jf, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False)
                touched.add(h)
        except Exception as exc:                  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
    updated = len(touched)
    # 早先躺进仓库的临时种（刷流 / 预览）顺手清掉：留着只会被算成「种子丢了」
    swept = _sweep_transient()
    _bank.update(at=time.time(), count=len(items), updated=updated, error=err,
                 brush=brush, swept=swept)
    return {"ok": not err, "count": len(items), "updated": updated,
            "brush": brush, "swept": swept, "error": err}


def bank_status():
    """仓库现状：存了多少、哪些种子 qB 里已经没有了（可一键重加）。"""
    d = bank_dir()
    have = {}
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if fn.endswith(".torrent"):
                have[fn[:-8]] = os.path.getsize(os.path.join(d, fn))
    live = set()
    try:
        live = {(t.get("hash") or "").lower() for t in _torrents()}
    except Exception:                             # noqa: BLE001 qB 挂了也要能看仓库
        pass
    gone, gone_brush = [], []
    for h in sorted(have):
        if h in live:
            continue
        meta = {}
        try:
            with open(os.path.join(d, h + ".json"), encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:                         # noqa: BLE001
            pass
        row = {"hash": h, "name": meta.get("name") or h,
               "size": meta.get("size") or 0,
               "save_path": meta.get("save_path") or ""}
        # 临时种（刷流落点 <盘根>/brush、预览落点 <盘根>/temp_dl/preview）删掉是
        # 设计好的，不是「种子丢了」。这种条目一旦进了 gone 清单，就会一直停在
        # 「修 = 重下整个包」上。
        if _on_transient(row["save_path"]):
            gone_brush.append(row)
        else:
            gone.append(row)
    return {"ok": True, "dir": d, "count": len(have),
            "bytes": sum(have.values()), "live": len(live & set(have)),
            "gone": gone[:50], "gone_total": len(gone),
            "brush_gone": gone_brush[:50], "brush_total": len(gone_brush),
            "last": _bank["at"], "error": _bank["error"], "sync_sec": SYNC_SEC}


def bank_drop(h):
    """从仓库里删掉这个种子的那份备份（<hash>.torrent + <hash>.json）。

    仓库只增不删的话，「用户明确删掉」的种子会永远留在 gone 清单里 —— 下一轮
    bank_status() 把 qB 里没有的都算成「种子丢了」，刚删掉的东西反过来劝你重下。
    所以凡是我们主动删种子的地方，都要顺手调它（server.py 的 _bank_drop 统一做）。

    返回是否真删掉了文件；仓库里本来没有不算失败（重复删除是常态）。
    """
    h = (h or "").strip().lower()
    if not h:
        return False
    d = bank_dir()
    n = 0
    for ext in (".torrent", ".json"):
        p = os.path.join(d, h + ext)
        try:
            if os.path.isfile(p):
                os.remove(p)
                n += 1
        except OSError:
            pass
    if not n:                    # 大小写 / 历史写法不一致时，按文件名再找一遍
        try:
            for fn in os.listdir(d):
                stem, ext = os.path.splitext(fn)
                if ext in (".torrent", ".json") and stem.strip().lower() == h:
                    try:
                        os.remove(os.path.join(d, fn))
                        n += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return bool(n)


def bank_drop_many(hashes):
    """批量版。返回真删掉了几份（不是传进来几个）。"""
    n = 0
    for h in dict.fromkeys([(x or "").strip().lower() for x in (hashes or [])]):
        if h and bank_drop(h):
            n += 1
    return n


def _sweep_transient():
    """清掉已经躺进仓库的临时种（刷流 / 预览）—— 它们设计上就会被删掉。"""
    d = bank_dir()
    dropped = 0
    try:
        names = os.listdir(d)
    except OSError:
        return 0
    for fn in names:
        if not fn.endswith(".json"):
            continue
        h = fn[:-5]
        meta = {}
        try:
            with open(os.path.join(d, fn), encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:                         # noqa: BLE001 半个文件按没有算
            continue
        if _on_transient(meta.get("save_path")):
            if bank_drop(h):
                dropped += 1
    return dropped


def readd(h):
    """从仓库把种子重新加回 qB（原落点 + 原 tracker 凭据，不再回馒头要种子）。"""
    h = (h or "").lower().strip()
    d = bank_dir()
    tf = os.path.join(d, h + ".torrent")
    if not os.path.isfile(tf):
        return {"ok": False, "error": "仓库里没有这个种子"}
    meta = {}
    try:
        with open(os.path.join(d, h + ".json"), encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:                             # noqa: BLE001
        pass
    qb = _client()
    try:
        if h in qb.all_hashes():
            return {"ok": False, "error": "qB 里已经有这个种子"}
    except Exception:                             # noqa: BLE001
        pass
    save = meta.get("save_path") or ""
    org = _org()
    disk_id = "d1"
    if save:
        try:
            disk_id = org.path_disk(save)["id"]
        except Exception:                         # noqa: BLE001
            disk_id = "d1"
    with open(tf, "rb") as f:
        raw = f.read()
    ok = qb.add_seed_file(raw, (meta.get("name") or h)[:80] + ".torrent",
                          save, h, trackers=meta.get("trackers") or [],
                          download_path=org.disk_temp_root(disk_id))
    return {"ok": bool(ok), "hash": h,
            "error": "" if ok else "qB 拒收了这个种子",
            "save_path": save}


# ------------------------------------------------ 入库即对齐（断链的根上修）
def _seed_dir_of(h):
    """找 .seed/<hash>/ 在哪个盘上（入库那一刻由 keep_originals 建好）。"""
    for d in _org().DISKS:
        p = os.path.join(d["root"], "downloads", SEED_DIRNAME, h)
        if os.path.isdir(p):
            return p
    return ""


def align_after_organize(rec):
    """入库完成的那一刻，把 qB 认的落点对齐一次 —— 从根上修「改名脱钩」。

    断链是这样形成的：organizer 按刮削结果把 Blades…-WiKi.mkv 改名成
    镖人：风起大漠 (2026).mkv，qB 仍按发布原名在它自己的落点找文件（而且没下完
    的种落点是 /data/temp_dl），于是「文件在、记录在、Jellyfin 能播，从 qB 看
    却是 0%」。

    不等用户点体检：入库刚落好的 downloads/.seed/<hash>/ 里就是原名硬链，按
    torrent 的文件清单逐个链接到 qB 的落点，再让它重校验。不扫描、不复制、
    不下载；找不到的保持原样（体检 / 手动修复时才处理）。
    """
    try:
        h = str((rec or {}).get("hash") or "").lower()
        if not h:
            return 0
        qb = _client()
        t = _torrent(h)
        if not t or float(t.get("progress") or 0) < 0.999:
            return 0                      # 还在下载的种子不碰
        if (t.get("state") or "") in CHECK_SKIP_STATES:
            return 0
        sd = _seed_dir_of(h)
        if not sd:
            return 0
        by_name = {}
        for dp, _dn, fns in os.walk(sd):
            for fn in fns:
                by_name.setdefault(fn, os.path.join(dp, fn))
        if not by_name:
            return 0
        fl = json.loads(qb.call("/api/v2/torrents/files?hash=" + h) or "[]")
        top = t.get("name") or ""
        cp = (t.get("content_path") or "").rstrip("/")
        single = os.path.isfile(cp) if cp else False
        base = os.path.dirname(cp) if single else cp
        if not base:
            return 0
        linked = 0
        for fi in fl:
            rel = fi.get("name") or ""
            want = int(fi.get("size") or 0)
            bn = os.path.basename(rel)
            src = by_name.get(bn)
            if not src:
                continue
            if single:
                dst = os.path.join(base, os.path.basename(cp) or bn)
            else:
                r = rel[len(top) + 1:] if rel.startswith(top + "/") else rel
                dst = os.path.join(base, r)
            if os.path.isfile(dst) and os.path.getsize(dst) == want:
                continue
            try:
                os.makedirs(os.path.dirname(dst) or base, exist_ok=True)
                os.link(src, dst)
                linked += 1
            except OSError:
                continue
        if linked:
            try:
                sent = request_recheck(qb, h, t.get("name") or "")
            except Exception:                      # noqa: BLE001
                sent = False
            print("[seedguard] 入库即对齐：%d 个文件硬链到 qB 落点 → %s，%s"
                  % (linked, base, "已重校验" if sent else "盘在忙，重校验已排队"),
                  flush=True)
        with _lock:
            _health_cache.update(at=0.0, data=None)
        return linked
    except Exception as exc:                      # noqa: BLE001 绝不阻塞入库
        print("[seedguard] 入库即对齐失败（不影响入库）：%s: %s"
              % (type(exc).__name__, exc), flush=True)
        return 0


# ------------------------------------------------- 单条修复（手动、选择性）
def _torrent(h):
    h = (h or "").lower().strip()
    for t in _torrents():
        if (t.get("hash") or "").lower() == h:
            return t
    return None


def _set_prio(qb, h, ids, prio):
    ids = [int(i) for i in ids if str(i).isdigit()]
    if not ids:
        return False
    for sep in ("|", ","):
        try:
            qb.call("/api/v2/torrents/filePrio",
                    {"hash": h, "id": sep.join(str(i) for i in ids),
                     "priority": prio}, retry=False)
            return True
        except Exception:                          # noqa: BLE001
            continue
    return False


def link_one(h):
    """给**一个**种子补链：按字节数找盘上文件 → 硬链到 qB 认的路径 → 重校验。

    找不到的文件一律设成不下载 —— 这个函数从不替用户补全内容。
    ★ 还在下（progress < 0.999 且 qB 还想要其中某些文件）的种一律拒绝：
      对下载中的种来说「盘上没有」就是「还没下到」，补链等于替用户决定
      「剩下的不要了」，它可能永远下不完。2026-11-25 刚踩到现场：
      斗破苍穹 98.3% 正在下，这种种出现在清单里时一按「补链」就会中招。
    """
    qb = _client()
    t = _torrent(h)
    if not t:
        return {"ok": False, "error": "qB 里没有这个种子（可以从仓库重加）"}
    if (t.get("state") or "") in CHECK_SKIP_STATES:
        return {"ok": False, "error": "正在校验/搬移，等它跑完再来"}
    try:
        fl = json.loads(qb.call("/api/v2/torrents/files?hash=" + h) or "[]")
    except Exception as exc:                       # noqa: BLE001
        return {"ok": False, "error": f"读不到文件清单：{exc}"}
    if not fl:
        return {"ok": False, "error": "这个种子没有文件清单"}
    # 见 docstring 最后一段：还在下的种绝不补链，否则等于把没下完的文件设成不下载。
    prog = float(t.get("progress") or 0)
    if prog < 0.999:
        wants = [f for f in fl if int(f.get("priority") or 0) > 0]
        if wants:
            return {"ok": False,
                    "error": "这个种子还在下（%.1f%%）：补链会把没下完的文件设成"
                             "「不下载」，它可能永远下不完 —— 等它下完再补。"
                             % (prog * 100)}
    top = t.get("name") or ""
    cp = (t.get("content_path") or "").rstrip("/")
    single = os.path.isfile(cp) if cp else False
    base = os.path.dirname(cp) if single else cp
    if not base:
        return {"ok": False, "error": "qB 没给落点（content_path 为空）"}
    idx = _size_index({int(f.get("size") or 0) for f in fl})
    linked, held, restore, dead = 0, 0, [], []
    for pos, f in enumerate(fl):
        rel = f.get("name") or ""
        want = int(f.get("size") or 0)
        if single:
            dst = os.path.join(base, os.path.basename(cp) or os.path.basename(rel))
        else:
            r = rel[len(top) + 1:] if rel.startswith(top + "/") else rel
            dst = os.path.join(base, r)
        if os.path.isfile(dst) and os.path.getsize(dst) == want:
            held += 1
            restore.append(f.get("index", pos))
            continue
        src = _pick(_same_dev_cands(idx.get(want, []), dst), os.path.basename(rel))
        if not src:
            dead.append(f.get("index", pos))
            continue
        try:
            os.makedirs(os.path.dirname(dst) or base, exist_ok=True)
            _safe_replace_hardlink(src, dst)
            linked += 1
            restore.append(f.get("index", pos))
        except OSError:
            dead.append(f.get("index", pos))
    # 补上的（以及原本就在位的）文件恢复成「下载/做种」：体检那次可能把它们全设成
    # 0 了（SamplePack 就是这么变成 0% 的），不恢复的话补完还是不做种。
    if restore:
        _set_prio(qb, h, restore, 1)
    if dead:
        _set_prio(qb, h, dead, 0)
    sent = False
    if restore:
        try:
            sent = request_recheck(qb, h, t.get("name") or "")
        except Exception:                          # noqa: BLE001
            sent = False
    with _lock:
        _health_cache.update(at=0.0, data=None)
    return {"ok": True, "hash": h, "linked": linked, "held": held,
            "missing": len(dead), "rechecked": sent, "queued": bool(restore and not sent),
            "msg": (f"补链 {linked} 个" if linked else "文件都已在位")
                   + (f"，{len(dead)} 个盘上没有（保持不下载）" if dead else "")
                   + ("，已重校验" if sent
                      else ("，盘在忙，重校验已排队（下载停下后自动补）" if restore else ""))}


# ----------------------------- 停着的种子自己开起来（2026-11-27 事故后补）
# 事故恢复里反复出现同一种状态：文件其实都在盘上，qB 却把种子停在 stoppedDL /
# pausedDL / missingFiles，界面上看不出「它其实只是没开」，做种收益就这么白丢。
# 这里给一个「只对**盘上确实齐了**的种子点继续」的自愈：
#   · 判据是文件系统，不是 qB 的 progress —— 这类种子 progress 常被归零，
#     拿它判会把该恢复的全判成「没下完」；
#   · 逐个文件比对大小；有一点点对不上就不碰（宁可不动，也不把缺文件的种拉起来）；
#   · 刷流临时种（category 在 brush 里）跳过：它们本来就是短命的。
_RESUME_STATES = {"stoppedDL", "stoppedUP", "pausedDL", "pausedUP", "missingFiles"}


def _data_complete_on_disk(qb, t, max_files=4000):
    """这个种的数据在盘上是不是齐的（按文件系统判断，不看 qB 的 progress）。"""
    sp = str(t.get("save_path") or "")
    if not sp:
        return False, "qB 没给保存路径"
    rows = _files_of(qb, str(t.get("hash") or t.get("info_hash") or ""))
    if not rows:
        return False, "拿不到文件清单"
    if len(rows) > max_files:
        return False, "文件太多，跳过（%d 个）" % len(rows)
    checked = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        rel = str(r.get("name") or "").replace("\\", "/").lstrip("/")
        if not rel:
            continue
        size = int(r.get("size") or 0)
        path = os.path.join(sp, rel)
        try:
            st = os.stat(path)
        except OSError:
            return False, "缺文件：%s" % rel[:40]
        if size and int(st.st_size) != size:
            return False, "大小对不上：%s" % rel[:40]
        checked += 1
    return (checked > 0), ("盘上齐了（%d 个文件）" % checked if checked else "文件清单是空的")


def _bad_file_ids(qb, t):
    """这个种里「盘上缺 / 大小不符」的文件序号（给 `seedpart` 用）。"""
    sp = str(t.get("save_path") or "")
    rows = _files_of(qb, str(t.get("hash") or t.get("info_hash") or ""))
    bad = []
    for i, f in enumerate(rows):
        if not isinstance(f, dict):
            continue
        nm = str(f.get("name") or "").replace("\\", "/").lstrip("/")
        if not nm:
            continue
        size = int(f.get("size") or 0)
        path = os.path.join(sp, nm)
        try:
            st = os.stat(path)
        except OSError:
            bad.append(str(f.get("index", i)))
            continue
        if size and int(st.st_size) != size:
            bad.append(str(f.get("index", i)))
    return bad


def stranded_seeds(qb=None, limit=50):
    """停着的、但盘上数据齐全的种子 —— 本该在做种却没在做的那批。"""
    qb = qb if qb is not None else _client()
    out = []
    try:
        rows_all = json.loads(qb.call("/api/v2/torrents/info") or "[]")
    except Exception:                          # noqa: BLE001
        return []
    if not isinstance(rows_all, list):
        return []
    for t in rows_all:
        st = str(t.get("state") or "")
        if st not in _RESUME_STATES:
            continue
        cat = str(t.get("category") or "")
        if cat and "brush" in cat.lower():
            continue
        ok, why = _data_complete_on_disk(qb, t)
        row = {"hash": str(t.get("hash") or t.get("info_hash") or ""),
               "name": str(t.get("name") or "")[:48],
               "state": st, "category": cat,
               "progress": round(float(t.get("progress") or 0.0), 4),
               "ok": ok, "why": why}
        out.append(row)
        if len(out) >= limit:
            break
    return out


def resume_stranded(qb=None, dry_run=True, limit=50):
    """把「盘上齐了却停着」的种子点继续（默认只报告，不动手）。"""
    qb = qb if qb is not None else _client()
    rows = stranded_seeds(qb, limit=limit)
    ready = [r for r in rows if r["ok"]]
    started = []
    if not dry_run:
        for r in ready:
            try:
                qb.call("/api/v2/torrents/start", {"hashes": r["hash"]}, retry=False)
                started.append(r["hash"])
            except Exception:                  # noqa: BLE001
                pass
        if started:
            with _lock:
                _health_cache.update(at=0.0, data=None)
            print("[seedguard] 把 %d 个「盘上其实齐了却没在做种」的种子开起来了"
                  % len(started), flush=True)
    return {"ok": True, "dry_run": bool(dry_run), "checked": len(rows),
            "ready": len(ready), "started": started, "rows": rows}


def fix(h, action):
    """对单个种子做一个明确的修复动作（界面上每行按钮直接调它）。"""
    h = (h or "").lower().strip()
    action = (action or "").strip()
    qb = _client()
    t = _torrent(h)
    if action == "readd":
        return readd(h)
    if action == "purge":
        # 已经堆在仓库里的孤儿（种子早就不在了，重加也没意义）的出口。
        # 必须在 t 判空之前处理：这类条目在 qB 里本来就没有种。
        gone = bank_drop(h)
        return {"ok": True,
                "msg": "仓库里那份备份已经删掉（以后不会再提示重加）" if gone
                       else "仓库里本来就没有这个种子的备份"}
    if not t:
        return {"ok": False, "error": "qB 里没有这个种子（可以从仓库重加）"}
    if action == "link":
        return link_one(h)
    if action == "recheck":
        if (t.get("state") or "") in CHECK_SKIP_STATES:
            return {"ok": False, "error": "已经在校验了"}
        try:
            sent = request_recheck(qb, h, t.get("name") or "")
        except Exception as exc:                   # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": True, "queued": not sent,
                "msg": "已重校验" if sent
                       else "盘在忙（有下载在写盘），已排队；下载停下来后自动重校验"}
    if action == "restart":
        # 停再开：只摘状态，不校验、不动文件 —— 卡在校验 / 站方说「重复下载会话」时用
        try:
            qb.call("/api/v2/torrents/stop", {"hashes": h}, retry=False)
            time.sleep(1.0)
            qb.call("/api/v2/torrents/start", {"hashes": h}, retry=False)
        except Exception as exc:                   # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        _stuck_tick(h, False)
        with _lock:
            _health_cache.update(at=0.0, data=None)
        return {"ok": True, "msg": "已停再开（摘掉旧状态；不重新校验、不动文件）"}
    if action == "reannounce":
        try:
            qb.call("/api/v2/torrents/reannounce", {"hashes": h}, retry=False)
        except Exception as exc:                   # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": True, "msg": "已重新 announce（下一轮上报见结果）"}
    if action == "seedpart":
        # 只做种「盘上已经有」的那部分：把缺失/大小不符的文件设成不下载，再开起来。
        # 2026-11-27 事故里典型：1417 个文件只差 39 张预览图，整包 31 GB 却一直停着不做种。
        bad = _bad_file_ids(qb, t)
        if not bad:
            return {"ok": True, "skipped": 0,
                    "msg": "文件全齐，不需要设「不下载」——直接开起来就行"}
        # 护栏：一个文件都不在盘上时**不做**。全设成不下载会让 qB 认为「100% 完成、
        # 0 可下」，等于凭空举着一包空种去做种 —— 对站方是骗流量，对自己也没意义。
        _rows = _files_of(qb, str(t.get("hash") or ""))
        if len(bad) >= len(_rows):
            return {"ok": False,
                    "error": "这个种一个文件都不在盘上，不能只做种已有部分"
                             "（要恢复请重新下载，或直接删掉）"}
        for k in range(0, len(bad), 40):
            qb.call("/api/v2/torrents/filePrio",
                    {"hash": h, "id": "|".join(bad[k:k + 40]), "priority": "0"},
                    retry=False)
        qb.call("/api/v2/torrents/start", {"hashes": h}, retry=False)
        with _lock:
            _health_cache.update(at=0.0, data=None)
        print("[seedguard] %s：把 %d 个缺文件设成不下载，其余开始做种"
              % ((t.get("name") or h)[:24], len(bad)), flush=True)
        return {"ok": True, "skipped": len(bad),
                "msg": "把 %d 个缺失/大小不符的文件设成不下载，其余开始做种"
                       % len(bad)}
    if action == "skip":
        ids = [f.get("index", i) for i, f in enumerate(
            json.loads(qb.call("/api/v2/torrents/files?hash=" + h) or "[]"))]
        ok = _set_prio(qb, h, ids, 0)
        return {"ok": ok, "msg": "已设为全部不下载（只做种已有的）" if ok
                else "qB 拒收了这个请求"}
    return {"ok": False, "error": f"不认识的修复动作：{action}"}


# ------------------------------------------------- 做种健康：能不能连馒头做种
_health_cache = {"at": 0.0, "data": None}
HEALTH_TTL = 30.0        # 界面 15 秒一刷，后端 30 秒内复用同一份


def _mt_tracker(trs):
    for x in trs or []:
        if "m-team" in str(x.get("url") or ""):
            return x
    return None


# ------------------------------------------------ 卡在校验（2026-11-25 实测教训）
# qB 的哈希校验在下载写盘时会被饿死：/data 闲着顺序读 164 MB/s，下载一写就塌到
# 6.4 MB/s，checking 里 pieces_have 十几分钟不动。短时间算「忙」，超过 STUCK_SEC
# 还停在校验就不是「等它跑完」了 —— 那时只能停再开（摘掉状态）或等下载停下来。
STUCK_SEC = int(os.environ.get("SEED_STUCK_SEC", "1800") or 0)
_stuck = {}                       # hash -> 第一次看到它停在 checking 的时间


def _stuck_load():
    if _stuck:
        return _stuck
    try:
        with open(os.path.join(_org().STATE_DIR, "seed_stuck.json"),
                  encoding="utf-8") as fh:
            for k, v in (json.load(fh) or {}).items():
                if isinstance(v, (int, float)):
                    _stuck[str(k)] = float(v)
    except Exception:                              # noqa: BLE001
        pass
    return _stuck


def _stuck_save():
    try:
        p = os.path.join(_org().STATE_DIR, "seed_stuck.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(_stuck, fh)
        os.replace(p + ".tmp", p)
    except Exception:                              # noqa: BLE001
        pass


def _stuck_tick(h, checking):
    """记下第一次看到它停在 checking 的时间；离开校验状态就清掉。返回已卡秒数。"""
    d = _stuck_load()
    now = time.time()
    if not checking:
        if d.pop(h, None) is not None:
            _stuck_save()
        return 0
    if h not in d:
        d[h] = now
        _stuck_save()
        return 0
    return now - d[h]


def _health_one(qb, t):
    h = (t.get("hash") or "").lower()
    row = {"hash": h, "name": t.get("name") or "",
           "state": t.get("state") or "",
           "progress": round(float(t.get("progress") or 0) * 100, 1),
           "size": int(t.get("size") or 0),
           "content_path": t.get("content_path") or "",
           "save_path": t.get("save_path") or "",
           "files": 0, "have": 0, "skip": 0,
           "seeds": -1, "tst": None, "msg": "", "level": "ok", "why": ""}
    try:
        trs = json.loads(qb.call("/api/v2/torrents/trackers?hash=" + h) or "[]")
    except Exception:                              # noqa: BLE001
        trs = []
    tr = _mt_tracker(trs)
    fl = _files_of(qb, h)
    row["files"] = len(fl)
    row["have"] = sum(1 for f in fl if float(f.get("progress") or 0) >= 1)
    row["skip"] = sum(1 for f in fl if int(f.get("priority") or 0) == 0)
    st = row["state"]
    if tr is None:
        row.update(level="bad", why="没有馒头 tracker（凭据丢了）")
    else:
        row["tst"] = tr.get("status")
        row["msg"] = (tr.get("msg") or "")[:120]
        try:
            row["seeds"] = int(tr.get("num_seeds") if tr.get("num_seeds") is not None else -1)
        except (TypeError, ValueError):
            row["seeds"] = -1
        msg = row["msg"]
        if "Invalid credential" in msg:
            row.update(level="bad", why="tracker 凭据失效，要重下种子")
        elif tr.get("status") == 2:
            row["why"] = "做种中" + (f"（{row['seeds']} 个做种）" if row["seeds"] >= 0 else "")
        elif "already are downloading the same torrent" in msg:
            row.update(level="warn",
                       why="站方判「重复下载会话」，这不计做种 —— 停再开可摘掉旧会话")
        elif tr.get("status") in (0, 1, None):
            row.update(level="warn", why="还没和 tracker 联系上（等下一轮 announce）")
        elif tr.get("status") == 4:
            row.update(level="bad", why="tracker 报种子未注册（可能已被删）")
        else:
            row.update(level="warn", why=msg or f"tracker status={tr.get('status')}")
    if st.startswith("checking") or st in ("queuedForChecking", "moving", "allocating"):
        stuck = _stuck_tick(h, True)
        if stuck >= STUCK_SEC:
            row.update(level="warn", stuck=int(stuck),
                       why="卡在校验 %d 分钟还没动（下载写盘时 qB 哈希会被饿死）"
                           " —— 停再开，或等下载停下来再校验" % (stuck // 60))
        else:
            row.update(level="busy", why="正在校验/搬移，等它跑完")
    else:
        _stuck_tick(h, False)
    if row["skip"]:
        row["why"] = (row["why"] + "；" if row["why"] else "") + \
                     f"部分做种（{row['skip']} 个文件设为不下载）"
    return row


def plan_rows(hh):
    """把 health 结果压成「清单行」：只留需要用户决定的那几条。

    正常的种子不占清单（只报数），正在校验的也不占（它们会自己结束）。
    每一行都同时给「修」和「删」两条路 —— 选哪条由用户决定，这里不排序、
    不替他决定。
    """
    rows = []
    counts = {"ok": 0, "warn": 0, "bad": 0, "busy": 0, "part": 0}
    for r in (hh or {}).get("rows") or []:
        lv = r.get("level") or "ok"
        counts[lv] = counts.get(lv, 0) + 1
        if r.get("skip"):
            counts["part"] += 1
        if lv not in ("bad", "warn"):
            continue
        miss = max(0, int(r.get("files") or 0) - int(r.get("have") or 0))
        # 影响面写在这一行上：用户点之前就该知道「修」会动什么、要下多少。
        hint = []
        if miss:
            hint.append("补链最多 %d 个文件（只链接盘上已有的，不下载）" % miss)
        if r.get("skip"):
            hint.append("其中 %d 个已设「不下载」" % r["skip"])
        hint.append("删 = 种子 + 盘上文件 + 记录一起清（走回收站）")
        rows.append({"kind": "d", "hash": r.get("hash") or "",
                     "name": r.get("name") or "", "level": lv,
                     "why": r.get("why") or "", "msg": r.get("msg") or "",
                     "state": r.get("state") or "",
                     "progress": r.get("progress") or 0,
                     "have": r.get("have") or 0, "files": r.get("files") or 0,
                     "skip": r.get("skip") or 0, "seeds": r.get("seeds"),
                     "miss": miss, "effect": "；".join(hint),
                     "stuck": r.get("stuck") or 0,
                     "size": r.get("size") or 0})
    rows.sort(key=lambda x: 0 if x["level"] == "bad" else 1)
    return rows, counts


def health(fresh=False):
    """每个种子一行：能不能连上馒头做种 + 文件齐不齐。

    只读 qB 的现成状态（tracker announce 结果 + 每文件 progress），不扫盘、
    不打站方接口 —— 贵的那一步留给「补链」这类用户点名的动作。
    """
    now = time.time()
    with _lock:
        if not fresh and _health_cache["data"] and now - _health_cache["at"] < HEALTH_TTL:
            return _health_cache["data"]
    qb = _client()
    rows = [_health_one(qb, t) for t in _torrents()]
    out = {"ok": True, "at": now, "rows": rows,
           "ok_n": sum(1 for r in rows if r["level"] == "ok"),
           "warn_n": sum(1 for r in rows if r["level"] == "warn"),
           "bad_n": sum(1 for r in rows if r["level"] == "bad"),
           "busy_n": sum(1 for r in rows if r["level"] == "busy"),
           "part_n": sum(1 for r in rows if r["skip"])}
    with _lock:
        _health_cache.update(at=now, data=out)
    return out


# ------------------------------------------------------- 入库时保留原名硬链
def _seed_root(disk_id):
    d = _org().disk_by_id(disk_id) or {"root": "/data"}
    return os.path.join(d["root"], "downloads", SEED_DIRNAME)


def keep_originals(path, rec):
    """把刚入库的文件按**下载时的原名**再硬链一份到 downloads/.seed/<hash>/。

    为什么在这里做：organizer 改名之后，原名与库内文件就只剩「同一个 inode」
    这一条线索；留一份原名链接，qB 任何时候都能对上名字，改名问题从根上消失。

    只硬链、不复制；同一个盘内零额外空间（都是同一个 inode 的第二个名字）。
    """
    try:
        h = str((rec or {}).get("hash") or "").lower()
        if not h:
            return 0
        org = _org()
        disk_id = org.path_disk(path)["id"]
        base = os.path.join(_seed_root(disk_id), h)
        n = 0
        for f in (rec.get("files") or []):
            dst = f.get("to") or ""
            if not dst or not os.path.isfile(dst):
                continue
            name = os.path.basename(f.get("from") or dst)
            tgt = os.path.join(base, name)
            if os.path.exists(tgt):
                continue
            try:
                os.makedirs(base, exist_ok=True)
                os.link(dst, tgt)
                n += 1
            except OSError:
                continue
        if n:
            print(f"[seedguard] 保留原名硬链 {n} 个 → {base}", flush=True)
        return n
    except Exception as exc:                      # noqa: BLE001 绝不阻塞入库
        print(f"[seedguard] 保留原名硬链失败（不影响入库）："
              f"{type(exc).__name__}: {exc}", flush=True)
        return 0


# ------------------------------------------------------------------ 种子体检
CHECK_SKIP_STATES = {"checkingDL", "checkingUP", "checkingResumeData",
                     "queuedForChecking", "moving", "allocating", "metaDL"}
# 真在下的种子里，缺口是用户自己要的，体检不许插手（改优先级就是掐他的下载）。
DL_STATES = {"downloading", "forcedDL", "stalledDL", "queuedDL", "metaDL"}


def _safe_replace_hardlink(src, dst):
    """原子替换硬链接：先建临时硬链再 os.replace，避免 os.link 失败（如 EXDEV）时已删掉原 dst。"""
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    if not os.path.exists(dst):
        os.link(src, dst)
        return
    tmp = f"{dst}.linktmp.{os.getpid()}.{time.time_ns()}"
    try:
        os.link(src, tmp)
        os.replace(tmp, dst)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise


def _same_dev_cands(cands, dst):
    """优先只选与目标所在目录同一设备(st_dev)的候选源，防止多盘场景跨盘 EXDEV。"""
    if not cands:
        return []
    probe = dst if os.path.exists(dst) else os.path.dirname(dst)
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if not probe:
        return cands
    try:
        dst_dev = os.stat(probe).st_dev
    except OSError:
        return cands
    same = []
    for p in cands:
        try:
            if os.stat(p).st_dev == dst_dev:
                same.append(p)
        except OSError:
            continue
    return same


def _size_index(sizes):
    """把盘上「大小命中 sizes」的文件建成 {size: [路径, ...]}。

    扫三处，优先级就是列表顺序（先原名仓库，再媒体库，最后下载区）：
      downloads/.seed/<hash>/  —— 原名硬链（最准）
      media/                   —— 归档后的正名文件
      downloads/               —— 还没入库的
    """
    org = _org()
    out = {}
    roots = []
    for d in org.DISKS:
        roots.append((os.path.join(d["root"], "downloads", SEED_DIRNAME), 0))
        roots.append((os.path.join(d["root"], "media"), 1))
        roots.append((os.path.join(d["root"], "downloads"), 2))
    for root, prio in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                if st.st_size not in sizes:
                    continue
                out.setdefault(st.st_size, []).append((prio, fp))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return {k: [p for _prio, p in v] for k, v in out.items()}


def _skip_files(qb, h, idxs):
    """把没下完的文件设成「不下载」（优先级 0）。

    体检只负责「让 qB 认出盘上已有的文件」，**绝不替用户补全**：缺口一律设成
    不下载，这样即使这个种被 start，qB 也只上传已有的部分。qB 的 filePrio
    在同一批里认 `0|1|2` 这种竖线写法，新版也认逗号，两种都试一遍。
    """
    idxs = [int(i) for i in idxs if str(i).isdigit()]
    if not idxs:
        return 0
    for sep in ("|", ","):
        try:
            qb.call("/api/v2/torrents/filePrio",
                    {"hash": h, "id": sep.join(str(i) for i in idxs),
                     "priority": 0}, retry=False)
            return len(idxs)
        except Exception:                          # noqa: BLE001
            continue
    return 0


def _norm(s):
    return "".join(ch for ch in (s or "").lower()
                   if ch.isalnum())


def _pick(cands, want_name):
    """同大小的候选里优先挑文件名像的那个（改名前后往往还留着原片名片段）。"""
    if not cands:
        return ""
    wn = _norm(os.path.splitext(want_name)[0])
    best, best_score = cands[0], -1
    for p in cands:
        bn = _norm(os.path.splitext(os.path.basename(p))[0])
        score = 0
        if bn and wn:
            if bn == wn:
                score = 100
            elif bn in wn or wn in bn:
                score = 60
            else:
                score = len(set(bn) & set(wn))
        if score > best_score:
            best, best_score = p, score
    return best


def start_check():
    with _lock:
        if _job["running"]:
            return {"ok": False, "error": "体检正在跑，等它跑完"}
        _job.update(running=True, started=time.time(), finished=0.0,
                    phase="准备中", done=0, total=0, rows=[], error="",
                    linked=0, recheck=0, skipped=0)
    threading.Thread(target=_check_worker, name="seed-check", daemon=True).start()
    return {"ok": True, "started": _job["started"]}


def job_status():
    with _lock:
        return dict(_job)


def _check_worker():
    try:
        _check_impl()
    except Exception as exc:                      # noqa: BLE001
        with _lock:
            _job.update(error=f"{type(exc).__name__}: {exc}")
    finally:
        with _lock:
            _job.update(running=False, phase="完成", finished=time.time())


def _check_impl():
    qb = _client()
    items = [t for t in _torrents()
             if (t.get("state") or "") not in CHECK_SKIP_STATES]
    with _lock:
        _job.update(phase="读种子文件", total=len(items))
    work = []
    need = set()
    for i, t in enumerate(items):
        h = (t.get("hash") or "").lower()
        row = {"hash": h, "name": t.get("name") or "", "state": t.get("state") or "",
               "progress": round(float(t.get("progress") or 0) * 100, 1),
               "files": 0, "missing": 0, "linked": 0, "skipped": 0, "note": ""}
        try:
            fl = json.loads(qb.call("/api/v2/torrents/files?hash=" + h) or "[]")
        except Exception:                          # noqa: BLE001
            fl = []
        # priority==0 的文件是「已经设成不下载」的，别再算进缺口 —— 否则每体检
        # 一次都会把它们重新拎出来补链、把用户「只要这几集」的选择反复推翻。
        miss = [f for f in fl
                if float(f.get("progress") or 0) < 1
                and int(f.get("priority") or 0) != 0]
        row["files"] = len(fl)
        row["missing"] = len(miss)
        if miss:
            work.append((t, row, miss))
            need.update(int(f.get("size") or 0) for f in miss)
        else:
            row["note"] = "已完整" if fl else "没有文件"
        with _lock:
            _job["rows"].append(row)
            _job["done"] = i + 1
    with _lock:
        _job.update(phase="扫盘建索引", done=0, total=len(work))
    idx = _size_index(need) if need else {}

    with _lock:
        _job.update(phase="按字节数补链")
    done = 0
    for t, row, miss in work:
        h = row["hash"]
        # content_path 对多文件种子是条目根目录、对单文件种子是文件本身。
        # 先看盘上到底是什么（最可靠），再退回「第一个缺失文件的相对路径」判断。
        cp = (t.get("content_path") or "").rstrip("/")
        top = row["name"]
        single = os.path.isfile(cp) if cp else False
        base = os.path.dirname(cp) if single else cp
        n = 0
        held = 0
        remain = []
        for pos, f in enumerate(miss):
            rel = f.get("name") or ""
            if single:
                # 单文件种子：qB 认的就是 content_path 这个名字
                dst_name = os.path.basename(cp) or os.path.basename(rel)
            else:
                if rel.startswith(top + "/"):
                    rel = rel[len(top) + 1:]
                dst_name = rel
            dst = os.path.join(base, dst_name)
            src = _pick(_same_dev_cands(idx.get(int(f.get("size") or 0), []), dst), os.path.basename(rel))
            if not src:
                remain.append(f.get("index", pos))
                continue
            try:
                if os.path.isfile(dst) and os.path.getsize(dst) == f.get("size"):
                    held += 1
                    continue
                os.makedirs(os.path.dirname(dst) or base, exist_ok=True)
                _safe_replace_hardlink(src, dst)
                n += 1
            except OSError:
                continue
        row["linked"] = n
        # ★ 体检永不下载：剩下没找到文件的缺口，一律设成「不下载」。
        # 不去碰真在下的种子（用户自己要的那些集）。
        if remain and (t.get("state") or "") not in DL_STATES:
            row["skipped"] = _skip_files(qb, h, remain)
        # 有空缺「本来就在位」时也要重校验：qB 的文件进度还是旧的（比如它把
        # 种子的内容路径指到过 temp_dl），不校验就永远显示没下完。
        sent = False
        if n or held:
            try:
                sent = request_recheck(qb, h, t.get("name") or "")
            except Exception:                      # noqa: BLE001
                pass
            with _lock:
                if sent:
                    _job["recheck"] += 1
                else:
                    _job["queued"] = int(_job.get("queued") or 0) + 1
        with _lock:
            _job["linked"] += n
            done += 1
            _job["done"] = done
        bits = []
        if n:
            bits.append(f"补链 {n} 个")
        elif held:
            bits.append("文件已在位，等重校验")
        if row["skipped"]:
            bits.append(f"缺 {row['skipped']} 个（已设为不下载）")
        if remain and not row["skipped"]:
            bits.append("盘上没有对应大小的文件，只能重下")
        if n or held:
            bits.append("已重校验" if sent else "重校验已排队（盘在忙）")
        row["note"] = "，".join(bits)
    with _lock:
        _job.update(phase="完成")
