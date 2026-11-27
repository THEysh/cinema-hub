#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""入库前「容器魔数闸门」回归：文件头认不出任何容器的文件，绝不进媒体库。

为什么会有这道闸门（2026-11-17 的真实事故）：
    USB 桥接器失稳，把写入**整体偏移 7168 字节**。qB 全程显示 100%（它校验的是
    自己写下去的那一刻），盘上当天完成的 178 个文件头 7KB 全是别人的数据 ——
    mp4 的 `ftyp` 落在 7168、mkv 的 EBML 落在 7168，前面是随机字节或一段 x265
    命令行文本。入库器照旧硬链接进库，Jellyfin 里 178 个条目全部「致命错误 /
    moov atom not found」，用户是点播放时才发现的。

本文件锁住四条约束：
  1. 头认不出来 = 坏 → **不入库**、登记到 `bad_files`、日志大声说出来；
  2. 全 0 头 / 0 字节 = **还没写完**（qB 预分配就是这样）→ 静默跳过、不登记、
     下一轮再看，否则半成品会被永久拉黑；
  3. 非媒体扩展名（.srt/.nfo/海报）不检查 —— 它们的判据不是魔数；
  4. 扩展名和内容装错（.mkv 里是 PDF、.epub 里是 mkv）也算坏。

