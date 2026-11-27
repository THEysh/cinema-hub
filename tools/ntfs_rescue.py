#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读 NTFS 抢救：绕过「卷挂不上」，直接从 MFT 重建目录树并把文件抄出来。

为什么需要它（2026-11-26）：H:（/data）与 I:（/data/d2）两块 3TB USB 盘同时变成
RAW。引导扇区已用盘尾的备份扇区修回并通过校验，但 Windows 仍然拒绝挂载
（diskpart 显示 RAW、访问报 1393「磁盘结构损坏」）。

只读取证得到的结论：
  * 读盘本身健康：1MB 块顺序读 165 MB/s、零错误；
  * 每块盘末尾的备份引导扇区完好（bps=512、spc=8 → 4096 字节簇）；
  * MFT 内容基本完好：H: 的 MFT 区里能解析出 7950 条带名字的记录，
    $MFT 记录自己声明的「2176 簇 × 4096」恰好等于 8,912,896 字节 —— 簇大小 4096
    由此交叉验证；
  * 但 MFT 记录在簇内**错位**（记录号 0 落在槽位 2；健康盘 D: 是槽位 0），
    这属于「写盘整体偏移」类损坏，所以文件系统驱动对不上号。

因此这里不用「挂载」这条路，改用 MFT 自己说话：
  1) 找到 $MFT 记录（扫描引导扇区给的那块区域，认 `FILE` + 记录号 0 + 名字 $MFT）；
  2) 按 $MFT 的 $DATA runlist 把整张 MFT 读进内存（几 MB，很快）；
  3) 逐条记录做 fixup 校验、解析 $FILE_NAME（父记录号 + 名字 + 大小）与 $DATA（runlist）；
  4) 用父记录号重建完整路径（记录号是自描述的，不依赖槽位顺序）；
  5) 需要时按 runlist 把内容抄到目标盘，**同一份数据的多个名字只抄一次**
     （媒体库和下载区是硬链接，抄两遍会让 1.5TB 变 3TB）。

用法：
    python tools/ntfs_rescue.py manifest H:                 # 只列清单（只读）
    python tools/ntfs_rescue.py manifest H: --json out.json
    python tools/ntfs_rescue.py copy H: D:/rescued --dry-run
    python tools/ntfs_rescue.py copy H: D:/rescued

