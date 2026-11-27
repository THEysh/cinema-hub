# -*- coding: utf-8 -*-
"""「已删记录」账本：摘记录前存档，还原 / 手动恢复时接回来。

背景（2026-11-25 现场）：记录是媒体库路径的唯一来源。外部删除同步摘掉记录之后，
用户哪怕把文件撤销回来，那堆文件也再没人认得（界面：「库里没记录」），种子也一起
没了。所以摘记录之前先整条写进 append-only 账本 <STATE_DIR>/records_bye.jsonl。

这个文件钉住：
  [1] 账本读写：一行一条、能按天过滤；
  [2] bye_find 按哈希 / 下载名 / 库内路径都能对上；
  [3] bye_targets 给出「可接回」的文件与目录；
  [4] adopt_record：把记录接回台账（已有就拒绝、对不上就说清楚）；
  [5] restore_records：回收站还原后按 src 接回，返回要 recheck 的 hash；
  [6] delete_entries 真的会存档（在 pop 之前），记录删了账本还在；
  [7] 静态：server 的 /api/trash/restore 补扫 + recheck；organizer 有 adopt_record。
      （2026-11-26 资源账本重构后 scan_gap_act 的 adopt 入口与「接回记录」
        UI 按钮随旧找漏链下线，相应静态断言移除。）

跑法：python tools/tests/test_records_bye.py
"""

import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

BASE = tempfile.mkdtemp(prefix="mpj_bye_")
os.environ.update({
    "STATE_DIR": os.path.join(BASE, "state"),
    "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0", "SETTLE_SECONDS": "0",
    "STALE_GRACE": "0",
})
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer as o  # noqa: E402

OK, BAD = [], []


def check(cond, msg, extra=""):
    (OK if cond else BAD).append(msg)
    print(("  \u2713 " if cond else "  \u2717 ") + msg +
          (("  \u2192 " + str(extra)) if extra and not cond else ""))


def mkvid(p, tag=b"A"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + tag * 2044)
    t = time.time() - 7200
    os.utime(p, (t, t))


def fresh_disk(tag):
    d1 = os.path.join(BASE, "d_" + tag)
    for sub in ("media/movies", "media/tv", "downloads/tv"):
        os.makedirs(os.path.join(d1, sub), exist_ok=True)
    o.SETTLE_SECONDS = 0
    o.DISKS = [{"id": "d1", "root": d1, "media": os.path.join(d1, "media")}]
    o._state["organized"] = {}
    o._snap_refresh()
    return d1


def make_entry(d1, name):
    pack = os.path.join(d1, "downloads", "tv", name)
    mkvid(os.path.join(pack, name + " S01E01.mkv"), b"A")
    mkvid(os.path.join(pack, name + " S01E01.srt"), b"S")
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()
    return pack, rec


def wipe_bye():
    try:
        os.remove(o.BYE_FILE)
    except OSError:
        pass


