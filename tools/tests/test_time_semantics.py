# -*- coding: utf-8 -*-
"""时间语义：mtime 落在未来、时钟回拨（长期测试第 56 轮，F-114，P2）。

## 现场
`_entry_ready()` 只做一道减法：`time.time() - newest >= SETTLE_SECONDS`。
只要文件的 mtime 落在**未来**，这个差值永远是负数 → **这个文件永远不入库**。
而且界面会安慰用户「有 N 个包刚变动过（还在复制/下载），等 45 秒后再点一次」——
等一小时也不会好。

三种真实来源：
1. 从 NAS / 另一台机器拷过来（或从回收站还原）的文件带着**原来的 mtime**，
   两台机器时钟差几小时；
2. NTP 把机器时钟往回调过（开机前的时钟快了）；
3. 时区 / 夏令时错配。

## 修法
`_entry_ready()` 里加一条：mtime 比现在晚 1 秒以上 → 直接判「已就绪」（没人会往
未来写文件；1 秒余量吸收文件系统时间戳精度）。`scan_gaps` 侧补两处：
`age` 不许是负数（`max(0, …)`），以及新原因码 `future-mtime` 把话说明白。

跑法：python tools/tests/test_time_semantics.py
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="ts56-state-")
D1 = tempfile.mkdtemp(prefix="ts56-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "45", "SCAN_INTERVAL": "3600", "STALE_GRACE": "180",
    "TRASH_DIR": os.path.join(D1, ".trash"), "TMDB_API_KEY": "",
    "QB_URL": "http://127.0.0.1:1", "JELLYFIN_URL": "http://127.0.0.1:1",
    "FINDER_USER": "", "FINDER_PASS": "", "RECLAIM_ON_DELETE": "0",
    "RECON_WARM_SEC": "0",
})
import organizer as O  # noqa: E402
import server as S     # noqa: E402

ok = 0
bad = 0


def check(cond, msg, extra=""):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s%s" % (msg, ("  " + str(extra)) if extra else ""))


def mkvid(path, data=b"\x1a\x45\xdf\xa3demo", mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


DL = os.path.join(D1, "downloads")
now = time.time()


def main():
    print("[1] mtime 在未来 → 判「已就绪」（以前永远不入库）")
    pk = os.path.join(DL, "tv", "未来剧")
    mkvid(os.path.join(pk, "未来剧.S01E01.mkv"), mtime=now - 7200)
    mkvid(os.path.join(pk, "未来剧.S01E02.mkv"), mtime=now + 7200)
    check(O._entry_ready(pk) is True, "[1] 包里有未来时间戳的文件 → 就绪")
    rec = O.organize_entry(pk, "tv")
    check(bool(rec and rec.get("ok")), "[1] 能入库", (rec or {}).get("error"))
    check(len((rec or {}).get("files") or []) == 2, "[1] 两集都进了记录",
          len((rec or {}).get("files") or []))

    print("\n[2] 单文件（不是包目录）同理")
    one = mkvid(os.path.join(DL, "movies", "未来电影.2026.mkv"), mtime=now + 7200)
    check(O._entry_ready(one) is True, "[2] 单文件 mtime 在未来 → 就绪")
    rec2 = O.organize_entry(one, "movies")
    check(bool(rec2 and rec2.get("ok")), "[2] 单文件能入库", (rec2 or {}).get("error"))

    print("\n[3] 静置期本身不能因此失效（刚写完的文件仍要等）")
    fresh = mkvid(os.path.join(DL, "tv", "刚写完", "刚写完.S01E01.mkv"))
    check(O._entry_ready(os.path.dirname(fresh)) is False,
          "[3] mtime 就是「现在」→ 仍判未就绪（防半成品入库）")

    print("\n[4] 时钟回拨（NTP 把时钟往回拨 6 小时）→ 不许停止入库")
    real = O.time.time
    try:
        O.time.time = lambda: real() - 6 * 3600
        pk2 = os.path.join(DL, "tv", "回拨剧")
        mkvid(os.path.join(pk2, "回拨剧.S01E01.mkv"), mtime=real() - 7200)
        check(O._entry_ready(pk2) is True, "[4] 回拨后文件仍算就绪")
        rec3 = O.organize_entry(pk2, "tv")
        check(bool(rec3 and rec3.get("ok")), "[4] 回拨期间照样能入库", (rec3 or {}).get("error"))
    finally:
        O.time.time = real

    print("\n[6] 台账 ts 在未来：不许判失联（保守方向）")
    key = O.find_key(pk) or pk
    rec = dict(O.get_entry(pk) or {})
    rec["ts"] = time.time() + 86400
    O._state["organized"][key] = rec
    O._save_state()
    try:
        sn = O.stale_now()
        check(isinstance(sn, list), "[6] stale_now 不抛异常（%s）" % type(sn).__name__)
        hit = [x for x in sn if "未来剧" in str(x[0])]
        check(not hit, "[6] ts 在未来时不判失联", hit)
    except Exception as exc:  # noqa: BLE001
        check(False, "[6] stale_now 不抛异常", "%s: %s" % (type(exc).__name__, exc))

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
