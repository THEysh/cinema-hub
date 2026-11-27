#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抢救出来的文件「归位」：把 _orphan/recN 下面认得出结构的子树搬回正常位置。

背景：H: 盘的 MFT 记录被写偏，`ntfs_rescue.py` 能读出**文件名和内容**，但有 44 个
父目录记录本身丢了，于是 9 千多个文件落在 `_orphan/rec39/…` 这种路径下。
实际打开看，`_orphan/rec39/media/tv/斗破苍穹/…` —— 也就是 rec39 就是那个 `lib`
目录，只是它的名字记录丢了。

这个脚本做两件事（都是搬目录，不动文件内容）：
  1. 对每个 `_orphan/recN`，看它下面有没有 `media` / `downloads` / `.finder` /
     `temp_dl` / `brush` 这类**认得出来的结构名**；有，就把这棵树当成一个 `lib`
     根，把它的子目录搬到目标根（如 `I:/lib`）；
  2. 剩下认不出来的，原样留在 `_orphan/`（不动，供人工判断），并打印清单。

用法：
    python tools/rescue_rehome.py "I:/recovered/H" "I:/lib" --dry-run
    python tools/rescue_rehome.py "I:/recovered/H" "I:/lib"
"""

import argparse
import os
import shutil
import sys

KNOWN = ("media", "downloads", ".finder", "temp_dl", "brush", "torrents")


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.1f %s" % (n, u)) if u != "B" else ("%d B" % n)
        n /= 1024.0
    return "%.1f TB" % n


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def find_roots(src):
    """返回 [(orphan_dir, [认得出的子目录名…])]。"""
    out = []
    orphan_root = os.path.join(src, "_orphan")
    if not os.path.isdir(orphan_root):
        return out
    for name in sorted(os.listdir(orphan_root)):
        d = os.path.join(orphan_root, name)
        if not os.path.isdir(d):
            continue
        try:
            kids = [k for k in os.listdir(d) if os.path.isdir(os.path.join(d, k))]
        except OSError:
            continue
        # 有的层级是 `lib/` 再往下才是 media/downloads，最多看三层
        hits = []
        for k in kids:
            if k in KNOWN:
                hits.append(k)
            else:
                for k2 in _subdirs(os.path.join(d, k), depth=2):
                    if k2 in KNOWN:
                        hits.append(k2)
        if hits:
            out.append((d, sorted(set(hits))))
    return out


def _subdirs(path, depth=2):
    if depth <= 0:
        return []
    try:
        names = os.listdir(path)
    except OSError:
        return []
    out = list(names)
    for n in names:
        p = os.path.join(path, n)
        if os.path.isdir(p):
            out.extend(_subdirs(p, depth - 1))
    return out


def move_dir(sub, dst, dry_run):
    """把 sub 搬到 dst；目标已存在就逐个名字并进去（不覆盖已有文件）。"""
    os.makedirs(dst, exist_ok=True)
    moved, skipped = 0, 0
    for name in os.listdir(sub):
        s = os.path.join(sub, name)
        d = os.path.join(dst, name)
        if not os.path.exists(d):
            if not dry_run:
                shutil.move(s, d)
            moved += 1
            continue
        if os.path.isdir(s) and os.path.isdir(d):
            # 目录级合并：逐个孩子再试一次
            for n2 in os.listdir(s):
                s2, d2 = os.path.join(s, n2), os.path.join(d, n2)
                if os.path.exists(d2):
                    skipped += 1
                else:
                    if not dry_run:
                        shutil.move(s2, d2)
                    moved += 1
        else:
            skipped += 1
    return moved, skipped


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("src", help="抢救输出根，如 I:/recovered/H")
    ap.add_argument("dst", help="目标根，如 I:/lib")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    roots = find_roots(args.src)
    print("在 %s 下找到 %d 棵能认出来的子树：" % (args.src, len(roots)))
    total_moved = total_skipped = 0
    for d, hits in roots:
        size = dir_size(d)
        print("  %-28s 认得：%-40s %8s" % (os.path.basename(d), ",".join(hits),
                                          human(size)))
        for name in hits:
            sub = os.path.join(d, name)
            if not os.path.isdir(sub):
                continue
            m, s = move_dir(sub, os.path.join(args.dst, name), args.dry_run)
            total_moved += m
            total_skipped += s
    print("\n%s：搬过去 %d 项，目标已存在跳过 %d 项"
          % ("[dry-run]" if args.dry_run else "完成", total_moved, total_skipped))
    left = [n for n in (os.listdir(os.path.join(args.src, "_orphan"))
                        if os.path.isdir(os.path.join(args.src, "_orphan")) else [])]
    if left:
        print("仍在 _orphan/ 下的 %d 项（认不出结构，需人工看）：" % len(left))
        for n in left[:20]:
            print("   " + n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
