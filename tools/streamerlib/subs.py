# -*- coding: utf-8 -*-
"""streamerlib.subs —— 字幕：抽取（文本/PGS）、切片缓存、预热、清理。

由 tools/streamer.py 拆出（P3）。只搬家，逻辑一字未改；
对外契约仍是 streamer 这个模块（薄壳 re-export）。
"""

import collections
import base64
import hashlib
import html
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import uuid
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from streamerlib.core import FFMPEG, PORT, SUBDIR, log
from streamerlib.probes import PROBES


SUB_SEG = float(os.environ.get("SUB_SEG") or 60)       # 段长（秒）


SUB_LEAD = float(os.environ.get("SUB_LEAD") or 5)      # 前后各多抽几秒，防段边界切句


SUB_FILL = (os.environ.get("SUB_FILL") or "1") != "0"  # 闲时把整集补完


SUBS_RUNNING = set()     # {(hash, idx, seg)} 正在抽


SUBS_LOCK = threading.RLock()


SUBS_QUEUE = []          # [(prio, seq, hash, idx, seg)]  prio 越小越先


_sub_seq = [0]


FILL = {"key": None, "next": 0, "nseg": 0, "at": 0.0}  # 最近打开那一集的补全进度


SEG_FAIL = {}            # {(hash, idx, seg): (连续失败次数, 最近一次的时间)}
# ★ 失败计数必须带时间窗（长期测试第 48 轮）：这些失败里有一大半是**瞬时**的
#   （盘读不到、文件正在跨卷搬、qB 正在 recheck 还没落盘）。没有窗口时，三次
#   瞬时失败就把这一段字幕永久钉成 500 —— 盘恢复了也不重试，只能重启进程，
#   而提示还写着「片源里的字幕块可能损坏」，把人引到完全错的方向。
SEG_FAIL_TTL = float(os.environ.get("SUB_FAIL_TTL") or 600)


def seg_fail_n(h, idx, k, now=None):
    """这一段「有效」的连续失败次数（超过 SEG_FAIL_TTL 的旧账不算）。"""
    v = SEG_FAIL.get((h, idx, k))
    if not v:
        return 0
    try:
        n, ts = v
    except (TypeError, ValueError):        # 兼容老格式（纯 int）
        return 0
    if (now or time.time()) - float(ts or 0) > SEG_FAIL_TTL:
        return 0
    return int(n or 0)


def sub_path(h, idx, n):
    """整片字幕。老缓存的布局，现在也当「这一轨已经全抽完」的标记用。"""
    return os.path.join(SUBDIR, "%s-%d-s%d.vtt" % (h[:16], idx, n))


def seg_path(h, idx, n, k):
    """第 k 段。文件名里的 c 是 chunk，别和轨号 n 混。"""
    return os.path.join(SUBDIR, "%s-%d-s%d-c%d.vtt" % (h[:16], idx, n, k))


BITMAP_SUBS = ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle",
               "dvb_teletext", "hdmv_text_subtitle")


def is_bitmap_sub(s):
    c = (s.get("codec") or "").lower()
    return c in BITMAP_SUBS or "pgs" in c


def sub_cached(h, idx, n):
    p = sub_path(h, idx, n)
    return os.path.isfile(p) and os.path.getsize(p) > 10


def seg_dir(h, idx, n, k):
    """位图轨第 k 段的 PNG 目录（一秒一张合成帧，md5 去重后只留变化帧）。"""
    return os.path.join(SUBDIR, "%s-%d-s%d-c%d.d" % (h[:16], idx, n, k))


def seg_json_path(h, idx, n, k):
    """位图轨第 k 段的事件清单：[[绝对秒, png 文件名|null], ...]。
    img=null 是清屏事件（这条字幕到此消失）；文件名是全片唯一的（含绝对秒）。"""
    return os.path.join(SUBDIR, "%s-%d-s%d-c%d.json" % (h[:16], idx, n, k))


