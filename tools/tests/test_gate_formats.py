# -*- coding: utf-8 -*-
"""第 63 轮：魔数闸门的「反向风险」—— 合法格式被判成坏文件。

闸门的正向作用（7168 偏移那种坏文件不许入库）在 `test_container_guard.py` 里钉着。
这里管反向：`_CHECK_EXT` 里**每一个**扩展名都必须有出路，否则那种格式的文件会被
永久拒绝入库，而界面只写「文件头不对」——用户会以为是下载坏了。

做法：给每个扩展名造一个「按格式规范正确」的文件头，丢给 `container_verdict()`，
要求 `ok`。顺带钉住「扩展名与内容装错」「空文件/全 0 不算坏」这两条。
"""
import io
import os
import shutil
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

import organizer as O  # noqa: E402

_OK = [0, 0]


def check(cond, msg):
    if cond:
        _OK[0] += 1
        print("✓ %s" % msg)
    else:
        _OK[1] += 1
        print("✗ %s" % msg)


def ts_head(off, step):
    b = bytearray(step * 4 + 8)
    for i in range(4):
        b[off + i * step] = 0x47
    return bytes(b)


def sample(ext):
    """按格式规范造一个正确的文件头（后缀字节补 0）。"""
    e = ext.lower()
    table = {
        ".mkv": b"\x1a\x45\xdf\xa3", ".webm": b"\x1a\x45\xdf\xa3",
        ".mp4": b"\x00\x00\x00\x18ftypisom", ".m4v": b"\x00\x00\x00\x18ftypM4V ",
        ".mov": b"\x00\x00\x00\x14ftypqt  ",
        ".avi": b"RIFF" + struct.pack("<I", 1000) + b"AVI LIST",
        ".wav": b"RIFF" + struct.pack("<I", 1000) + b"WAVEfmt ",
        ".flv": b"FLV\x01\x05\x00\x00\x00\x09",
        ".wmv": b"\x30\x26\xb2\x75\x8e\x66\xcf\x11",
        ".rmvb": b".RMF", ".rm": b".RMF",
        ".mpg": b"\x00\x00\x01\xba", ".mpeg": b"\x00\x00\x01\xba",
        ".vob": b"\x00\x00\x01\xba",
        ".ogg": b"OggS\x00\x02", ".opus": b"OggS\x00\x02",
        ".flac": b"fLaC", ".mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00",
        ".m4a": b"\x00\x00\x00\x20ftypM4A ", ".aac": b"\x00\x00\x00\x20ftypM4A ",
        ".ape": b"MAC ", ".dsf": b"DSD ",
        ".dff": b"FRM8", ".tta": b"TTA1", ".wv": b"wvpk",
        ".aiff": b"FORM" + struct.pack(">I", 100) + b"AIFF",
        ".alac": b"caff\x00\x01",
        ".pdf": b"%PDF-1.7\n",
        ".epub": b"PK\x03\x04", ".cbz": b"PK\x03\x04",
        ".cbr": b"Rar!\x1a\x07\x00",
        ".djvu": b"AT&TFORM",
    }
    if e in (".mobi", ".azw3", ".azw"):
        b = bytearray(80)
        b[60:68] = b"BOOKMOBI"
        return bytes(b)
    if e == ".ts":
        return ts_head(0, 188)
    if e == ".m2ts":
        return ts_head(4, 192)
    if e == ".iso":
        # 光盘镜像：前 512 字节内没有可靠魔数（CD001 在偏移 32769），
        # 闸门对它的要求只有「不是空、不是全 0」
        return b"\x00" * 32 + b"iso9660-ish" + b"\x00" * 400
    return table.get(e)


def main():
    tmp = tempfile.mkdtemp(prefix="mpj_fmt_")
    try:
        # [1] 每个受检扩展名都要能过
        missing = []
        for ext in sorted(O._CHECK_EXT):
            head = sample(ext)
            if head is None:
                missing.append((ext, "测试里没有样本"))
                continue
            p = os.path.join(tmp, "x" + ext)
            io.open(p, "wb").write(head + b"\x00" * 64)
            verdict, why = O.container_verdict(p)
            if verdict != "ok":
                missing.append((ext, "%s：%s" % (verdict, why)))
            os.remove(p)
        check(not missing, "受检的 %d 个扩展名都有出路（坏 %d 个）"
              % (len(O._CHECK_EXT), len(missing)))
        for ext, why in missing:
            print("    ✗ %-6s %s" % (ext, why))

        # [2] 新增扩展名时不许「忘了配魔数」
        known = {m[2] for m in O._MEDIA_MAGIC} | {"ts", "mp3", "mpeg", "mobi"}
        check("aiff" in known and "tta" in known and "wv" in known,
              "第六十三轮补的五种音频容器都在魔数表里")
        check(O._NO_MAGIC_EXT == {".iso"}, "ISO 单列在 _NO_MAGIC_EXT（没有可靠魔数）")

        # [3] 装错要拦住（两个方向）
        p = os.path.join(tmp, "mis1.mkv")
        io.open(p, "wb").write(sample(".pdf"))
        v, why = O.container_verdict(p)
        check(v == "bad" and "pdf" in why, "视频扩展名 + pdf 内容 → bad")
        p = os.path.join(tmp, "mis2.epub")
        io.open(p, "wb").write(sample(".mkv"))
        v, why = O.container_verdict(p)
        check(v == "bad" and "mkv" in why, "电子书扩展名 + mkv 内容 → bad")

        # [4] 空文件 / 全 0 是「还没写完」，不是坏
        p = os.path.join(tmp, "zero.aiff")
        io.open(p, "wb").write(b"\x00" * 4096)
        check(O.container_verdict(p)[0] == "pending", "全 0 头 → pending")
        p = os.path.join(tmp, "empty.wv")
        io.open(p, "wb").write(b"")
        check(O.container_verdict(p)[0] == "pending", "0 字节 → pending")

        # [5] 认不出的扩展名根本不查
        p = os.path.join(tmp, "x.srt")
        io.open(p, "wb").write(b"1\n00:00:01,000 --> 00:00:02,000\nhi\n")
        check(O.container_verdict(p) == ("ok", ""), "字幕不查魔数")

        # [6] 坏的还是坏的
        p = os.path.join(tmp, "rot7168.mkv")
        io.open(p, "wb").write(b"\xad\x44\x47\x9b\x7a\x7a\x7a\x7a" + b"x" * 4096)
        v, why = O.container_verdict(p)
        check(v == "bad" and "不是任何已知容器" in why, "7168 偏移那种坏头仍判 bad")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("ok=%d fail=%d" % (_OK[0], _OK[1]))
    return 1 if _OK[1] else 0


if __name__ == "__main__":
    raise SystemExit(main())
