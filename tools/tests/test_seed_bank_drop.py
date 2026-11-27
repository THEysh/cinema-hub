# -*- coding: utf-8 -*-
"""删种子的时候，仓库里那份备份也要跟着走（2026-11-25 用户发现的漏删）。

现场：用户在检查页点了「三项删除」，qB 里的种子没了、下载区文件没了、硬链接没了，
但 <STATE_DIR>/seedbank/<hash>.json 与 .torrent 还留着。下一轮 bank_status() 把
「qB 里没有的都算成 gone」→ 检查页开出一行「种子丢了 · 重加」，等于刚删完就劝你
把整个 199 GB 的包重下回来。仓库只增不删，没有任何出口。

四条口径：
  ① 主动删种子（三项删除 / 批量删除 / 回收 / 外部删除同步 / torrent_drop）时，
     顺手 bank_drop 掉那份备份；
  ② 预览临时种（落点 <盘根>/temp_dl/preview/<hash>）跟刷流种一样是「设计上会被
     删掉」的，本来就不该进仓库；早先进去的老条目在 bank_sync 时顺手清掉；
  ③ bank_status 里这种条目不进 gone（单独列在 brush_gone 里看得见，但不催人修）；
  ④ 已经堆下的孤儿有出口：G 类行「删掉备份」→ /api/seed/fix {action: purge}。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_bank_drop_")
os.environ.setdefault("STATE_DIR", os.path.join(TMP, "state"))
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402
import seedguard          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ok " if cond else "  XX ") + msg
          + (("  -> " + str(extra)) if extra and not cond else ""))


organizer.DISKS = [{"id": "d1", "root": TMP, "label": "d1"}]
organizer.DISK_DL = {"d1": os.path.join(TMP, "downloads")}
organizer.DISK_TEMP = {"d1": os.path.join(TMP, "temp_dl")}
organizer.STATE_DIR = os.path.join(TMP, "state")

PREV = sorted(seedguard.preview_roots())
PREV_DIR = PREV[0] if PREV else ""


class FakeQB:
    def __init__(self, torrents):
        self.torrents = list(torrents)
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append(path)
        if path.startswith("/api/v2/torrents/info"):
            return json.dumps(self.torrents)
        if path.startswith("/api/v2/torrents/trackers"):
            return json.dumps([{"url": "https://tracker.m-team.cc/announce?credential=SIG"}])
        return ""

    def get_bytes(self, path, timeout=120):
        # 真种子几百字节以上；给够 100 字节，否则 bank_sync 每轮都当「文件太小」重取
        return (b"d4:infod4:name4:testee" + b"0" * 120) if "export" in path else b""

    def all_hashes(self):
        return {(t.get("hash") or "").lower() for t in self.torrents}


def put(h, save_path, size=123):
    """在仓库里放一份「备份」（json + torrent），模拟已经被删掉的种。"""
    d = seedguard.bank_dir()
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, h + ".torrent"), "wb") as f:
        f.write(b"d4:infod4:name1:x" + b"0" * 120)
    with open(os.path.join(d, h + ".json"), "w", encoding="utf-8") as f:
        json.dump({"hash": h, "name": "测试-" + h[:6], "save_path": save_path,
                   "size": size}, f)


def have(h):
    d = seedguard.bank_dir()
    return ([f for f in os.listdir(d) if f.startswith(h)] if os.path.isdir(d) else [])


def main():
    print("[1] 预览临时种的落点判据")
    check(PREV_DIR == os.path.join(TMP, "temp_dl", "preview").replace(chr(92), "/"),
          "预览落点 = <盘根>/temp_dl/preview", PREV)
    check(seedguard._on_preview(PREV_DIR) is True, "等于根本身算预览种")
    check(seedguard._on_preview(os.path.join(PREV_DIR, "abc123")), "子目录算")
    check(seedguard._on_preview(os.path.join(PREV_DIR, "abc123", "0.mkv")), "里面的文件算")
    check(seedguard._on_preview(os.path.join(TMP, "temp_dl")) is False,
          "temp_dl 本身不算（那是真在下的种，要进仓库）")
    check(seedguard._on_preview(PREV_DIR + "x") is False, "previewx 这种前缀相近的不算")
    check(seedguard._on_preview("", None) is False, "空值不算、不抛")
    check(seedguard._on_transient(os.path.join(TMP, "brush")) is True,
          "刷流临时种也算 transient")
    check(seedguard._on_transient(os.path.join(TMP, "downloads", "movies")) is False,
          "正常下载区不算")

    print("[2] bank_drop：两个文件一起删，重复删不抛")
    H1 = "a" * 40
    put(H1, os.path.join(TMP, "downloads", "movies"))
    check(len(have(H1)) == 2, "先有 json + torrent 两份", have(H1))
    check(seedguard.bank_drop(H1) is True, "删掉了")
    check(have(H1) == [], "两份都不在了", have(H1))
    check(seedguard.bank_drop(H1) is False, "再删一次返回 False（没有不算失败）")
    check(seedguard.bank_drop("") is False, "空 hash 不抛")
    check(seedguard.bank_drop(None) is False, "None 不抛")

    print("[3] 大小写 / 空格容错")
    H2 = "b" * 40
    put(H2, os.path.join(TMP, "downloads", "tv"))
    check(seedguard.bank_drop("  " + H2.upper() + "  ") is True,
          "大写 + 前后空格也能删掉", have(H2))
    check(have(H2) == [], "文件真的没了", have(H2))

    print("[4] 磁盘上的文件名大小写不一致时按名字再找一遍")
    H3 = "c" * 40
    d = seedguard.bank_dir()
    with open(os.path.join(d, H3.upper() + ".torrent"), "wb") as f:
        f.write(b"d4:infod4:name1:z" + b"0" * 120)
    with open(os.path.join(d, H3.upper() + ".json"), "w", encoding="utf-8") as f:
        json.dump({"hash": H3, "name": "大写文件名", "save_path": TMP}, f)
    check(seedguard.bank_drop(H3) is True, "按小写 hash 也能删掉大写文件名",
          os.listdir(d))
    check([f for f in os.listdir(d) if f.lower().startswith(H3)] == [], "清干净了")

    print("[5] bank_drop_many：去重，返回真删掉的份数")
    H4, H5, H6 = "d" * 40, "e" * 40, "f" * 40
    put(H4, os.path.join(TMP, "downloads", "movies"))
    put(H5, os.path.join(TMP, "downloads", "movies"))
    n = seedguard.bank_drop_many([H4, H4.upper(), H5, H6, "", None])
    check(n == 2, "两个真删掉了、重复的与不存在的不算", n)
    check(have(H4) == [] and have(H5) == [], "两个都没了")
    check(seedguard.bank_drop_many([]) == 0, "空清单返回 0")

    print("[6] bank_sync：预览临时种不进仓库")
    H7 = "1" * 40
    seedguard.configure(FakeQB([{"hash": H7, "name": "预览占位", "category": "",
                                "save_path": os.path.join(PREV_DIR, H7), "size": 41943040,
                                "content_path": os.path.join(PREV_DIR, H7, "0.mkv")}]))
    r = seedguard.bank_sync()
    check(have(H7) == [], "一个字节都没落进仓库", have(H7))
    check(r.get("brush") == 1, "算进临时种（不进仓库）的计数", r)

    print("[7] 已经躺进仓库的预览条目：bank_sync 顺手清掉")
    H8 = "2" * 40
    put(H8, os.path.join(PREV_DIR, H8), size=41943040)
    r2 = seedguard.bank_sync()      # qB 里没有它，也没关系：判据只看 save_path
    check(have(H8) == [], "预览条目被清掉", have(H8))
    check(r2.get("swept") == 1, "swept 计数 1", r2)
    check(r2.get("ok") is True, "不抛", r2)

    print("[8] bank_status：预览 / 刷流的 gone 不算 gone")
    H9 = "3" * 40
    put(H9, os.path.join(PREV_DIR, H9), size=41943040)
    H10 = "4" * 40
    put(H10, os.path.join(TMP, "downloads", "movies"))
    seedguard.configure(FakeQB([]))
    st = seedguard.bank_status()
    gone = [x["hash"] for x in st.get("gone") or []]
    transient = [x["hash"] for x in st.get("brush_gone") or []]
    check(H9 not in gone, "预览条目不在「该修」清单里", gone)
    check(H9 in transient, "但能在 brush_gone 里看见", transient)
    check(H10 in gone, "真丢了的种照旧算 gone", gone)

    print("[9] fix(purge)：孤儿种子的出口")
    seedguard.configure(FakeQB([]))          # qB 里根本没有这个种
    res = seedguard.fix(H10, "purge")
    check(res.get("ok") is True, "ok（不报「qB 里没有这个种子」）", res)
    check(have(H10) == [], "备份删掉了", have(H10))
    check("删掉" in (res.get("msg") or ""), "文案说明删掉了", res)
    res2 = seedguard.fix(H10, "purge")
    check(res2.get("ok") is True and "本来就没有" in (res2.get("msg") or ""),
          "再点一次：本来就没有（不报错）", res2)
    check(seedguard.fix(H10, "unknown").get("ok") is False, "不认识的动作照旧报错")  # 修掉截断���照旧报错")

    print("[10] 静态断言：每条主动删种子的路径都清了备份")
    sv = open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("def _bank_drop(hashes):" in sv, "server.py 有 _bank_drop")
    check("seedguard.bank_drop_many(" in sv, "_bank_drop 走 seedguard.bank_drop_many")
    check("_bank_drop(hlist)" in sv, "批量删除 API 清备份")
    # 2026-11-26 资源账本重构：旧 reconcile drop3 分支与 torrent_drop 裸调用
    # 已删，_bank_drop(safe) 剩 /api/delete 与外部删除同步两处。
    check(sv.count("_bank_drop(safe)") >= 2,
          "删除 / 外部删除同步两处都清", sv.count("_bank_drop(safe)"))
    check("if not _on_transient(" not in sv, "临时种判据只在 seedguard 里")
    sg = open(os.path.join(TOOLS, "seedguard.py"), encoding="utf-8").read()
    check("def bank_drop(h):" in sg and "def bank_drop_many(" in sg,
          "seedguard 有 bank_drop / bank_drop_many")
    check("def _sweep_transient(" in sg, "有清理老条目的 _sweep_transient")
    check("PREVIEW_SUBDIR" in sg, "预览落点常量在")

    # [11]（原「删掉备份」按钮的界面断言）随 2026-11-26 资源账本重构下线：
    # data-sgpurge 按钮属于旧检查卡 G 类行，页面里已整体移除；后端 fix(purge)
    # 出口由上面的 [9] 直接钉住。

    print()
    print("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
          else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED)))
    for m in FAILED:
        print("   XX " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAILED else 1


sys.exit(main())