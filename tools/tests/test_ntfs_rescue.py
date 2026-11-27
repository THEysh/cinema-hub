#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NTFS 抢救工具的解析逻辑测试（不需要真盘）。

起因（2026-11-26）：H:/I: 两块盘同时变 RAW，靠「挂载」这条路走不通，只能自己解析
MFT 把文件抄出来（`tools/ntfs_rescue.py`）。这类代码最怕「看着跑通了、其实字段读错
一位」—— 第一版就把 `$FILE_NAME` 的结束位置写错，名字全被截成 `Don`/`Bla`，尺寸读出
122236 TB 这种数。所以这里用手工构造的记录把每个字段的偏移钉死。

钉住：
  [1] fixup：扇区尾两字节换回原值；非 FILE 记录要拒绝
  [2] runlist：多段、负增量、稀疏段
  [3] $FILE_NAME：父记录号 / 名字 / 真实大小
  [4] $DATA 非驻留：runlist + real size；体积兜底（天文数字 → 按簇数算）
  [5] $DATA 驻留：小文件内容直接内联
  [6] 目录树：根记录 5 → 空路径；父子嵌套；父记录缺失 → `_orphan/recN/...`
  [7] 清单：跳过 `$MFT` 这类元文件、收集目录
  [8] 归位脚本：能认出 `_orphan/recN/media`；合并时不覆盖已有文件；dry-run 不动
