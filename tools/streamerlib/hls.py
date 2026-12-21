# -*- coding: utf-8 -*-
"""streamerlib.hls —— HLS：ffmpeg 起停、播放列表改写、分片判定、续播位置、播放会话 sid。

由 tools/streamer.py 拆出（P3）。只搬家，逻辑一字未改；
对外契约仍是 streamer 这个模块（薄壳 re-export）。
"""

import collections
import base64
import hashlib
import html
import http.cookiejar
import json
import math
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

from streamerlib.core import COPY_V, FFMPEG, PORT, SUBDIR, log
from streamerlib.sources import QB, SESSIONS, session
from streamerlib.probes import PROBES


# 清晰度档位。两个特殊值必须分清（用户 2026-11-18 提的「想原画转码」就是第二条）：
#   0  = 原画**直通**（copy）：能直通就直通，画质无损、起播最快，但浏览器解不了 HEVC 时放不了
#   -1 = 原画**转码**：不缩放（保持源分辨率），只把编码换成 H.264 —— 1080p 软转实测 1.3x 实时，
#        这是「画质想保住、浏览器又只认 H.264」时唯一正确的选择（以前只能退到 720p）
QUALITY = (("orig", 0), ("src", -1), ("1080", 1080), ("720", 720), ("480", 480))
SOURCE_TC = -1

# 码率上限（kbps）：只压清晰度不限码率的话，4K 片源转 720p 仍然可能跑不动 ——
# 软转的瓶颈是解码 + 编码，限码率能顺手把编码端从「清晰但跑不动」拉回实时。
QUALITY_MAXRATE = {0: (0, 0), 480: (1500, 3000), 720: (3000, 6000),
                   1080: (6000, 12000), 1440: (10000, 20000), 2160: (18000, 36000)}


def quality_of(v):
    """把 `?q=` 解析成目标高度（0 = 原画直通，-1 = 原画转码）。认不出来的一律当原画。

    ★ 这里绝不能抛异常：一个乱写的查询参数不该让整条播放挂掉。
    ★ -1 不是「没指定」：它明确要求「转码但不缩放」。别把它当非法值丢掉，否则
      用户选了「原画转码」却拿到 copy，放出来还是那个解不了的 HEVC。
    """
    s = str(v or "").strip().lower()
    if not s or s in ("orig", "original", "auto", "0", "off"):
        return 0
    if s in ("-1", "src", "source", "origtc", "orig-tc", "原画转码", "srctc"):
        return SOURCE_TC
    s = s.rstrip("p")
    try:
        n = int(s)
    except ValueError:
        return 0
    return n if n in (360, 480, 720, 1080, 1440, 2160) else 0


def audio_of(v):
    """把 `?a=` 解析成音轨序号（None = 交给 pick_audio 选默认轨）。

    ★ 负数必须夹到 0：`-map 0:a:-1` 会让 ffmpeg 当场报参数错退出，用户看到的是
      「取 playlist 等 20 秒然后 503」，像是「这一集没下完」，实际是这个参数。
      认不出来的值当「没指定」，行为与不传一致。
    """
    if v in (None, ""):
        return None
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return max(0, n)


def is_10bit_pix(pix):
    s = str(pix or "").lower()
    return any(x in s for x in ("p010", "10le", "10be", "12le", "12be"))


def can_vcopy(vc, pix):
    """这个视频轨能否浏览器零转码直通（不含浏览器能力差异，只排除所有浏览器都解不了的）。"""
    v = (vc or "").lower()
    if v not in COPY_V:
        return False
    # 10bit H.264（番剧常见 yuv420p10le）没有任何主流浏览器能解，直通必然「有声音黑屏」
    if v == "h264" and is_10bit_pix(pix):
        return False
    return True


