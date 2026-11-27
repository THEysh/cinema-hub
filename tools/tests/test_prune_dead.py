# -*- coding: utf-8 -*-
"""「摘空账」：记录里两边都没了的文件条目 —— 只摘账，不动盘。

背景（2026-11-26 现场）：删掉 308 个重复副本之后，记录「2026年6月精品国产视频合集1」
里 107 个文件变成「库侧和下载区都没了，只剩记录这一笔」。检查页只给了一个按钮
「删除」—— 可那条记录还牵着 619 个活文件，点下去就把它们一起变成无人认领的孤儿。
于是有了第三个动作：摘空账。

这个文件钉住的东西：
  [1] 活文件（库内还在）保留；
  [2] 库内没了、下载区还有源 → 保留（那是「可回收」，归 reclaim）；
  [3] 两边都没了 → 摘掉，并且真的落盘；
  [4] 整条记录都是空账 → 拒绝（那属于整条失联，必须走删除，绝不能把记录摘空）；
  [5] 没有空账时如实说 0；
  [6] 摘过的次数记在 pruned_n 上（可观测）；
  [7] 静态：organizer 里走目录/stat 在锁外。

跑法：python tools/tests/test_prune_dead.py
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_prune_")
os.makedirs(os.path.join(BASE, "downloads"), exist_ok=True)
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

# find_key() 只认「某块盘 downloads 下的一个条目」（绝对路径要过 _is_entry_path），
# 所以把这块测试盘整个搬到临时目录，别去碰真实的 /data 与 H:/lib。
o.DISKS[:] = [{"id": "d1", "root": BASE, "label": "d1"}]
o.DISK_DL["d1"] = os.path.join(BASE, "downloads")

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x")
    return path


def setup(key, files):
    rec = {"ok": True, "src": os.path.basename(key), "ts": 0, "hash": "a" * 40,
           "files": files}
    o._state["organized"] = {key: rec}
    o._SNAP["organized"] = {key: rec}
    o._save_state()
    return rec


def main():
    dlsrc = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    orgsrc = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()
    ui = open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()

    print("[1] 活文件保留、两边都没了的摘掉")
    key = os.path.join(BASE, "downloads", "cat", "pack1")
    os.makedirs(key, exist_ok=True)
    alive = touch(os.path.join(BASE, "lib", "pack1", "a.mkv"))
    src_ok = touch(os.path.join(key, "sub", "b.mkv"))       # 库内没了，但源还在
    files = [
        {"to": alive, "from": "a.mkv"},
        {"to": os.path.join(BASE, "lib", "pack1", "b.mkv"), "from": "b.mkv"},
        {"to": os.path.join(BASE, "lib", "pack1", "c.mkv"), "from": "c.mkv"},
    ]
    rec = setup(key, files)
    res = o.prune_dead_files(key)
    check(res.get("ok") is True, "摘空账成功", res)
    check(res.get("pruned") == 1, "只摘掉那 1 条两边都没了的", res.get("pruned"))
    check(res.get("left") == 2, "剩下 2 条（活文件 + 源还在的）", res.get("left"))
    stayed = [f.get("from") for f in (rec.get("files") or [])]
    check(stayed == ["a.mkv", "b.mkv"], "记录里的顺序与内容都对", stayed)
    check(os.path.isfile(alive) and os.path.isfile(src_ok), "盘上一个文件都没动")

    print("[2] 真的落盘了")
    disk = json.load(open(os.path.join(os.environ["STATE_DIR"], "organized.json"),
                          encoding="utf-8"))
    org = disk.get("organized") or {}
    got = [f.get("from") for f in (org.get(key, {}).get("files") or [])]
    check(got == ["a.mkv", "b.mkv"], "state 文件里也是摘过的版本", got)
    check(int(rec.get("pruned_n") or 0) == 1, "摘过的条数记在 pruned_n", rec.get("pruned_n"))
    check(bool(rec.get("pruned_at")), "留了 pruned_at 时间戳")

    print("[3] 没有空账时如实说 0")
    res = o.prune_dead_files(key)
    check(res.get("ok") is True and res.get("pruned") == 0,
          "再摘一次是 0（幂等）", res)

    print("[4] 整条都是空账 → 拒绝，绝不把记录摘空")
    key2 = os.path.join(BASE, "downloads", "cat", "pack2")
    os.makedirs(key2, exist_ok=True)
    files2 = [{"to": os.path.join(BASE, "lib", "pack2", "x.mkv"), "from": "x.mkv"},
              {"to": os.path.join(BASE, "lib", "pack2", "y.mkv"), "from": "y.mkv"}]
    rec2 = setup(key2, files2)
    res = o.prune_dead_files(key2)
    check(res.get("ok") is False, "整条空账被拒绝", res)
    check("删除" in str(res.get("error") or ""), "并且指明该走「删除」", res.get("error"))
    check(len(rec2.get("files") or []) == 2, "记录一条都没被摘掉",
          len(rec2.get("files") or []))

    print("[5] 不认识的记录 → 明确失败")
    res = o.prune_dead_files(os.path.join(BASE, "downloads", "cat", "nope"))
    check(res.get("ok") is False, "没找到就返回失败")
    check(res.get("error"), "带原因", res.get("error"))

    print("[6] 静态：organizer 侧（2026-11-26 资源账本重构后 prune 的 server 分支与"
          "摘空账 UI 按钮随旧 reconcile_act 下线，这里只钉 organizer 本体）")
    i = orgsrc.find("def prune_dead_files(")
    check(i > 0, "organizer 仍定义 prune_dead_files")
    pseg = orgsrc[i:i + 6000]
    check(pseg.index("with _lock:") > pseg.index("paths = lib_paths()"),
          "走目录/stat 都在锁外（不然主循环会被卡几秒）")

    print()
    print("通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    if BAD:
        for b in BAD:
            print("  \u2717 " + b)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())
