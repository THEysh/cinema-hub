# -*- coding: utf-8 -*-
"""hardlink() 的「同目录同 inode 就跳过」不能再遍历目录（2026-11-26 110 秒移动）。

现场：`POST /api/relocate 110674ms`。算术对得上：那条记录是 3573 个文件的合集包，
而 hardlink() 为了「同目录已有同 inode 文件就跳过」这一步，**每建一个链**
都 `os.listdir(parent)` + 逐个 `os.stat` —— 9P 上 10 毫秒一次，等于 O(N²)。

本文件钉住：
  [1] 语义完全不变：同 inode 已在目录里（换个名字）→ "exists"，不建新名字
  [2] 不同文件 → "linked"，内容真的链上了（同一 inode）
  [3] force=True → 仍然可以建出第二个名字（改名场景靠它）
  [4] 目标被别的文件占着（同名不同 inode）→ "conflict"，不覆盖
  [5] 性能：目录里已有几百个文件时，连续建 50 个链只允许 scandir 少数几次

跑法：python tools/tests/test_hardlink_ino_cache.py
"""

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_hl_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "JELLYFIN_API_KEY": "",
    "TMDB_API_KEY": "", "FINDER_WARM": "0", "MTEAM_API_KEY": "",
    "FINDER_DISKS": BASE, "MEDIA_ROOT": os.path.join(BASE, "media"),
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, FAILED = [], []


def check(cond, msg, extra=""):
    (OK if cond else FAILED).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


src_dir = os.path.join(BASE, "dl", "某片")
dst_dir = os.path.join(BASE, "lib", "某片")
a = touch(os.path.join(src_dir, "a.mkv"), b"AAA")

print("[1] 同 inode 已在目标目录里 → equals exists，不再建新名字")
o._DIR_INO.clear()
check(o.hardlink(a, os.path.join(dst_dir, "a.mkv")) == "linked", "第一次建链成功")
o._DIR_INO.clear()                        # 强制重建索引，模拟新进程
check(o.hardlink(a, os.path.join(dst_dir, "另一个名字.mkv")) == "exists",
      "同 inode 换个名字 → exists")
check(not os.path.exists(os.path.join(dst_dir, "另一个名字.mkv")), "没有真的建出来")

print("[2] 不同文件 → linked，且是同一个 inode")
b = touch(os.path.join(src_dir, "b.mkv"), b"BBB")
check(o.hardlink(b, os.path.join(dst_dir, "b.mkv")) == "linked", "第二个文件建链成功")
st1 = os.stat(os.path.join(dst_dir, "b.mkv"))
st2 = os.stat(b)
check((st1.st_ino, st1.st_dev) == (st2.st_ino, st2.st_dev), "硬链接指向同一 inode")
with open(os.path.join(dst_dir, "b.mkv"), "rb") as fh:
    check(fh.read() == b"BBB", "内容一致")

print("[3] force=True 仍然能建第二个名字")
check(o.hardlink(a, os.path.join(dst_dir, "强制第二个名字.mkv"), force=True) == "linked",
      "force 建出第二个名字")
check(os.path.exists(os.path.join(dst_dir, "强制第二个名字.mkv")), "第二个名字真的在盘上")

print("[4] 同名不同 inode → conflict，且不覆盖")
c = touch(os.path.join(src_dir, "c.mkv"), b"CCC")
touch(os.path.join(dst_dir, "c.mkv"), "别人的".encode())
check(o.hardlink(c, os.path.join(dst_dir, "c.mkv")) == "conflict", "报 conflict")
with open(os.path.join(dst_dir, "c.mkv"), "rb") as fh:
    check(fh.read() == "别人的".encode(), "原文件没被覆盖")

print("[4b] 库内链接被删掉后必须能补回来（缓存不能当结论）")
d = touch(os.path.join(src_dir, "d.mkv"), b"DDD")
tgt = os.path.join(dst_dir, "d.mkv")
check(o.hardlink(d, tgt) == "linked", "先建一次")
os.remove(tgt)                                  # 库里那份被删（Jellyfin/回收）
check(o.hardlink(d, tgt) == "linked",
      "同 inode 缓存里还有它，但文件已经删了 → 必须重建链接")
check(os.path.exists(tgt), "链接真的补回来了")

print("[5] 性能：几百个文件的目录里连建 50 个链，scandir 只允许少数几次")
bulk_src = os.path.join(BASE, "dl", "合集")
bulk_dst = os.path.join(BASE, "lib", "合集")
os.makedirs(bulk_dst, exist_ok=True)
for i in range(300):                       # 目标目录里先塞 300 个无关文件
    touch(os.path.join(bulk_dst, "old-%03d.txt" % i), b"o")
calls = {"n": 0}
real_scandir = os.scandir


def counting_scandir(path="."):
    calls["n"] += 1
    return real_scandir(path)


o.os.scandir = counting_scandir
try:
    o._DIR_INO.clear()
    for i in range(50):
        s_i = touch(os.path.join(bulk_src, "f%02d.mkv" % i), b"x" * 10)
        r = o.hardlink(s_i, os.path.join(bulk_dst, "f%02d.mkv" % i))
        if r != "linked":
            check(False, "第 %d 个建链失败：%s" % (i, r))
            break
finally:
    o.os.scandir = real_scandir
check(calls["n"] <= 3, "50 次建链只扫了 %d 次目录（不是每个文件一次）" % calls["n"])

shutil.rmtree(BASE, ignore_errors=True)
print()
if FAILED:
    print("FAILED %d / %d" % (len(FAILED), len(OK) + len(FAILED)))
    for f in FAILED:
        print("   -", f)
    sys.exit(1)
print("OK %d 项全部通过" % len(OK))
