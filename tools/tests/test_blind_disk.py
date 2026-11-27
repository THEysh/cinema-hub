# -*- coding: utf-8 -*-
"""媒体库「只坏了一小块」时的盘上走查（长期测试第四十二轮）。

9p / USB 盘的故障常常是「大部分能读、某个子目录 EIO」。
这时盘还是 online，但那棵子树的文件一个都没读到 —— 如果把「没读到」当成
「盘上没有」，界面会看着像「几百个文件被删了」。

`disk_paths()` 的 `bad_roots` 就是为这件事准备的：哪个根没走完，那个根下的结论
只能是「不知道」（跳过），不能是 0。

跑法：python tools/tests/test_blind_disk.py
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_blind_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "", "TMDB_API_KEY": "",
    "FINDER_WARM": "0", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})

import organizer as o   # noqa: E402
import server           # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def disk_setup():
    d1 = os.path.join(TMP, "d1")
    d2 = os.path.join(TMP, "d2")
    for r in (d1, d2):
        os.makedirs(os.path.join(r, "media", "tv"), exist_ok=True)
        open(os.path.join(r, "media", "tv", "某剧 S01E01.mkv"), "wb").write(b"x" * 16)
    o.DISKS[:] = [{"id": "d1", "root": d1, "label": "d1"},
                  {"id": "d2", "root": d2, "label": "d2"}]
    o.MEDIA_ROOT = os.path.join(d1, "media")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(d1, "media", k)
    return d1, d2


def _norm(s):
    return os.path.normpath(s)


def main():
    d1, d2 = disk_setup()
    m1 = os.path.join(d1, "media")
    m2 = os.path.join(d2, "media")
    gone = os.path.join(TMP, "gone", "media")   # 盘掉线：整根算「没走到」
    # 生产环境是 Linux 容器（/data），_onerr 用「r + "/"」归因子目录错误；
    # 这里用正斜杠根，走的是同一条真实代码路径
    m1f, m2f, gonef = (p.replace("\\", "/") for p in (m1, m2, gone))

    print("[1] disk_paths：没走完的根进 bad_roots，别的盘照常走")
    server.disk_set_drop()
    real_walk = os.walk

    def fake_walk(root, onerror=None, *a, **k):
        if _norm(root) == _norm(m2):
            # 模拟 9p 上某个子目录 EIO：os.walk 靠 onerror 回调报上来
            err = OSError("EIO")
            err.filename = m2f + "/tv"
            if onerror:
                onerror(err)
            return iter([])          # 这棵没走到：一个路径都没有
        return real_walk(root, onerror=onerror)

    os.walk = fake_walk
    try:
        paths, bad = server.disk_paths([m1f, m2f, gonef], ttl=0)
    finally:
        os.walk = real_walk
    npaths = {_norm(p) for p in paths}
    nbad = {_norm(b) for b in bad}
    check(_norm(os.path.join(m1, "tv", "某剧 S01E01.mkv")) in npaths,
          "d1 正常走完，文件在集合里")
    check(all(_norm(os.path.join(m2, "tv", "某剧 S01E01.mkv")) not in p for p in npaths),
          "d2 下的文件没有出现（没走到 ≠ 没有别的盘的结论）")
    check(_norm(m2) in nbad, "EIO 的根被记进 bad_roots", nbad)
    check(_norm(gone) in nbad, "掉线的整根也进 bad_roots（不是当 0）", nbad)
    check(_norm(m1) not in nbad, "走完的根不在 bad_roots 里", nbad)

    print("\n[2] disk_set_drop：清缓存后重新走，结论跟盘的实际状态一致")
    server.disk_set_drop()
    paths2, bad2 = server.disk_paths([m1], ttl=0)
    check(_norm(os.path.join(m1, "tv", "某剧 S01E01.mkv")) in {_norm(p) for p in paths2},
          "正常盘的文件在集合里")
    check(not bad2, "没有根被记 bad", bad2)

    print("\n[3] 幽灵条目：没走完的根下，一个都不许判幽灵")
    all_files = {os.path.join(m1, "tv", "某剧 S01E01.mkv")}   # d2 那棵没走到
    items = [{"Id": "e1", "Type": "Episode", "Name": "某剧 S01E01",
              "Path": "/media/d2/tv/某剧 S01E01.mkv"},
             {"Id": "e2", "Type": "Episode", "Name": "某剧 S01E01",
              "Path": "/media/tv/某剧 S01E01.mkv"}]
    o.JF_URL = "http://jf.fake"
    o.JF_KEY = "k"
    o.JF_MEDIA_ROOT = "/media"
    o.all_media_roots = (lambda: [os.path.join(m1, k) for k in ("tv", "movies", "adult")]
                         + [os.path.join(m2, k) for k in ("tv", "movies", "adult")])
    kind2 = [r for r in o.all_media_roots() if os.path.normpath(r).startswith(os.path.normpath(d2))]
    o._DISK_WALKER[0] = lambda roots: ({os.path.normpath(x) for x in all_files},
                                       {os.path.normpath(r) for r in kind2})

    class R:
        def __init__(self, payload=b"{}"):
            self.p = payload

        def read(self):
            return self.p

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    import json
    o.OPENER.open = lambda req, timeout=None: R(json.dumps({"Items": items}).encode())
    g = o.jf_ghost_scan()
    names = [i.get("Name") for i in g.get("items") or []]
    check(not names, "没有误判幽灵", names)
    check((g.get("skipped") or 0) >= 1, "d2 那条被算进 skipped", g.get("skipped"))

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
