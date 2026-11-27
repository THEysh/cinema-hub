# -*- coding: utf-8 -*-
"""第 74 轮：海报磁盘缓存（`STATE_DIR/poster`，上限 300MB）的记账与淘汰。

为什么挑它：这块是所有缓存里**唯一会真占几百 MB 磁盘**的，而且跑在 USB 盘上。
它有三个容易出错的地方：①进程内索引（`_POSTER_INDEX`）与磁盘真值可能漂移；
②淘汰按索引里的 mtime 删；③Windows 上「删一个正在被别人打开的文件」会失败。
记账漂移不会立刻出错——它会慢慢把「已用字节」算成错的数，之后要么该淘汰的不淘汰
（撑爆盘），要么把还热的删掉。

钉住四条：
  1. 并发写不同 URL 之后，`_POSTER_DISK_BYTES` 必须等于磁盘上真实字节数；
  2. 超过上限必须真的降下来（降到 FLOOR 附近），并且降完记账还是对得上；
  3. Windows 上删不掉（文件被打开）时不许抛、也不许把账记成「已删」；
  4. 重启（索引丢失）后重建索引，字节数与文件数要和磁盘一致。

跑法：python tools/tests/test_poster_cache.py
"""

import io
import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_poster_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
})

import server as S  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def disk_state():
    total, n = 0, 0
    for f in os.listdir(S._POSTER_DISK) if os.path.isdir(S._POSTER_DISK) else []:
        p = os.path.join(S._POSTER_DISK, f)
        if os.path.isfile(p):
            total += os.path.getsize(p)
            n += 1
    return total, n


def reset(max_bytes=None):
    if os.path.isdir(S._POSTER_DISK):
        shutil.rmtree(S._POSTER_DISK, ignore_errors=True)
    os.makedirs(S._POSTER_DISK, exist_ok=True)
    S._POSTER_INDEX = None
    S._POSTER_DISK_BYTES = 0
    if max_bytes:
        S._POSTER_DISK_MAX = max_bytes
        S._POSTER_DISK_FLOOR = int(max_bytes * 0.8)


def main():
    real_max, real_floor = S._POSTER_DISK_MAX, S._POSTER_DISK_FLOOR

    print("[1] 并发写不同 URL：记账必须等于磁盘真值")
    try:
        reset(max_bytes=64 * 1024)
        blob = b"x" * 4096
        errs = []

        def worker(tag):
            try:
                for i in range(10):
                    S._poster_disk_put("https://image.tmdb.org/t/p/w342/%s-%d.jpg" % (tag, i), blob)
            except BaseException as exc:      # noqa: BLE001
                errs.append(exc)

        ts = [threading.Thread(target=worker, args=("t%d" % k,)) for k in range(8)]
        [t.start() for t in ts]
        [t.join(30) for t in ts]
        check(not errs, "8 线程 × 10 张并发写没有抛异常（%r）" % (errs or None))
        real_bytes, files = disk_state()
        check(S._POSTER_DISK_BYTES == real_bytes,
              "记账字节 == 磁盘真值（记账 %d / 磁盘 %d）" % (S._POSTER_DISK_BYTES, real_bytes))
        check(real_bytes <= S._POSTER_DISK_MAX,
              "没有超出上限（%d <= %d，%d 个文件）" % (real_bytes, S._POSTER_DISK_MAX, files))
        check(len(S._POSTER_INDEX or {}) == files,
              "索引条目数 == 磁盘文件数（%d / %d）" % (len(S._POSTER_INDEX or {}), files))

        print("[2] 重启（索引丢失）后重建：字节数与文件数要与磁盘一致")
        before_bytes, before_n = disk_state()
        S._POSTER_INDEX = None
        S._POSTER_DISK_BYTES = 0
        idx = S._poster_index_get()
        check(S._POSTER_DISK_BYTES == before_bytes,
              "重建后记账 == 磁盘（%d / %d）" % (S._POSTER_DISK_BYTES, before_bytes))
        check(len(idx) == before_n, "重建后条目数 == 文件数（%d / %d）" % (len(idx), before_n))

        print("[3] 命中要刷 mtime（否则热门海报会被当最旧的先删）")
        u = "https://image.tmdb.org/t/p/w342/hot.jpg"
        S._poster_disk_put(u, blob)
        name = S._poster_name(u)
        old = S._POSTER_INDEX.get(name)
        time.sleep(0.02)
        data = S._poster_disk_get(u)
        check(data == blob, "命中返回内容一致（%d 字节）" % (len(data or b"")))
        new = S._POSTER_INDEX.get(name)
        check(old and new and new[1] > old[1],
              "索引里的 mtime 被推进（%r → %r）" % (old and round(old[1], 3), new and round(new[1], 3)))
        mt_disk = os.path.getmtime(os.path.join(S._POSTER_DISK, name))
        check(abs(mt_disk - new[1]) < 2.0, "磁盘 mtime 与索引一致（差 %.2fs）" % abs(mt_disk - new[1]))

        print("[4] 淘汰降到 FLOOR 附近，且降完记账还对")
        reset(max_bytes=40 * 1024)
        for i in range(20):
            S._poster_disk_put("https://image.tmdb.org/t/p/w342/p%d.jpg" % i, blob)
        real_bytes, files = disk_state()
        check(real_bytes <= S._POSTER_DISK_MAX,
              "二十张之后仍在上限内（%d <= %d）" % (real_bytes, S._POSTER_DISK_MAX))
        check(S._POSTER_DISK_BYTES == real_bytes,
              "淘汰后记账 == 磁盘（%d / %d）" % (S._POSTER_DISK_BYTES, real_bytes))
        check(real_bytes <= S._POSTER_DISK_FLOOR + 4096,
              "落到 FLOOR 附近而不是贴着上限（%d <= %d + 4K）"
              % (real_bytes, S._POSTER_DISK_FLOOR))

        print("[5] 文件被打开时删不掉（Windows）：不许抛，也不许把账记成已删")
        reset(max_bytes=24 * 1024)
        keep = "https://image.tmdb.org/t/p/w342/opened.jpg"
        S._poster_disk_put(keep, blob)
        keep_path = os.path.join(S._POSTER_DISK, S._poster_name(keep))
        fh = io.open(keep_path, "rb")
        try:
            for i in range(10):
                S._poster_disk_put("https://image.tmdb.org/t/p/w342/q%d.jpg" % i, blob)
            real_bytes, files = disk_state()
            check(True, "文件被占用时连续写入没有抛异常（%d 个文件）" % files)
            check(S._POSTER_DISK_BYTES == real_bytes,
                  "占用期间的记账仍等于磁盘真值（记账 %d / 磁盘 %d）"
                  % (S._POSTER_DISK_BYTES, real_bytes))
        finally:
            fh.close()
    finally:
        S._POSTER_DISK_MAX, S._POSTER_DISK_FLOOR = real_max, real_floor
        shutil.rmtree(TMP, ignore_errors=True)

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
