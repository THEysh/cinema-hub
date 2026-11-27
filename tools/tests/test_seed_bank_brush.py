# -*- coding: utf-8 -*-
"""种子仓库不该把「刷流的临时种」当成「种子丢了」（2026-11-25）。

现场：仓库清单里冒出一行 G 类
  watchable-gwenthebookofsand-2160.mkv / 24.5 GB / 修 = 按种子仓库里的原样重加
而它其实是刷流用的临时种（save_path = /data/brush），刷完连种带文件一起删掉 ——
**设计如此**。仓库在它活着的时候存了一份 .torrent，于是它永远留在
「仓库里有、qB 里没有了」清单上，谁看见都会以为该花 24.5 GB 把它重下回来。

两条口径：
  ① 落点在 <盘根>/brush 的种不进仓库（判据只认路径，与 tools/brush.py 一致）；
  ② 已经进了的老条目不算 gone，单独列在 brush_gone 里（要能看见，但不催人修）。

顺带钉住「元信息不是写一次就定稿」：种子被移动/换分类后旧 json 的 save_path
必须是会刷新的，否则②的判据本身就会骗人。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_bank_")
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

H_NORMAL = "b" * 40
H_BRUSH = "c" * 40


class FakeQB:
    def __init__(self, torrents):
        self.torrents = list(torrents)
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append(path)
        if path.startswith("/api/v2/torrents/info"):
            return json.dumps(self.torrents)
        if path.startswith("/api/v2/torrents/trackers"):
            return json.dumps([{"url": "https://tracker.m-team.cc/announce?credential=SIG",
                                "status": 2}])
        if path.startswith("/api/v2/torrents/files"):
            return "[]"
        return ""

    def get_bytes(self, path, timeout=120):
        # 真种子几百字节以上；给够 100 字节，否则 bank_sync 每轮都当「文件太小」重取
        return (b"d4:infod4:name4:testee" + b"0" * 120) if "export" in path else b""

    def all_hashes(self):
        return {(t.get("hash") or "").lower() for t in self.torrents}


def bank_files():
    d = seedguard.bank_dir()
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def main():
    print("[1] 判据：brush 根（含根本身、子目录、反斜杠写法）")
    root = TMP.replace("\\", "/").rstrip("/")
    check(seedguard.brush_roots() == {root + "/brush"},
          "刷流根只由盘根 + brush 拼出来", seedguard.brush_roots())
    check(seedguard._on_brush(root + "/brush") is True, "等于根本身算刷流")
    check(seedguard._on_brush(root + "/brush/某片/1.mkv"), "子目录算刷流")
    check(seedguard._on_brush(TMP + "\\brush\\某片"), "反斜杠也认", TMP)
    check(seedguard._on_brush(root + "/brushy/x") is False,
          "brushy 这种前缀相近的不算（必须整段路径段）")
    check(seedguard._on_brush(root + "/downloads/movies") is False, "普通下载区不算")
    check(seedguard._on_brush("", None) is False, "空值不算、不抛")

    print("[2] bank_sync：刷流临时种不进仓库")
    qb = FakeQB([
        {"hash": H_NORMAL, "name": "Blades.WiKi", "save_path": root + "/downloads/movies",
         "category": "movies", "size": 123, "content_path": root + "/downloads/movies/Blades.WiKi"},
        {"hash": H_BRUSH, "name": "watchable-2160.mkv", "save_path": root + "/brush",
         "category": "", "size": 24521688640, "content_path": root + "/brush/watchable-2160.mkv"},
    ])
    seedguard.configure(qb)
    r = seedguard.bank_sync()
    files = bank_files()
    check(r.get("brush") == 1, "跳过 1 个刷流种", r)
    check((H_NORMAL + ".torrent") in files and (H_NORMAL + ".json") in files,
          "正常种照旧进仓库", files)
    check(not any(H_BRUSH in f for f in files), "刷流种一个字节都没落", files)
    check(r.get("updated") == 1, "只算真存进去的那一个", r)

    print("[3] bank_sync：只落在 content_path 上也认")
    qb2 = FakeQB([{"hash": H_BRUSH, "name": "x", "save_path": root + "/temp_dl",
                   "category": "", "size": 1,
                   "content_path": root + "/brush/x"}])
    seedguard.configure(qb2)
    r2 = seedguard.bank_sync()
    check(r2.get("brush") == 1 and not any(H_BRUSH in f for f in bank_files()),
          "save_path 正常但 content_path 在 brush 下也跳过", r2)

    print("[4] 老条目：刷流的 gone 不算 gone，但要能看见")
    seedguard.configure(FakeQB([]))       # 都从 qB 里没了，才谈得上 gone
    d = seedguard.bank_dir()
    with open(os.path.join(d, H_BRUSH + ".torrent"), "wb") as f:
        f.write(b"d4:infod4:name1:x" + b"0" * 120)
    with open(os.path.join(d, H_BRUSH + ".json"), "w", encoding="utf-8") as f:
        json.dump({"hash": H_BRUSH, "name": "watchable-2160.mkv",
                   "save_path": root + "/brush", "size": 24521688640}, f)
    st = seedguard.bank_status()
    gone = [x["hash"] for x in st.get("gone") or []]
    brush = [x["hash"] for x in st.get("brush_gone") or []]
    check(H_BRUSH not in gone, "不在「该修」清单里", gone)
    check(H_BRUSH in brush, "在 brush_gone 里看得见", brush)
    check(st.get("brush_total") == 1, "brush_total 计数", st.get("brush_total"))
    check(st.get("gone_total") == 1 and H_NORMAL in gone,
          "gone 里只有真的那个（下载区的）", st.get("gone"))

    print("[5] 真丢的种照旧算 gone（别把②做过头）")
    H_REAL = "d" * 40
    with open(os.path.join(d, H_REAL + ".torrent"), "wb") as f:
        f.write(b"d4:infod4:name1:y" + b"0" * 120)
    with open(os.path.join(d, H_REAL + ".json"), "w", encoding="utf-8") as f:
        json.dump({"hash": H_REAL, "name": "真丢了的片", "save_path": root + "/downloads/tv",
                   "size": 999}, f)
    st2 = seedguard.bank_status()
    check(H_REAL in [x["hash"] for x in st2.get("gone") or []],
          "下载区里丢了 ⇒ 还是 gone", st2.get("gone"))
    check(st2.get("gone_total") == 2, "gone_total 只数真的（两个）", st2.get("gone_total"))
    check(len(st2.get("brush_gone") or []) == 1, "刷流那个仍然单独放着",
          st2.get("brush_gone"))

    print("[6] 元信息会刷新：种子被移动后 save_path 不再是旧值")
    jf = os.path.join(d, H_NORMAL + ".json")
    before = json.load(open(jf, encoding="utf-8"))
    check(before.get("save_path") == root + "/downloads/movies", "初值", before)
    qb3 = FakeQB([{"hash": H_NORMAL, "name": "Blades.WiKi",
                   "save_path": root + "/downloads/tv", "category": "tv", "size": 123}])
    seedguard.configure(qb3)
    r3 = seedguard.bank_sync()
    after = json.load(open(jf, encoding="utf-8"))
    check(after.get("save_path") == root + "/downloads/tv", "save_path 跟着变", after)
    check(after.get("category") == "tv", "category 跟着变", after)
    check(after.get("at") == before.get("at"), "入库时间（at）保留首次那一次", after.get("at"))
    check(r3.get("updated") == 1, "刷新也算一次更新", r3)

    print("[7] 没有变化时不去打扰 qB（别每个 10 分钟重写一遍）")
    qb4 = FakeQB([{"hash": H_NORMAL, "name": "Blades.WiKi",
                   "save_path": root + "/downloads/tv", "category": "tv", "size": 123}])
    seedguard.configure(qb4)
    r4 = seedguard.bank_sync()
    check(r4.get("updated") == 0, "一次都没重写", r4)
    check(not any("trackers" in c for c in qb4.calls),
          "tracker 凭据也只在需要时才去问", qb4.calls)

    print("[8] 坏的 json 不影响同步")
    with open(os.path.join(d, H_REAL + ".json"), "w", encoding="utf-8") as f:
        f.write("{半截")
    qb5 = FakeQB([{"hash": H_REAL, "name": "真丢了的片", "save_path": root + "/downloads/tv",
                   "category": "tv", "size": 999}])
    seedguard.configure(qb5)
    r5 = seedguard.bank_sync()
    fixed = json.load(open(os.path.join(d, H_REAL + ".json"), encoding="utf-8"))
    check(r5.get("ok") is True, "不抛", r5)
    check(fixed.get("hash") == H_REAL and fixed.get("trackers"),
          "半个文件按没有算，重写成完整的一份", fixed)

    print("\n" + ("全部通过（通过 %d，失败 0）" % len(PASSED) if not FAILED
                  else "失败 %d 项（通过 %d）" % (len(FAILED), len(PASSED))))
    for m in FAILED:
        print("   XX " + m)
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if not FAILED else 1


sys.exit(main())
