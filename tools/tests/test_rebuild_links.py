#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""库内链接重建 `organizer.rebuild_links()`（迭代 B9）。

两个真实场景：①换盘（`docs/MIGRATE-TO-I.md`，硬链接不能跨卷，媒体库那侧必须重建）；
②库侧被外部删掉（记录还在、下载区还在，Jellyfin 里整集消失）。

本测试钉住：
  [1] dry_run 只统计不动手
  [2] 真跑：库内缺失的文件被重新链成硬链接（同 inode）
  [3] 已存在的文件不动（不覆盖、不重复建）
  [4] 大小对不上 → 计入 mismatch，不建
  [5] 下载区没有源 → 计入 nosrc
  [6] 同名多义（合集包里两个 `a.mkv`）→ 按相对路径精确匹配，不张冠李戴
  [7] 记录里改过名（相对路径对不上）→ 退回 basename，唯一命中才用
  [8] 只建不删：跑完记录、下载区都原样

跑法：python tools/tests/test_rebuild_links.py
"""

import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_rbl_")
os.environ.update({"STATE_DIR": os.path.join(BASE, "state"),
                   "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
                   "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "",
                   "FINDER_WARM": "0", "SETTLE_SECONDS": "0",
                   "FINDER_DISKS": os.path.join(BASE, "d1")})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as O       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


def mkfile(path, n=100):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with io.open(path, "wb") as f:
        f.write(b"x" * n)
    return path


def setup(recs):
    O._state = {"organized": dict(recs), "jf_ts": 0, "ignored": set(), "bad_files": {}}
    O.lib_drop()


def main():
    dl = os.path.join(BASE, "downloads", "Pack")
    lib = os.path.join(BASE, "media", "adult", "Pack")
    os.makedirs(lib, exist_ok=True)

    # 下载区：完整的三份文件
    a = mkfile(os.path.join(dl, "甲", "a.mkv"), 200)
    b = mkfile(os.path.join(dl, "乙", "b.mkv"), 300)
    c = mkfile(os.path.join(dl, "海报.jpg"), 50)

    rec = {
        "hash": "h" * 40, "kind": "adult", "category": "adult/movies",
        "target": lib, "dest": lib, "src": "Pack",
        "files": [
            {"from": "a.mkv", "to": os.path.join(lib, "甲", "a.mkv"), "size": 200, "state": "ok"},
            {"from": "b.mkv", "to": os.path.join(lib, "乙", "b.mkv"), "size": 300, "state": "ok"},
            {"from": "海报.jpg", "to": os.path.join(lib, "海报.jpg"), "size": 50, "state": "ok"},
        ],
    }
    setup({dl: rec})

    print("[1] dry_run 只统计")
    r = O.rebuild_links(dry_run=True)
    check(r["checked"] == 3, "检查 3 个文件", r)
    check(r["rebuilt"] == 3 and r["exists"] == 0, "3 个都要重建", r)
    check(not os.path.exists(os.path.join(lib, "甲", "a.mkv")), "dry_run 真没动手")

    print()
    print("[2] 真跑：链回原位、同 inode、不占双份")
    r2 = O.rebuild_links(dry_run=False)
    check(r2["rebuilt"] == 3, "重建 3 个", r2)
    made = os.path.join(lib, "甲", "a.mkv")
    check(os.path.exists(made), "库内文件回来了")
    check(os.stat(made).st_ino == os.stat(a).st_ino, "是硬链接（同 inode）")
    check(os.stat(made).st_nlink >= 2, "nlink ≥ 2")

    print()
    print("[3] 再跑一次：已存在的跳过，不重复建")
    r3 = O.rebuild_links(dry_run=False)
    check(r3["rebuilt"] == 0 and r3["exists"] == 3, "全部跳过", r3)

    print()
    print("[4] 大小对不上 → mismatch，不建")
    mkfile(os.path.join(dl, "乙", "b.mkv"), 999)      # 尺寸变了
    os.remove(os.path.join(lib, "乙", "b.mkv"))
    r4 = O.rebuild_links(dry_run=False)
    check(r4["mismatch"] == 1, "记进 mismatch", r4)
    check(not os.path.exists(os.path.join(lib, "乙", "b.mkv")), "没把错的链进去")

    print()
    print("[5] 下载区没有源 → nosrc")
    os.remove(os.path.join(dl, "海报.jpg"))
    os.remove(os.path.join(lib, "海报.jpg"))
    r5 = O.rebuild_links(dry_run=False)
    check(r5["nosrc"] >= 1, "记进 nosrc", r5)

    print()
    print("[6] 同名多义：按相对路径精确匹配")
    dl2 = os.path.join(BASE, "downloads", "Pack2")
    lib2 = os.path.join(BASE, "media", "adult", "Pack2")
    os.makedirs(lib2, exist_ok=True)
    mkfile(os.path.join(dl2, "甲", "same.mkv"), 111)
    mkfile(os.path.join(dl2, "乙", "same.mkv"), 222)
    rec2 = {"hash": "g" * 40, "kind": "adult", "target": lib2, "src": "Pack2",
            "files": [
                {"from": "same.mkv", "to": os.path.join(lib2, "乙", "same.mkv"), "size": 222},
                {"from": "same.mkv", "to": os.path.join(lib2, "甲", "same.mkv"), "size": 111},
            ]}
    setup({dl2: rec2})
    r6 = O.rebuild_links(dry_run=False)
    check(r6["rebuilt"] == 2, "两个都重建了", r6)
    got_b = os.stat(os.path.join(lib2, "乙", "same.mkv")).st_size
    got_a = os.stat(os.path.join(lib2, "甲", "same.mkv")).st_size
    check((got_a, got_b) == (111, 222), "各自配到自己的源（没张冠李戴）", (got_a, got_b))

    print()
    print("[7] 改过名的记录：basename 唯一才用")
    dl3 = os.path.join(BASE, "downloads", "Pack3")
    lib3 = os.path.join(BASE, "media", "tv", "Some Show")
    os.makedirs(lib3, exist_ok=True)
    mkfile(os.path.join(dl3, "ShowPack.S01E01.mkv"), 400)
    name = os.path.getatime.__name__   # 占位，避免 lint 抱怨未用变量
    rec3 = {"hash": "f" * 40, "kind": "tv", "target": lib3, "src": "Pack3",
            "files": [{"from": "Some Show S01E01.mkv",
                       "to": os.path.join(lib3, "Some Show S01E01.mkv"), "size": 400}]}
    setup({dl3: rec3})
    r7 = O.rebuild_links(dry_run=False)
    check(r7["nosrc"] == 1, "改名对不上又不唯一 → 不猜", r7)
    check(not os.path.exists(os.path.join(lib3, "Some Show S01E01.mkv")), "没有乱建")

    print()
    print("[8] 只建不删")
    check(os.path.exists(os.path.join(dl, "甲", "a.mkv")), "下载区源文件还在")
    check(os.path.exists(os.path.join(lib, "甲", "a.mkv")), "库内文件还在")

    print()
    print("[9] 服务端契约")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("rebuild_links" in srv, "server 里能调到 rebuild_links")
    check('"/api/library/rebuild-links"' in srv, "有 /api/library/rebuild-links 路由")
    doc = io.open(os.path.join(TOOLS, "..", "docs", "MIGRATE-TO-I.md"),
                  encoding="utf-8").read()
    check("rebuild_links" in doc, "换盘手册里写了这一步")

    print()
    if FAILED:
        print("FAILED %d / %d" % (len(FAILED), len(PASSED) + len(FAILED)))
        for m in FAILED:
            print("   - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
