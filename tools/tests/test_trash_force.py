# -*- coding: utf-8 -*-
"""第 53 轮回归：回收站的两种保护必须分开。

`trash_sweep()` 原来把「正在还原」和「刚还原过（防抖 10 分钟）」当成一件事，
结果 force=True（人点「清空过期批次」、维护脚本、测试）也压不过防抖 ——
刚点过还原的那一批，10 分钟内谁也清不掉，看起来像「过期清理失效了」。

规矩：
  · 正在还原（_TRASH_BUSY）→ 任何情况都不清（rmtree 会删掉还原到一半的文件）；
  · 刚还原过（_TRASH_TOUCH 冷却）→ 只有非 force 才跳过。
"""
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="trashforce-")
os.environ["STATE_DIR"] = os.path.join(TMP, "state")
os.environ["TRASH_DIR"] = os.path.join(TMP, ".trash")
os.environ["TRASH_KEEP_DAYS"] = "7"
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def mkfile(path, data=b"x" * 32):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def main():
    dl = os.path.join(TMP, "downloads")
    src = mkfile(os.path.join(dl, "a.mkv"))

    # 造一批，然后**只还原其中一个**（这一步会写 _TRASH_TOUCH）。
    # ★ 第 15 轮起「整批还原完就把空批次删掉」（_trash_prune_restored），
    #   所以这里必须留一个文件在批次里，否则批次日录当场消失，后面没法「改老再测」。
    src_keep = mkfile(os.path.join(dl, "keep.mkv"))
    out = o.trash_paths([src, src_keep])
    check(out.get("moved") == 1 or out.get("files") == 1 or bool(out.get("batch")),
          "挪进回收站（%s）" % str(out.get("batch"))[:20])
    batch = out.get("batch") or ""
    batches = o.trash_batches()
    check(len(batches) == 1, "有一批")
    dirp = batches[0]["dir"]
    res = o.trash_restore(batch=batch or batches[0]["batch"], names=["a.mkv"])
    check(os.path.exists(src), "还原回原位")
    check(os.path.isdir(dirp), "批次还在（里面还有没还原的文件）")

    # 把这一批改老（超过 keep）
    old = time.time() - 8 * 86400
    os.utime(dirp, (old, old))
    man = os.path.join(dirp, "manifest.jsonl")
    if os.path.exists(man):
        os.utime(man, (old, old))

    # 非 force：防抖窗口内不许清
    o._trash_last["ts"] = 0.0
    n = o.trash_sweep(force=False)
    check(n == 0 and os.path.isdir(dirp), "非 force：刚还原过的先不清（清了 %d 批）" % n)

    # force：必须真的清掉
    o._trash_last["ts"] = 0.0
    n = o.trash_sweep(force=True)
    check(n >= 1 and not os.path.isdir(dirp), "force：压过防抖，真清掉（清了 %d 批）" % n)

    # 正在还原：force 也不许清
    src2 = mkfile(os.path.join(dl, "b.mkv"))
    o.trash_paths([src2])
    b2 = o.trash_batches()[0]["dir"]
    old = time.time() - 8 * 86400
    os.utime(b2, (old, old))
    o._TRASH_BUSY.add(b2)
    o._trash_last["ts"] = 0.0
    n = o.trash_sweep(force=True)
    check(os.path.isdir(b2), "正在还原：force 也不清（清了 %d 批）" % n)
    o._TRASH_BUSY.discard(b2)

    # 清干净
    o._trash_last["ts"] = 0.0
    o.trash_sweep(force=True)
    check(o.trash_batches() == [], "最后都清掉了")

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