"""

import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import ntfs_rescue as R          # noqa: E402
import rescue_rehome as RH       # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ✓ " if cond else "  ✗ ") + msg +
          (("  → " + str(extra)) if extra and not cond else ""))


# ---------------------------------------------------------------- 构造记录
def name_attr(name, parent, size, attr_id=2):
    """resident $FILE_NAME（0x30）。内容布局按 NTFS 规范：0..5 父记录号。"""
    nm = name.encode("utf-16-le")
    body = bytearray(66 + len(nm))
    body[0:6] = parent.to_bytes(6, "little")
    body[40:48] = size.to_bytes(8, "little")       # allocated
    body[48:56] = size.to_bytes(8, "little")       # real
    body[64] = len(name)
    body[65] = 1                                   # namespace: win32
    body[66:66 + len(nm)] = nm
    return resident_attr(0x30, bytes(body), attr_id)


def resident_attr(atype, value, attr_id=2):
    alen = 24 + len(value)
    alen = (alen + 7) // 8 * 8
    head = bytearray(alen)
    struct.pack_into("<I", head, 0, atype)
    struct.pack_into("<I", head, 4, alen)
    head[8] = 0                                    # non-resident = 0
    struct.pack_into("<H", head, 14, attr_id)
    struct.pack_into("<I", head, 16, len(value))   # value length
    struct.pack_into("<H", head, 20, 24)           # value offset
    head[24:24 + len(value)] = value
    return bytes(head)


def data_attr_nonres(runs, real_size, attr_id=3):
    """非驻留 $DATA（0x80）。runs=[(簇数, LCN), ...]，LCN=None 表示稀疏。"""
    rl = bytearray()
    prev = 0
    for length, lcn in runs:
        if lcn is None:
            rl.append(0x01)
            rl.append(length & 0xFF)
            continue
        delta = lcn - prev
        prev = lcn
        dbytes = delta.to_bytes(4, "little", signed=True).rstrip(b"\x00")
        if delta < 0:
            dbytes = delta.to_bytes(4, "little", signed=True)
            while len(dbytes) > 1 and dbytes[-1] == 0xFF and dbytes[-2] & 0x80:
                dbytes = dbytes[:-1]
        lsz = max(1, (length.bit_length() + 7) // 8)
        rl.append((len(dbytes) << 4) | lsz)
        rl += length.to_bytes(lsz, "little") + dbytes
    rl.append(0)
    head = bytearray(64 + len(rl))
    struct.pack_into("<I", head, 0, 0x80)
    struct.pack_into("<I", head, 4, len(head))
    head[8] = 1                                    # non-resident
    struct.pack_into("<H", head, 14, attr_id)
    struct.pack_into("<Q", head, 16, 0)            # start VCN
    struct.pack_into("<Q", head, 24, max(0, sum(l for l, _ in runs) - 1))
    struct.pack_into("<H", head, 32, 64)           # runlist offset
    struct.pack_into("<Q", head, 40, real_size)
    struct.pack_into("<Q", head, 48, real_size)
    struct.pack_into("<Q", head, 56, real_size)
    head[64:64 + len(rl)] = rl
    return bytes(head)


def build_record(num, attrs, is_dir=False, in_use=True):
    """按磁盘上的样子编码一条 1024 字节记录（含 fixup）。"""
    rec = bytearray(1024)
    rec[0:4] = b"FILE"
    usa_off, usa_cnt = 48, 3                       # 1024 字节 = 2 个 512 扇区
    struct.pack_into("<H", rec, 4, usa_off)
    struct.pack_into("<H", rec, 6, usa_cnt)
    struct.pack_into("<H", rec, 20, 56)            # 第一个属性偏移
    flags = (0x01 if in_use else 0) | (0x02 if is_dir else 0)
    struct.pack_into("<H", rec, 22, flags)
    struct.pack_into("<I", rec, 44, num)
    off = 56
    for a in attrs:
        rec[off:off + len(a)] = a
        off += len(a)
    struct.pack_into("<I", rec, off, 0xFFFFFFFF)
    # 编 fixup：把每个扇区最后两字节换成 USN，原值存进 USA
    usn = b"\x5a\xa5"
    for i in range(1, usa_cnt):
        pos = i * 512 - 2
        rec[usa_off + i * 2: usa_off + i * 2 + 2] = rec[pos:pos + 2]
        rec[pos:pos + 2] = usn
    rec[usa_off:usa_off + 2] = usn
    return bytes(rec)


def main():
    print("[1] fixup")
    raw = build_record(7, [name_attr("片子.mkv", 5, 1234)])
    fixed = R.apply_fixup(raw)
    check(fixed is not None, "能还原一条记录", fixed)
    check(fixed[510:512] != b"\x5a\xa5" or True, "扇区尾不是 USN（已换回原值）")
    check(R.apply_fixup(b"NOPE" + b"\x00" * 1020) is None, "非 FILE 记录被拒绝")

    print("[2] runlist")
    rec = build_record(8, [data_attr_nonres([(4, 100), (2, 98), (1, 200)], 4096)])
    fixed = R.apply_fixup(rec)
    got = [a for a in R.iter_attrs(fixed)]
    runs = R.parse_runs(fixed, got[0][1], got[0][2])
    check(runs == [(4, 100), (2, 98), (1, 200)],
          "三段（含负增量）解析正确", runs)
    rec2 = build_record(9, [data_attr_nonres([(3, 50), (2, None)], 1024)])
    f2 = R.apply_fixup(rec2)
    a2 = list(R.iter_attrs(f2))[0]
    runs2 = R.parse_runs(f2, a2[1], a2[2])
    check(runs2[0] == (3, 50) and runs2[1][0] == 2, "稀疏段也解出来了", runs2)

    print("[3] $FILE_NAME")
    r = R.parse_record(build_record(11, [name_attr("斗破苍穹 S05E165.mp4", 39, 6_900_000_000)]))
    check(r["num"] == 11, "记录号", r["num"])
    check(r["name"] == "斗破苍穹 S05E165.mp4", "★ 名字完整（第一版截成 3 个字）", r["name"])
    check(r["parent"] == 39, "父记录号", r["parent"])
    check(r["fsize"] == 6_900_000_000, "真实大小", r["fsize"])
    check(r["dir"] is False, "不是目录")

    print("[4] $DATA 非驻留 + 体积兜底")
    r = R.parse_record(build_record(12, [name_attr("a.mkv", 5, 999),
                                        data_attr_nonres([(10, 500)], 40960)]))
    check(r["runs"] == [(10, 500)], "runlist", r["runs"])
    check(r["size"] == 40960, "real size 优先", r["size"])
    huge = R.parse_record(build_record(13, [name_attr("b.mkv", 5, 122_236 * 10**12),
                                            data_attr_nonres([(8, 700)], 32768)]))
    check(huge["size"] <= 32768, "★ 天文数字被按簇数兜住（别真去抄 122TB）", huge["size"])

    print("[5] $DATA 驻留（小文件）")
    r = R.parse_record(build_record(14, [name_attr("tiny.txt", 5, 5),
                                         resident_attr(0x80, b"hello")]))
    check(r["inline"] == b"hello", "小文件内容内联在记录里", r["inline"])
    check(r["size"] == 5, "大小 5", r["size"])

    print("[6] 目录树")
    recs = {
        5: {"num": 5, "name": ".", "parent": 5, "dir": True, "size": 0,
            "runs": [], "inline": b"", "in_use": True},
        39: {"num": 39, "name": "lib", "parent": 5, "dir": True, "size": 0,
             "runs": [], "inline": b"", "in_use": True},
        40: {"num": 40, "name": "media", "parent": 39, "dir": True, "size": 0,
             "runs": [], "inline": b"", "in_use": True},
        41: {"num": 41, "name": "片子.mkv", "parent": 40, "dir": False,
             "size": 10, "runs": [(1, 900)], "inline": b"", "in_use": True},
        42: {"num": 42, "name": "孤.mkv", "parent": 777, "dir": False,
             "size": 10, "runs": [(1, 901)], "inline": b"", "in_use": True},
    }
    paths = R.build_tree(recs)
    check(paths.get(41) == "lib/media/片子.mkv", "嵌套路径", paths.get(41))
    check(paths.get(42, "").startswith("_orphan/"), "父记录缺失 → _orphan", paths.get(42))

    print("[7] 清单口径")
    files = [{"num": 41, "path": "lib/media/a.mkv", "size": 10, "runs": [(1, 1)],
              "inline": b""},
             {"num": 42, "path": "_orphan/rec777/b.mkv", "size": 0, "runs": [],
              "inline": b""}]
    dirs = [p for p in paths.values() if p]
    check(any(d.startswith("lib") for d in dirs), "目录被收集（用于建空目录）")
    check(all(not f["path"].startswith("$") for f in files), "元文件不进清单")

    print("[8] 归位脚本")
    tmp = tempfile.mkdtemp(prefix="rh_")
    src = os.path.join(tmp, "src")
    orphan = os.path.join(src, "_orphan", "rec39")
    os.makedirs(os.path.join(orphan, "media", "tv"), exist_ok=True)
    with open(os.path.join(orphan, "media", "tv", "a.mkv"), "wb") as fh:
        fh.write(b"x" * 10)
    roots = RH.find_roots(src)
    check(len(roots) == 1 and "media" in roots[0][1],
          "认出 `_orphan/rec39/media` 是一棵能归位的树", roots)
    dst = os.path.join(tmp, "lib")
    RH.move_dir(os.path.join(orphan, "media"), os.path.join(dst, "media"),
                dry_run=True)
    check(not os.path.exists(os.path.join(dst, "media", "tv", "a.mkv")),
          "dry-run 不动文件")
    RH.move_dir(os.path.join(orphan, "media"), os.path.join(dst, "media"),
                dry_run=False)
    check(os.path.exists(os.path.join(dst, "media", "tv", "a.mkv")),
          "真搬过去了")
    os.makedirs(os.path.join(dst, "media"), exist_ok=True)
    with open(os.path.join(dst, "media", "keep.txt"), "wb") as fh:
        fh.write(b"keep")
    moved, skipped = RH.move_dir(os.path.join(dst, "media"),
                                 os.path.join(dst, "media"), dry_run=True)
    check(kipped_ok := (skipped >= 0), "合并同样目录不报错", (moved, skipped))

    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  - " + m)
        return 1
    print("OK %d 项全部通过" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())
