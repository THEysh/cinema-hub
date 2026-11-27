"""边下边播的 iOS / HLS 通道回归测试。

跑法：  python tools/tests/test_hls.py

为什么需要这些断言（都是踩出来的，不是拍脑袋）：
  1. iPhone 上「任何格式都播不了、连 mp4 也不行」的根因不在编码，在于
     Safari 的 AVFoundation 不认 empty_moov 的 fMP4 渐进流。fMP4 在 iOS 上
     只有 HLS 与 MSE 两个入口。所以 iOS 必须走 /hls/，这条链路一旦被谁
     顺手删掉，现象会退化成「用户只看到格式不支持」。
  2. playlist 里的分片名是裸名（seg00000.ts），必须改写成带 hash/index 的
     绝对路径，否则 iOS 会去 /hls/<hash>/<idx>/ 找一个不存在的目录。
  3. 分片必须按时间切（split_by_time）。片源 GOP 常见 6~13 秒，不切的话
     一个分片就是一整个 GOP，实测首播要等 12.5 秒，体感等于坏掉。
  4. 同一集只能有一条 ffmpeg 会话：拖动就是换 ?t= 重起，不收拾旧会话会有
     两三个 ffmpeg 一起抢 USB 盘的随机读（H 盘队列深度只有 1~2）。
  5. 播放页要深色。白底在手机上夜里看片是刺眼的，而且和 app 的深色不一致。

ffmpeg 不在本机时，「[3] 真跑分片」自动跳过，不算失败。
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)

ok = 0
fail = 0
skip = 0


def check(cond, name, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  \u2713 %s" % name)
    else:
        fail += 1
        print("  \u2717 %s" % name)
        if detail:
            for line in str(detail).splitlines():
                print("      " + line)


def note(name):
    global skip
    skip += 1
    print("  - %s（跳过）" % name)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def find_ffmpeg():
    for cand in (os.environ.get("FFMPEG"), "ffmpeg",
                 r"G:\Program Files (x86)\ffmpeg-7.0.2-full_build\bin\ffmpeg.exe",
                 r"C:\ffmpeg\bin\ffmpeg.exe"):
        if not cand:
            continue
        p = shutil.which(cand) if os.sep not in cand and ":" not in cand else cand
        if p and os.path.exists(p):
            return p
    return None


def read_stream_src(tools):
    """P3 拆包后源码分散在 tools/streamer.py（薄壳）+ tools/streamerlib/*.py，
    源码级断言必须把两边拼起来看，否则「找不到路由」的假失败会一路报下去。"""
    parts = [read(os.path.join(tools, "streamer.py"))]
    pkg = os.path.join(tools, "streamerlib")
    if os.path.isdir(pkg):
        for fn in sorted(os.listdir(pkg)):
            if fn.endswith(".py"):
                parts.append(read(os.path.join(pkg, fn)))
    return "\n".join(parts)


def load_streamer():
    """导入 streamer 只为拿纯函数（不启动服务、不碰生产 data）。"""
    sys.path.insert(0, TOOLS)
    # 指向一个必然拒绝的地址：模块级会试一次登录，别让它打到真 qB 上
    os.environ.setdefault("QB_URL", "http://127.0.0.1:1")
    import streamer
    return streamer


def main():
    src = read_stream_src(TOOLS)
    S = load_streamer()
    # CSS / JS 从 2026-11-18 起在 tools/static/ 下（P1 拆包），源码级断言统一走
    # S.PLAYER_SRC（= CSS + caps.js + list.js + player.js），别再读 streamer.py。
    js = S.PLAYER_SRC

    print("[1] 路由与通道选择")
    check(re.search(r'\^/hls/\(\[0-9a-fA-F\]\{40\}\)/\(\\d\+\)/\(index\\\.m3u8\|seg\\d\+\\\.ts\)\$',
                    src) is not None, "有 /hls/<hash>/<idx>/(index.m3u8|segN.ts) 路由")
    check('def hls(self, h, idx, name, q, base=None):' in src,
          "H.hls 处理器存在（base = 会话路由的分片前缀）")
    check('application/vnd.apple.mpegurl' in src, "m3u8 的 Content-Type 正确")
    check('"video/mp2t"' in src, "分片的 Content-Type 是 video/mp2t")
    check('for x in ("iphone", "ipad", "ipod")' in src,
          "服务端按 UA 给 iOS 首屏地址")
    check("var IS_IOS=/iPad|iPhone|iPod/.test(navigator.userAgent)" in js,
          "前端也自己判断 iOS（iPadOS 桌面模式 UA 是 Macintosh）")
    check("var MODE=IS_IOS?'hls':'mp4'" in js, "默认通道 hls/mp4 二选一")
    check("v.addEventListener('error'" in js and "MODE='hls'" in js,
          "mp4 通道报格式错误时自动切 HLS（一次）")

    print("[1b] 不存在的种子不该 500（也不该把内部异常原文吐给浏览器）")
    check('raise LookupError("qB 里没有这个种子")' in src, "play_page 先查种子存在性")
    check("except LookupError as exc:\n                        return self._send(404, str(exc))" in src,
          "/play/ 路由把 LookupError 转成 404")

    print("[2] 命令与 playlist 重写（纯函数）")
    args = S.hls_ffmpeg_args("/x/src.mkv", "/tmp/hls/k",
                             {"aai": 0, "v": "h264", "h": 1080}, True, False, 0.0)
    joined = " ".join(args)
    check("-f hls" in joined, "输出格式是 hls")
    check("-hls_playlist_type event" in joined, "playlist 是 event 型（累积、可边生成边播）")
    check("split_by_time" in joined, "按时间切分片（否则首播等一整个 GOP）")
    check("-hls_time 2" in joined, "分片 2 秒")
    check("-hls_segment_filename" in joined and "seg%05d.ts" in joined,
          "分片命名可预测")
    check(args.index("-i") < args.index("-f"), "输入在输出选项之前")
    check("-ss" not in args, "起点 0 时不塞 -ss")

    args2 = S.hls_ffmpeg_args("/x/src.mkv", "/tmp/hls/k",
                              {"aai": 1, "v": "hevc", "h": 2160}, False, True, 600.0)
    j2 = " ".join(args2)
    check("-ss 600.000" in j2, "拖动时用输入侧 -ss 定位")
    check("-force_key_frames" in j2, "转码时强制 2 秒一个关键帧")
    check("scale=-2:1080" in j2, "4K 转码降到 1080p")
    check("hvc1" not in j2, "mpegts 输出不加 hvc1 tag（会报错）")

    args3 = S.hls_ffmpeg_args("/x/a.mp4", "/tmp/hls/k",
                              {"aai": 0, "v": "hevc", "h": 1080}, True, False, 0.0)
    check("-tag:v hvc1" not in " ".join(args3),
          "HLS 通道里 HEVC copy 不加 mp4 tag")

    pl = ("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\nseg00000.ts\n"
          "#EXTINF:2.0,\nseg00001.ts\n#EXT-X-ENDLIST\n")
    h40 = "a" * 40
    out = S.rewrite_playlist(pl, h40, 3)
    check("/hls/%s/3/seg00000.ts" % h40 in out, "分片名被改写成绝对路径")
    check("/hls/%s/3/seg00001.ts" % h40 in out, "第二个分片同样被改写")
    check("\nseg00000.ts" not in out, "不再留下裸分片名")
    check("#EXT-X-TARGETDURATION:2" in out and "#EXTINF:2.0," in out,
          "playlist 其它行原样保留")

    print("[3] 真跑一次分片（长 GOP 源 → 短分片）")
    ff = find_ffmpeg()
    if not ff:
        note("没找到 ffmpeg，跳过真跑分片")
    else:
        tmp = tempfile.mkdtemp(prefix="hlstest-")
        try:
            srcmp4 = os.path.join(tmp, "long.mp4")
            make = [ff, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=12",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
                    "-c:v", "libx264", "-g", "300", "-keyint_min", "300",
                    "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", srcmp4]
            rc = subprocess.call(make, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            check(rc == 0, "生成 12 秒 / GOP 12 秒的测试源", "ffmpeg rc=%d" % rc)
            outdir = os.path.join(tmp, "out")
            os.makedirs(outdir, exist_ok=True)
            a = S.hls_ffmpeg_args(srcmp4, outdir,
                                  {"aai": 0, "v": "h264", "h": 180}, True, False, 0.0)
            a[0] = ff
            rc = subprocess.call(a, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            check(rc == 0, "ffmpeg 生成 HLS 成功", "rc=%d" % rc)
            segs = sorted(x for x in os.listdir(outdir) if x.endswith(".ts"))
            check(len(segs) >= 4, "切出多个分片（共 %d 个）" % len(segs))
            body = read(os.path.join(outdir, "index.m3u8"))
            check("#EXTM3U" in body and "#EXTINF" in body, "playlist 有 EXTINF")
            check("#EXT-X-PLAYLIST-TYPE:EVENT" in body, "playlist 是 EVENT 型")
            durs = [float(x) for x in re.findall(r"#EXTINF:([\d.]+),", body)]
            check(bool(durs) and max(durs) <= 3.6,
                  "单分片 ≤3.6 秒（长 GOP 也被切开）", "实测 %s" % durs[:6])
            if segs:
                with open(os.path.join(outdir, segs[0]), "rb") as fh:
                    head = fh.read(1)
                check(head == b"\x47", "分片首字节是 TS 同步字 0x47")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    print("[4] 会话管理")
    # 同一集**不是**无条件全杀（那会让「两台设备看同一集」「拖了进度再开一次」
    # 互相踢，实测每取一次 playlist 就白等 0.4~0.9 秒）。改成「最多留 HLS_PER_EP 条，
    # 超了才按最久没取分片的淘汰」。
    check("HLS_PER_EP" in src and "sib[:max(0, len(sib) - HLS_PER_EP + 1)]" in src,
          "同一集有上限 HLS_PER_EP 条，超了才淘汰最久没动的")
    check("if s and s[\"proc\"].poll() is None:" in src, "活着的会话直接复用")
    check("HLS_IDLE" in src and "def hls_gc()" in src, "有空闲回收")
    check("hls_gc_loop" in src and "target=hls_gc_loop" in src, "回收线程已启动")
    check("shutil.rmtree(s[\"dir\"], ignore_errors=True)" in src,
          "回收时删掉分片目录（否则写满 Docker 虚拟盘）")
    check(re.search(r"HLS_DIR = os\.path\.join\(tempfile\.gettempdir\(\), \"hls\"\)", src)
          is not None, "分片写容器临时层，不碰 USB 盘")

    print("[5] 暂停后续播不跳回片头（2026-11-09）")
    # 会话被 HLS_IDLE 回收后再播，旧行为是 hls_start(h, idx, 0, 0) —— 从片头重来。
    # 现在要按「最后播到的秒数」续，并且分片缺失用 503（可重试）而不是 404（永久失败）。
    check('self._send(404, "这个分片还没生成")' not in src,
          "分片未生成不再回 404（HLS 客户端会当成永久失败）")
    check("def hls_pos_set(" in src and "def hls_pos_touch(" in src,
          "有播放位置存档（hls_pos_set / hls_pos_touch）")
    check(re.search(r"sess = _hls_sess\(h, idx\)\s*\n\s*if not sess:", src) is not None,
          "分片请求发现会话没了 → 走续播分支")
    check('extra={"Retry-After": "3"}' in src, "分片未就绪回 503 + Retry-After")
    check('hls_start(h, idx, 0, 0)' not in src,
          "不再有任何「从 0 重建会话」的静默重启")

    # seg_offset：拷贝模式的分片跟着源 GOP 走，不能用 k*2 估
    tmp2 = tempfile.mkdtemp(prefix="hlsseg-")
    try:
        with open(os.path.join(tmp2, "index.m3u8"), "w", encoding="utf-8") as fh:
            fh.write("#EXTM3U\n#EXT-X-TARGETDURATION:6\n"
                     "#EXTINF:6.0,\nseg00000.ts\n#EXTINF:6.0,\nseg00001.ts\n"
                     "#EXTINF:2.0,\nseg00002.ts\n#EXT-X-ENDLIST\n")
        check(abs(S.seg_offset(tmp2, 0) - 0.0) < 0.01, "第 0 段偏移 0 秒")
        check(abs(S.seg_offset(tmp2, 1) - 6.0) < 0.01, "第 1 段偏移 6 秒（不是 2 秒）")
        check(abs(S.seg_offset(tmp2, 2) - 12.0) < 0.01, "第 2 段偏移 12 秒")
        check(S.seg_offset(os.path.join(tmp2, "nope"), 1) is None,
              "playlist 不在时返回 None（调用方跳过记录位置）")
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)

    # hls_resume_pos：只有「还是最初那个 ?t=」才算续播；用户拖动要放行
    h2, i2 = "b" * 40, 0
    S.HLS_POS.clear()
    check(S.hls_resume_pos(h2, i2, 0) is None, "没存档时不续（按 URL 的 t 处理）")
    S.hls_pos_set(h2, i2, 120.0, False, 0.0)
    check(S.hls_resume_pos(h2, i2, 0) == 120.0, "拿最初的 ?t=0 回来 → 从 120 秒续")
    check(S.hls_resume_pos(h2, i2, 300) is None, "用户拖到 300 秒 → 当成新起点")
    S.hls_pos_set(h2, i2, 126.0, False, 0.0)
    check(S.hls_resume_pos(h2, i2, 0) == 126.0, "位置随分片推进（120 → 126）")

    print("[6] 播放页深色与防黑屏护栏")
    check("--bg:#090B10" in js or "background:#0d1117" in js, "页面底色是深色")
    check("--surface:rgba(17,21,32" in js or "background:#161b22" in js, "卡片是深色")
    check("background:#f6f7f9" not in src, "没有残留的浅色页面底色")
    check("background:#fff;border:1px solid #d8dee4" not in src,
          "没有残留的白色卡片")
    check("color:#656d76" not in src, "没有残留的浅色灰字")
    for hard in ("#fff8e5", "#ffebe9"):
        check(hard not in src, "提示卡片不再用浅色底 %s" % hard)

    # 防黑屏回归断言：10bit H.264 不直通、iOS HEVC HLS 走 fMP4 + hvc1、前端有 videoWidth===0 哨兵
    check(S.can_vcopy("h264", "yuv420p") is True, "8bit H.264 允许直通")
    check(S.can_vcopy("h264", "yuv420p10le") is False, "10bit H.264 禁止直通（防黑屏）")
    args_fmp4 = S.hls_ffmpeg_args("/x/a.mkv", "/tmp/hls/k",
                                  {"aai": 0, "v": "hevc", "h": 2160}, True, False, 0.0, use_fmp4=True)
    j_fmp4 = " ".join(args_fmp4)
    check("-hls_segment_type fmp4" in j_fmp4 and "-tag:v hvc1" in j_fmp4 and "seg%05d.m4s" in j_fmp4,
          "iOS HEVC HLS 走 fMP4 + hvc1（防有声音黑屏）")
    pl_fmp4 = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.0,\nseg00000.m4s\n'
    out_fmp4 = S.rewrite_playlist(pl_fmp4, h40, 3)
    check('/hls/%s/3/init.mp4' % h40 in out_fmp4 and '/hls/%s/3/seg00000.m4s' % h40 in out_fmp4,
          "fMP4 playlist 的 init.mp4 和 m4s 分片都正确改写")
    check("v.videoWidth===0" in js, "前端具备有声黑屏自动切 H.264 转码哨兵")

    print("\n%d 通过 / %d 失败 / %d 跳过" % (ok, fail, skip))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    try:
        _rc = main()
    except Exception as e:                                  # noqa: BLE001
        import traceback
        traceback.print_exc()
        _rc = 1
    # 导入 streamer 会起线程（qB 登录 / 缓存），直接 sys.exit 会和 daemon
    # 线程抢 stdout 锁，偶发 abort（本项目已踩过）。统一 flush + os._exit。
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
