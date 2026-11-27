# -*- coding: utf-8 -*-
"""自动补中文字幕（`tools/subtitle_fetch.py`）—— 937 行、此前只有 2 次测试引用。

它做的事很贵：**每申请一次下载链接就扣一次站方配额**（免费额度 20 次/天）。
所以这里钉住的都是「不该浪费额度」和「不该留下半截文件」的契约。

第 47 轮实测到的问题：
  · `save_json()` 直写 → 半截 JSON 被当成「没有文件」，`state.json` 里
    「试过 / 放弃过」全丢，下一轮把整库重搜重下（白烧配额）；
  · 字幕文件也是直写 → 中途被杀留半截，而 `sidecar_zh()` 把它当「已有中文字幕」，
    这条坏字幕**永远不会被换掉**；
  · `Api.fetch()` 无条件 `read()` → 站方给多大的东西就吃多大内存；
  · 压缩包解压没有大小上限（zip bomb 能把入库器线程撑爆）。
"""
import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
BASE = Path(tempfile.mkdtemp(prefix="mpj_sf_"))
os.environ.update({"STATE_DIR": str(BASE / "state"), "OS_API_KEY": "",
                   "JELLYFIN_URL": "http://127.0.0.1:1"})
sys.path.insert(0, TOOLS)

import subtitle_fetch as S                                      # noqa: E402

PASSED, FAILED = [], []
SRT = ("1\n00:00:01,000 --> 00:00:03,000\n你好，世界\n\n"
       "2\n00:00:04,000 --> 00:00:06,000\n这是一句中文字幕\n\n")
ASS = ("[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name\n\n"
       "[Events]\nDialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,你好\n")


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


class FakeResp(object):
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.chunks.pop(0) if self.chunks else b""


