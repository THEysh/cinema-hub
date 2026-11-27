"""Jellyfin HLS 拖动性能基准（在 **Windows 宿主机** 上跑）。

## 它测的是什么

浏览器（Jellyfin Web）播 mkv 只能走 HLS remux，真实链路是：

    POST /Items/{id}/PlaybackInfo   → 拿到转码参数
    GET  /Videos/{id}/main.m3u8     → **立刻**返回全片的分片清单（1450 个，每片 6 秒）
    GET  /Videos/{id}/hls1/main/N.ts → 这里才真正拉起 ffmpeg 读盘

**用户等的就是最后一个**：点播放 = 请求第 0 片；拖到 20 分钟 = 请求第 200 片。
Jellyfin 收到靠后的分片请求时，会让 ffmpeg 重新 -ss 定位，于是又要冷读一次盘。

## 用法

    # 基线：测 0/200/700 号分片（起播 / 20 分钟 / 70 分钟）
    python tools/hls_bench.py --item <itemId> --indices 0,200,700

    # 同一个 item 复测（预热后）
    python tools/hls_bench.py --item <itemId> --indices 0,200,700 --label 预热后

输出每个分片的「首字节时间」，那就是用户盯着转圈的时间。
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)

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
BASE = "http://127.0.0.1:%d" % int(ENV.get("JELLYFIN_PORT") or 8096)
KEY = os.environ.get("JELLYFIN_API_KEY") or ENV.get("JELLYFIN_API_KEY") or ""
if not KEY:
    raise SystemExit("缺少 JELLYFIN_API_KEY：请在项目根 .env 里配置")
UA = "Mozilla/5.0 JellyfinHlsBench"


def get(url, timeout=300):
    """返回 (http状态, 首字节秒数, 总秒数, 字节数, 内容)。"""
    req = urllib.request.Request(
        url, headers={"Authorization": "MediaBrowser Token=" + KEY, "User-Agent": UA})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            first = r.read(1)
            t_first = time.time() - t0
            body = first + r.read()
            return r.status, t_first, time.time() - t0, len(body), body.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        return e.code, time.time() - t0, time.time() - t0, len(body), body


def item_info(item_id):
    st, _, _, _, body = get(BASE + "/Items?Ids=%s&Fields=MediaSources,Path,Name" % item_id)
    if st != 200:
        raise SystemExit("拿不到条目信息：HTTP %s" % st)
    it = json.loads(body)["Items"][0]
    ms = (it.get("MediaSources") or [{}])[0]
    streams = ms.get("MediaStreams") or []
    v = next((s for s in streams if s.get("Type") == "Video"), {})
    return {
        "name": it.get("Name"),
        "msid": ms.get("Id") or item_id,
        "bitrate": ms.get("Bitrate") or 8000000,
        "container": ms.get("Container"),
        "size": ms.get("Size") or 0,
        "res": "%sx%s" % (v.get("Width"), v.get("Height")),
    }


def playlist(item, ps):
    q = ("MediaSourceId=%(msid)s&VideoCodec=h264&AudioCodec=aac"
         "&VideoBitrate=%(br)s&AudioBitrate=192000"
         "&TranscodingContainer=ts&TranscodingProtocol=hls"
         "&PlaySessionId=%(ps)s&StartTimeTicks=0") % {"msid": item["msid"], "br": item["bitrate"], "ps": ps}
    st, _, _, _, body = get("%s/Videos/%s/main.m3u8?%s" % (BASE, item["msid"], q))
    if st != 200:
        raise SystemExit("main.m3u8 失败：HTTP %s" % st)
    segs = [ln.strip() for ln in body.splitlines() if ln.startswith("hls1/")]
    durs = [float(ln.split(":")[1].split(",")[0]) for ln in body.splitlines() if ln.startswith("#EXTINF")]
    return segs, durs


def stop_session(ps):
    try:
        req = urllib.request.Request(
            "%s/Videos/ActiveEncodings?playSessionId=%s" % (BASE, ps),
            headers={"Authorization": "MediaBrowser Token=" + KEY}, method="DELETE")
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:  # noqa: BLE001
        pass


def kill_encoders(quiet=True):
    """杀掉所有 HLS 转码进程并清空分片缓存。

    ★ 必须做，否则上一次测试的 ffmpeg 会带着 `-readrate 10` 一直往下跑，
      把后面请求的分片提前生成好，测出来的「等待时间」全是假的。
    """
    import subprocess
    cmd = ("ps aux | grep '[f]fmpeg.real' | grep hls | awk '{print $2}' | xargs -r kill -9; "
           "rm -rf /config/cache/transcodes/*")
    try:
        subprocess.run(["docker", "exec", "jellyfin", "sh", "-c", cmd],
                       capture_output=True, timeout=30)
        if not quiet:
            print("[清理] 已杀掉残留转码进程并清空分片缓存")
    except Exception as e:  # noqa: BLE001
        print("[清理] 失败（继续测）：%s" % e)


def main():
    ap = argparse.ArgumentParser(description="Jellyfin HLS 拖动性能基准")
    ap.add_argument("--item", required=True, help="Jellyfin itemId")
    ap.add_argument("--indices", default="0,200,700", help="要测的分片序号，逗号分隔")
    ap.add_argument("--label", default="基线", help="这一轮的标签（打印用）")
    ap.add_argument("--gap", type=float, default=1.0, help="两个分片之间的间隔秒（默认 1）")
    a = ap.parse_args()

    item = item_info(a.item)
    print("片源：%s | %s | %s | %.2f GB | %s Mbps"
          % (item["name"], item["container"], item["res"],
             item["size"] / 2 ** 30, round(item["bitrate"] / 1e6, 1)))

    ps = uuid.uuid4().hex
    t0 = time.time()
    segs, durs = playlist(item, ps)
    print("分片清单：%d 个，每片约 %.1f 秒，总时长 %.0f 分钟（清单本身耗时 %.2fs）"
          % (len(segs), durs[0] if durs else 0, sum(durs) / 60, time.time() - t0))

    print("\n%-10s %-9s %-10s %-12s %-12s %s"
          % ("分片", "时间点", "大小", "首字节(秒)", "完成(秒)", "说明"))
    print("-" * 74)

    # 每个点都用全新会话 + 先清场：模拟用户「第一次拖到这里」的真实等待。
    # 不清场的话上一次的 ffmpeg 会预生成分片，测出来的数字会好看得离谱。
    results = []
    for idx in [int(x) for x in a.indices.split(",") if x.strip()]:
        if idx >= len(segs):
            print("  %-8d 超出范围，跳过" % idx)
            continue
        kill_encoders()
        ps = uuid.uuid4().hex
        segs2, durs2 = playlist(item, ps)
        pos = sum(durs2[:idx])
        url = "%s/Videos/%s/%s" % (BASE, item["msid"], segs2[idx])
        st, tf, tt, n, body = get(url)
        note = "" if st == 200 else ("HTTP %s: %s" % (st, body[:60]))
        print("%-12d %-9s %-10s %-12.2f %-12.2f %s"
              % (idx, "%d:%02d" % (pos // 60, pos % 60), "%.1fMB" % (n / 2 ** 20), tf, tt, note))
        results.append((idx, pos, tf, tt, n))
        stop_session(ps)
        time.sleep(a.gap)

    kill_encoders()

    if results:
        print("\n[%s] 平均首字节 %.2fs（最大 %.2fs）"
              % (a.label,
                 sum(r[2] for r in results) / len(results),
                 max(r[2] for r in results)))
        print("提示：>2s 用户会明显感到卡顿；>5s 会以为坏了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