def enc_args(info, vcopy, fmt="mp4", quality=0):
    """返回视频/音频编码参数。fmt 只影响 codec tag（mp4 / fmp4 要 hvc1）。"""
    args = []
    if vcopy and not quality:
        args += ["-c:v", "copy"]
        # Safari / Chrome / QuickTime 只认 hvc1，ffmpeg 默认给 hev1 —— 同一份 HEVC，
        # tag 不对就是「有声音黑屏」或格式不支持。mpegts 没有 tag 概念，给了会报错。
        if fmt in ("mp4", "fmp4") and (info.get("v") or "").lower() == "hevc":
            args += ["-tag:v", "hvc1"]
    else:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                 "-profile:v", "high", "-level:v", "4.1",
                 "-pix_fmt", "yuv420p"]
        src_h = int(info.get("h") or 0)
        if int(quality or 0) == SOURCE_TC:
            # 原画转码：只换编码、不缩放，也不限码率（限了就成了「有损降质」，
            # 而用户选这一档的动机恰恰是要画质）。实测 1080p 软转 1.3x 实时。
            target = 0
        else:
            # 用户没点清晰度时维持老行为：4K 软转压到 1080p 才可能实时
            target = int(quality or 0) or (1080 if src_h > 1080 else 0)
        if target and (not src_h or target < src_h):
            args += ["-vf", "scale=-2:%d" % target]
        mr, bf = QUALITY_MAXRATE.get(target or 0, (0, 0))
        if mr:
            args += ["-maxrate", "%dk" % mr, "-bufsize", "%dk" % bf]
    # 音频统一转 AAC 立体声：AC3 / DTS / pcm_bluray / TrueHD 浏览器全都不认，
    # 这正是「有画面没声音」的唯一原因。
    args += ["-c:a", "aac", "-ac", "2", "-b:a", "192k"]
    return args


def src_url(h, idx, t):
    """ffmpeg 的输入地址：已下完读本地路径，否则读 /s/（会等分片）。
    本地路径可自由 seek，绕开 mpegts demuxer「必须 seek 到文件尾」那套陷阱。"""
    url = "http://127.0.0.1:%d/s/%s/%d" % (PORT, h, idx)
    try:
        if (t or {}).get("progress", 0) >= 0.999:
            p = (SESSIONS.get((h, idx)) or session(h, idx)).path
            if p and os.access(p, os.R_OK):
                return p
    except Exception as e:                                  # noqa: BLE001
        log("取本地路径失败 %s/%d：%r" % (h[:8], idx, e))
    return url


HLS_DIR = os.path.join(tempfile.gettempdir(), "hls")


HLS_LOCK = threading.RLock()


HLS_SESS = {}          # key -> {"proc":Popen, "dir":str, "at":last_touch,


HLS_IDLE = float(os.environ.get("HLS_IDLE") or 240)   # 这么久没人取分片就回收

# 同时在跑的 HLS 流上限。「一个 (hash, idx) 只留一条」不等于总量可控：十几条不同的
# 剧集各开一条，就是十几个 ffmpeg 抢同一块 USB 盘的随机读（盘队列深度 1~2），
# 机器直接卡死。超了淘汰最久没人取分片的那条。
try:
    HLS_MAX = max(1, int(os.environ.get("STREAM_HLS_MAX") or "8"))
    HLS_PER_EP = max(1, int(os.environ.get("STREAM_HLS_PER_EP") or "2"))
    # 活跃的 HLS 客户端每 2 秒就会取一次分片；超过 20 秒没人取说明观众已切集或关页，
    # 无需死等 90 秒导致同一用户切集/拖动时把自己锁死在上限外。
    HLS_EVICT_IDLE = max(10, int(os.environ.get("STREAM_HLS_EVICT_IDLE") or "20"))
except ValueError:
    HLS_MAX = 8


HLS_POS = {}


HLS_POS_MAX = 64       # 只留最近这些集，别让字典无限涨


HLS_KEY = 0


# ---- 续播记忆（P4）：跨浏览器、跨设备、跨重启记住「这一集看到哪了」 ----------
# 为什么不用 HLS_POS：那是「这条 ffmpeg 会话的起点」，会话一回收就没了，而且只活在
# 内存里。用户关掉页面、第二天换手机打开，需要的是「上次看到 12:34」这种长期记忆。
RESUME_FILE = os.path.join(SUBDIR, "resume.json")

RESUME = {}                    # "hash:idx" -> {"t":秒, "dur":秒, "ts":写入时间}

RESUME_LOCK = threading.Lock()