def main():
    print("[1] 账本读写")
    wipe_bye()
    rec = {"src": "PackA", "hash": "a" * 40, "ok": True, "ts": 1.0,
           "target": "/d1/media/tv/PackA/PackA S01E01.mkv",
           "files": [{"from": "PackA S01E01.mkv",
                       "to": "/d1/media/tv/PackA/PackA S01E01.mkv", "state": "linked"}]}
    check(o.bye_save(rec, key="/d1/downloads/tv/PackA", reason="删除") is True,
          "存档成功")
    rows = o.bye_rows()
    check(len(rows) == 1, "读回一条", len(rows))
    check(rows and rows[0].get("key") == "/d1/downloads/tv/PackA", "key 落盘")
    check(rows and rows[0].get("rec", {}).get("files"), "整条记录都在（不是只存名字）")
    check(rows and rows[0].get("reason") == "删除", "存了原因")

    print("[2] 按天过滤")
    with open(o.BYE_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": time.time() - 40 * 86400, "reason": "旧",
                             "key": "/d1/downloads/tv/Old", "src": "Old",
                             "hash": "b" * 40, "rec": {"src": "Old"}},
                            ensure_ascii=False) + "\n")
    check(len(o.bye_rows()) == 1, "超出保留期的行读不出来", len(o.bye_rows()))
    check(len(o.bye_rows(days=60)) == 2, "放宽天数就能看到", len(o.bye_rows(days=60)))

    print("[3] bye_find：哈希 / 下载名 / 库内路径")
    check((o.bye_find(hash_="a" * 40) or {}).get("key") == "/d1/downloads/tv/PackA",
          "按哈希能对上")
    check((o.bye_find(name="PackA") or {}).get("key") == "/d1/downloads/tv/PackA",
          "按下载名能对上")
    check((o.bye_find(path="/d1/media/tv/PackA/PackA S01E01.mkv") or {}).get("key")
          == "/d1/downloads/tv/PackA", "按库内路径能对上")
    check(o.bye_find(name="NoSuchPack") is None, "对不上就返回 None")

    print("[4] bye_targets：哪些行可以「接回记录」")
    files, dirs = o.bye_targets()
    check(os.path.normpath("/d1/media/tv/PackA/PackA S01E01.mkv") in files,
          "有库内文件路径")
    check(os.path.normpath("/d1/media/tv/PackA") in dirs, "有所在目录")

    print("[5] adopt_record：把记录接回台账")
    d1 = fresh_disk("adopt")
    os.makedirs(os.path.join(d1, "media", "tv", "PackA"), exist_ok=True)
    pack = os.path.join(d1, "downloads", "tv", "PackA")
    res = o.adopt_record(os.path.join(d1, "media", "tv", "PackA"))
    check(res.get("ok") is False, "账本里的路径和这块盘对不上时不硬接", res)
    # 用这块盘的账本行，模拟「记录被摘了、文件又回来了」
    wipe_bye()
    rec2 = {"src": "PackB", "hash": "c" * 40, "ok": True, "ts": 1.0,
            "target": os.path.join(d1, "media", "tv", "PackB", "PackB S01E01.mkv"),
            "files": [{"from": "PackB S01E01.mkv",
                        "to": os.path.join(d1, "media", "tv", "PackB",
                                           "PackB S01E01.mkv"), "state": "linked"}]}
    o.bye_save(rec2, key=os.path.join(d1, "downloads", "tv", "PackB"), reason="删除")
    res = o.adopt_record(os.path.join(d1, "media", "tv", "PackB"))
    check(res.get("ok") is True, "按目录接回成功", res)
    check(res.get("hash") == "c" * 40, "带回 hash（调用方要用它去 recheck）", res)
    check(os.path.join(d1, "downloads", "tv", "PackB") in o._state["organized"],
          "记录真的进了台账")
    res = o.adopt_record(os.path.join(d1, "media", "tv", "PackB"))
    check(res.get("ok") is False and "已经在台账" in str(res.get("error")),
          "重复接回被拒绝", res)
    res = o.adopt_record(os.path.join(d1, "media", "tv"))
    check(res.get("ok") is False, "对不上的目录不瞎接", res)

    print("[6] restore_records：回收站还原来接记录")
    got = o.restore_records([os.path.join(d1, "downloads", "tv", "PackB")])
    check(got == [], "已经在台账里的不重复接")
    o._state["organized"].pop(os.path.join(d1, "downloads", "tv", "PackB"), None)
    got = o.restore_records([os.path.join(d1, "downloads", "tv", "PackB")])
    check(len(got) == 1, "摘掉的记录被接回来了", got)
    check((got or [{}])[0].get("hash") == "c" * 40, "带回 hash")
    check(os.path.join(d1, "downloads", "tv", "PackB") in o._state["organized"],
          "台账里真的有这条")

    print("[7] delete_entries 真的会存档（在摘记录之前）")
    d2 = fresh_disk("del")
    wipe_bye()
    pack2, _rec = make_entry(d2, "PackC")
    res = o.delete_entries([pack2])
    check(pack2 not in o._state["organized"], "记录被摘掉了")
    rows = o.bye_rows()
    check(len(rows) == 1, "摘之前存了一份", len(rows))
    check(rows and os.path.normpath(rows[0].get("key") or "") == os.path.normpath(pack2),
          "存的是这条的 key", rows[:1] and rows[0].get("key"))
    check(bool((rows or [{}])[0].get("rec", {}).get("files")), "整条记录都在")
    res2 = o.adopt_record(pack2)
    check(res2.get("ok") is True, "删完还能按账本接回来", res2)

    print("[8] 静态：server / 界面接线")
    srv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    # 实现体已从 do_POST 提成 Handler._restore_route（第 15 轮 async 化），
    # 所以要在方法体里找，不能在路由分发行里找。
    i_rest = srv.find("def _restore_route(")
    i_next = srv.find("\n    def ", i_rest + 10)
    seg = srv[i_rest:i_next if i_next > 0 else i_rest + 3000]
    check("seedguard.request_recheck" in seg, "还原之后让种子重新校验")
    check(seg.count("organizer.trash_restore") == 1, "还原入口只调一次")
    check("def adopt_record" in open(os.path.join(TOOLS, "organizer.py"),
                                     encoding="utf-8").read(), "organizer 有 adopt_record")

    print()
    print("通过 %d 项，失败 %d 项" % (len(OK), len(BAD)))
    if BAD:
        for b in BAD:
            print("  \u2717 " + b)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())