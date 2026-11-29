#!/usr/bin/env python3
"""Regression tests for Season 00 handling, incremental show-root nesting prevention,
and multi-season library grouping.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, TOOLS)

import organizer as O

FAILS = 0


def check(cond, msg):
    global FAILS
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗ FAIL:", msg)
        FAILS += 1


def main():
    print("[1] _per_file_targets supports Season 00 (Specials) + regular seasons")
    dest = "/data/media/tv/斗破苍穹"
    vids = [
        "/data/downloads/tv/国漫/斗破苍穹/DouPoCangQiongS00E01.mp4",
        "/data/downloads/tv/国漫/斗破苍穹/DouPoCangQiongS00E24.mp4",
        "/data/downloads/tv/国漫/斗破苍穹/DouPoCangQiongS01E01.mp4",
        "/data/downloads/tv/国漫/斗破苍穹/DouPoCangQiongS04E24.mp4",
    ]
    res = O._per_file_targets("斗破苍穹", vids, vids, None, dest, tmdb_id=None)
    check(len(res) == 4, f"all 4 files mapped ({len(res)})")
    check(res[vids[0]].replace("\\", "/") == "/data/media/tv/斗破苍穹/Season 00/斗破苍穹 S00E01.mp4",
          f"S00E01 -> Season 00: {res.get(vids[0])}")
    check(res[vids[1]].replace("\\", "/") == "/data/media/tv/斗破苍穹/Season 00/斗破苍穹 S00E24.mp4",
          f"S00E24 -> Season 00: {res.get(vids[1])}")
    check(res[vids[2]].replace("\\", "/") == "/data/media/tv/斗破苍穹/Season 01/斗破苍穹 S01E01.mp4",
          f"S01E01 -> Season 01: {res.get(vids[2])}")
    check(res[vids[3]].replace("\\", "/") == "/data/media/tv/斗破苍穹/Season 04/斗破苍穹 S04E24.mp4",
          f"S04E24 -> Season 04: {res.get(vids[3])}")

    # Even if season_guess=1 is passed, S00 must NOT be overwritten by truthiness bug
    res2 = O._per_file_targets("斗破苍穹", [vids[0]], [vids[0]], 1, dest, tmdb_id=None)
    check(res2[vids[0]].replace("\\", "/") == "/data/media/tv/斗破苍穹/Season 00/斗破苍穹 S00E01.mp4",
          f"season_guess=1 does not clobber S00: {res2.get(vids[0])}")

    print("[2] _topup_entry prefers prev['dest'] show root and never nests Season inside raw subdir")
    tmp = tempfile.mkdtemp(prefix="mpj_s00_topup_")
    orig_disks = list(O.DISKS)
    try:
        O.DISKS[:] = [{"id": "d1", "root": tmp, "label": "D1"}]
        src_dir = os.path.join(tmp, "downloads", "tv", "斗破苍穹")
        show_dest = os.path.join(tmp, "media", "tv", "斗破苍穹")
        raw_sub = os.path.join(show_dest, "斗破苍穹S00")
        os.makedirs(src_dir, exist_ok=True)
        os.makedirs(raw_sub, exist_ok=True)
        # Create valid dummy MP4 files (>1KB) so gate_files passes
        mp4_hdr = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00" * 2048
        f_old = os.path.join(src_dir, "DouPoCangQiongS00E01.mp4")
        f_new = os.path.join(src_dir, "DouPoCangQiongS01E01.mp4")
        with open(f_old, "wb") as fh:
            fh.write(mp4_hdr)
        with open(f_new, "wb") as fh:
            fh.write(mp4_hdr)
        old_dst = os.path.join(raw_sub, "DouPoCangQiongS00E01.mp4")
        os.link(f_old, old_dst)
        prev = {
            "src": "斗破苍穹",
            "category": "tv",
            "kind": "tv",
            "target": old_dst,
            "dest": show_dest,
            "meta": {"title": "斗破苍穹", "kind": "tv"},
            "files": [{"from": "DouPoCangQiongS00E01.mp4", "to": old_dst, "state": "linked"}],
        }
        rec = O._topup_entry(src_dir, prev, allow_busy=True)
        check(rec is not None, "_topup_entry linked new episode")
        new_to = [f["to"].replace("\\", "/") for f in (prev.get("files") or []) if "S01E01" in f["from"]]
        expected_s01 = os.path.join(show_dest, "Season 01", "斗破苍穹 S01E01.mp4").replace("\\", "/")
        check(new_to == [expected_s01], f"S01E01 placed at show root Season 01 (not nested): {new_to}")
    finally:
        O.DISKS[:] = orig_disks

    print("[3] _cjk_en_split extracts CJK head & English tail for 2-3 word PT titles")
    check(O._cjk_en_split("海贼王 One Piece") == ("海贼王", "One Piece"),
          f"2-word English split: {O._cjk_en_split('海贼王 One Piece')}")
    check(O._cjk_en_split("斗破苍穹年番 Fights Break Sphere") == ("斗破苍穹", "Fights Break Sphere"),
          f"3-word + 年番 suffix stripped: {O._cjk_en_split('斗破苍穹年番 Fights Break Sphere')}")
    check(O._cjk_en_split("三体 2") == ("", ""),
          f"short numeric suffix not falsely split: {O._cjk_en_split('三体 2')}")

    print("[4] Frontend LibraryDetailModal & LibraryPage checks")
    modal_src = open(
        os.path.join(ROOT, "web", "src", "components", "library", "LibraryDetailModal.tsx"),
        encoding="utf-8",
    ).read()
    lib_src = open(
        os.path.join(ROOT, "web", "src", "pages", "LibraryPage.tsx"),
        encoding="utf-8",
    ).read()
    check("分季剧集清单" in modal_src and "setActiveSeason" in modal_src, "LibraryDetailModal has season tabs")
    check("特别篇 S00" in modal_src, "Season 00 labeled as 特别篇 S00")
    check("selectedKey" in lib_src, "LibraryPage tracks live selectedKey (no stale modal snapshot)")

    print(f"\nResult: {'ALL PASSED' if FAILS == 0 else f'{FAILS} FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