跑法：python tools/tests/test_container_guard.py
"""

import io
import json
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="mpj_guard_"))
os.environ.setdefault("JELLYFIN_API_KEY", "")
os.environ.setdefault("SUBTITLE_AUTO", "0")

import organizer as o                                          # noqa: E402

FAILED = []

MKV = b"\x1a\x45\xdf\xa3"
MP4 = b"\x00\x00\x00\x18ftypisom"
AVI = b"RIFF\x00\x00\x00\x00AVI "
WAV = b"RIFF\x00\x00\x00\x00WAVE"


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


def write(path, head, size=0):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(head + b"\x00" * size)
    return path


def ts_head(start, step):
    """造一个同步字节对得上的 MPEG-TS 头（192 字节一包时 start=4）。"""
    buf = bytearray(b"\x00" * 600)
    for i in range(3):
        buf[start + step * i] = 0x47
    buf[1] = 0x01                      # 别让整段都是 0（那会被判成「没写完」）；别碰同步字节
    return bytes(buf)


def setup(tmp):
    dl = os.path.join(tmp, "downloads")
    media = os.path.join(tmp, "media")
    o.DISKS[:] = [{"id": "d1", "root": tmp, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(tmp, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(tmp, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o.SETTLE_SECONDS = 0
    o._tmdb_movie = lambda name: None
    o.tmdb_show = lambda name: None
    o.entry_hash = lambda name: ""
    os.makedirs(dl, exist_ok=True)
    os.makedirs(os.path.join(media, "other"), exist_ok=True)
    return dl, media


def test_magic(tmp):
    print("\n[1] 认得出来的容器（{按扩展名检查的那些}）")
    cases = [
        ("a.mkv", MKV), ("a.mp4", MP4), ("a.mov", MP4), ("a.m4a", MP4),
        ("a.avi", AVI), ("a.wav", WAV), ("a.flv", b"FLV\x01"), ("a.wmv", b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"),
        ("a.rmvb", b".RMF"), ("a.mpg", b"\x00\x00\x01\xba"), ("a.vob", b"\x00\x00\x01\xb9"),
        ("a.flac", b"fLaC"), ("a.mp3", b"ID3\x03\x00"), ("a.mp4.mp3", b"\xff\xfb\x90\x64"),
        ("a.aac", b"\xff\xf1\x50\x80"), ("a.ogg", b"OggS"), ("a.ape", b"MAC "), ("a.dsf", b"DSD "),
        ("a.epub", b"PK\x03\x04"), ("a.cbz", b"PK\x03\x04"), ("a.cbr", b"Rar!\x1a\x07\x00"),
        ("a.pdf", b"%PDF-1.7"), ("a.djvu", b"AT&TFORM"),
    ]
    for name, head in cases:
        p = write(os.path.join(tmp, "magic", name), head, 128)
        v, why = o.container_verdict(p)
        check(v == "ok", "%s → ok（%s）" % (name, why or "magic"))
    p = write(os.path.join(tmp, "magic", "a.ts"), ts_head(0, 188), 64)
    check(o.container_verdict(p)[0] == "ok", "a.ts → ok（188 字节同步）")
    p = write(os.path.join(tmp, "magic", "b.m2ts"), ts_head(4, 192), 64)
    check(o.container_verdict(p)[0] == "ok", "b.m2ts → ok（192 字节同步）")
    mobi = b"\x00" * 60 + b"BOOKMOBI" + b"\x00" * 8
    p = write(os.path.join(tmp, "magic", "a.mobi"), mobi, 64)
    check(o.container_verdict(p)[0] == "ok", "a.mobi → ok（偏移 60 的 BOOKMOBI）")


def test_bad(tmp):
    print("\n[2] 头认不出来 = 坏（这次事故的全部形态）")
    # 真实样本：SONE-096-C.mp4 的头 24 字节，ftyp 在 7168 处，前面是别人的数据
    real = bytes.fromhex("ad44479b89dee883bcace194c000006a90e395706c4f44cc")
    for name, head, hint in [
        ("shift.mp4", real, "7168 偏移后的真样本"),
        ("params.mkv", b"x265 [info]: frame I: 1  kb: 640  open-gop min-keyint=25 crf=29\n", "mkv 头里是 x265 参数文本"),
        ("filler.mkv", b"A" * 512, "纯填充（旧测试就是这么造的）"),
        ("text.mp4", "这是字幕文本不是视频".encode("utf-8"), "中文文本"),
        ("junk.avi", bytes(range(1, 200)), "有结构但认不出来的字节"),
    ]:
        p = write(os.path.join(tmp, "bad", name), head, 200)
        v, why = o.container_verdict(p)
        check(v == "bad", "%s → bad（%s）" % (name, hint))
        check("文件头" in why, "  理由说清了是文件头（%s）" % why[:40])

    print("\n[3] 扩展名和内容装错也算坏")
    p = write(os.path.join(tmp, "bad", "fake.mkv"), b"%PDF-1.7", 64)
    v, why = o.container_verdict(p)
    check(v == "bad" and "pdf" in why, "PDF 改名成 .mkv → bad（%s）" % why)
    p = write(os.path.join(tmp, "bad", "fake.epub"), MKV, 64)
    v, why = o.container_verdict(p)
    check(v == "bad" and "mkv" in why, "mkv 改名成 .epub → bad（%s）" % why)


def test_pending(tmp):
    print("\n[4] 没写完 = 静默跳过（不登记、不告警）")
    p = write(os.path.join(tmp, "wait", "empty.mkv"), b"", 0)
    check(o.container_verdict(p)[0] == "pending", "0 字节 → pending")
    p = write(os.path.join(tmp, "wait", "zeros.mp4"), b"", 4096)
    v, why = o.container_verdict(p)
    check(v == "pending" and "0" in why, "全 0 头 → pending（%s）" % why)
    check(o.container_verdict(os.path.join(tmp, "wait", "nope.mkv"))[0] == "pending",
          "文件不存在 → pending（不是 bad）")
    d = os.path.join(tmp, "wait", "isdir.mkv")
    os.makedirs(d, exist_ok=True)
    check(o.container_verdict(d)[0] == "pending", "同名目录（读不出来）→ pending")

    print("\n[5] 非媒体扩展名根本不检查")
    for name in ("a.srt", "a.nfo", "a.jpg", "a.txt"):
        p = write(os.path.join(tmp, "auxfiles", name), b"A" * 64)
        check(o.container_verdict(p)[0] == "ok", "%s → ok（不按魔数判）" % name)


def test_gate(tmp):
    print("\n[6] gate_files：好的留下、坏的登记、pending 不登记")
    o._state["bad_files"].clear()
    good = write(os.path.join(tmp, "gate", "good.mkv"), MKV, 64)
    bad = write(os.path.join(tmp, "gate", "bad.mkv"), b"A" * 64)
    wait = write(os.path.join(tmp, "gate", "wait.mkv"), b"", 0)
    keep, rejected = o.gate_files([good, bad, wait])
    check(keep == [good], "只留下头正确的那一个")
    check([p for p, _r in rejected] == [bad], "只把坏的那个报上去")
    reg = o._state.get("bad_files") or {}
    check(list(reg) == [bad], "bad_files 里只登记了坏的那个（pending 不进）")
    check(reg and "文件头" in (reg[bad].get("reason") or ""), "登记里带原因")
    check(reg and reg[bad].get("size") == 64, "登记里带文件大小")
    check(reg and reg[bad].get("name") == "bad.mkv", "登记里带文件名")


def test_organize(tmp):
    print("\n[7] 坏文件绝不进库：整条都是坏的时候直接不建记录")
    dl, media = setup(tmp)
    entry = os.path.join(dl, "BrokenPack")
    write(os.path.join(entry, "BrokenPack.mkv"), b"\xad\x44\x47\x9b" + b"z" * 500)
    rec = o.organize_entry(entry, "other")
    check(rec is None, "全部是坏文件 → organize_entry 返回 None（不入库）")
    check(not os.path.exists(os.path.join(media, "other", "BrokenPack")),
          "媒体库里没有建出任何东西")
    check(len(o._state.get("bad_files") or {}) == 1,
          "坏文件被登记了（%d 条：%s）" % (len(o._state.get("bad_files") or {}),
                                     list((o._state.get("bad_files") or {}).values())))
    check(o._state["organized"] == {}, "也没有留下「永久失败」的记录")

    print("\n[8] 混合条目：好的照常进库，坏的跳过并告警")
    setup(tmp)
    entry = os.path.join(dl, "MixedPack")
    write(os.path.join(entry, "01.mkv"), MKV, 512)
    os.makedirs(os.path.join(entry, "CHS"), exist_ok=True)
    write(os.path.join(entry, "CHS", "02.mkv"), MP4, 512)
    write(os.path.join(entry, "03.mkv"), b"x265 [info]: crf=29" + b"z" * 500)
    rec = o.organize_entry(entry, "other")
    check(rec is not None, "混合条目照常入库（不是整条放弃）")
    names = sorted(f.get("from") for f in (rec.get("files") or []))
    check(names == ["01.mkv", "02.mkv"], "只入库了两个好文件（记录里存 basename）：%s" % names)
    lib = os.path.join(media, "other", "MixedPack")
    check(os.path.exists(os.path.join(lib, "01.mkv")), "好文件在库里（01.mkv）")
    check(os.path.exists(os.path.join(lib, "CHS", "02.mkv")), "子目录里的好文件也在（CHS/02.mkv）")
    check(not os.path.exists(os.path.join(lib, "03.mkv")), "坏文件没有出现在库里")
    check(len(o._state.get("bad_files") or {}) == 1, "坏文件被登记（1 条）")

    print("\n[9] 补集也过闸门：只跳过坏的那个，好的照旧补进来")
    setup(tmp)
    entry = os.path.join(dl, "TopupPack")
    write(os.path.join(entry, "e1.mkv"), MKV, 256)
    rec = o.organize_entry(entry, "other")
    check(rec is not None and len(rec.get("files") or []) == 1, "先入库 1 个")
    write(os.path.join(entry, "e2.mkv"), MKV, 256)
    write(os.path.join(entry, "e3.mkv"), b"not a video" * 40)
    o._state["organized"][entry] = rec
    rec2 = o._topup_entry(entry, rec)
    got = sorted(f.get("from") for f in (rec2.get("files") or []))
    check(got == ["e1.mkv", "e2.mkv"], "补进来的是 e1+e2，坏掉的 e3 被挡：%s" % got)


def test_state(tmp):
    print("\n[10] 登记表落盘 / 读回 / 形状容错")
    setup(tmp)
    p = write(os.path.join(tmp, "state", "x.mkv"), b"A" * 128)
    o.gate_files([p])
    on_disk = json.load(open(o.STATE_FILE, encoding="utf-8"))
    check(isinstance(on_disk.get("bad_files"), dict) and p in on_disk["bad_files"],
          "状态文件里有 bad_files，且键是文件的绝对路径")
    got = o.bad_files()
    check(len(got) == 1 and got[0]["path"] == p, "bad_files() 读得回来")
    check(o.clear_bad([p]) == 1 and not o.bad_files(), "clear_bad(paths) 只清指定的")
    o.gate_files([p])
    check(o.clear_bad() == 1 and not o.bad_files(), "clear_bad() 全清")

    # 形状不对（被手改成 list）不能让服务起不来
    with open(o.STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump({"organized": {}, "bad_files": [1, 2, 3]}, fh)
    o._state["bad_files"] = {"旧": {"x": 1}}
    o._load_state()
    check(o._state.get("bad_files") == {}, "bad_files 形状不对 → 按空表加载（不炸）")


def test_settle_zero(tmp):
    print("\n[11] 静置期设成 0 时，刚写完的文件必须立刻算就绪")
    setup(tmp)
    dl = os.path.join(tmp, "downloads")
    d = os.path.join(dl, "Settle.Zero")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "a.mkv")
    with open(p, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"A" * 1024)
    old = o.SETTLE_SECONDS
    try:
        o.SETTLE_SECONDS = 0
        # 连做 12 次：文件系统时间戳精度会让 mtime 落在 now 之后几微秒，
        # 以前这里会偶发返回 False，表现为「刚下完的片子偶尔不入库」。
        vals = [o._entry_ready(d) for _ in range(12)]
        check(all(vals), "SETTLE_SECONDS=0 时 12 次全部就绪（%d/12）"
              % sum(1 for v in vals if v))
        o.SETTLE_SECONDS = 600
        check(o._entry_ready(d) is False, "静置期 600 秒时刚写完不算就绪")
    finally:
        o.SETTLE_SECONDS = old


def test_note_bad_idempotent(tmp):
    print("\n[12] 同一个坏文件被反复扫到：只登记一次、只吼一次")
    setup(tmp)
    d = os.path.join(tmp, "downloads", "Repeat.Bad")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "repeat.mkv")
    with open(p, "wb") as fh:
        fh.write(b"Z" * 4096)

    buf = io.StringIO()
    with redirect_stdout(buf):
        for _ in range(10):          # 模拟主循环每秒扫一次
            o._note_bad(p, "文件头不是任何已知容器")
    lines = [x for x in buf.getvalue().splitlines() if "拒绝入库" in x]
    check(len(lines) == 1, "扫 10 轮只打 1 行日志（实际 %d 行）" % len(lines))
    ent = (o._state.get("bad_files") or {}).get(p) or {}
    first = ent.get("first_ts")
    check(bool(first), "first_ts 记下来了")
    with redirect_stdout(io.StringIO()):
        o._note_bad(p, "文件头不是任何已知容器")
    ent2 = (o._state.get("bad_files") or {}).get(p) or {}
    check(ent2.get("first_ts") == first, "重复登记不改 first_ts（不会被刷成新文件）")
    check(len(o._state.get("bad_files") or {}) == 1, "表里仍然只有这一条")

    # 文件被覆盖成别的大小 → 说明换了一份内容，要重新吼一次
    with open(p, "wb") as fh:
        fh.write(b"Z" * 8192)
    buf = io.StringIO()
    with redirect_stdout(buf):
        o._note_bad(p, "文件头不是任何已知容器")
    check("拒绝入库" in buf.getvalue(), "大小变了会重新告警一次")


def main():
    tmp = tempfile.mkdtemp(prefix="mpj_guard_case_")
    try:
        test_magic(tmp)
        test_bad(tmp)
        test_pending(tmp)
        test_gate(tmp)
        test_organize(tmp)
        test_state(tmp)
        test_settle_zero(tmp)
        test_note_bad_idempotent(tmp)
    finally:
        o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for f in FAILED:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