RESUME_MAX = 2000              # 条目上限，超了按 ts 淘汰最旧的

RESUME_MIN = 15.0              # 小于这么多秒不值得记（片头广告还没放完就关掉）
RESUME_MAX_T = 24 * 3600.0     # 单集不可能有 24 小时：比这还大只可能是脏数据

_RESUME_LAST = {"w": 0.0}      # 落盘节流：最多 5 秒写一次盘


def _resume_key(h, idx):
    return "%s:%d" % (h, int(idx))


def resume_load():
    """启动时把续播表读回来。读坏了就空表 —— 播放位置丢了不算事故。"""
    try:
        with open(RESUME_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            RESUME.clear()
            for k, v in raw.items():
                if not isinstance(v, dict) or not isinstance(v.get("t"), (int, float)):
                    continue
                try:
                    t = float(v["t"])
                    dur = float(v.get("dur") or 0)
                except (TypeError, ValueError):
                    continue
                # 手改过 / 老版本写坏的 NaN 一律丢掉，否则整张表跟着一起废
                if not math.isfinite(t) or not math.isfinite(dur):
                    continue
                RESUME[k] = {"t": t, "dur": dur, "ts": float(v.get("ts") or 0)}
        log("续播记忆加载 %d 条" % len(RESUME))
    except FileNotFoundError:
        pass
    except Exception as e:                                  # noqa: BLE001
        log("续播记忆读取失败（按空表处理）：%r" % (e,))


def resume_save(force=False):
    now = time.time()
    if not force and now - _RESUME_LAST["w"] < 5:
        return
    _RESUME_LAST["w"] = now
    with RESUME_LOCK:
        if len(RESUME) > RESUME_MAX:
            for k, _v in sorted(RESUME.items(), key=lambda kv: kv[1].get("ts") or 0
                                )[:len(RESUME) - RESUME_MAX // 2]:
                RESUME.pop(k, None)
        # allow_nan=False：宁可少存一条，也不能写出 NaN 让下次整份读不出来
        try:
            snap = json.dumps(RESUME, ensure_ascii=False, allow_nan=False)
        except ValueError:
            for k in [k for k, v in RESUME.items()
                      if not math.isfinite(float(v.get("t") or 0))]:
                RESUME.pop(k, None)
            snap = json.dumps(RESUME, ensure_ascii=False, allow_nan=False)
    try:
        os.makedirs(SUBDIR, exist_ok=True)
        tmp = RESUME_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(snap)
        os.replace(tmp, RESUME_FILE)
    except Exception as e:                                  # noqa: BLE001
        log("续播记忆写入失败：%r" % (e,))


def resume_set(h, idx, t, dur=0.0):
    """记一次播放位置。返回真正落下的值（没落下就是 0.0）。"""
    try:
        t = float(t or 0)
        dur = float(dur or 0)
    except (TypeError, ValueError):
        return 0.0
    # ★ NaN / Infinity 不是位置：json.dumps 会把它们写成 NaN / Infinity 字面量，
    #   那不是合法 JSON —— 这张表在下次启动时整份都读不出来，等于把所有人的
    #   进度清空。所以进门就挡掉。
    if not math.isfinite(t) or not math.isfinite(dur):
        return 0.0
    if t < 0:
        t = 0.0
    # 位置比视频本身还长 = 脏数据，不能存。以前只在 dur>0 时判，于是
    # `{"t": 1e308}`（不带 dur）会原样写进 resume.json，下次续播拿它去 seek，
    # 播放器直接卡死在一个不存在的秒数上。
    limit = (dur - 3) if dur > 0 else RESUME_MAX_T
    if t > limit:
        t = 0.0
    k = _resume_key(h, idx)
    with RESUME_LOCK:
        if t < RESUME_MIN:
            RESUME.pop(k, None)      # 片头就关掉不该留痕
            t = 0.0                  # 没落下就老实回 0，别让调用方以为记住了
        else:
            RESUME[k] = {"t": round(t, 1), "dur": round(dur, 1), "ts": time.time()}
    resume_save()
    return t


def resume_get(h, idx):
    with RESUME_LOCK:
        rec = RESUME.get(_resume_key(h, idx))
        return dict(rec) if rec else None


def resume_all():
    with RESUME_LOCK:
        return [dict(v, hash=k.split(":")[0], idx=int(k.split(":")[1]))
                for k, v in RESUME.items()]


B_MAX = int(os.environ.get("STREAM_MAX_PROCS") or 4)


B_LIVE = {"n": 0}


B_LOCK = threading.Lock()


def hls_ffmpeg_args(src, outdir, info, vcopy, force_keyframe=False, start=0.0,
                    aai=None, quality=0, use_fmp4=False):
    """HLS 分片命令。抽成纯函数是为了能直接跑测试（不依赖 qB）。

    ★ iOS Safari 规范：HEVC 绝不能装进 MPEG-TS（.ts），装进去 iOS 只放声音、画面全黑！
      HEVC 零转码直通走 HLS 必须用 fMP4（init.mp4 + seg%05d.m4s + -tag:v hvc1）。
    """
    aai = audio_of(info.get("aai") or 0) if aai is None else audio_of(aai)
    if aai is None:
        aai = 0
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if start and start > 0:
        # 输入侧 seek：先跳到关键帧再解，比输出侧 -ss 快一个数量级，
        # 和 /b/ 通道的语义完全一致（拖动就是「从 t 重起一条新流」）。
        args += ["-ss", "%.3f" % start]
    args += ["-i", src, "-map", "0:v:0", "-map", "0:a:%d?" % aai]
    args += enc_args(info, vcopy, "fmp4" if use_fmp4 else "mpegts", quality=quality)
    if force_keyframe:
        # 转码时把关键帧钉成 2 秒一个：否则分片跟着源 GOP 走（常见 5~10 秒），
        # iOS 起播要等一整个分片落盘，拖动一次等十秒，体感就是「卡死」。
        args += ["-force_key_frames", "expr:gte(t,n_forced*2)", "-sc_threshold", "0"]
    args += ["-f", "hls", "-hls_time", "2", "-hls_playlist_type", "event",
             "-hls_list_size", "0",
             "-hls_flags", "independent_segments+temp_file+split_by_time"]
    if use_fmp4:
        args += ["-hls_segment_type", "fmp4",
                 "-hls_fmp4_init_filename", "init.mp4",
                 "-hls_segment_filename", os.path.join(outdir, "seg%05d.m4s")]
    else:
        args += ["-hls_segment_filename", os.path.join(outdir, "seg%05d.ts")]
    args += ["-start_number", "0", os.path.join(outdir, "index.m3u8")]
    return args


def _hls_kill(key):
    s = HLS_SESS.pop(key, None)
    if not s:
        return
    # ★ 先 poll 再 kill：ffmpeg 自己退出（参数错、解码错）之后再 kill() 会抛
    #   ProcessLookupError，被 except 吞掉的同时连 wait() 也跳过了 —— 那个进程
    #   就永远以僵尸态挂在容器里（ps 里显示成 [ffmpeg]）。所以 wait 必须无条件走。
    try:
        if s["proc"].poll() is None:
            s["proc"].kill()
        s["proc"].wait(timeout=3)
    except Exception:                                       # noqa: BLE001
        pass
    shutil.rmtree(s["dir"], ignore_errors=True)


def _hls_pref(h, idx):
    return "%s_%d_" % (h[:12], idx)


def hls_start(h, idx, start, tc, orig=None, aai=None, quality=0):
    """建（或复用）一条 HLS 会话，返回会话目录；**返回 None 表示被容量上限拒绝**。

    `orig` 是播放器 URL 里那个原始的 ?t=（用于识别「这是同一段播放的续播」），
    不传就等于 start —— 拖动/换集本来就是新的一条。
    `aai` / `quality` 是这次播放要的音轨序号（0 起）与清晰度（0 = 原画）；
    ★ 同一集只留一条 ffmpeg，所以**换音轨/换清晰度 = 杀掉重起**（会话 key 里不含
      这两个参数，否则会同时存在两条抢同一块 USB 盘）。
    """
    quality = int(quality or 0)
    key = "%s_%d_%d_%d" % (h[:12], idx, int(start), 1 if tc else 0)
    with HLS_LOCK:
        s = HLS_SESS.get(key)
        if s and s["proc"].poll() is None:
            same = int(s.get("q") or 0) == quality and \
                   (aai is None or int(s.get("aai") or 0) == int(aai))
            if same:
                s["at"] = time.time()
                return s["dir"]
            log("HLS %s/%d 换轨/换清晰度（音轨 %s→%s，清晰度 %s→%s），重起这条流"
                % (h[:8], idx, s.get("aai"), aai, s.get("q"), quality))
            _hls_kill(key)
        elif s:
            _hls_kill(key)
        # 同一集最多留 HLS_PER_EP 条：**不能无条件全杀** —— 那会让「两台设备
        # 看同一集」「同一台设备拖了进度再开一次」互相踢，两边每取一次 playlist
        # 就重起一次 ffmpeg（实测每次白等 0.4~0.9 秒，画面上一直在黑屏）。
        sib = sorted([x for x in HLS_SESS if x.startswith(_hls_pref(h, idx))],
                     key=lambda x: HLS_SESS[x]["at"])
        for k in sib[:max(0, len(sib) - HLS_PER_EP + 1)]:
            log("同一集已经有 %d 条流了（上限 %d），先回收最久没动的 %s"
                % (len(sib), HLS_PER_EP, k))
            _hls_kill(k)
        # 全站上限：先优先清理「ffmpeg 已转完退出且超过 10 秒没人取分片」的已完成会话
        # （不再占 CPU/磁盘，没理由占着并发槽位把刚切集的用户挡在门外），再按 HLS_EVICT_IDLE 淘汰。
        if len(HLS_SESS) >= HLS_MAX:
            now = time.time()
            need = len(HLS_SESS) - HLS_MAX + 1
            done_idle = sorted(
                [k for k in HLS_SESS
                 if HLS_SESS[k]["proc"].poll() is not None
                 and now - float(HLS_SESS[k].get("at") or 0) >= 10],
                key=lambda x: HLS_SESS[x]["at"],
            )
            for k in done_idle[:need]:
                log("HLS 流到上限 %d，优先回收已转完且空闲 %ds 的 %s"
                    % (HLS_MAX, int(now - float(HLS_SESS[k].get("at") or 0)), k))
                _hls_kill(k)
        if len(HLS_SESS) >= HLS_MAX:
            need = len(HLS_SESS) - HLS_MAX + 1
            now = time.time()
            idle = sorted([k for k in HLS_SESS
                           if now - float(HLS_SESS[k].get("at") or 0) >= HLS_EVICT_IDLE],
                          key=lambda x: HLS_SESS[x]["at"])
            if len(idle) < need:
                log("HLS 流到上限 %d，但 %d 条都在活动（最近 %d 秒内取过分片），"
                    "拒绝新的这一条（返回 None）"
                    % (HLS_MAX, len(HLS_SESS), HLS_EVICT_IDLE))
                return None
            for k in idle[:need]:
                log("HLS 流到上限 %d，回收已经 %d 秒没人取分片的 %s"
                    % (HLS_MAX, int(now - float(HLS_SESS[k].get("at") or 0)), k))
                _hls_kill(k)
        d = os.path.join(HLS_DIR, key)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)
        # ★ 起播最多等 3.5 秒拿真实编码（命中缓存 0ms），避免冷启动盲目 copy 漏加 hvc1 或误 copy 10bit H.264
        info = PROBES.get_wait(h, idx, 3.5)
        unknown = info is None
        if unknown:
            info = {"ok": False, "unknown": True}
        want_aai = int(info.get("aai") or 0) if aai is None else int(aai)
        auds = info.get("auds") or []
        if want_aai < 0 or (auds and want_aai >= len(auds)):
            log("HLS %s/%d 音轨序号 %d 越界（共 %d 条），改用默认音轨"
                % (h[:8], idx, want_aai, len(auds)))
            want_aai = int(info.get("aai") or 0)
        vc = (info.get("v") or "").lower()
        pix = (info.get("pix") or "").lower()
        # 选了清晰度或遇到 10bit H.264 就必须转码；copy 模式下 HEVC/AV1 在 iOS HLS 必须走 fMP4 分片，
        # 绝不能装进 .ts（Apple 规范禁止 HEVC 进 MPEG-TS → 否则必然有声音黑屏！）
        vcopy = (can_vcopy(vc, pix) or unknown) and not tc and not quality
        use_fmp4 = bool(vcopy and vc in ("hevc", "av1"))
        cmd = hls_ffmpeg_args(src_url(h, idx, QB.torrent(h)), d, info, vcopy,
                              force_keyframe=not vcopy, start=start,
                              aai=want_aai, quality=quality, use_fmp4=use_fmp4)
        log("HLS %s/%d 起点 %.1fs 视频=%s(%s) 音频=%s(第%d轨) 清晰度=%s 封装=%s → %s"
            % (h[:8], idx, start, vc or "?", pix or "?",
               info.get("a") or "?", want_aai + 1,
               "原画转码" if quality == SOURCE_TC else (quality or "原画"),
               "fmp4" if use_fmp4 else "ts",
               "copy" if vcopy else "x264"))
        # ★ stderr 落盘到会话目录（会话回收时一起清掉）：以前是 DEVNULL，
        #   于是「起不来」只能靠超时猜原因。有了日志就能区分
        #   「MP4 索引还在文件尾部、没下到」和「文件压根没下」。
        _elog = open(os.path.join(d, "ffmpeg.log"), "wb")
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=_elog)
        finally:
            _elog.close()          # 子进程已 dup 走，父进程不用留着
        HLS_SESS[key] = {"proc": p, "dir": d, "at": time.time(),
                         "start": float(start), "tc": bool(tc),
                         "aai": want_aai, "q": quality}
        hls_pos_set(h, idx, start, tc, orig if orig is not None else start)
        return d


