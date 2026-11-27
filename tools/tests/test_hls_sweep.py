# -*- coding: utf-8 -*-
"""HLS 分片目录的「孤儿回收」。

第二十四轮：`/tmp/hls/<key>` 是 ffmpeg 的落盘目录。`_hls_kill()` 会删自己那份，
`hls_gc()` 只回收**活会话**里空闲超时的 —— 于是进程重启 / ffmpeg 起手就崩留下的
目录没有任何会话认领，**永远留着**。一集 1080p 的中间分片几百 MB，
重启几次就能把 Docker 的 overlay 临时层写满（盘满会连带打死整个 Docker）。

修法：新增 `hls_sweep_dirs(max_age)`，`hls_gc()` 每轮按 `HLS_IDLE` 扫一遍；
启动时（`main()`）传 `max_age=0` 全清 —— 那时本来就没有活会话。
"""
import os
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="hls-"))
sys.path.insert(0, TOOLS)

import streamer as S  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkdir_with(name, mb=1, age_sec=0):
    d = os.path.join(TMP_HLS, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "seg00000.ts")
    with open(p, "wb") as fh:
        fh.write(b"x" * (mb * 1024 * 1024))
    if age_sec:
        old = time.time() - age_sec
        os.utime(p, (old, old))
        os.utime(d, (old, old))
    return d


def main():
    global TMP_HLS
    TMP_HLS = tempfile.mkdtemp(prefix="hlsdir-")
    saved = S.patch_attr("HLS_DIR", TMP_HLS)
    saved_sess = S.patch_attr("HLS_SESS", {})
    try:
        print("\n[1] 启动时（max_age=0）：所有没人认领的目录都清掉")
        a = mkdir_with("aaaa_0_0_0", mb=2)
        b = mkdir_with("bbbb_1_0_0", mb=1, age_sec=99999)
        r = S.hls_sweep_dirs(max_age=0)
        check(r["removed"] == 2, "[1] 清掉 2 份（%r）" % (r,))
        check(not os.path.exists(a) and not os.path.exists(b), "[1] 目录真没了")
        check(r["freed"] >= 3 * 1024 * 1024, "[1] 统计出释放字节（%r）" % (r["freed"],))

        print("\n[2] 有活会话的那份**不许**动")
        c = mkdir_with("cccc_0_0_0", mb=1)
        S.HLS_SESS["cccc_0_0_0"] = {"dir": c, "at": time.time(), "proc": None}
        r = S.hls_sweep_dirs(max_age=0)
        check(r["removed"] == 0, "[2] 一份都没清（%r）" % (r,))
        check(os.path.isdir(c), "[2] 活会话的目录还在")

        print("\n[3] 按年龄扫：新鲜的不删，旧的删")
        d = mkdir_with("dddd_0_0_0", mb=1)                    # 刚创建
        e = mkdir_with("eeee_0_0_0", mb=1, age_sec=3600)      # 一小时前
        r = S.hls_sweep_dirs(max_age=600)
        check(os.path.isdir(d), "[3] 新鲜目录保留")
        check(not os.path.exists(e), "[3] 旧目录被清（%r）" % (r,))

        print("\n[4] 普通文件不误删（只处理目录）")
        keep = os.path.join(TMP_HLS, "not-a-dir.txt")
        open(keep, "w").write("x")
        S.hls_sweep_dirs(max_age=0)
        check(os.path.exists(keep), "[4] 文件还在")

        print("\n[5] hls_gc() 会顺带扫（不是只有启动那一回）")
        f = mkdir_with("ffff_0_0_0", mb=1, age_sec=S.HLS_IDLE + 60)
        S.hls_gc()
        check(not os.path.exists(f), "[5] gc 一轮就清掉了旧孤儿目录")

        print("\n[6] 目录不存在也不许抛")
        os.rmdir(TMP_HLS) if not os.listdir(TMP_HLS) else None
        err = None
        try:
            S.hls_sweep_dirs(max_age=0)
        except Exception as exc:                              # noqa: BLE001
            err = exc
        check(err is None, "[6] 不抛（%r）" % (err,))
    finally:
        S.restore_attr(saved)
        S.restore_attr(saved_sess)

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
