# -*- coding: utf-8 -*-
"""brush 的 items 里混进「坏条目」时：不许把刷流卡打崩、不许误删。

第二十二轮实测（脏数据走真实路径：先写 brush.json，再 `_load()`）：
- `status()` → `_disk_state()` 里 `it.get("save_path")` 遇到 str 条目 → AttributeError
  → `/api/brush/status` 500，刷流卡整块空白；
- `status()` 里 `int(info.get("size") or it.get("size"))` 遇到 `"很大"` → ValueError；
- `clean()` 同样在 str 条目上抛 → 主循环每轮都失败（刷流静默不干活）。

修法：`_load()` 用 `_norm_item()` 规整（只丢弃「不是对象」和「hash 认不出」），
`_num_or()` 把任何数字字段夹成有限值，三处循环都加 `isinstance(it, dict)` 守卫。
"""
import json
import os
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="baditems-")
os.environ.update({"STATE_DIR": TMP, "QB_URL": "http://127.0.0.1:1",
                   "MTEAM_API_KEY": "", "TMDB_API_KEY": ""})
sys.path.insert(0, TOOLS)

import brush as B  # noqa: E402

FAILED = []


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


class FakeQB(object):
    def __init__(self):
        self.deleted = []

    def call(self, path, form=None, retry=True):
        if "torrents/info" in path:
            base = int(time.time())
            return json.dumps([
                {"hash": "a" * 40, "name": "好种 A", "size": 1024, "state": "stalledUP",
                 "progress": 1.0, "dlspeed": 0, "upspeed": 0, "seeding_time": 3600,
                 "added_on": base - 7200, "tags": "brush", "save_path": "/data/downloads"},
                {"hash": "b" * 40, "name": "好种 B", "size": 2048, "state": "downloading",
                 "progress": 0.5, "dlspeed": 100, "upspeed": 0, "seeding_time": 0,
                 "added_on": base - 600, "tags": "brush", "save_path": "/data/downloads"},
                {"hash": "c" * 40, "name": "用户自己的种", "size": 4096, "state": "stalledUP",
                 "progress": 1.0, "dlspeed": 0, "upspeed": 0, "seeding_time": 99999,
                 "added_on": base - 99999, "tags": "", "save_path": "/data/downloads"}])
        return "[]"

    def delete_hashes(self, hashes, delete_files=False):
        self.deleted.extend(hashes)
        return True


BAD_ITEMS = {
    "a" * 40: {"hash": "a" * 40, "name": "好种 A", "size": 1024,
               "added": time.time() - 7200, "tag": "brush"},
    "d" * 40: {"hash": "d" * 40},                                   # 只剩 hash
    "e" * 40: {"hash": "e" * 40, "added": "昨天", "size": "很大"},   # 类型不对
    "f" * 40: {"hash": "f" * 40, "added": None, "size": None},      # 空值
    "e1" * 20: {"nohash": 1},                                       # 没有 hash（key 是合法 hash）
    "h" * 40: "不是字典",                                            # 不是对象
    "1" * 40: {"hash": "2" * 40, "added": time.time(), "size": 0},   # hash 与 key 不一致
    "b" * 40: {"hash": "b" * 40, "name": "好种 B", "size": 2048,
               "added": time.time() - 600, "tag": "brush"},
}


def reset(enabled=True):
    blob = {"config": {"enabled": enabled, "frozen": False},
            "items": BAD_ITEMS, "stats": {"added": 0, "deleted": 0, "uploaded": 0}}
    with open(os.path.join(TMP, "brush.json"), "w", encoding="utf-8") as fh:
        json.dump(blob, fh, ensure_ascii=False)
    B._load()
    B._cfg["enabled"] = enabled
    B._cfg["frozen"] = False
    B._state["error"] = ""
    B._state["idle_why"] = ""


def main():
    qb = FakeQB()
    B.configure(qb, lambda *a, **k: [], lambda *a, **k: None, lambda *a, **k: (0, 0))

    print("\n[1] status()：脏条目不许抛，数值字段必须有限")
    reset()
    err = None
    try:
        st = B.status()
    except Exception as exc:                                  # noqa: BLE001
        err, st = exc, {}
    check(err is None, "[1] 不抛（%r）" % (err,))
    check(5 <= (st.get("active") or 0) <= 8,
          "[1] 规整后还认得 5~8 条（%r）" % (st.get("active"),))
    bad = []
    for r in st.get("items") or []:
        for k in ("progress", "size", "seeding_h", "ratio", "added"):
            v = r.get(k)
            if not isinstance(v, (int, float)) or v != v:
                bad.append((str(r.get("hash"))[:6], k, v))
    check(not bad, "[1] 数值字段都是有限数字", bad[:3])

    print("\n[2] _load() 会规整/丢弃（丢弃的只有「不是对象」和「hash 认不出」）")
    reset()
    items = B._state["items"]
    check(all(isinstance(v, dict) for v in items.values()), "[2] 内存里全是对象")
    check("h" * 40 not in items, "[2] 不是对象的条目被丢弃")
    check("e1" * 20 in items and items["e1" * 20]["hash"] == "e1" * 20,
          "[2] 缺 hash 的用 key 补上（不静默脱管）")
    check(("2" * 40) in items and ("1" * 40) not in items,
          "[2] hash 与 key 不一致时按 hash 归一")

    print("\n[3] clean()：清掉已消失的，但绝不碰用户自己的种")
    qb.deleted = []
    reset()
    err = None
    try:
        B.clean()
    except Exception as exc:                                  # noqa: BLE001
        err = exc
    check(err is None, "[3] 不抛（%r）" % (err,))
    check("c" * 40 not in qb.deleted, "[3] 用户种没被动（%r）" % (qb.deleted[:3],))
    check(set(B._state["items"]) == {"a" * 40, "b" * 40},
          "[3] 只剩 qB 里还在的两条（%r）" % (sorted(x[:4] for x in B._state["items"]),))

    print("\n[4] 冻结 + 脏条目：一条都不许删")
    qb.deleted = []
    reset(enabled=False)
    err = None
    try:
        B.clean()
    except Exception as exc:                                  # noqa: BLE001
        err = exc
    check(err is None, "[4] 不抛（%r）" % (err,))
    check(not qb.deleted, "[4] 没删任何种子（%r）" % (qb.deleted[:3],))

    print("\n[5] _auto_fill()：脏条目也不许抛")
    reset()
    err = None
    try:
        B._auto_fill()
    except Exception as exc:                                  # noqa: BLE001
        err = exc
    check(err is None, "[5] 不抛（%r）" % (err,))

    print()
    if FAILED:
        print("✗ %d 项失败" % len(FAILED))
        for m in FAILED:
            print("   -", m)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