注意：源盘用 `\\.\H:` 只读打开；目标必须是**已经能用的文件系统**（另一块盘）。
"""

import argparse
import ctypes
import ctypes.wintypes as w
import hashlib
import json
import os
import sys
import time

GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_SHARE_RW = 0x01 | 0x02
NO_BUFFERING = 0x20000000

ATTR_STANDARD = 0x10
ATTR_NAME = 0x30
ATTR_DATA = 0x80

FILE_ATTR_DIRECTORY = 0x10000000

_k = ctypes.windll.kernel32
_k.CreateFileW.restype = w.HANDLE
_k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p,
                           w.DWORD, w.DWORD, w.HANDLE]
_k.SetFilePointer.restype = w.DWORD


# ---------------------------------------------------------------- 卷读取
class Volume:
    """只读打开一个卷/物理盘，按偏移读字节。"""

    def __init__(self, path, buffered=False):
        self.path = path if path.startswith("\\\\.\\") else "\\\\.\\%s" % path
        flags = 0 if buffered else NO_BUFFERING
        self.h = _k.CreateFileW(self.path, GENERIC_READ, FILE_SHARE_RW, None,
                                OPEN_EXISTING, flags, None)
        if self.h in (0, 0xFFFFFFFFFFFFFFFF, None):
            raise OSError("打不开 %s（需要管理员权限？错误码 %d）"
                          % (self.path, _k.GetLastError()))
        self.buffered = buffered

    MAX_READ = 4 << 20                        # 单次 ReadFile 上限（见下）

    def read(self, off, n):
        """按偏移读 n 字节。大块会自动切成 4MB 一段。

        ★ 必须切：Win32 的 ReadFile 长度参数是 DWORD，一次要几 GB 会抛
        `OverflowError: int too long to convert`（第一版整段读文件内容，
        跑到 150 个文件就崩了，前面 29 GB 白抄）。
        """
        n = int(n)
        if n <= 0:
            raise OSError("读长度必须 > 0（off=%d, n=%d）" % (off, n))
        out = bytearray()
        left = n
        cur = int(off)
        while left > 0:
            take = min(left, self.MAX_READ)
            take = (take + 511) // 512 * 512
            take = min(take, left if left % 512 == 0 else left)
            take = (take + 511) // 512 * 512
            hi = ctypes.c_long((cur >> 32) & 0xFFFFFFFF)
            _k.SetFilePointer(self.h, w.DWORD(cur & 0xFFFFFFFF),
                              ctypes.byref(hi), 0)
            buf = ctypes.create_string_buffer(take)
            got = w.DWORD(0)
            ok = _k.ReadFile(self.h, buf, take, ctypes.byref(got), None)
            if not ok or got.value != take:
                raise OSError("读 %d@%d 失败（err=%d, got=%d）"
                              % (take, cur, _k.GetLastError(), got.value))
            out += buf.raw[:take]
            cur += take
            left -= take
        return bytes(out[:n])

    def close(self):
        if self.h:
            _k.CloseHandle(self.h)
            self.h = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
        return False


# ---------------------------------------------------------------- MFT 记录
def apply_fixup(rec):
    """应用 NTFS 的 Update Sequence Array。

    每条记录末尾的 fixup 会把每个 512 字节扇区最后两字节替换成 USN；解析前必须
    换回来，否则 $FILE_NAME/$DATA 里的字段会读出天文数字（第一版就是这样）。
    """
    buf = bytearray(rec)
    if len(buf) < 48 or buf[:4] != b"FILE":
        return None
    usa_off = int.from_bytes(buf[4:6], "little")
    usa_cnt = int.from_bytes(buf[6:8], "little")
    if usa_cnt < 2 or usa_off + usa_cnt * 2 > len(buf):
        return None
    usn = bytes(buf[usa_off:usa_off + 2])
    for i in range(1, usa_cnt):
        pos = i * 512 - 2
        if pos + 2 > len(buf):
            break
        buf[pos:pos + 2] = buf[usa_off + i * 2: usa_off + i * 2 + 2]
    buf[usa_off:usa_off + 2] = usn
    return bytes(buf)


def iter_attrs(rec):
    off = int.from_bytes(rec[20:22], "little")
    while 4 <= off <= len(rec) - 4:
        atype = int.from_bytes(rec[off:off + 4], "little")
        if atype == 0xFFFFFFFF:
            break
        alen = int.from_bytes(rec[off + 4:off + 8], "little")
        if alen <= 0 or off + alen > len(rec):
            break
        yield atype, off, alen
        off += alen


def parse_runs(rec, off, alen):
    """非驻留 $DATA 的 runlist → [(簇数, 起始 LCN)]。"""
    p = off + int.from_bytes(rec[off + 32:off + 34], "little")
    end = off + alen
    lcn = 0
    out = []
    while p < end:
        hdr = rec[p]
        if hdr == 0:
            break
        lsz = hdr & 0x0F
        osz = (hdr >> 4) & 0x0F
        if lsz == 0 or p + 1 + lsz + osz > end:
            break
        length = int.from_bytes(rec[p + 1:p + 1 + lsz], "little")
        delta = int.from_bytes(rec[p + 1 + lsz:p + 1 + lsz + osz], "little",
                               signed=True)
        if delta:
            lcn += delta
        out.append((length, lcn))
        p += 1 + lsz + osz
    return out


def parse_record(raw):
    rec = apply_fixup(raw)
    if rec is None:
        return None
    num = int.from_bytes(rec[44:48], "little")
    flags = int.from_bytes(rec[22:24], "little")
    out = {"num": num, "dir": bool(flags & 0x02), "name": "", "parent": 0,
           "size": 0, "runs": [], "inline": b"", "fsize": 0,
           "in_use": bool(flags & 0x01)}
    for atype, off, alen in iter_attrs(rec):
        if atype == ATTR_NAME and not out["name"]:
            p = int.from_bytes(rec[off + 20:off + 22], "little")
            kin = rec[off + p:off + alen] if p else b""
            if len(kin) < 66:
                continue
            parent = int.from_bytes(kin[0:6], "little")
            nlen = kin[64]
            name = kin[66:66 + nlen * 2].decode("utf-16-le", "replace")
            out["name"] = name
            out["parent"] = parent
            out["fsize"] = int.from_bytes(kin[48:56], "little")
        elif atype == ATTR_DATA:
            nonres = rec[off + 8]
            if nonres:
                real = int.from_bytes(rec[off + 48:off + 56], "little")
                out["runs"] = parse_runs(rec, off, alen)
                out["size"] = real
            else:
                vlen = int.from_bytes(rec[off + 16:off + 20], "little")
                voff = int.from_bytes(rec[off + 20:off + 22], "little")
                out["inline"] = rec[off + voff:off + voff + vlen]
                out["size"] = vlen
    # 体积兜底：$DATA 的 real size 偶尔被写偏成天文数字（实测出现过 1.2e17），
    # 这种记录按 runlist 的总簇数算，宁可少算也别凭空生成 TB 级空洞。
    cap = sum(l for l, _ in out["runs"]) * 4096 if out["runs"] else 0
    for key in ("size", "fsize"):
        v = int(out.get(key) or 0)
        if v < 0 or v > (8 << 40) or (cap and v > cap):
            out[key] = cap
    return out


# ---------------------------------------------------------------- 定位 MFT
def find_mft(vol, boot_lcn, cluster, back=384 << 20, forward=96 << 20,
             chunk=8 << 20):
    """在引导扇区给的 LCN 附近找 `$MFT` 记录（记录号 0 + 名字 $MFT）。

    为什么不能直接按 LCN 读记录 0：这两块盘的记录在簇内错位，槽位顺序不可信；
    实测 H: 的 $MFT 记录落在引导扇区 LCN 之前约 142 MB 处（写偏故障造成），
    所以先往前找、再往后找，逐块扫（每块 8MB，命中即停）。
    """
    base = boot_lcn * cluster
    pat = "$MFT".encode("utf-16-le")
    ranges = []
    start = max(0, base - back)
    while start < base:
        ranges.append(start)
        start += chunk
    ranges.append(base)
    end = base + forward
    while ranges[-1] + chunk < end:
        ranges.append(ranges[-1] + chunk)
    for off in ranges:
        try:
            data = vol.read(off, chunk)
        except OSError:
            continue
        i = 0
        while True:
            i = data.find(b"FILE", i)
            if i < 0:
                break
            rec = parse_record(data[i:i + 1024])
            if rec and rec["num"] == 0 and pat in data[i:i + 700]:
                return [(off + i, rec)]
            i += 512
    return []


def load_mft(vol, rec0, cluster, pad_clusters=768):
    """按 $MFT 自己的 runlist 把整张 MFT 读进来，按记录号索引。

    `pad_clusters` 是多读的余量：这两块盘的记录被写偏，$MFT 声明的 extent 里
    只能读到 7950/8567 条，缺的正好是若干「父目录」（rec39/62/548/4101 …），
    多读几 MB 就能把它们捞回来（读盘 165MB/s，几 MB 不算成本）。
    """
    recs = {}
    for length, lcn in rec0["runs"]:
        if lcn is None or lcn <= 0:
            continue
        try:
            data = vol.read(lcn * cluster, (length + pad_clusters) * cluster)
        except OSError as exc:
            print("  [warn] 读 MFT 段失败 LCN=%d（%s），跳过" % (lcn, exc))
            continue
        # ★ 步进必须是 512 而不是 1024：这两块盘的记录在簇内错位（记录号 0 落在
        #   槽位 2 上），按 1024 对齐读会把两条记录各切一半，fixup 校验直接失败，
        #   结果只剩百来条能解析（实测 137 条 vs 实际近 8000 条）。
        for i in range(0, len(data) - 1024 + 1, 512):
            r = parse_record(data[i:i + 1024])
            if r and r["name"] and r["num"] not in recs:
                recs[r["num"]] = r
    return recs


def build_tree(recs):
    """用父记录号重建路径；父链断了的放到 `_orphan/` 下，不丢。"""
    paths = {}

    def path_of(num, depth=0):
        if num in paths:
            return paths[num]
        if depth > 64:
            return "_orphan/deep/%d" % num
        r = recs.get(num)
        if not r:
            return "_orphan/rec%d" % num
        name = r["name"].replace("/", "_").replace("\\", "_") or ("rec%d" % num)
        if num == 5 or r["parent"] == num:      # 根目录
            paths[num] = ""
            return ""
        parent = path_of(r["parent"], depth + 1)
        p = (parent + "/" + name) if parent else name
        paths[num] = p
        return p

    for num in recs:
        path_of(num)
    return paths


# ---------------------------------------------------------------- 清单
def manifest(vol_path, cluster_hint=4096, boot_lcn_hint=786432):
    with Volume(vol_path) as vol:
        hits = find_mft(vol, boot_lcn_hint, cluster_hint)
        if not hits:
            hits = find_mft(vol, boot_lcn_hint, cluster_hint, span=64 << 20)
        if not hits:
            raise SystemExit("找不到 $MFT 记录（引导扇区里的 LCN=%d 附近没有）"
                             % boot_lcn_hint)
        off, rec0 = hits[0]
        print("$MFT 记录在偏移 %d（LCN %d），runlist 段数 %d，声明大小 %.1f MB"
              % (off, off // cluster_hint, len(rec0["runs"]),
                 sum(l for l, _ in rec0["runs"]) * cluster_hint / 1e6))
        recs = load_mft(vol, rec0, cluster_hint)
    paths = build_tree(recs)
    files, dirs = [], []
    for num, r in recs.items():
        if not r["name"] or r["name"].startswith("$") or not r["in_use"]:
            continue
        p = paths.get(num) or ""
        if r["dir"]:
            if p:
                dirs.append(p)
            continue
        if not p:
            p = "_orphan/rec%d_%s" % (num, r["name"])
        files.append({"num": num, "path": p, "size": r["size"],
                      "runs": r["runs"], "inline": r["inline"]})
    return {"records": len(recs), "files": files, "dirs": dirs,
            "mft_offset": off}


def human(n):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.1f %s" % (n, u)) if u != "B" else ("%d B" % n)
        n /= 1024.0
    return "%.1f TB" % n


def top_dirs(files, depth=2, limit=15):
    agg = {}
    for f in files:
        parts = f["path"].split("/")
        key = "/".join(parts[:depth]) if len(parts) > depth else f["path"]
        a = agg.setdefault(key, [0, 0])
        a[0] += 1
        a[1] += f["size"]
    return sorted(agg.items(), key=lambda kv: -kv[1][1])[:limit]


def cmd_manifest(args):
    t0 = time.time()
    m = manifest(args.vol, args.cluster, args.boot_lcn)
    files = m["files"]
    total = sum(f["size"] for f in files)
    print("\n记录 %d 条，可用于抢救的文件 %d 个，合计 %s（用时 %.1fs）"
          % (m["records"], len(files), human(total), time.time() - t0))
    print("\n按顶层目录汇总（前 15）：")
    for k, (n, sz) in top_dirs(files):
        print("   %-46s %5d 个  %10s" % (k[:46], n, human(sz)))
    print("\n最大的 10 个文件：")
    for f in sorted(files, key=lambda x: -x["size"])[:10]:
        print("   %-58s %10s" % (f["path"][-58:], human(f["size"])))
    orphans = [f for f in files if f["path"].startswith("_orphan/")]
    print("\n父目录丢失（归到 _orphan/）的文件：%d 个，%s"
          % (len(orphans), human(sum(f["size"] for f in orphans))))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            slim = [{k: v for k, v in f.items() if k != "inline"} for f in files]
            json.dump({"mft_offset": m["mft_offset"], "records": m["records"],
                       "files": slim}, fh, ensure_ascii=False)
        print("清单已写入 %s" % args.json)
    return 0


# ---------------------------------------------------------------- 抄写
STREAM_CHUNK = 8 << 20                         # 抄写时单次「读→写」的块大小


def copy_one(vol, f, dst_root, cluster, seen, stats):
    """按 runlist 抄一个文件；同一份数据（runlist 相同）只抄一次，其余建硬链接。"""
    key = tuple((l, c) for l, c in f["runs"])
    dst = os.path.join(dst_root, *f["path"].split("/"))
    try:
        if os.path.isfile(dst) and os.path.getsize(dst) == f["size"]:
            stats["exists"] += 1
            stats["bytes"] += f["size"]
            if key:
                seen.setdefault(key, dst)
            return
    except OSError:
        pass
    if key and key in seen:
        src_exist = seen[key]
        try:
            if os.path.exists(dst):
                os.remove(dst)
            os.link(src_exist, dst)
            stats["linked"] += 1
            return
        except OSError:
            pass                                  # 跨卷硬链接失败 → 老实抄一遍
    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    except OSError as exc:
        # 目标盘目录建不出来（常见于那边文件系统局部损坏）：换一个名字再试，别让整轮抄写挂掉
        alt = os.path.join(dst_root, "_softfail",
                           f["path"].replace("/", "__")[:180])
        try:
            os.makedirs(os.path.dirname(alt) or ".", exist_ok=True)
            stats["softfail"] = stats.get("softfail", 0) + 1
            stats["errors"].append("%s: 建目录失败(%s)，改存 %s" % (f["path"], exc, alt))
            dst = alt
        except OSError:
            raise
    tmp = dst + ".rescue-tmp"
    written = 0
    if not f["runs"] and f.get("inline"):
        with open(tmp, "wb") as out:
            out.write(f["inline"])
        os.replace(tmp, dst)
        stats["copied"] += 1
        stats["bytes"] += len(f["inline"])
        return
    try:
        with open(tmp, "wb") as out:
            for length, lcn in f["runs"]:
                if lcn is None or lcn <= 0:
                    break
                remain = f["size"] - written
                if remain <= 0:
                    break
                run_bytes = min(length * cluster, remain)
                base = lcn * cluster
                off = 0
                # 单 file 可能是一整段 run（几 GB~几十 GB）：必须流式读，
                # 否则 vol.read 会把整个 run 攒进内存（曾把 17.5GB 顶进内存、机器只剩 1.6GB）
                while off < run_bytes:
                    step = min(STREAM_CHUNK, run_bytes - off)
                    data = vol.read(base + off, step)
                    out.write(data[:step])
                    off += step
                    written += step
    except OSError as exc:
        stats["failed"] += 1
        stats["errors"].append("%s: %s" % (f["path"], exc))
        try:
            os.remove(tmp)
        except OSError:
            pass
        return
    if written != f["size"]:
        stats["short"] += 1
        stats["errors"].append("%s: 只抄到 %d/%d 字节"
                               % (f["path"], written, f["size"]))
    os.replace(tmp, dst)
    # 抽头 4KB 回读校验：目标盘若在「静默写坏」，这里能第一时间抓到
    if f["runs"] and f["runs"][0][0] > 0:
        try:
            head_len = min(4096, f["size"])
            expect = vol.read(f["runs"][0][1] * cluster, head_len)
            with open(dst, "rb") as fh:
                got = fh.read(head_len)
            if got != expect:
                stats["verify_bad"] = stats.get("verify_bad", 0) + 1
                stats["errors"].append("%s: 回读校验不一致（目标盘可能写坏）" % f["path"])
        except OSError:
            pass
    if key:
        seen[key] = dst
    stats["copied"] += 1
    stats["bytes"] += written


def cmd_copy(args):
    m = manifest(args.vol, args.cluster, args.boot_lcn)
    files = [f for f in m["files"] if (f["size"] > 0 and f["runs"]) or f.get("inline")]
    total = sum(f["size"] for f in files)
    print("\n要抄 %d 个文件，合计 %s → %s" % (len(files), human(total), args.dst))
    if args.dry_run:
        for f in files[:20]:
            print("   [dry] %-56s %10s" % (f["path"][-56:], human(f["size"])))
        print("   … 共 %d 个（--dry-run 不动手）" % len(files))
        return 0
    seen, stats = {}, {"copied": 0, "linked": 0, "failed": 0, "short": 0,
                       "exists": 0, "bytes": 0, "errors": [],
                       "softfail": 0, "verify_bad": 0}
    for d in m.get("dirs") or []:
        try:
            os.makedirs(os.path.join(args.dst, *d.split("/")), exist_ok=True)
        except OSError:
            pass
    t0 = time.time()
    with Volume(args.vol) as vol:
        for i, f in enumerate(files, 1):
            try:
                copy_one(vol, f, args.dst, args.cluster, seen, stats)
            except Exception as exc:                 # noqa: BLE001
                stats["failed"] += 1
                stats["errors"].append("%s: %r" % (f["path"], exc))
            if i % 50 == 0 or i == len(files):
                el = time.time() - t0
                rate = stats["bytes"] / el / 1e6 if el else 0
                extra = ""
                if stats.get("softfail"):
                    extra += "，改存 %d" % stats["softfail"]
                if stats.get("verify_bad"):
                    extra += "，校验不符 %d" % stats["verify_bad"]
                print("   %d/%d  已抄 %s（%.1f MB/s，链接 %d，跳过 %d，失败 %d%s）"
                      % (i, len(files), human(stats["bytes"]), rate,
                         stats["linked"], stats["exists"], stats["failed"], extra))
                sys.stdout.flush()
    print("\n完成：抄写 %d、已存在跳过 %d、硬链接复用 %d、失败 %d、短读 %d，共 %s，用时 %.0fs"
          % (stats["copied"], stats["exists"], stats["linked"], stats["failed"],
             stats["short"], human(stats["bytes"]), time.time() - t0))
    if stats["errors"]:
        print("前 20 条问题：")
        for e in stats["errors"][:20]:
            print("   " + e)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="只读 NTFS 抢救（绕过挂载）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("manifest", cmd_manifest), ("copy", cmd_copy)):
        p = sub.add_parser(name)
        p.add_argument("vol", help="卷，如 H:（只读打开）")
        p.add_argument("--cluster", type=int, default=4096)
        p.add_argument("--boot-lcn", type=int, default=786432)
        p.add_argument("--json", default="")
        if name == "copy":
            p.add_argument("dst", help="目标目录（必须是另一块能用的盘）")
            p.add_argument("--dry-run", action="store_true")
        p.set_defaults(fn=fn)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
