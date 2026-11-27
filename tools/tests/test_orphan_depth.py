# -*- coding: utf-8 -*-
"""空壳清理的深度上限（长期测试第 3 轮）。

现场：H:/lib/media/other/2026精品收藏 各种原档经典作品大合集413V316P 在 Jellyfin 里
是个空白条目 —— 整棵树里一个视频都没有（du 显示 0），但它是
「<合集>/精选情侣自拍 4/泄密/<空目录>」这种 4 层嵌套，而 _only_aux_deep 的深度上限
原来是 3：第 4 层直接返回 False，于是开机清理跑了无数次都不碰它。

这个文件钉住：
  [1] 5 层纯空目录 -> 清掉（这就是那个空壳的形态）
  [2] 5 层里只有海报/nfo -> 清掉
  [3] 5 层里有一个真视频 -> 必须留着
  [4] 深层有软链 -> 必须留着（软链可能指向别处的真视频）
  [5] 台账里记着的目录 -> 一律不碰（哪怕看着像空壳）

跑法：python tools/tests/test_orphan_depth.py
"""

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_orphan_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "CLEAN_ORPHAN_DIRS": "1",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def deep(base, levels):
    p = base
    for i in range(levels):
        p = os.path.join(p, "第%d层" % (i + 1))
        os.makedirs(p, exist_ok=True)
    return p


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def main():
    d1 = os.path.join(BASE, "d1")
    media = os.path.join(d1, "media")
    os.makedirs(os.path.join(media, "movies"), exist_ok=True)
    o.DISKS = [{"id": "d1", "root": d1, "media": media}]
    o._state["organized"] = {}
    o._snap_refresh()

    shell = os.path.join(media, "movies", "空壳合集")
    deep(shell, 5)                     # 5 层纯空目录（比原来的上限多 2 层）
    with_vid = os.path.join(media, "movies", "有片的")
    touch(os.path.join(deep(with_vid, 5), "正片.mkv"), b"\x1a\x45\xdf\xa3" + b"v" * 64)
    with_pic = os.path.join(media, "movies", "只有图的")
    touch(os.path.join(deep(with_pic, 5), "poster.jpg"), b"jpg")
    with_link = os.path.join(media, "movies", "深层软链")
    target = os.path.join(BASE, "真视频.mkv")
    touch(target, b"real")
    link_ok = True
    try:
        os.symlink(target, os.path.join(deep(with_link, 5), "链接.mkv"))
    except (OSError, NotImplementedError):
        link_ok = False
        shutil.rmtree(with_link, ignore_errors=True)

    known = os.path.join(media, "movies", "台账里记着的")
    deep(known, 5)
    o._state["organized"] = {
        os.path.join(d1, "downloads", "movies", "x"): {
            "ok": True, "kind": "movies", "target": known,
            "files": [{"from": "x.mkv", "to": os.path.join(known, "第1层", "x.mkv"),
                       "state": "linked"}]},
    }
    o._snap_refresh()

    removed = o.cleanup_orphan_dirs()
    names = set(os.path.basename(p) for p in removed)
    check("空壳合集" in names, "5 层纯空目录被清掉了（现场那个空壳的形态）", removed)
    check(not os.path.exists(shell), " 目录真的没了")
    check("只有图的" in names, "5 层只有海报的也被清掉", removed)
    check(os.path.isdir(known), "台账里记着的目录不碰（哪怕整棵看着像空壳）")
    check(os.path.isdir(with_vid) and os.path.isfile(
        os.path.join(deep(with_vid, 5), "正片.mkv")), "有视频的 5 层目录必须留着")
    if link_ok:
        check(os.path.isdir(with_link), "深层软链的目录必须留着（可能指向真视频）")
    else:
        print("  （跳过软链一项：这台机器不让建符号链接）")

    print("\n通过 %d 项，失败 %d 项" % (len(OK), len(FAILED)))
    for m in FAILED:
        print("  \u2717 " + m)
    return 0 if not FAILED else 1


if __name__ == "__main__":
    code = main()
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(code)