def hls_pos_set(h, idx, pos, tc, orig):
    """记下「这一集最后播到哪」。会话被回收后靠它接着转。"""
    with HLS_LOCK:
        HLS_POS[(h, idx)] = {"orig": float(orig), "pos": float(pos),
                             "tc": bool(tc), "at": time.time()}
        if len(HLS_POS) > HLS_POS_MAX:
            for k in sorted(HLS_POS, key=lambda x: HLS_POS[x]["at"])[:len(HLS_POS) - HLS_POS_MAX]:
                HLS_POS.pop(k, None)


def hls_pos_get(h, idx):
    with HLS_LOCK:
        rec = HLS_POS.get((h, idx))
        return dict(rec) if rec else None


def hls_pos_touch(h, idx, pos):
    """分片被取走时更新播放位置（pos = 会话起点 + 这一段在会话内的偏移）。"""
    with HLS_LOCK:
        rec = HLS_POS.get((h, idx))
        if not rec:
            return
        rec["pos"] = max(rec.get("pos") or 0.0, float(pos))
        rec["at"] = time.time()


def hls_resume_pos(h, idx, url_start):
    """播放器拿着「最初那个 ?t=」重新请求 playlist 时，该从哪里续。

    返回 None = 按 URL 里的 t 正常处理（用户确实在拖动/换起点）；
    返回秒数 = 这是同一段播放的续播，从上次播到的位置接着转。
    """
    rec = hls_pos_get(h, idx)
    if not rec:
        return None
    if abs(url_start - rec.get("orig", 0.0)) > 1.5:
        return None                    # 用户拖到了别处 —— 那是新的起点
    if rec.get("pos", 0.0) <= url_start + 5:
        return None                    # 没往前进，不用续
    return rec["pos"]