def bmp_manifest(h, idx, n, k):
    """读位图段的清单，返回 {"v":2,"ev":[...]}；没抽过/坏文件/旧格式都返回 None。

    旧格式（v<2）是黑底无 alpha 的 PNG 缓存，贴上播放页就整屏糊黑 —— 当作不存在，
    连 PNG 目录一起清掉让分段重抽。"""
    jp = seg_json_path(h, idx, n, k)
    if not os.path.isfile(jp):
        return None
    try:
        with open(jp, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("v") == 2 and isinstance(d.get("ev"), list):
            return d
    except Exception:                                        # noqa: BLE110
        pass
    shutil.rmtree(seg_dir(h, idx, n, k), ignore_errors=True)
    try:
        os.remove(jp)
    except OSError:
        pass
    return None


def seg_cached(h, idx, n, k):
    if bmp_manifest(h, idx, n, k) is not None:           # 位图轨：新格式清单在就是完成
        return True
    p = seg_path(h, idx, n, k)
    return os.path.isfile(p) and os.path.getsize(p) > 10


def seg_range(k):
    """第 k 段的 (起点, 时长)。前后各多抽 SUB_LEAD 秒：`-ss` 正好落在段首时，
    那一刻正在显示的那条 cue 会被整个丢掉，接缝处就少一句。多抽的这几秒和相邻
    段重叠，前端按 (start,end,text) 去重。"""
    t0 = max(0.0, k * SUB_SEG - SUB_LEAD)
    return t0, (k + 1) * SUB_SEG + SUB_LEAD - t0


def read_part(p):
    """读正在写的 .part 并截到最后一整块 —— 半截的 cue 会解析出残缺时间轴。"""
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return ""
    cut = txt.rfind("\n\n")
    return txt[:cut + 2] if cut >= 0 else ""


def _sub_worker():
    while True:
        with SUBS_LOCK:
            job = None
            if SUBS_QUEUE:
                SUBS_QUEUE.sort(key=lambda j: (j[0], j[1]))   # 先 prio 后入队顺序
                job = SUBS_QUEUE.pop(0)
                SUBS_RUNNING.add((job[2], job[3], job[4]))
        if not job:
            if not _fill_step():                             # 队列空了才去补全
                time.sleep(1)
            continue
        try:
            _extract_seg(job[2], job[3], job[4])
        except Exception as exc:  # noqa: BLE001
            # ★ 这是**唯一**的字幕线程：一个段抽失败（ffmpeg 崩、磁盘满、
            #   字幕流损坏）如果让异常冒出去，整条线程就死了 —— 之后所有
            #   字幕请求都会一直排进队列却永远没人干，只能重启进程。
            print(f"[streamer] 字幕抽取失败 {job[4]}: {type(exc).__name__}: {exc}")
        finally:
            with SUBS_LOCK:
                SUBS_RUNNING.discard((job[2], job[3], job[4]))


def queue_seg(h, idx, k, prio=1):
    """排一个段。prio：0=用户正等着，1=预取相邻，2=开页预热，3=闲时补全。

    已缓存的段不再排（否则前端每秒重试会把同一段反复重抽）。"""
    if k < 0:
        return
    with SUBS_LOCK:
        key3 = (h, idx, k)
        if key3 in SUBS_RUNNING:
            return
        for i, j in enumerate(SUBS_QUEUE):
            if (j[2], j[3], j[4]) == key3:
                if prio < j[0]:                              # 有人更急，抬优先级
                    SUBS_QUEUE[i] = (prio, j[1], h, idx, k)
                return
        if len(SUBS_QUEUE) > 60:
            return
        _sub_seq[0] += 1
        SUBS_QUEUE.append((prio, _sub_seq[0], h, idx, k))


def _fill_step():
    """队列空的时候，接着把最近打开这一集的剩余段补完。

    补全不是必须的（拖到哪就抽哪），但整集补完只是一次顺序读，下一遍打开就完全
    无等待。两段之间至少隔 2 秒，别和正在播的那路抢盘。返回是否排上了活。"""
    if not SUB_FILL:
        return False
    with SUBS_LOCK:
        if not FILL["key"] or FILL["next"] >= FILL["nseg"]:
            FILL["key"] = None
            return False
        if time.time() - FILL["at"] < 2:
            return False
        k = FILL["next"]
        FILL["next"] = k + 1
        FILL["at"] = time.time()
        h, idx = FILL["key"]
    queue_seg(h, idx, k, prio=3)
    return True


def set_fill_target(h, idx):
    """把「闲时补全」的目标换成这一集。只记最近打开的一集 —— 同时开三集的话
    补全队列会互相打架，而用户真正在看的只有一路。"""
    info = PROBES.peek(h, idx) or {}
    dur = float(info.get("dur") or 0)
    if dur <= 0:
        try:
            dur = float(PROBES.get(h, idx).get("dur") or 0)   # 还没探过就现探一次
        except Exception:                                     # noqa: BLE001
            dur = 0
    with SUBS_LOCK:
        if dur <= 0:
            FILL.update({"key": None, "next": 0, "nseg": 0, "at": 0.0})
            return
        FILL.update({"key": (h, idx), "next": 1,
                     "nseg": int((dur + SUB_SEG - 1) // SUB_SEG), "at": 0.0})


WARMING = set()


WARM_DELAY = float(os.environ.get("SUB_WARM_DELAY") or 8)


def warm_subs(h, idx):
    """打开播放页就把第 0 段抽出来，并把「闲时补全」的目标设成本片。

    用户从头看的概率最大，所以先抽第 0 段（约 0.7 秒）；其余段由 worker 在没人
    要的时候按 1,2,3… 顺序补。抽取速度是播放速度的十几倍，追得上。

    延迟 SUB_WARM_DELAY 秒（默认 8）是为了让起播先拿到带宽；设成负数关闭预热。"""
    if WARM_DELAY < 0:
        return
    with SUBS_LOCK:
        k2 = (h, idx)
        if k2 in WARMING or any(r[0] == h and r[1] == idx for r in SUBS_RUNNING):
            return
        WARMING.add(k2)

    def run():
        time.sleep(WARM_DELAY)
        try:
            set_fill_target(h, idx)
            queue_seg(h, idx, 0, prio=2)
        finally:
            with SUBS_LOCK:
                WARMING.discard(k2)

    threading.Thread(target=run, daemon=True).start()


def _extract_seg(h, idx, k):
    """只抽第 k 段（约 SUB_SEG 秒），全部内嵌轨一起写，时间戳直接是整片绝对时间。

    `-output_ts_offset t0` 让 ffmpeg 把相对时间戳加回段起点，这样段文件可以直
    接读、直接拼，前端也不用记偏移。实测与整片抽取对齐 26/26（误差 < 20ms）。

    文本轨（subrip/ass…）写 WebVTT；位图轨（PGS 等）走 overlay 出 PNG + 事件清单，
    两条命令各自独立 —— 位图解不出来时不能把文本轨也连坐标成失败。"""
    info = PROBES.peek(h, idx) or {}
    subs = info.get("subs") or []
    if not subs:
        try:
            subs = PROBES.get(h, idx).get("subs") or []      # 还没探测过，现探一次
        except Exception as e:                               # noqa: BLE001
            log("字幕抽取：探测失败 %s/%d：%r" % (h[:8], idx, e))
            return
    todo = [s for s in subs
            if not sub_cached(h, idx, s["i"]) and not seg_cached(h, idx, s["i"], k)]
    if not todo:
        return

    txt = [s["i"] for s in todo if not is_bitmap_sub(s)]
    bmp = [s["i"] for s in todo if is_bitmap_sub(s)]
    t0, dur = seg_range(k)
    t1 = time.time()
    ok = 0
    if txt:
        ok += _extract_txt_tracks(h, idx, k, txt, t0, dur)
    if bmp:
        ok += _extract_bmp_tracks(h, idx, k, bmp, t0, dur,
                                  int(info.get("w") or 1920),
                                  int(info.get("h") or 1080))
    if ok:
        with SUBS_LOCK:
            SEG_FAIL.pop((h, idx, k), None)
        log("字幕段就绪 %s/%d 第%d段（%.0f~%.0fs）%d 条轨，用时 %.1fs"
            % (h[:8], idx, k, t0, t0 + dur, ok, time.time() - t1))
    else:
        # 一条轨都没落盘：片源里这块字幕坏了（或者格式根本抽不出来）。
        # 记次数，三次之后前端会收到 500 而不是无限重试一路 ffmpeg。
        with SUBS_LOCK:
            n_f = seg_fail_n(h, idx, k) + 1
            SEG_FAIL[(h, idx, k)] = (n_f, time.time())
        log("字幕段失败 %s/%d 第%d段（第 %d 次）" % (h[:8], idx, k, n_f))


def _extract_txt_tracks(h, idx, k, tracks, t0, dur):
    """文本轨：一条命令读一遍流，全部轨各写一份 WebVTT。"""
    url = "http://127.0.0.1:%d/s/%s/%d" % (PORT, h, idx)
    # -t 和 -output_ts_offset 都是 output 选项：必须跟在各自的 -map 后面，
    # 少写一个，那条轨就一直抽到片尾（整片 1.45GB 白读）。
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-ss", "%.3f" % t0, "-i", url]
    for n in tracks:
        args += ["-map", "0:s:%d" % n,
                 "-output_ts_offset", "%.3f" % t0,
                 "-t", "%.3f" % dur,
                 "-flush_packets", "1",     # 不留缓冲：冷盘上解到第 20 秒就能先显示
                 "-f", "webvtt", seg_path(h, idx, n, k) + ".part"]
    rc = 0
    try:
        rc = subprocess.run(args, timeout=1800).returncode
    except Exception as e:                                   # noqa: BLE001
        rc = -1
        log("字幕抽取失败 %s/%d 第%d段：%r" % (h[:8], idx, k, e))

    ok = 0
    for n in tracks:
        out = seg_path(h, idx, n, k)
        tmp = out + ".part"
        if not os.path.isfile(tmp):
            log("字幕抽取没有产出 %s/%d 第%d段 内嵌#%d" % (h[:8], idx, k, n))
            continue
        if rc != 0:
            # ★ ffmpeg 非 0 退出：最常见的原因是这一段落在**还没下载**的区域
            #   （/s/ 回 503，ffmpeg 从中途退出），此时 .part 里已经有前 20~30 秒
            #   的 cue（>10 字节）。旧代码不看 returncode 直接 os.replace 成正式
            #   文件、ok += 1、SEG_FAIL 清零 —— 这一段字幕就永久只剩开头一截，
            #   刷新页面也不会自愈（除非手工删 /tmp/subs）。
            try:
                os.remove(tmp)
            except OSError:
                pass
            log("字幕抽取中途失败 %s/%d 第%d段 内嵌#%d（rc=%s），丢弃半截结果等重试"
                % (h[:8], idx, k, n, rc))
            continue
        # rc==0：文件成立，哪怕只有一个 "WEBVTT" 头也是**合法的空段**
        # （片尾字幕早结束 / 长镜头无台词很常见）。以前用 getsize>10 判据把它
        # 当失败丢掉，同一段每次都要重解 3 遍，三次后前端直接 500。
        os.replace(tmp, out)
        ok += 1
    return ok


def _pgs_manifest(d):
    """把一段的 PNG 帧折叠成事件清单 [[绝对秒, 文件名|null], ...]。

    overlay 以 1fps 合成整片帧：字幕显示期间的相邻几秒是逐字节相同的 PNG，
    没字幕时是纯黑帧。md5 聚类后出现最多的那张就是「无字幕」基准 ——
    基准帧与重复帧的文件都删掉，只留每次变化的头一张。img=null 表示清屏。
    60 帧 60 秒折叠完通常只剩 20~30 个事件、十几个 PNG（共几百 KB）。"""
    frames = []
    for fn in os.listdir(d):
        m = re.match(r"^p(\d{5,})\.png$", fn)
        if not m:
            continue
        with open(os.path.join(d, fn), "rb") as f:
            dg = hashlib.md5(f.read()).hexdigest()
        frames.append((int(m.group(1)), dg, fn))
    frames.sort()
    if not frames:
        return []
    blank = collections.Counter(f[1] for f in frames).most_common(1)[0][0]
    evts, prev = [], None
    for t, dg, fn in frames:
        if dg == prev:
            try:                                             # 同一张图重复秒
                os.remove(os.path.join(d, fn))
            except OSError:
                pass
            continue
        prev = dg
        if dg == blank:                                      # 清屏：不留文件
            try:
                os.remove(os.path.join(d, fn))
            except OSError:
                pass
            evts.append([t, None])
        else:
            evts.append([t, fn])
    return evts


def _extract_bmp_tracks(h, idx, k, tracks, t0, dur, w, hgt):
    """位图轨：overlay 滤镜把字幕位图合成到**透明底**上，1fps 出带 alpha 的 PNG。

    底色必须是 `black@0`（全透明）而不是纯黑：PGS 调色板自带每色 alpha，overlay
    会原样保留 —— 出来的 PNG 只有字是不透明的，浏览器直接贴图就行。第一版用纯黑
    底 + 前端 `mix-blend-mode:screen` 融黑，结果真实浏览器里视频是独立合成层、
    混合不生效，字幕一出现整张 1080p 黑图盖住画面（黑屏）。透明底是根治。

    每条轨一个独立的 color 源 + overlay（filter_complex 里 [bN][0:s:N]），
    多输出和文本轨同规矩：`-output_ts_offset`/`-t`/`-vsync` 都要各写一遍。
    文件名就是时间戳（-frame_pts + 1fps + output_ts_offset → p00600.png=第600秒），
    manifest 的时间直接从文件名来，零换算。位图没法「边抽边给」（要全帧 md5
    聚类才知道哪些是空帧），所以清单在 ffmpeg 结束后一次性落盘。"""
    url = "http://127.0.0.1:%d/s/%s/%d" % (PORT, h, idx)
    fc = ";".join("color=c=black@0:s=%dx%d:r=1,format=rgba[bb%d];"
                  "[bb%d][0:s:%d]overlay=shortest=1,format=rgba[oo%d]"
                  % (w, hgt, j, j, n, j) for j, n in enumerate(tracks))
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-ss", "%.3f" % t0, "-i", url, "-filter_complex", fc]
    for j, n in enumerate(tracks):
        os.makedirs(seg_dir(h, idx, n, k), exist_ok=True)
        args += ["-map", "[oo%d]" % j,
                 "-output_ts_offset", "%.3f" % t0,
                 "-t", "%.3f" % dur,
                 "-vsync", "vfr", "-frame_pts", "1",
                 os.path.join(seg_dir(h, idx, n, k), "p%05d.png")]
    rc = 0
    try:
        rc = subprocess.run(args, timeout=1800).returncode
    except Exception as e:                                   # noqa: BLE001
        rc = -1
        log("位图字幕抽取失败 %s/%d 第%d段：%r" % (h[:8], idx, k, e))

    ok = 0
    for n in tracks:
        d = seg_dir(h, idx, n, k)
        jp = seg_json_path(h, idx, n, k)
        # ★ 一帧都没有 = ffmpeg 根本没跑起来（这段还在未下载区，/s/ 回 503）。
        #   旧代码照样调 _pgs_manifest(空目录) → []，写成 {"v":2,"ev":[]} →
        #   seg_cached 从此认为这一段已完成，前端永远拿到空数组：PGS 字幕在这
        #   一段**永久消失**，刷新页面也不自愈。没有帧就算失败，清掉目录等重试。
        pngs = ([x for x in os.listdir(d) if x.endswith(".png")]
                if os.path.isdir(d) else [])
        if rc != 0 or not pngs:
            shutil.rmtree(d, ignore_errors=True)
            log("位图字幕没有产出 %s/%d 第%d段 轨#%d（rc=%s，%d 帧），留待重试"
                % (h[:8], idx, k, n, rc, len(pngs)))
            continue
        try:
            evts = _pgs_manifest(d)
        except Exception as e:                               # noqa: BLE001
            log("位图字幕清单生成失败 %s/%d 第%d段 轨#%d：%r" % (h[:8], idx, k, n, e))
            continue
        try:
            with open(jp, "w", encoding="utf-8") as f:
                # v=2：带 alpha 的 PNG。旧版是黑底无透明（靠前端混合，真实浏览器黑屏），
                # bmp_manifest 读到旧格式会清掉重抽。
                json.dump({"v": 2, "ev": evts}, f, separators=(",", ":"))
        except OSError as e:
            log("位图字幕清单写入失败 %s：%r" % (jp, e))
            continue
        ok += 1
        log("位图字幕段就绪 %s/%d 第%d段 轨#%d：%d 个事件"
            % (h[:8], idx, k, n, len(evts)))
    return ok


_VTS = r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})"


_VTT_LINE = re.compile(r"^%s\s*-->\s*%s" % (_VTS, _VTS))


def _vsec(h, m, sec, ms):
    return int(h or 0) * 3600 + int(m) * 60 + int(sec) + int(ms) / 1000.0


def _vfmt(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    # 统一 hh:mm:ss：ffmpeg 给的常是 mm:ss，混着写虽然也合法，但有的播放器解析器
    # 对「59:50.000」这种卡在 59 分的边界值处理不一致，干脆一律补上小时位。
    return "%02d:%02d:%02d.%03d" % (h, m, sec, ms)


def shift_vtt(text, off):
    """把整张 VTT 的时间轴整体前移 off 秒，让字幕跟着带 ?t= 重起的视频流走。

    必须在服务端做：浏览器里 VTTCue.startTime/endTime 不接受负值，前端硬平移会
    先抛异常把 cue 卡在半截，结果拖到 700 秒时前面几百条全变成 [0,原end] 一起显示。
    早于起点的整块直接丢掉（不压成 [0,0]，那仍会被浏览器当成有效区间）。"""
    if off is None or off <= 0:
        return text
    out = []
    for block in re.split(r"\r?\n\s*\r?\n", text):
        if "-->" not in block:
            out.append(block)                      # WEBVTT 头 / NOTE / STYLE
            continue
        lines = block.splitlines()
        ti = next((i for i, l in enumerate(lines) if "-->" in l), -1)
        m = _VTT_LINE.match(lines[ti]) if ti >= 0 else None
        if not m:
            out.append(block)
            continue
        st = _vsec(*m.group(1, 2, 3, 4))
        en = _vsec(*m.group(5, 6, 7, 8))
        if en - off <= 0:
            continue                               # 整块都在起点之前
        lines[ti] = "%s --> %s" % (_vfmt(st - off), _vfmt(en - off))
        out.append("\n".join(lines))
    return "\n\n".join(out) + "\n"
