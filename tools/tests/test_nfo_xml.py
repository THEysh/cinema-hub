# -*- coding: utf-8 -*-
"""nfo 必须是合法 XML：片名里的 `&` 不能被原样写进去。

2026-11-21（第四十五轮）实测：`_safe_name()` 只清文件系统非法字符（`\\ / : * ? " < > |`
与控制字符），`&` 在文件名里是合法的 —— 于是「Tom & Jerry」「Fast & Furious」
「Beauty & the Beast」这类片名写进 nfo 就成了 `<title>Tom & Jerry</title>`：裸 `&`
不是合法 XML，Jellyfin 的 nfo 解析器直接失败，退回按文件名猜，海报/评分/集列表全丢。

本文件锁住三件事：
  1. 任何片名写出来的 nfo 都能被 XML 解析器解析；
  2. 解析出来的文本与片名逐字相同（转义不能把内容改掉）；
  3. `uniqueid` 仍然带 `default="true"`（否则 Jellyfin 不把它当主 ProviderIds）。
"""
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

import organizer as o  # noqa: E402

FAILED = []
TMP = tempfile.mkdtemp(prefix="nfoxml-")


def check(cond, msg):
    if cond:
        print("  ✓", msg)
    else:
        print("  ✗", msg)
        FAILED.append(msg)


def read_nfo(folder, name):
    p = os.path.join(folder, name)
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def parse(body):
    if not body:
        return None, "没写出来"
    text = body
    if text.startswith("<?xml"):
        text = text.split("\n", 1)[1]
    try:
        return ET.fromstring(text), ""
    except Exception as exc:            # noqa: BLE001
        return None, str(exc)


def test_ampersand():
    print("[1] 片名里带 & 也要写出合法 XML")
    cases = [
        ("movies", "Tom & Jerry", "movie.nfo"),
        ("movies", "Fast & Furious 9", "movie.nfo"),
        ("movies", "Dungeons & Dragons: Honor Among Thieves", "movie.nfo"),
        ("tv", "Law & Order", "tvshow.nfo"),
        ("tv", "A&B 特别版", "tvshow.nfo"),
        ("movies", "5 < 6 & 7 > 4", "movie.nfo"),
    ]
    for kind, raw, fname in cases:
        folder = os.path.join(TMP, "case-" + str(abs(hash((kind, raw))) % 10 ** 8))
        title = o._safe_name(raw)
        o._write_nfo(folder, {"title": title, "original": title,
                              "year": "2024", "tmdb_id": "12345", "kind": kind})
        body = read_nfo(folder, fname)
        root, err = parse(body)
        check(root is not None, "%s → XML 可解析%s" % (raw, "" if root is not None else "（%s）" % err))
        if root is None:
            continue
        got = (root.findtext("title") or "").strip()
        check(got == title.strip(), "解析出的标题与原名一致（%r == %r）" % (got, title.strip()))
        uid = root.find("uniqueid")
        check(uid is not None and uid.get("default") == "true",
              "%s：uniqueid 仍带 default=\"true\"" % raw)
        check((uid.text or "").strip() == "12345", "%s：uniqueid 值没被转义搞坏" % raw)


def test_no_stray_tags():
    print("[2] 转义不许把整段文本吞掉")
    d = os.path.join(TMP, "selfcheck")
    o._write_nfo(d, {"title": "Fast & Furious 9", "original": "Fast & Furious 9",
                     "year": "2021", "tmdb_id": "385128", "kind": "movies"})
    body = read_nfo(d, "movie.nfo")
    check("<title>" in body and "</title>" in body, "仍有 <title> 节点")
    check("&amp;" in body, "& 被写成 &amp;（%s）"
          % [l.strip() for l in body.splitlines() if "title" in l][:1])
    check("Fast & Furious 9" not in body, "原文里的裸 & 不再出现")
    root, err = parse(body)
    check(root is not None, "整体可解析%s" % ("" if root is not None else "（%s）" % err))
    if root is not None:
        check((root.findtext("title") or "").strip() == "Fast & Furious 9",
              "解析回来是原文")


try:
    test_ampersand()
    test_no_stray_tags()
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("")
if FAILED:
    print("失败 %d 项：" % len(FAILED))
    for m in FAILED:
        print("  -", m)
    sys.exit(1)
print("全部通过")
