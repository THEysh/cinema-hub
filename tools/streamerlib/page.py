# -*- coding: utf-8 -*-
"""streamerlib.page —— 页面：播放页、列表页（内联静态资源）。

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

from streamerlib.core import (
    CODE_VER, CSS, FAVICON, JS_CAPS, JS_LIST, JS_PLAY, MEDIA_EXT, _esc, human, log,
)
from streamerlib.sources import QB, SESSIONS, head_contiguous, session
from streamerlib.probes import PROBES
from streamerlib.subs import SUB_LEAD, SUB_SEG, warm_subs


def index_page():
    return ("<!doctype html><meta charset=utf-8><title>边下边播</title>"
            "<link rel=icon type=image/svg+xml href='%s'>"
            "<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
            "<style>%s</style>"
            "<header class=topbar>"
            "<a class=brand href='/stream/'><div class=brand-ic>▶</div>"
            "<div><span class=brand-t>边下边播</span><span class=brand-s>Cinema Stream · 实时硬解与自动转码</span></div></a>"
            "<div class=top-act><span class=meta id=tcnt></span>"
            "<a class=btn href='/'>← 返回 cinema-hub</a></div>"
            "</header>"
            "<main class=wrap>"
            "<p class=sub>直连 qB 下载与锚点目录，按分片实时流式播放；遇到浏览器无法硬解的视频将自动切换 H.264 转码防止黑屏。</p>"
            "<div class=card id=caps style='padding:10px 14px'><span class=meta>检测浏览器解码能力…</span></div>"
            "<div class=toolbar>"
            "<div class=tabs>"
            "<button type=button class='tab on' data-f=all>全部</button>"
            "<button type=button class=tab data-f=dl>下载中</button>"
            "<button type=button class=tab data-f=done>已完成</button>"
            "</div>"
            "<input class=qinp id=q type=search placeholder='筛选任务名称或路径…'>"
            "</div>"
            "<div id=list></div>"
            "</main>"
            "<script>%s</script>" % (FAVICON, CSS, JS_LIST))


def play_page(h, idx, ua=""):
    # ★ 种子不存在时 QB.files 会抛 HTTPError(404)，一路冒到路由层就变成
    #   「500 内部错误：<HTTPError 404: 'Not Found'>」—— 和 /s/ /hls/ 的
    #   「404 qB 里没有这个种子」完全不一致，还把内部异常原文吐给了浏览器。
    #   这里先问一句，没有就抛 LookupError，由路由层统一回 404。
    if not QB.torrent(h):
        raise LookupError("qB 里没有这个种子")
    files = QB.files(h)

    # 传进来的 idx 未必是媒体文件：BDMV 包的 0 号是 index.bdmv/.mpls，有的大包 0 号
    # 是 .nfo/封面。这类文件 ffmpeg 一个包都吐不出来，页面看起来就是「点了播放没反应」。
    # 这里直接跳到第一个真正可播的文件上。
    def is_media(x):
        return (os.path.splitext(x["name"])[1].lower() in MEDIA_EXT
                and int(x.get("size") or 0) > 0)

    if files and (idx >= len(files) or not is_media(files[idx])):
        cand = sorted([x for x in files if is_media(x)], key=lambda y: y["name"])
        if cand:
            # 挑一个「最可能放得出来」的：先看已下完的，同样条件下先看体积大的。
            # 以前直接取按名字排序的第一个 —— 合集包里那往往是 5MB 的 sample，
            # 或者根本没勾选下载的某一集，点进去必然「无法播放」。
            def rank(x):
                try:
                    prog = float(x.get("progress") or 0)
                except (TypeError, ValueError):
                    prog = 0.0
                return (0 if prog >= 0.999 else 1, -int(x.get("size") or 0))
            best = sorted(cand, key=rank)[0]
            tgt = best["index"]
            log("%s/%d 不是媒体文件，跳到 %d（%s）" % (h[:8], idx, tgt, best["name"]))
            return ("<!doctype html><meta charset=utf-8>"
                    "<meta http-equiv=refresh content='0;url=/play/%s/%d'>"
                    "<p style=\"font:14px sans-serif;padding:20px\">第 %d 个文件不是视频，"
                    "正在跳到 <a href='/play/%s/%d'>%s</a>…</p>"
                    % (h, tgt, idx, h, tgt, _esc(best["name"])))
        return ("<!doctype html><meta charset=utf-8><p style=\"font:14px sans-serif;padding:20px\">"
                "这个种子（%d 个文件）里没有可播的视频文件。</p>" % len(files))

    burl = "/b/%s/%d" % (h, idx)
    # iOS 首屏地址直接给 HLS：Safari 不认 fMP4 渐进流（见 JS_PLAY 顶部注释），
    # 先给 /b/ 只会白挨一次「格式不支持」。iPadOS 桌面模式 UA 是 Macintosh，
    # 这里认不出来，由前端 MODE 判断再补一刀。
    _ua = (ua or "").lower()
    vurl = ("/hls/%s/%d/index.m3u8" % (h, idx)) if any(
        x in _ua for x in ("iphone", "ipad", "ipod")) else burl
    warm_subs(h, idx)          # 后台预热字幕，等用户点下拉时通常已经好了
    f = files[idx] if idx < len(files) else {"name": "?", "size": 0}
    t = QB.torrent(h) or {}
    # 只列真正的媒体文件：BDMV 一包 280 个文件里 200 多个是 .clpi/.mpls/.bdmv 垃圾，
    # 全列出来既慢又让人点不到正片（这就是「点播放没反应」的来源）。
    media = [x for x in files
             if os.path.splitext(x["name"])[1].lower() in MEDIA_EXT and int(x["size"]) > 0]
    multi = len(media) > 1
    info = PROBES.peek(h, idx) or {}

    # 每一行右侧也带一个可播性标记：一个 BDMV 包里几十集编码可能不一样（4K 和 1080p
    # 混装很常见），只看整包的一个结论会误导。
    rows = "".join(
        "<div class='row pick%s' onclick=\"location.href='/play/%s/%d'\">"
        "<div class=nm>%s%s</div><span class=meta>%s</span><span class=meta>%.1f%%</span>"
        "<span class='bdg wait' data-pv2='%s:%d' title='正在探测编码'>检测中…</span></div>"
        % (" cur" if x["index"] == idx else "",
           h, x["index"], _esc(x["name"].split("/")[-1]),
           "<span class=cur-tag>正在播放</span>" if x["index"] == idx else "",
           human(x["size"]), (x.get("progress") or 0) * 100, h, x["index"])
        for x in sorted(media, key=lambda y: y["name"])[:80])

    # 会话状态：让「现在读的是哪条路径、切过几次」直接看得见，不用翻日志
    sess = SESSIONS.get((h, idx))
    if sess and sess.fd >= 0:
        live = ("<div class=card><div class=meta>当前读取：<code>%s</code>"
                "（位置跟随已生效，切换 %d 次；下载完成后会自动切到新目录，播放不断）"
                "</div></div>" % (_esc(sess.path), sess.moved))
    else:
        live = ""

    # 「能播到哪」：碎片化下载的文件中间有洞，洞后面的数据播放器读不过去
    hint = ""
    try:
        s0 = sess or session(h, idx)
        head = head_contiguous(h, s0)
        if head is not None and 0 < head < s0.size:
            dur = float(info.get("dur") or 0)
            span = ""
            if dur > 0 and s0.size > 0:
                sec = int(head / float(s0.size) * dur)
                span = "，约 %d 分 %d 秒" % (sec // 60, sec % 60)
            hint = ("<div class='card warn-card'>"
                    "<div class=meta><b>这个文件没有下完，且中间有缺口。</b><br>"
                    "从头能连续播到 <b>%s</b>（占 %.1f%%%s），再往后会停住等下载。"
                    "</div></div>"
                    % (human(head), head * 100.0 / s0.size, span))
    except Exception as e:                                  # noqa: BLE001
        log("算连续可播范围失败 %s/%d：%r" % (h[:8], idx, e))

    _ext = os.path.splitext(f["name"])[1].lower()
    _ext_js = re.sub(r"[^a-z0-9.]", "", _ext)
    if _ext in (".m2ts", ".mts", ".ts", ".mpg", ".mpeg") and (t.get("progress") or 0) < 0.999:
        hint = ("<div class='card err-card'>"
                "<div class=meta><b>TS / M2TS 不支持边下边播。</b><br>"
                "这类流没有全局索引，等它下完（或用 Jellyfin）再看。</div></div>") + hint

    return ("<!doctype html><meta charset=utf-8><title>%s</title>"
            "<link rel=icon type=image/svg+xml href='%s'>"
            "<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'><style>%s</style>"
            "<header class=topbar>"
            "<a class=brand href='/stream/'><div class=brand-ic>▶</div>"
            "<div><span class=brand-t>边下边播</span><span class=brand-s>Cinema Player</span></div></a>"
            "<div class=top-act>"
            "<a class=btn href='/stream/'>← 播放列表</a>"
            "<a class=btn href='/'>cinema-hub</a>"
            "</div></header>"
            "<main class=wrap>"
            "<h1>%s <span class='bdg wait' id=badge title='正在探测编码'>检测中…</span></h1>"
            "<p class=sub>进度 %.1f%% · 状态 %s · <span id=codec>编码探测中…</span></p>"
            "<div class=player id=pl>"
            "<div class=vwrap>"
            "<video id=v playsinline preload=metadata data-base='%s' src='%s'></video>"
            "<div id=subline></div>"
            "<div id=subimg><img id=subimgel alt=\"\"></div>"
            "<div id=toast></div>"
            "</div>"
            "<div class=ctrl>"
            "<button class='cbtn playbtn' id=pp title='播放 / 暂停（空格）'>"
            "<svg viewBox='0 0 24 24' width='16' height='16' fill='currentColor'><path d='M8 5v14l11-7z'/></svg></button>"
            "<button class='cbtn seek10' id=rw title='快退 10 秒'>"
            "<svg viewBox='0 0 24 24' width='18' height='18' fill='none' stroke='currentColor' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M3 12a9 9 0 1 0 3-6.7L3 8'/><path d='M3 3v5h5'/>"
            "<text x='12' y='15.2' text-anchor='middle' font-size='7.2' font-weight='700' fill='currentColor' stroke='none'>10</text></svg></button>"
            "<button class='cbtn seek10' id=fw title='快进 10 秒'>"
            "<svg viewBox='0 0 24 24' width='18' height='18' fill='none' stroke='currentColor' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M21 12a9 9 0 1 1-3-6.7L21 8'/><path d='M21 3v5h-5'/>"
            "<text x='12' y='15.2' text-anchor='middle' font-size='7.2' font-weight='700' fill='currentColor' stroke='none'>10</text></svg></button>"
            "<span class=tm id=tcur>0:00</span>"
            "<div class=seekwrap><div class=rail></div><div class=buf id=buf></div>"
            "<input type=range id=seek min=0 max=1000 value=0 step=1 disabled></div>"
            "<span class=tm id=tdur>--:--</span>"
            "<button class=cbtn id=mute title='静音'>"
            "<svg viewBox='0 0 24 24' width='16' height='16' fill='none' stroke='currentColor' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<polygon points='11 5 6 9 2 9 2 15 6 15 11 19 11 5'/><path d='M15.54 8.46a5 5 0 0 1 0 7.07'/><path d='M19.07 4.93a10 10 0 0 1 0 14.14'/></svg></button>"
            "<input type=range class=vol id=vol min=0 max=100 value=100 step=1 title='音量'>"
            "<button class='cbtn ratebtn' id=rate title='倍速'>1×</button>"
            "<button class=cbtn id=rot title='旋转画面 90°（手机横屏全屏）'>"
            "<svg viewBox='0 0 24 24' width='16' height='16' fill='none' stroke='currentColor' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8'/><path d='M21 3v5h-5'/></svg></button>"
            "<button class=cbtn id=fs title='全屏'>"
            "<svg viewBox='0 0 24 24' width='16' height='16' fill='none' stroke='currentColor' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
            "<polyline points='15 3 21 3 21 9'/><polyline points='9 21 3 21 3 15'/><line x1='21' y1='3' x2='14' y2='10'/><line x1='3' y1='21' x2='10' y2='14'/></svg></button>"
            "</div></div>"
            "<div class=card><div class=row>"
            "%s</div>"
            "<div class=row style='margin-top:8px' id=trkrow>"
            "<span class=meta id=trkhint>音轨 / 清晰度：等编码探测完再出现</span>"
            "<select id=audsel style='display:none'></select>"
            "<select id=qualsel style='display:none'></select>"
            "<label class=meta style='margin-left:6px;display:inline-flex;align-items:center;gap:5px;cursor:pointer'>"
            "<input type=checkbox id=autonext checked> 播完自动下一集</label>"
            "</div>"
            "<div class=row style='margin-top:8px' id=subbox><span class=meta>字幕探测中…</span></div></div>"
            "%s%s"
            "<div class=card><div class=meta style='margin-bottom:8px;font-weight:600;color:#CBD5E1'>选集 / 媒体文件%s</div>"
            "<div class=ep-list>%s</div></div>"
            "</main>"
            "<div id=verbar style='display:none;position:fixed;left:0;right:0;top:0;z-index:99;"
            "background:#9e6a03;color:#fff;font-size:13px;padding:7px 12px;text-align:center;"
            "cursor:pointer' onclick=\"location.reload()\">后台代码已更新，点这里刷新页面</div>"
            "<script>var H='%s',I=%d,X='%s',P=%.4f,VER='%s',SSEG=%g,SLEAD=%g,"
            "VH=%d,VC='%s';%s%s</script>"
            % (_esc(f["name"]), FAVICON, CSS, _esc(f["name"].split("/")[-1]),
               (t.get("progress") or 0) * 100, t.get("state"),
               burl, vurl,
               ("<a class=btn href='/prio/%s/%d' onclick=\"return confirm('会把该种子其它文件暂停下载，确定？')\">"
                "⤒ 优先下载本集</a>" % (h, idx)) if multi else "",
               live,
               hint,
               ("（%d 个可播）" % len(media)) if len(media) != len(files) else "",
               rows, h, idx, _ext_js, float(t.get("progress") or 0), CODE_VER,
               SUB_SEG, SUB_LEAD,
               int(info.get("h") or 0),
               re.sub(r"[^a-z0-9]", "", (info.get("v") or "").lower()),
               JS_CAPS, JS_PLAY))
