# -*- coding: utf-8 -*-
"""第 66 轮：成人库的本地封面「大小写 / 后缀」认不出来（F-70）。

`adult_cover_path()` 以前按固定小写名字（`folder.jpg` `poster.jpg` `cover.jpg`
`fanart.jpg`）逐个 `os.path.isfile()`。媒体库在 NTFS 上，但容器经 9p 读，**查找是
大小写敏感的** —— `Folder.jpg`、`Poster.JPG`、`Cover.PNG` 全都认不到，成人卡片就没封面，
而 Jellyfin 自己认得（它列目录比对）。

改成列一次目录、按小写比，顺带支持 `.jpeg` / `.png`。
"""
import io
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402
import server as S  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def touch(path, data=b"\xff\xd8\xff\xe0" + b"x" * 64):
    with open(path, "wb") as fh:
        fh.write(data)


def main():
    tmp = tempfile.mkdtemp(prefix="mpj_cover_")
    real_kind_dirs = O.kind_dirs
    try:
        # 把「成人库根」指到临时目录
        O.kind_dirs = lambda kind: [tmp] if kind == "adult" else []
        pkg = os.path.join(tmp, "某合集")
        os.makedirs(pkg)

        # [1] 以前认不到的写法
        for name in ("Folder.jpg", "Poster.JPG", "cover.png", "Fanart.JPEG"):
            for f in os.listdir(pkg):
                os.remove(os.path.join(pkg, f))
            touch(os.path.join(pkg, name))
            got = S.adult_cover_path("某合集")
            check(bool(got) and os.path.basename(got) == name,
                  "认得 %s（%r）" % (name, os.path.basename(got or "")))

        # [2] 优先级：folder > poster > cover > fanart
        for f in os.listdir(pkg):
            os.remove(os.path.join(pkg, f))
        touch(os.path.join(pkg, "fanart.jpg"))
        touch(os.path.join(pkg, "cover.jpg"))
        touch(os.path.join(pkg, "poster.jpg"))
        touch(os.path.join(pkg, "folder.jpg"))
        check(os.path.basename(S.adult_cover_path("某合集")) == "folder.jpg",
              "folder.jpg 优先")
        os.remove(os.path.join(pkg, "folder.jpg"))
        check(os.path.basename(S.adult_cover_path("某合集")) == "poster.jpg",
              "去掉 folder 后 poster 优先")

        # [3] 非图片后缀不算封面，别把 folder.txt 当封面
        for f in os.listdir(pkg):
            os.remove(os.path.join(pkg, f))
        touch(os.path.join(pkg, "folder.txt"))
        check(S.adult_cover_path("某合集") == "", "folder.txt 不算封面")

        # [4] 没有封面 → 空串（不要抛）
        for f in os.listdir(pkg):
            os.remove(os.path.join(pkg, f))
        check(S.adult_cover_path("某合集") == "", "没有封面返回空串")

        # [5] 路径穿越 / NUL / 空 → 空串，且不能读到库外
        outside = os.path.join(tempfile.mkdtemp(prefix="mpj_out_"), "x")
        os.makedirs(outside, exist_ok=True)
        touch(os.path.join(outside, "folder.jpg"))
        check(S.adult_cover_path("../x") == "", ".. 穿越被挡")
        check(S.adult_cover_path("a\x00b") == "", "NUL 被挡（不抛）")
        check(S.adult_cover_path("") == "", "空参数返回空")
        check(S.adult_cover_path("某/../../x") == "", "多级穿越被挡")

        # [6] 子目录里的封面也算（qB 包常见 合集/CHS/folder.jpg 不算，只认条目根）
        touch(os.path.join(pkg, "Folder.png"))
        ok = os.path.basename(S.adult_cover_path("某合集"))
        check(ok == "Folder.png", "根目录的 Folder.png 认得（%r）" % ok)

        # [7] 线上真实数据：现有成人条目里有多少个能拿到封面
        O.kind_dirs = real_kind_dirs
        roots = O.kind_dirs("adult")
        found, total = 0, 0
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                names = sorted(os.listdir(root))
            except OSError:
                continue
            for nm in names:
                p = os.path.join(root, nm)
                if not os.path.isdir(p):
                    continue
                total += 1
                if S.adult_cover_path(nm):
                    found += 1
        print("  · 线上成人条目 %d 个，能拿到本地封面 %d 个" % (total, found))
        check(True, "线上统计完成（这条只记录事实，不做断言）")
    finally:
        O.kind_dirs = real_kind_dirs
        shutil.rmtree(tmp, ignore_errors=True)

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
