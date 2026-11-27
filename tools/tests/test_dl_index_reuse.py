# -*- coding: utf-8 -*-
"""下载区索引的「一次判定只走一遍」—— 一次对账不能把同一个目录走 495 次。

背景（2026-11-26 现场）：删掉 308 个重复文件之后，某条记录的 107 个文件在库里彻底
只剩账，检查页的 dead 段从 3 秒变成 248 秒（can 段也慢到 33 秒）。根因不是 stat、
也不是目录遍历本身变慢：dead_entries() 对每个「两处都没了」的文件都现走一遍
「basename -> 路径」全表，同一个目录被走了 **495 次**、白花 214 秒
（instrument 实测：dl_index calls=495 total=214.0s）。

修法不是加跨请求缓存（那样「刚建/刚删的文件」会看不见，判「同名多义」就不可靠了
—— 缓存版当场被 test_reclaim 抓红），而是**把索引交给调用方，在一次判定里复用**。

这个文件钉住的东西：
  [1] _dl_locate(key, name, idx=None)：给了 idx 就不再走目录；
  [2] 一条记录里问 60 个文件 —— 只走一遍目录；
  [3] 语义一点没变：直拼优先、唯一命中、同名多义返回空；
  [4] dead_entries() 端到端：60 个死文件只走一遍下载目录；
  [5] 没有跨请求缓存（源码里不许再出现 _DL_WALK / DL_WALK_TTL）；
  [6] 静态：dead_entries 里确实是「先看直拼、再借用同一个 idx」。

跑法：python tools/tests/test_dl_index_reuse.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_dlidx_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


class Counter:
    """数「走了几遍目录」：包住 os.walk 并记每次调用的起点。"""

    def __init__(self):
        self.n = 0
        self._real = os.walk

    def __enter__(self):
        o.os.walk = self._wrap
        return self

    def __exit__(self, *exc):
        o.os.walk = self._real
        return False

    def _wrap(self, top, *a, **k):
        self.n += 1
        return self._real(top, *a, **k)


def tree(root, names):
    for n in names:
        p = os.path.join(root, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"x")
    return root


def main():
    src = open(os.path.join(TOOLS, "organizer.py"), encoding="utf-8").read()

    print("[1] 给了索引就不再走目录")
    pack = tree(os.path.join(BASE, "dl", "pack1"), ["a.mkv", "sub/b.mkv"])
    with Counter() as c:
        o._dl_locate(pack, "a.mkv")          # 直拼就命中，不该走目录
    check(c.n == 0, "直拼命中时不走目录", c.n)
    with Counter() as c:
        o._dl_locate(pack, "b.mkv")          # 需要索引：走一遍
    check(c.n == 1, "不带 idx 时自己走一遍", c.n)
    idx = o._dl_index(pack)
    with Counter() as c:
        for _ in range(5):
            o._dl_locate(pack, "b.mkv", idx)
    check(c.n == 0, "带 idx 时一次都不走", c.n)
    check(o._dl_locate(pack, "b.mkv", idx) == os.path.join(pack, "sub", "b.mkv"),
          "带 idx 也能按 basename 找回来")

    print("[2] 一条记录里问 60 个文件 —— 只走一遍")
    big = tree(os.path.join(BASE, "dl", "pack2"),
               ["real/f%03d.mkv" % i for i in range(60)])
    with Counter() as c:
        cache = None
        for i in range(60):
            frm = "f%03d.mkv" % i
            if cache is None and not os.path.isfile(os.path.join(big, frm)):
                cache = o._dl_index(big)     # 与 dead_entries 同一写法
            o._dl_locate(big, frm, cache)
    check(c.n == 1, "60 个文件只走 1 遍目录（旧代码 60 遍）", c.n)

    print("[3] 语义没变：直拼优先 / 同名多义返回空")
    dup = tree(os.path.join(BASE, "dl", "pack3"), ["1.jpg", "p/1.jpg"])
    check(o._dl_locate(dup, "1.jpg") == os.path.join(dup, "1.jpg"),
          "顶层直拼优先（不因为同名多义就放弃）")
    check(os.path.normpath(o._dl_locate(dup, "p/1.jpg"))
          == os.path.normpath(os.path.join(dup, "p", "1.jpg")),
          "带子目录的 from 直拼能命中")
    amb = tree(os.path.join(BASE, "dl", "pack3b"), ["x/2.jpg", "y/2.jpg"])
    aidx = o._dl_index(amb)
    check(o._dl_locate(amb, "2.jpg") == "", "两处同名 → 返回空（猜错就是删错）")
    check(o._dl_locate(amb, "2.jpg", aidx) == "", "带 idx 时同名多义同样返回空")

    print("[4] dead_entries 端到端：60 个死文件只走一遍")
    key = tree(os.path.join(BASE, "dl", "pack4"),
               ["other/z%03d.dat" % i for i in range(5)])
    keep = tree(os.path.join(BASE, "lib", "pack4"), ["keep.mkv"])
    files = [{"to": os.path.join(keep, "keep.mkv"), "from": "keep.mkv"}]
    for i in range(60):
        files.append({"to": "/lib/gone/f%03d.mkv" % i, "from": "f%03d.mkv" % i})
    rec = {"ok": True, "src": "pack4", "ts": 0, "hash": "", "files": files}
    o._state["organized"] = {key: rec}
    o._SNAP["organized"] = {key: rec}     # 跨线程遍历读的是快照（见 _org_items）
    o.STALE_GRACE = 0
    old = (o.lib_paths, o._media_root_alive, o._disk_alive, o.skip_unknown_disk)
    o.lib_paths = lambda: {os.path.normpath(os.path.join(keep, "keep.mkv"))}
    o._media_root_alive = lambda: True
    o._disk_alive = lambda _i: True
    o.skip_unknown_disk = lambda _p, _d: (False, [])
    try:
        with Counter() as c:
            dead = o.dead_entries()
        check(len(dead) == 60, "60 个「两处都没了」的文件都被识别", len(dead))
        check(c.n == 1, "整条记录只走 1 遍下载目录（旧代码 60 遍）", c.n)
    finally:
        (o.lib_paths, o._media_root_alive, o._disk_alive,
         o.skip_unknown_disk) = old
        o._state["organized"] = {}
        o._SNAP["organized"] = {}

    print("[5] 不做跨请求缓存")
    check("_DL_WALK" not in src and "DL_WALK_TTL" not in src,
          "源码里没有跨请求缓存（刚建/刚删的文件必须立刻看得见）")
    check("def _dl_locate(key, name, idx=None)" in src,
          "_dl_locate 接受 idx 参数")

    print("[6] 静态：dead_entries 用的是「同一个 idx」")
    i = src.find("def dead_entries(")
    seg = src[i:i + 4000]
    check("if idx is None and not os.path.isfile(os.path.join(key, frm))" in seg,
          "先看直拼、再决定要不要走目录")
    check("dl = _dl_locate(key, frm, idx)" in seg, "把同一个索引交给 _dl_locate")
    check(seg.index("dl = _dl_locate(key, frm, idx)")
          < seg.index("cand = idx.get("), "复用发生在按 basename 兜底之前")

    print()
    print("通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    if BAD:
        for b in BAD:
            print("  \u2717 " + b)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())