def main():
    print("[1] `save_json` 是原子写：不留 .tmp、内容可读回")
    p = BASE / "state.json"
    S.save_json(p, {"tried": {"a": 1}})
    check(not list(p.parent.glob("*.tmp")), "没有残留的 .tmp")
    check(json.loads(p.read_text(encoding="utf-8"))["tried"] == {"a": 1}, "内容正确")
    p.write_text("{半截", encoding="utf-8")
    check(S.load_json(p, {"x": 1}) == {"x": 1}, "坏文件回落默认值（不会被当成空成功）")

    print()
    print("[2] `_broken_sub`：残缺字幕要认出来")
    zero = BASE / "z.zh.srt"
    zero.write_bytes(b"")
    check(S._broken_sub(zero) is True, "0 字节 → 残")
    tiny = BASE / "t.zh.srt"
    tiny.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\n")
    check(S._broken_sub(tiny) is True, "小于 64 字节 → 残")
    good = BASE / "g.zh.srt"
    good.write_text(SRT, encoding="utf-8")
    check(S._broken_sub(good) is False, "正常 SRT → 不残")
    gass = BASE / "g.zh.ass"
    gass.write_text(ASS, encoding="utf-8")
    check(S._broken_sub(gass) is False, "ASS 也认时间轴")

    print()
    print("[3] `sidecar_zh`：残缺那份不算「已经有字幕」")
    vid = BASE / "某片 (2024).mkv"
    vid.write_bytes(b"V" * 128)
    (BASE / "某片 (2024).zh.srt").write_bytes(b"")
    check(S.sidecar_zh(vid) is None, "0 字节的同名中文字幕被忽略")
    (BASE / "某片 (2024).zh.srt").write_text(SRT, encoding="utf-8")
    hit = S.sidecar_zh(vid)
    check(hit is not None and hit.name == "某片 (2024).zh.srt", "正常那份能找到", hit)

    print()
    print("[4] `extract_payload`：压缩包/编码/上限")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("sub.srt", SRT)
        zf.writestr("__MACOSX/._sub.srt", b"junk")
    got = S.extract_payload(buf.getvalue())
    check(got and got[0] == "srt" and "中文字幕" in got[1].decode("utf-8"), "zip 里取到 srt", got and got[0])

    buf2 = io.BytesIO()
    with zipfile.ZipFile(buf2, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("huge.srt", b"0" * (S.ZIP_ENTRY_MAX + 1024))
    check(S.extract_payload(buf2.getvalue()) is None, "超上限的条目直接放弃（防 zip bomb）")

    buf3 = io.BytesIO()
    with zipfile.ZipFile(buf3, "w") as zf:
        zf.writestr("__MACOSX/._only.srt", b"junk")
    check(S.extract_payload(buf3.getvalue()) is None, "只有 __MACOSX 时算没有字幕")

    check(S.extract_payload(b"Rar!\x1a\x07\x00") is None, "rar 明确放弃（不装作成功）")
    gbk = SRT.encode("gb18030")
    got2 = S.extract_payload(gbk)
    check(got2 and got2[0] == "srt", "GB18030 纯文本也认")
    check(S.extract_payload(ASS.encode("utf-8"))[0] == "ass", "ASS 判成 ass")
    check(S.extract_payload(b"\x00\x01\x02\x03") is None, "二进制垃圾 → None")

    print()
    print("[5] `Api.fetch`：下载有上限")
    api = S.Api({"api_key": "k"})
    real_opener = S.OPENER

    class FakeOpener(object):
        def __init__(self, chunks):
            self.chunks = chunks

        def open(self, req, timeout=None):
            return FakeResp(self.chunks)
    S.OPENER = FakeOpener([b"x" * (1 << 20)] * 40)          # 40MB
    try:
        check(api.fetch("https://example.com/big") is None, "超过 32MB → 放弃，不吃满内存")
    finally:
        S.OPENER = FakeOpener([SRT.encode("utf-8"), b""])
    try:
        ok = api.fetch("https://example.com/ok")
        check(ok is not None and b"00:00:01" in ok, "正常小文件照旧能下")
    finally:
        S.OPENER = real_opener

    print()
    print("[6] `install`：坏字幕能被换掉、好字幕不重下、写失败不留半截")
    class FakeApi(object):
        def __init__(self, payload):
            self.payload = payload
            self.calls = 0

        def download_link(self, fid):
            self.calls += 1
            return "https://example.com/sub"

        def fetch(self, link):
            return self.payload

    class FakeJF(object):
        def __init__(self):
            self.notified = []

        def notify_new_file(self, path, item_id=None):
            self.notified.append(path)
            return True

    def plan_for(video, duration=600.0):
        return S.Plan(item={"Id": "abc"}, path=video, jf_path="/media/x", title="某片",
                      year=2024, duration=duration, params={}, hint="",
                      kind="movie", picked={"attributes": {"files": [{"file_id": 1}],
                                                           "release": "某片.2024"}},
                      score=9.0)

    vid2 = BASE / "另一片 (2024).mkv"
    vid2.write_bytes(b"V" * 128)
    broken = BASE / "另一片 (2024).zh.srt"
    broken.write_bytes(b"")                                  # 上一轮写坏的
    api2 = FakeApi(SRT.encode("utf-8"))
    jf = FakeJF()
    msg = S.install(api2, jf, plan_for(vid2), 0.25, False)
    check("已保存" in msg, "残缺的那份被换掉了", msg)
    check(broken.stat().st_size > 64, "文件现在是有内容的", broken.stat().st_size)
    check(not list(BASE.glob("*.tmp")), "没留下 .tmp 半成品")
    check(jf.notified and jf.notified[0].endswith(".zh.srt"), "通知了 Jellyfin", jf.notified)

    msg2 = S.install(FakeApi(SRT.encode("utf-8")), jf, plan_for(vid2), 0.25, False)
    check("已有中文字幕" in msg2, "第二次不再申请下载（不白烧配额）", msg2)

    print()
    print("[7] `install`：中文占比不足 / 时间轴不匹配 → 丢弃，一个文件都不留")
    vid3 = BASE / "英文片 (2024).mkv"
    vid3.write_bytes(b"V" * 128)
    eng = "1\n00:00:01,000 --> 00:00:03,000\nHello world\n\n"
    msg3 = S.install(FakeApi(eng.encode("utf-8")), jf, plan_for(vid3), 0.25, False)
    check("中文占比过低" in msg3, "英文占位字幕被判掉", msg3)
    check(not (BASE / "英文片 (2024).zh.srt").exists(), "没写文件")
    long_sub = SRT + "3\n00:08:20,000 --> 00:08:30,000\n最后一句中文字幕\n\n"
    msg4 = S.install(FakeApi(long_sub.encode("utf-8")), jf,
                     plan_for(vid3, duration=60.0), 0.25, False)
    check("字幕比视频长" in msg4, "字幕明显长于视频 → 判掉", msg4)
    check(not (BASE / "英文片 (2024).zh.srt").exists(), "也没写文件")

    print()
    print("[9] 日志会滚：不再无限增长")
    S.LOG_FILE.write_text("x" * (S.LOG_MAX + 10), encoding="utf-8")
    S._LOG_BYTES[0] = None
    S._LOG_SEEN.clear()
    S.log("触发一次滚动")
    bak = S.LOG_FILE.with_name(S.LOG_FILE.name + ".1")
    check(bak.exists(), "旧日志被滚成 .1", bak.name)
    check(S.LOG_FILE.stat().st_size < S.LOG_MAX, "新日志重新开始", S.LOG_FILE.stat().st_size)
    check("触发一次滚动" in S.LOG_FILE.read_text(encoding="utf-8"), "新一行进了新文件")

    print()
    print("[8] 配额计数：申请过链接就算用过（哪怕后面丢弃）")
    quota = {"used": False}
    vid4 = BASE / "另一部 (2024).mkv"
    vid4.write_bytes(b"V" * 128)
    S.install(FakeApi(eng.encode("utf-8")), jf, plan_for(vid4), 0.25, False, quota=quota)
    check(quota["used"] is True, "额度已经消耗 → 本地要记上（否则显示 0/20 而站方已耗尽）")


try:
    main()
finally:
    import shutil
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
