# -*- coding: utf-8 -*-
"""影子核对（tools/shadow_check.py）—— 新增工具，先把契约钉住。

它比的是「Jellyfin 眼里的库」和「盘上真实文件」：对账那三边（台账/盘上/qB）
都绿的时候，Jellyfin 仍可能给人看一个打不开的条目。这里覆盖两个方向 + 路径映射。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
BASE = tempfile.mkdtemp(prefix="mpj_sh_")
os.environ.update({"JF_MEDIA_ROOT": "/media", "JF_FINDER_ROOT": BASE,
                   "JELLYFIN_API_KEY": "k", "D1_ROOT": BASE})
sys.path.insert(0, TOOLS)

import shadow_check as S                                        # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


def touch(rel, data=b"V" * 32):
    p = os.path.join(BASE, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


def main():
    print("[1] 路径映射：Jellyfin 前缀 → finder 前缀")
    check(S.to_finder("/media/movies/a.mkv") == BASE + "/movies/a.mkv", "库根下正常映射",
          S.to_finder("/media/movies/a.mkv"))
    check(S.to_finder("/media") == BASE, "正好等于库根")
    check(S.to_finder("/mediax/a.mkv") is None, "前缀像但不是（/mediax）→ 不算")
    check(S.to_finder("/config/plugins/x.dll") is None, "库根之外 → None")
    check(S.to_finder("") is None and S.to_finder(None) is None, "空/None → None")
    check(S.to_finder("/media/tv/a\\b.mkv") == BASE + "/tv/a/b.mkv", "反斜杠归一")
    check(S.to_finder("/media/tv/a\\b.mkv").count("\\\\") == 0, "结果里没有双反斜杠")

    print()
    print("[2] Jellyfin → 盘：缺文件 / 0 字节 / 重复入库")
    ok = touch("movies/ok.mkv")
    gone = touch("movies/gone.mkv")
    empty = touch("movies/empty.mkv", b"")
    os.remove(gone)
    entries = [
        {"Name": "ok", "Path": "/media/movies/ok.mkv"},
        {"Name": "gone", "Path": "/media/movies/gone.mkv"},
        {"Name": "empty", "Path": "/media/movies/empty.mkv"},
        {"Name": "dup", "Path": "/media/movies/ok.mkv"},
        {"Name": "no-path"},
        {"Name": "out", "Path": "/media2/elsewhere.mkv"},
    ]
    a = S.audit(entries, [os.path.join(BASE, "movies")])
    check(a["missing"] == [BASE + "/movies/gone.mkv"], "盘上找不到的文件被列出", a["missing"])
    check(a["empty"] == [BASE + "/movies/empty.mkv"], "0 字节被列出", a["empty"])
    check(len(a["dup"]) == 1 and a["dup"][0]["items"] == 2,
          "同一文件被两条引用 → 重复入库", a["dup"])
    check(a["no_path"] == ["no-path"], "没有 Path 的单独记")
    check(a["unmapped"] == ["/media2/elsewhere.mkv"], "库根外的路径单独记")
    check(a["jf_total"] == 6, "总数取全部条目", a["jf_total"])

    print()
    print("[3] 盘 → Jellyfin：库里有、库里没有的（漏扫）")
    orph = touch("shelf/lost.mkv")
    touch("shelf/known.mkv")
    a = S.audit([{"Name": "known", "Path": "/media/shelf/known.mkv"}],
                [os.path.join(BASE, "shelf")])
    check(a["orphans"] == [S._norm(orph)], "盘上有、Jellyfin 没收录 → orphan", a["orphans"])
    check(a["disk_total"] == 2, "盘上视频总数也算出来", a["disk_total"])

    print()
    print("[4] 隐藏目录/系统目录不该算成 orphan（NAS 垃圾目录）")
    touch("movies/@eaDir/thumb.mkv")
    touch("movies/.hidden/x.mkv")
    a = S.audit([{"Name": "ok", "Path": "/media/movies/ok.mkv"}],
                [os.path.join(BASE, "movies")])
    bad = [p for p in a["orphans"] if "@eaDir" in p or "/.hidden/" in p]
    check(bad == [], "@eaDir / .hidden 被跳过", bad)

    print()
    print("[5] bad_count / main 的退出码")
    clean = S.audit([{"Name": "ok", "Path": "/media/movies/ok.mkv"}], [])
    check(S.bad_count(clean) == 0, "一致时计数 0", S.bad_count(clean))
    check(S.bad_count({"no_path": ["x"], "unmapped": [], "missing": ["y"], "empty": [],
                       "dup": [], "orphans": []}) == 2, "不一致时按处数累加")

    keep_key, keep_api = S.JF_KEY, S.items
    try:
        S.JF_KEY = ""
        check(S.main([]) == 2, "没配 key → 退出码 2（跳过，不算失败）")
        S.JF_KEY = "k"
        S.items = lambda: (_ for _ in ()).throw(TimeoutError("boom"))
        check(S.main([]) == 2, "Jellyfin 连不上 → 退出码 2（不是 1）")
        S.items = lambda: [{"Name": "ok", "Path": "/media/movies/ok.mkv"}]
        check(S.main(["--json"]) == 1, "有 orphan 时 --json 退出码 1")
        S.items = lambda: []
        os.remove(os.path.join(BASE, "shelf/lost.mkv"))
        check(S.main([]) in (0, 1), "空库也能跑完（不抛）")
    finally:
        S.JF_KEY, S.items = keep_key, keep_api


try:
    main()
finally:
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
