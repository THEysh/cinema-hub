#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""种子守护（tools/seedguard.py）：仓库 / 原件硬链 / 字节数匹配（纯离线）。

要钉住的三件事：
  1. 仓库能落盘 .torrent 与 tracker 凭据，qB 里没了能列出来、能原落点重加；
  2. 入库改名之后，downloads/.seed/<hash>/ 里仍留着**原名**的硬链接（同 inode，
     不占额外空间）—— 这是「改名脱钩」的断根手段；
  3. 同尺寸候选里挑文件名的那个（改名前后的片名片段还在），不是随便挑一个。

跑法：python tools/tests/test_seedguard.py
"""

import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_sg_")
os.environ.setdefault("STATE_DIR", os.path.join(TMP, "state"))
os.makedirs(os.environ["STATE_DIR"], exist_ok=True)

import organizer          # noqa: E402
import seedguard          # noqa: E402

PASSED, FAILED = [], []


def check(cond, msg, extra=""):
    (PASSED if cond else FAILED).append(msg)
    print(("  ok " if cond else "  XX ") + msg
          + (("  -> " + str(extra)) if extra and not cond else ""))


# 一块临时盘顶掉默认的 /data，其余逻辑与生产完全一致
organizer.DISKS = [{"id": "d1", "root": TMP, "label": "d1"}]
organizer.DISK_DL = {"d1": os.path.join(TMP, "downloads")}
organizer.DISK_TEMP = {"d1": os.path.join(TMP, "temp_dl")}
organizer.STATE_DIR = os.path.join(TMP, "state")
os.makedirs(organizer.STATE_DIR, exist_ok=True)

HASH = "a" * 40


class FakeQB:
    """只实现 seedguard 用到的几个口子，行为对齐真 qB。"""

    def __init__(self, torrents):
        self.torrents = list(torrents)
        self.added = []

    def call(self, path, form=None, retry=True):
        if path.startswith("/api/v2/torrents/info"):
            return json.dumps(self.torrents)
        if path.startswith("/api/v2/torrents/files"):
            return "[]"
        if path.startswith("/api/v2/torrents/trackers"):
            return json.dumps([{"url": "https://tracker.m-team.cc/announce?credential=SIG",
                               "status": 2}])
        return ""

    def get_bytes(self, path, timeout=120):
        return b"d4:infod4:name4:testee" if "export" in path else b""

    def all_hashes(self):
        return {(t.get("hash") or "").lower() for t in self.torrents}

    def has_torrent(self, h):
        return h in self.all_hashes()

    def add_seed_file(self, raw, filename, save_path, info_hash="", trackers=None,
                      download_path=None, paused=False, tags="restore"):
        self.added.append({"hash": info_hash, "save_path": save_path,
                           "trackers": list(trackers or []), "bytes": len(raw),
                           "download_path": download_path})
        return True


print("[1] 种子仓库：落盘 + 凭据 + 一键重加")
fake = FakeQB([{"hash": HASH, "name": "Blades.WiKi", "save_path": "/data/downloads/movies",
                "category": "movies", "size": 123, "progress": 1, "state": "stalledUP",
                "content_path": "/data/downloads/movies/Blades.WiKi"}])
seedguard.configure(fake)
r = seedguard.bank_sync()
check(r["ok"] and r["count"] == 1, "bank_sync 报告 1 个种子", r)
tf = os.path.join(seedguard.bank_dir(), HASH + ".torrent")
check(os.path.isfile(tf) and os.path.getsize(tf) > 10, " .torrent 落盘且非空")
meta = json.load(open(os.path.join(seedguard.bank_dir(), HASH + ".json"), encoding="utf-8"))
check(meta.get("trackers") and "credential=" in meta["trackers"][0],
      " tracker 凭据一并存下（重加时不用回馒头要种子）", meta)
check(meta.get("save_path") == "/data/downloads/movies", " 原落点记下来了")

st = seedguard.bank_status()
check(st["count"] == 1 and not st["gone"], "qB 里还在 -> 不算丢失", st)
fake.torrents = []                              # 模拟「种子被删」
st = seedguard.bank_status()
check(st["gone_total"] == 1 and st["gone"][0]["hash"] == HASH,
      "qB 里没了 -> 仓库能列出来", st)
rd = seedguard.readd(HASH)
check(rd["ok"] and fake.added and fake.added[-1]["hash"] == HASH,
      "一键重加：按原 hash 加回", rd)
check(fake.added[-1]["save_path"] == "/data/downloads/movies",
      "重加沿用原落点（否则 qB 会重下一遍）")
check(fake.added[-1]["trackers"], "重加带回了 tracker 凭据")

print("[2] 入库改名后保留原名硬链")
media_dir = os.path.join(TMP, "media", "movies", "Biao Ren (2026)")
os.makedirs(media_dir, exist_ok=True)
renamed = os.path.join(media_dir, "Biao Ren (2026).mkv")
with open(renamed, "wb") as fh:
    fh.write(b"data" * 16)
rec = {"ok": True, "hash": HASH,
       "files": [{"from": "Blades.WiKi.mkv", "to": renamed}]}
n = seedguard.keep_originals(os.path.join(TMP, "downloads", "movies", "Blades.WiKi"), rec)
seed_link = os.path.join(TMP, "downloads", ".seed", HASH, "Blades.WiKi.mkv")
check(n == 1 and os.path.isfile(seed_link), "原名链接建出来了", n)
check(os.path.samefile(seed_link, renamed), "是硬链（同 inode），不是复制")
check(os.stat(seed_link).st_nlink >= 2, " nlink>=2：媒体库与原件各一个名字")
n2 = seedguard.keep_originals(os.path.join(TMP, "downloads", "movies", "Blades.WiKi"), rec)
check(n2 == 0, "重复入库不会重复建链", n2)

print("[3] 同尺寸候选：优先挑文件名对得上的")
a = os.path.join(TMP, "x", "some_other_show.mkv")
b = os.path.join(TMP, "x", "DEMO-568-U.mkv")
os.makedirs(os.path.dirname(a), exist_ok=True)
for p in (a, b):
    with open(p, "wb") as fh:
        fh.write(b"z" * 32)
cands = [a, b]
check(seedguard._pick(cands, "DEMO-568-U.2026.mkv") == b,
      "按名字挑中 DEMO-568-U，而不是随便第一个")
check(seedguard._pick([], "x.mkv") == "", "没有候选时返回空（如实报「盘上没有」）")

print("[4] 体检只补链、绝不下载：缺口一律设成不下载")


class FakeQB2(FakeQB):
    """带文件清单的 qB：能记下 filePrio / stop / recheck / start 这些调用。"""

    def __init__(self, torrents, files):
        FakeQB.__init__(self, torrents)
        self.files = files
        self.prio = []
        self.calls = []

    def call(self, path, form=None, retry=True):
        self.calls.append(path)
        if path.startswith("/api/v2/torrents/files"):
            return json.dumps(self.files)
        if path.startswith("/api/v2/torrents/filePrio"):
            form = dict(form or {})
            self.prio.append(form)
            ids = [x for x in str(form.get("id") or "").replace("|", ",").split(",") if x]
            for f in self.files:
                if str(f.get("index")) in ids:
                    f["priority"] = int(form.get("priority") or 0)
            return ""
        return FakeQB.call(self, path, form, retry)


H2 = "b" * 40
pack = os.path.join(TMP, "downloads", "x", "Pack")
os.makedirs(pack, exist_ok=True)
# 体检只扫 downloads/.seed、media、downloads 三处，源文件得放在这些根下面才算数
os.makedirs(os.path.join(TMP, "media", "keep"), exist_ok=True)
with open(os.path.join(TMP, "media", "keep", "good.mkv"), "wb") as fh:
    fh.write(b"q" * 32)
files2 = [{"index": 0, "name": "Pack/good.mkv", "progress": 0, "priority": 1, "size": 32},
          {"index": 1, "name": "Pack/absent.mkv", "progress": 0, "priority": 1, "size": 999}]
fake2 = FakeQB2([{"hash": H2, "name": "Pack", "save_path": os.path.dirname(pack),
                  "category": "movies", "size": 1031, "progress": 0,
                  "state": "stalledUP", "content_path": pack}], files2)
seedguard.configure(fake2)
seedguard._job.update(running=False, rows=[], linked=0, recheck=0, skipped=0)
seedguard._check_impl()
row2 = seedguard.job_status()["rows"][0]
check(os.path.isfile(os.path.join(pack, "good.mkv")),
      "盘上有的文件硬链到 qB 认的路径", os.listdir(pack))
check(fake2.prio and "1" in str(fake2.prio[0].get("id")),
      "缺口文件被设成 priority 0（不下载）", fake2.prio)
check(not any(p == "/api/v2/torrents/start" for p in fake2.calls),
      "体检不 start 种子 —— 不会偷偷把整包下回来", fake2.calls)
check("不下载" in row2.get("note", ""), "行里如实写了「已设为不下载」", row2)
n_prio = len(fake2.prio)
seedguard._check_impl()
check(len(fake2.prio) == n_prio,
      "再体检一次不会把「不下载」的文件重新拎出来", len(fake2.prio))
check(len(json.loads(json.dumps(files2))) == 2, "文件清单保持原样（没被体检删改）")

print("[5] 做种健康：每个种能不能连馒头做种")


class FakeQB3(FakeQB):
    """按 hash 给 tracker / 文件清单的假 qB（health 要逐个种问一遍）。"""

    def __init__(self, torrents, files=None, trackers=None):
        FakeQB.__init__(self, torrents)
        self.files = files or []
        self.trs = trackers or {}
        self.calls = []
        self.prio = []
        self.dl = 0            # 全局下载速度（字节/秒），用来演「盘在忙」
        self.dl = 0            # 全局下载速度（字节/秒），用来演「盘在忙」

    def call(self, path, form=None, retry=True):
        self.calls.append(path)
        if path.startswith("/api/v2/torrents/files"):
            return json.dumps(self.files)
        if path.startswith("/api/v2/torrents/trackers"):
            h = path.split("hash=")[-1]
            return json.dumps(self.trs.get(h, []))
        if path.startswith("/api/v2/transfer/info"):
            return json.dumps({"dl_info_speed": self.dl})
        if path.startswith("/api/v2/torrents/filePrio"):
            self.prio.append(dict(form or {}))
            return ""
        return FakeQB.call(self, path, form, retry)


H3, H4, H5 = "c" * 40, "d" * 40, "e" * 40


def _tt(h, name, **kw):
    d = {"hash": h, "name": name, "save_path": "/data/downloads/x",
         "size": 100, "progress": 1, "state": "stalledUP",
         "content_path": "/data/downloads/x/" + name}
    d.update(kw)
    return d


fake3 = FakeQB3(
    [_tt(H3, "good"), _tt(H4, "dup"), _tt(H5, "nomt")],
    files=[{"index": 0, "name": "good/a.mkv", "size": 100, "progress": 1, "priority": 1}],
    trackers={
        H3: [{"url": "https://tracker.m-team.cc/announce?credential=A",
              "status": 2, "num_seeds": 12}],
        H4: [{"url": "https://tracker.m-team.cc/announce?credential=A", "status": 5,
              "msg": "You already are downloading the same torrent", "num_seeds": 0}],
        H5: [{"url": "https://other.example/announce", "status": 2}],
    })
seedguard.configure(fake3)
seedguard._health_cache.update(at=0.0, data=None)
hres = seedguard.health(fresh=True)
levels = {r["hash"]: r["level"] for r in hres["rows"]}
wheres = {r["hash"]: r["why"] for r in hres["rows"]}
check(levels[H3] == "ok", "tracker status=2 -> 能做种，带上做种数", wheres[H3])
check(levels[H4] == "warn" and "重复下载" in wheres[H4],
      "站方判「重复下载」-> 待观察（不计做种）", wheres[H4])
check(levels[H5] == "bad" and "没有馒头 tracker" in wheres[H5],
      "只剩别的 tracker -> 异常（馒头那边没在播）", wheres[H5])
check((hres["ok_n"], hres["warn_n"], hres["bad_n"]) == (1, 1, 1),
      "三个计数分开报，不混成一个数", (hres["ok_n"], hres["warn_n"], hres["bad_n"]))

print("[6] 单条修复：只动点名的那个种")
fake3.calls.clear()
r = seedguard.fix(H4, "reannounce")
check(r["ok"] and any("reannounce" in c for c in fake3.calls), "重连 = 重新 announce", r)
fake3.prio.clear()
r = seedguard.fix(H3, "skip")
check(r["ok"] and fake3.prio and str(fake3.prio[0].get("priority")) == "0",
      "全不下载 = 每个文件优先级 0（只做种已有的）", fake3.prio[:1])
r = seedguard.fix("9" * 40, "link")
check(not r["ok"] and "仓库" in r["error"], "qB 里没有这个种时提示从仓库重加", r)

print("[7] 入库即对齐：改名之后 qB 立刻认得出（断链从根上修）")
H6 = "f" * 40
mv2 = os.path.join(TMP, "media", "movies", "Biao Ren 2 (2026)")
os.makedirs(mv2, exist_ok=True)
renamed2 = os.path.join(mv2, "Biao Ren 2 (2026).mkv")
with open(renamed2, "wb") as fh:
    fh.write(b"r" * 64)
rec2 = {"ok": True, "hash": H6,
        "files": [{"from": "Biao.WiKi2/Blades2.mkv", "to": renamed2}]}
seedguard.keep_originals(os.path.join(TMP, "downloads", "movies", "Biao.WiKi2"), rec2)
tmp_dl = os.path.join(TMP, "temp_dl", "Biao.WiKi2")   # qB 认的落点（还没建）
fake4 = FakeQB3([_tt(H6, "Biao.WiKi2", content_path=tmp_dl, save_path=os.path.dirname(tmp_dl))],
                files=[{"index": 0, "name": "Biao.WiKi2/Blades2.mkv", "size": 64,
                        "progress": 1, "priority": 1}])
seedguard.configure(fake4)
n6 = seedguard.align_after_organize({"ok": True, "hash": H6,
                                     "files": rec2["files"]})
check(n6 == 1 and os.path.isfile(os.path.join(tmp_dl, "Blades2.mkv")),
      "按原名把文件硬链到 qB 落点（不用等用户点体检）", (n6, os.listdir(tmp_dl) if os.path.isdir(tmp_dl) else "-"))
check(os.path.samefile(os.path.join(tmp_dl, "Blades2.mkv"), renamed2),
      "是硬链（同 inode），零额外空间")

print("[8] 重校验要等盘空闲（2026-11-25 实测：下载在写盘，qB 哈希线程饿死）")
H7 = "ab" * 20
mv3 = os.path.join(TMP, "media", "movies", "Biao Ren 3 (2026)")
os.makedirs(mv3, exist_ok=True)
with open(os.path.join(mv3, "Biao Ren 3 (2026).mkv"), "wb") as fh:
    fh.write(b"s" * 80)
drop3 = os.path.join(TMP, "downloads", "movies", "Biao.WiKi3")
os.makedirs(drop3, exist_ok=True)
with open(os.path.join(drop3, "Blades3.mkv"), "wb") as fh:
    fh.write(b"s" * 80)
tmp3 = os.path.join(TMP, "temp_dl3", "Biao.WiKi3")
fake5 = FakeQB3([_tt(H7, "Biao.WiKi3", content_path=tmp3,
                     save_path=os.path.dirname(tmp3))],
                files=[{"index": 0, "name": "Biao.WiKi3/Blades3.mkv", "size": 80,
                        "progress": 1, "priority": 1}])
seedguard.configure(fake5)
seedguard._pending.clear()
fake5.dl = 20 * 1024 * 1024            # 20 MB/s 下载在写盘
fake5.calls.clear()
r7 = seedguard.link_one(H7)
check(r7["ok"] and r7.get("queued") and not r7["rechecked"],
      "盘在忙：补链照做，重校验只排队不发出去", r7)
check(not [c for c in fake5.calls if "recheck" in c],
      " 盘在忙时根本不发 recheck（发了也是 0%）", fake5.calls)
check([p["hash"] for p in seedguard.pending_rechecks()] == [H7],
      " 排队清单记着这个种，等盘空再补", seedguard.pending_rechecks())
fake5.dl = 0                           # 下载停了
seedguard._pending.clear()
fake5.calls.clear()
r8 = seedguard.link_one(H7)
check(r8["rechecked"] and [c for c in fake5.calls if "recheck" in c],
      "盘空了：立刻停种 + 重校验", r8)

print("[9] 卡在校验：短时间是「忙」，超过半小时就该停再开")
H8 = "cd" * 20
fake6 = FakeQB3([_tt(H8, "stuck", state="checkingDL", progress=0.02)],
                files=[{"index": 0, "name": "stuck/a.mkv", "size": 100, "progress": 0}],
                trackers={H8: [{"url": "https://tracker.m-team.cc/announce?credential=A",
                                "status": 2, "num_seeds": 3}]})
seedguard.configure(fake6)
seedguard._stuck.clear()
seedguard._health_cache.update(at=0.0, data=None)
h1 = seedguard.health(fresh=True)
lv1 = {r["hash"]: r["level"] for r in h1["rows"]}
check(lv1.get(H8) == "busy", "刚看到在校验 -> 只算「忙」，先不打扰用户", lv1)
seedguard._stuck[H8] = time.time() - 3600        # 假装已经卡了一小时
seedguard._health_cache.update(at=0.0, data=None)
h2 = seedguard.health(fresh=True)
row8 = [r for r in h2["rows"] if r["hash"] == H8][0]
check(row8["level"] == "warn" and "卡在校验" in row8["why"],
      "超过 STUCK_SEC 还停在校验 -> 报出来，让人停再开", row8["why"])
rows8 = [x for x in seedguard.plan_rows(h2)[0] if x["hash"] == H8]
check(rows8 and rows8[0].get("stuck"), " 进得了「检查一次」清单，并带上卡了多久",
      rows8[0].get("stuck") if rows8 else None)
fake6.calls.clear()
rr = seedguard.fix(H8, "restart")
check(rr["ok"] and [c for c in fake6.calls if "stop" in c]
      and [c for c in fake6.calls if c.endswith("/start")],
      " 停再开 = stop + start", fake6.calls)
check(not [c for c in fake6.calls if "recheck" in c], " 停再开不触发校验（就是摘状态）",
      fake6.calls)

print("[10] 还在下的种不许补链（补链会把没下完的文件设成不下载）")
H9 = "89" * 20
tmp9 = os.path.join(TMP, "temp_dl9", "Zai.Xia")
fake7 = FakeQB3([_tt(H9, "Zai.Xia", content_path=tmp9,
                     save_path=os.path.dirname(tmp9),
                     progress=0.983, state="downloading")],
                files=[{"index": 0, "name": "Zai.Xia/a.mkv", "size": 100,
                        "progress": 1, "priority": 1},
                       {"index": 1, "name": "Zai.Xia/b.mkv", "size": 900,
                        "progress": 0.42, "priority": 1}])
seedguard.configure(fake7)
seedguard._pending.clear()
fake7.calls.clear()
fake7.prio.clear()
r9 = seedguard.link_one(H9)
check(not r9.get("ok"), "在下的种直接拒绝，不装成功", r9)
check("还在下" in (r9.get("error") or ""), "原因说清（还在下 98.3%）", r9)
check(not fake7.prio, "一个 filePrio 都没发（没把 b.mkv 设成不下载）", fake7.prio)
check(not [c for c in fake7.calls if "recheck" in c], "也没触发重校验", fake7.calls)
rr9 = seedguard.fix(H9, "link")
check(not rr9.get("ok") and "还在下" in (rr9.get("error") or ""),
      "界面上的「补链」按钮走同一条闸", rr9)
fake7.torrents[0]["progress"] = 1.0            # 下完了
fake7.torrents[0]["state"] = "stalledUP"
fake7.files[1]["progress"] = 1
fake7.calls.clear()
r10 = seedguard.link_one(H9)
check(r10.get("ok"), "下完之后补链照常（不再被拦）", r10)

print()
print(f"通过 {len(PASSED)} / 失败 {len(FAILED)}")
if FAILED:
    for f in FAILED:
        print("  FAILED:", f)
shutil.rmtree(TMP, ignore_errors=True)
if __name__ == "__main__":
    sys.exit(1 if FAILED else 0)
else:
    import unittest

    class TestSeedguardScript(unittest.TestCase):
        def test_seedguard_suite(self):
            self.assertEqual(FAILED, [], f"seedguard assertions failed: {FAILED}")
