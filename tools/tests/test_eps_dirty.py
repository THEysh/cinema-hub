# -*- coding: utf-8 -*-
"""第 78 轮：集列表（`/api/eps`）与库卡片（`/api/library`）遇到脏数据时。

上一轮证明了「读取路径只守一半」是个模式（台账里一条畸形记录让三张卡一起空白）。
这一轮接着看两个**每次打开页面都会走**的读取接口，但把脏数据放在另外两个位置：

  1. **记录里的标量字段**（`hash` 是数字、`dropped` 是字符串、`meta` 是字符串）；
  2. **qB 回来的形状**（`/api/v2/torrents/files` 少字段、`name` 是 None、`size` 是字符串）。

第 2 点特别现实：qB 版本会变、被反向代理挡了会回 JSON 对象而不是数组、
种子里文件多时偶尔出现半截记录。`eps_payload()` 里是直接 `f["name"]` / `f["index"]`
下标取值 —— 只要缺一个键就是 `KeyError`，整个集管理面板 500。

不变量：
  1. 这两个接口对脏数据不许抛；
  2. 脏数据条目要么被跳过、要么被规整成可用值，**不许**编造（例如把 `size` 的字符串
     硬转成 0 而让界面少显示一集）；
  3. 好的那部分必须照旧显示（不能因为一条脏数据就整块空白）。
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

TMP = tempfile.mkdtemp(prefix="mpj_eps_")
os.environ.update({
    "STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1", "PROWLARR_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "TMDB_API_KEY": "", "FINDER_WARM": "0",
    "SETTLE_SECONDS": "0", "STALE_GRACE": "0",
})

import organizer as o  # noqa: E402
import server as S     # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


def mkvid(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"z" * 512)
    t = time.time() - 7200
    os.utime(path, (t, t))
    return os.path.normpath(path)


def setup():
    root = tempfile.mkdtemp(prefix="eps-", dir=TMP)
    dl = os.path.join(root, "downloads")
    media = os.path.join(root, "media")
    o.DISKS[:] = [{"id": "d1", "root": root, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(root, "temp_dl")
    for k in ("tv", "movies", "adult", "other", "books", "music"):
        o.KIND_DIRS[k] = os.path.join(media, k)
        os.makedirs(o.KIND_DIRS[k], exist_ok=True)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(root, "organized.json")
    o.TRASH_DIR = os.path.join(root, ".trash")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set(), "bad_files": {}}
    o._miss.clear()
    o.set_disk_walker(lambda roots: (
        {os.path.normpath(os.path.join(dp, f)) for r in roots
         for dp, _d, fs in os.walk(r) for f in fs}, []))
    o.lib_drop()
    open(os.path.join(media, "tv", ".keep"), "w").write("x")
    return root, dl, media


class FakeQB:
    """qB 的 /files 端口：按需返回各种畸形形状。"""

    def __init__(self, rows, boom=False):
        self.rows, self.boom = rows, boom

    def files(self, h, *a, **k):
        if self.boom:
            raise OSError("[WinError 10061] Connection refused")
        return self.rows

    def one(self, h, *a, **k):
        # eps_payload 里还有一次 QB_CLIENT.one(hash) 取种子总览
        return {"name": "某剧", "size": 4096, "progress": 1.0, "state": "stalledUP"}


def main():
    root, dl, media = setup()
    pack = os.path.join(dl, "tv", "某剧")
    rows_ok = []
    for i in (1, 2, 3):
        p = mkvid(os.path.join(pack, "某剧.S01E0%d.mkv" % i))
        rows_ok.append({"index": i - 1, "name": os.path.basename(p), "size": 1024,
                        "priority": 1, "progress": 1.0})
    t = time.time() - 7200
    os.utime(pack, (t, t))
    rec = o.organize_entry(pack, "tv")
    o._state["organized"][pack] = rec
    o._save_state()
    o._snap_refresh()

    real_qb = S.QB_CLIENT
    try:
        print("[1] 正常形状：集列表出 3 行（基线）")
        S.QB_CLIENT = FakeQB(rows_ok)
        r = S.eps_payload(pack)
        check(r.get("ok") is not False and len((r.get("files") or []) or []) == 3,
              "3 行（%d）" % len((r.get("files") or []) or []))

        print("[2] qB 回的形状不对（缺字段 / name 是 None / size 是字符串）：不许抛")
        bad_rows = [
            {"index": 0, "name": "某剧.S01E01.mkv", "size": 1024, "priority": 1, "progress": 1.0},
            {"index": 1},                                   # 只给 index
            {"index": 2, "name": None, "size": None},        # name/size 是 None
            {"index": 3, "name": "某剧.S01E04.mkv", "size": "很大", "progress": "NaN"},
            "不是字典",                                       # 整个条目不是对象
            {"name": "某剧.S01E05.mkv", "size": 2048},        # 没有 index
        ]
        S.QB_CLIENT = FakeQB(bad_rows)
        try:
            r = S.eps_payload(pack)
            check(r.get("ok") is not False, "没有抛异常，返回了结果")
            got = (r.get("files") or []) or []
            check(len(got) >= 1, "至少把好的那条列出来了（%d 行）" % len(got))
            check(all(isinstance(x.get("name"), str) for x in got),
                  "每行的 name 都是字符串（%r）" % ([x.get("name") for x in got][:3],))
            check(any(x.get("name") == "某剧.S01E01.mkv" for x in got),
                  "好的那条照旧显示")
        except BaseException as exc:      # noqa: BLE001
            check(False, "eps_payload 抛了 %s: %s" % (type(exc).__name__, exc))

        print("[3] 记录里的标量字段脏（hash 是数字、dropped 是字符串）：不许抛")
        o._state["organized"][pack] = dict(rec, hash=12345, dropped="某剧.S01E02.mkv",
                                          meta="不是对象")
        o._save_state()
        o._snap_refresh()
        S.QB_CLIENT = FakeQB(rows_ok)
        try:
            r = S.eps_payload(pack)
            check(r.get("ok") is not False, "hash 是数字也能出集列表")
            check(len((r.get("files") or []) or []) == 3, "仍然是 3 行（%d）" % len((r.get("files") or []) or []))
        except BaseException as exc:      # noqa: BLE001
            check(False, "eps_payload 在脏标量上抛了 %s: %s" % (type(exc).__name__, exc))

        print("[4] qB 整个连不上：仍然要能按记录列出已入库的集")
        # ★ 这一节要用**正常** hash 的记录：上一节把 hash 弄脏了，而第 79 轮起
        #   `_clean_rec()` 会把脏 hash 归一成空串 —— 那时 eps_payload 根本不会去问
        #   qB，qb_error 自然是空的（这是对的）。想测「qB 挂了」就得给真 hash。
        # 隔离实例里入库时 qB 不可达，记录里本来就没有 hash；这里补一个合法 hash，
        # 否则 eps_payload 压根不会去问 qB（那 qb_error 当然为空）。
        o._state["organized"][pack] = dict(rec, hash="a" * 40)
        o._save_state()
        o._snap_refresh()
        S.QB_CLIENT = FakeQB([], boom=True)
        try:
            r = S.eps_payload(pack)
            check(r.get("ok") is not False, "qB 挂了也有结果")
            check(bool(r.get("qb_error")), "并如实带上 qb_error（%r）"
                  % ((r.get("qb_error") or "")[:40],))
            check(len((r.get("files") or []) or []) == 3, "按记录列出 3 集（%d）"
                  % len((r.get("files") or []) or []))
        except BaseException as exc:      # noqa: BLE001
            check(False, "qB 挂掉时 eps_payload 抛了 %s: %s" % (type(exc).__name__, exc))

        print("[5] 库卡片：meta 是字符串、target 是数字时不许抛")
        o._state["organized"][pack] = dict(rec, meta="不是对象", target=999)
        o._save_state()
        o._snap_refresh()
        try:
            lib = S.library_payload()
            check(isinstance(lib, dict) and (lib.get("groups") is not None),
                  "library_payload 正常返回（%r 组）" % (len(lib.get("groups") or []),))
            names = [g.get("title") for g in (lib.get("groups") or [])]
            check(all(isinstance(n, str) for n in names), "每组的标题都是字符串")
        except BaseException as exc:      # noqa: BLE001
            check(False, "library_payload 抛了 %s: %s" % (type(exc).__name__, exc))
    finally:
        S.QB_CLIENT = real_qb

    print("ok=%d fail=%d" % (len(FAILED) and 0 or 0, len(FAILED)))
    print("失败项：%r" % (FAILED or None))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