def seg_offset(d, k):
    """第 k 个分片在会话内的起点（秒）：按 playlist 的 EXTINF 累加。

    ★ 不能用 k*2 估：拷贝模式的分片跟着源 GOP 走（常见 6~13 秒），
      按 2 秒算会把「暂停后的续播位置」估到前面去，等于又跳了一次。
    """
    off = 0.0
    i = 0
    try:
        with open(os.path.join(d, "index.m3u8"), encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.startswith("#EXTINF:"):
                    continue
                if i >= k:
                    break
                try:
                    off += float(line[8:].split(",")[0])
                except (ValueError, IndexError):
                    pass
                i += 1
    except OSError:
        return None
    return off


def rewrite_playlist(body, h, idx, base=None):
    """把 playlist 里的裸分片名（seg00000.ts / seg00000.m4s / init.mp4）改成带会话路径的绝对地址。"""
    if base is None:
        base = "/hls/%s/%d" % (h, idx)
    body = re.sub(r'(#EXT-X-MAP:URI=")(init\.mp4)(")', r"\1" + base + r"/\2\3", body)
    return re.sub(r"^(seg\d+\.(?:ts|m4s))$", base + "/\\1", body, flags=re.M)


def seg_verdict(playlist, name):
    """分片请求该怎么回：'ok' 盘上就有 / 'soon' 转码还没跟上 / 'gone' 名字不对。"""
    if name == "init.mp4":
        return "ok" if "init.mp4" in (playlist or "") else "soon"
    segs = [int(x) for x in re.findall(r"seg(\d+)\.(?:ts|m4s)", playlist or "")]
    if not segs:
        return "soon"                     # 第一段都还没吐出来：等
    if re.search(r"(?<![\d])%s(?![\d])" % re.escape(name), playlist or ""):
        return "ok"                       # playlist 里就是这个名字，只是还没落完
    try:
        want = int(re.sub(r"^seg|\.(?:ts|m4s)$", "", name) or 0)
    except ValueError:
        return "gone"
    if want > max(segs) + 50:
        return "gone"     # 领先 50 段以上不可能是「转码还没跟上」，是有人在乱猜
    return "gone" if want <= max(segs) else "soon"


def _hls_sess(h, idx):
    """当前这一集最新活着的会话（dict），没有则 None（拖动进度条新开会话时优先命中最新会话）。"""
    pre = _hls_pref(h, idx)
    with HLS_LOCK:
        best = None
        for k, s in HLS_SESS.items():
            if k.startswith(pre):
                if best is None or float(s.get("at") or 0.0) >= float(best.get("at") or 0.0):
                    best = s
        if best is not None:
            best["at"] = time.time()
            return best
    return None


def _hls_cur(h, idx):
    """当前这一集活着的会话目录（分片请求靠它找文件）。"""
    s = _hls_sess(h, idx)
    return s["dir"] if s else None


SIDS = {}                       # sid -> dict


SID_LOCK = threading.Lock()


SID_TTL = float(os.environ.get("SESSION_TTL") or 7200)    # 这么久没动静就回收


SID_MAX = int(os.environ.get("SESSION_MAX") or 64)        # 上限，防 sid 被刷爆


def new_sid():
    return uuid.uuid4().hex[:16]


def sid_create(h, idx, mode="hls", start=0.0, tc=False, client="", ua="",
               aai=None, quality=None):
    """开一条会话。同一个 (h, idx, mode) 复用同一条 —— 刷新页面不该多出一条。

    `aai` / `quality` 记在会话上：换音轨、换清晰度是在**同一条会话**里换轨重起，
    不是另开一条（另开会让前端拿到新的 sid，书签/续播全乱）。
    """
    now = time.time()
    with SID_LOCK:
        for s in SIDS.values():
            if (s["hash"], s["idx"], s["mode"]) == (h, idx, mode) and \
                    now - s["touched"] < 600:
                s["touched"] = now
                s["client"] = client or s["client"]
                if aai is not None:
                    s["aai"] = int(aai)          # 换轨就更新会话，不换 sid
                if quality is not None:
                    s["q"] = int(quality)        # 支持从 720p 切回原画(0)
                return dict(s)
        # 先清过期的，再防上限
        for k in [k for k, v in SIDS.items() if now - v["touched"] > SID_TTL]:
            SIDS.pop(k, None)
        if len(SIDS) >= SID_MAX:
            oldest = min(SIDS.items(), key=lambda kv: kv[1]["touched"])[0]
            SIDS.pop(oldest, None)
        sid = new_sid()
        while sid in SIDS:
            sid = new_sid()
        SIDS[sid] = {
            "sid": sid, "hash": h, "idx": idx, "mode": mode,
            "start": max(0.0, float(start or 0.0)), "tc": bool(tc),
            "created": now, "touched": now, "client": client, "ua": ua,
            "reqs": 0,
            # 音轨：None = 交给 pick_audio 自动选（默认轨/中文优先）
            "aai": (int(aai) if aai is not None else None),
            "q": int(quality or 0),
        }
        return dict(SIDS[sid])


def sid_touch(sid, n=1):
    with SID_LOCK:
        s = SIDS.get(sid)
        if not s:
            return None
        s["touched"] = time.time()
        s["reqs"] += n
        return dict(s)


def sid_drop(sid):
    with SID_LOCK:
        return SIDS.pop(sid, None)


def sid_gc():
    now = time.time()
    with SID_LOCK:
        dead = [k for k, v in SIDS.items() if now - v["touched"] > SID_TTL]
        for k in dead:
            SIDS.pop(k, None)
    return len(dead)


def sid_list():
    now = time.time()
    with SID_LOCK:
        items = sorted(SIDS.values(), key=lambda s: -s["touched"])
    return [{
        "sid": s["sid"], "hash": s["hash"], "index": s["idx"], "mode": s["mode"],
        "start": round(s["start"], 1), "reqs": s["reqs"], "client": s["client"],
        "age_sec": int(now - s["created"]), "idle_sec": int(now - s["touched"]),
        "hls": "/sv/%s/index.m3u8" % s["sid"], "remux": "/sv/%s/b" % s["sid"],
    } for s in items]


def sid_urls(sid):
    return {
        "sid": sid,
        "hls": "/sv/%s/index.m3u8" % sid,
        "remux": "/sv/%s/b" % sid,
        "seg": "/sv/%s/seg00000.ts" % sid,
        "sub": "/sv/%s/sub/<key>" % sid,
    }


def hls_sweep_dirs(max_age=0.0, now=None):
    """删掉**没有活会话对应**的分片目录（重启/崩溃残留）。

    ★ 2026-11-20（第二十四轮）：`hls_gc()` 原来只遍历 `HLS_SESS` ——
      进程重启（或 ffmpeg 起手就崩）之后，`/tmp/hls/<key>` 没有任何会话认领，
      于是**永远留在那儿**。一集 1080p 转码的中间分片几百 MB，几次重启就能把
      Docker 的 overlay 临时层写满 —— 盘满会连带打死整个 Docker（GC 那段注释
      自己写着这句话，但只防住了「活会话空闲」这一半）。

    `max_age` 是「目录 mtime 至少这么旧」才删；启动时传 0（那时本来就没有活会话）。
    """
    now = time.time() if now is None else now
    live = set(HLS_SESS)
    removed, freed = 0, 0
    try:
        names = os.listdir(HLS_DIR)
    except OSError:
        return {"removed": 0, "freed": 0}
    for n in names:
        if n in live:
            continue
        d = os.path.join(HLS_DIR, n)
        try:
            stt = os.stat(d)
        except OSError:
            continue
        if not os.path.isdir(d):
            continue
        if now - stt.st_mtime < max_age:
            continue
        try:
            size = sum(e.stat().st_size for e in os.scandir(d) if e.is_file())
        except OSError:
            size = 0
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
        freed += size
    if removed:
        log("清掉 %d 份没人认领的分片目录（%.1f MB）" % (removed, freed / 1048576.0))
    return {"removed": removed, "freed": freed}


def hls_gc():
    now = time.time()
    for k in list(HLS_SESS):
        s = HLS_SESS.get(k)
        if s and now - s["at"] > HLS_IDLE:
            log("HLS 回收 %s（空闲 %.0fs）" % (k, now - s["at"]))
            _hls_kill(k)
    hls_sweep_dirs(max_age=HLS_IDLE, now=now)


def hls_gc_loop():
    # 分片落在容器临时层（overlay，不碰 USB 盘），一集 1.5G 也就几百 MB 分片，
    # 但没人回收的话几集下来会把 Docker 虚拟盘写满 —— 盘满会连带打死整个 Docker。
    while True:
        time.sleep(20)
        try:
            with HLS_LOCK:
                hls_gc()
            sid_gc()          # 会话过期回收（SID_TTL，默认 2 小时）
        except Exception as e:                              # noqa: BLE001
            log("HLS 回收出错：%r" % (e,))
