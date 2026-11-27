# -*- coding: utf-8 -*-
"""Jellyfin 扫库进行中 / 半成品数据时，「清理幽灵条目」不许误伤（长期测试第四十一轮）。

`DELETE /Items/{id}` 在 Jellyfin 里会**连磁盘文件一起删**，并且向下级联
（删 Season 会把整季的 Episode 文件删掉）——11-17 那次事故就是这么来的。

所以「Path 为空」只能作为**叶子**条目（Movie/Episode/Video/... ）判幽灵的依据。
容器（Series/Season/Folder/BoxSet/PhotoAlbum/...）的 Path 为空可能只是因为
Jellyfin 正在扫库、或者它本来就是虚拟目录，而它的子条目文件好好地在盘上。

跑法：python tools/tests/test_jf_midscan.py
"""

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_jfmid_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://jf.fake", "JELLYFIN_API_KEY": "k", "TMDB_API_KEY": "",
    "FINDER_WARM": "0", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})

ROOT = os.path.join(TMP, "media")
for _k in ("tv", "movies", "adult", "other", "books", "music"):
    os.makedirs(os.path.join(ROOT, _k), exist_ok=True)
VIDEO = os.path.join(ROOT, "tv", "某剧", "Season 01", "某剧 S01E01.mkv")
os.makedirs(os.path.dirname(VIDEO), exist_ok=True)
with open(VIDEO, "wb") as fh:
    fh.write(b"\x1a\x45\xdf\xa3" + b"m" * 512)

import organizer as o  # noqa: E402

o.DISKS[:] = [{"id": "d1", "root": TMP, "label": "d1"}]
o.MEDIA_ROOT = ROOT
for _k in ("tv", "movies", "adult", "other", "books", "music"):
    o.KIND_DIRS[_k] = os.path.join(ROOT, _k)
o.JF_MEDIA_ROOT = "/media"
o._DISK_WALKER[0] = None          # 退回逐个 exists（测试里没有 server 注入）
o.all_media_roots = lambda: [ROOT]

FAILED = []
DELETED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def fake_jf(items):
    class R:
        def __init__(self, payload=b"{}"):
            self.p = payload

        def read(self):
            return self.p

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        url = getattr(req, "full_url", str(req))
        if getattr(req, "method", "GET") == "DELETE":
            DELETED.append(url)
            return R(b"")
        return R(json.dumps({"Items": items}).encode())

    o.OPENER.open = opener


def run(items):
    fake_jf(items)
    DELETED.clear()
    g = o.jf_ghost_scan()
    res = o.jf_purge_missing()
    return g, res, list(DELETED)


def main():
    print("[1] 扫库进行中：父级没 Path、子条目文件还在")
    g, res, dele = run([
        {"Id": "s1", "Type": "Series", "Name": "某剧", "Path": None},
        {"Id": "se1", "Type": "Season", "Name": "Season 01", "Path": ""},
        {"Id": "e1", "Type": "Episode", "Name": "某剧 S01E01",
         "Path": "/media/tv/某剧/Season 01/某剧 S01E01.mkv"},
    ])
    check(g.get("ok") is True, "扫描成功")
    check(not g.get("items"), "没有把父级当幽灵", [i.get("Name") for i in g.get("items") or []])
    check(g.get("no_path") == 2, "并把「2 个容器没 Path」单独计数", g.get("no_path"))
    check(not dele, "一个 DELETE 都没发", dele)
    check(os.path.exists(VIDEO), "盘上的视频还在")

    print("\n[2] 叶子条目的 Path 确实不存在：要删")
    g, res, dele = run([{"Id": "e2", "Type": "Episode", "Name": "某剧 S01E09",
                         "Path": "/media/tv/某剧/Season 01/某剧 S01E09.mkv"}])
    check([i.get("Name") for i in g.get("items") or []] == ["某剧 S01E09"],
          "判成幽灵", [i.get("Name") for i in g.get("items") or []])
    check(len(dele) == 1 and dele[0].endswith("/e2"), "发了 1 个 DELETE", dele)
    check(os.path.exists(VIDEO), "没有连带删掉还在盘上的别的文件")

    print("\n[3] 虚拟目录（Folder / BoxSet / PhotoAlbum）Path 为空：跳过")
    g, res, dele = run([
        {"Id": "f1", "Type": "Folder", "Name": "合集目录", "Path": None},
        {"Id": "b1", "Type": "BoxSet", "Name": "系列合集", "Path": None},
        {"Id": "p1", "Type": "PhotoAlbum", "Name": "影集", "Path": None},
    ])
    check(not g.get("items"), "三个都没当幽灵", [i.get("Name") for i in g.get("items") or []])
    check(not dele, "没有 DELETE", dele)
    check(g.get("no_path") == 3, "no_path 记了 3 个", g.get("no_path"))

    print("\n[4] 真幽灵的照片仍然能删（叶子类型不受影响）")
    g, res, dele = run([{"Id": "ph1", "Type": "Photo", "Name": "poster.jpg",
                         "Path": "/media/adult/某/post.jpg"}])
    check([i.get("Name") for i in g.get("items") or []] == ["poster.jpg"],
          "照片判成幽灵", [i.get("Name") for i in g.get("items") or []])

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
