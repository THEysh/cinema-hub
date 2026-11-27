"""刷流开关：关 = 全停（暂停下载 + 冻结删除），已下载好的继续做种。

背景（2026-11-09，用户提出）：
    「停止刷流的开关，应该表示暂停所有的刷流的下载……已经下载好的内容，上传部分
      不影响。」当时的实现两条都不符：
        1. `enabled` 只挡住 `_auto_fill()`，qB 里跑到一半的种照样全速下载
           （实测开关关着，两个种还在 4.06 MB/s + 0.98 MB/s 地下）；
        2. `clean()` 关着也照跑全部删除规则，做种满 keep_hours 的种照样删种删文件。

本测试盯住五件事：
    1. 关机只停「未下完」，已完成的（做成种上传）一个都不碰；
    2. 开机只恢复「引擎自己停的」（靠 brushpaused tag 区分用户手动暂停）；
    3. 暂停期间免费期过掉的种不恢复（再下要全额计费），标 hold；
    4. 冻结期 clean() 一条都不删，只对账；
    5. `_is_dead()` 不把暂停中的种判死（否则「暂停」= 缓刑 dead_after_h 小时）。

跑法：python tools/tests/test_brush_switch.py
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="mpj_brush_")
os.environ["STATE_DIR"] = TMP

import server          # noqa: E402
import brush            # noqa: E402

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print("  ✓   %s" % name)
    else:
        fail += 1
        print("  FAIL %s%s" % (name, ("  ← " + str(detail)) if detail else ""))


class FakeQB:
    """只实现这条链路用到的四个动作，其余照旧抛错（免得测试偷偷依赖真 qB）。"""

    def __init__(self, rows=None):
        self.rows = rows or {}
        self.paused = []
        self.resumed = []
        self.tags = {}
        self.calls = []

    def call(self, path, form=None):
        self.calls.append(path)
        if "torrents/info" in path:
            return json.dumps(list(self.rows.values()))
        if path.endswith("/torrents/addTags"):
            for h in str((form or {}).get("hashes") or "").split("|"):
                self.tags.setdefault(h, set()).add((form or {}).get("tags"))
            return ""
        if path.endswith("/torrents/removeTags"):
            for h in str((form or {}).get("hashes") or "").split("|"):
                self.tags.setdefault(h, set()).discard((form or {}).get("tags"))
            return ""
        return ""

    def pause(self, hashes):
        self.paused.extend([h for h in str(hashes).split("|") if h])
        return True

    def resume(self, hashes):
        self.resumed.extend([h for h in str(hashes).split("|") if h])
        return True


def reset(qb=None):
    brush._cfg.update(dict(brush.DEFAULTS))
    brush._state["items"] = {}
    brush._state["log"] = []
    brush._hold_tag_ok = None
    brush._qb = qb or FakeQB()


def main():
    src = open(os.path.join(ROOT, "brush.py"), encoding="utf-8").read()
    html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()

    print("[1] 关机只停未下完的，已完成的（正在做种上传）一个都不碰")
    reset()
    qb = brush._qb
    brush._cfg["enabled"] = False
    alive = {
        "dl1": {"progress": 0.20, "state": "downloading", "tags": "brush"},
        "dl2": {"progress": 0.53, "state": "downloading", "tags": "brush"},
        "se1": {"progress": 1.0, "state": "uploading", "tags": "brush"},
        "se2": {"progress": 1.0, "state": "stalledUP", "tags": "brush"},
        "se3": {"progress": 1.0, "state": "queuedUP", "tags": "brush"},
    }
    r = brush._apply_engine_switch(alive)
    check("暂停 2 个未下完的", r.get("paused") == 2, r)
    check("暂停的就是那两个下载中的", sorted(qb.paused) == ["dl1", "dl2"], qb.paused)
    check("已完成的三个一个都没被暂停",
          not any(h in qb.paused for h in ("se1", "se2", "se3")), qb.paused)

    print("\n[2] 重复收敛是幂等的（每轮 _loop 都会调一次）")
    # 暂停后 qB 报的是 stoppedDL：再来一轮不该重复 pause，也不该重复写日志
    alive2 = {
        "dl1": {"progress": 0.20, "state": "stoppedDL", "tags": "brush, brushpaused"},
        "dl2": {"progress": 0.53, "state": "stoppedDL", "tags": "brush, brushpaused"},
        "se1": {"progress": 1.0, "state": "uploading", "tags": "brush"},
    }
    before = len([x for x in brush._state["log"] if "停止刷流" in x])
    r2 = brush._apply_engine_switch(alive2)
    after = len([x for x in brush._state["log"] if "停止刷流" in x])
    check("第二轮不再暂停任何种", r2.get("paused") == 0, r2)
    check("第二轮不再写「停止刷流」日志", after == before, (before, after))

    print("\n[3] 开机只恢复引擎自己停的，用户手动暂停的不碰")
    reset()
    qb = brush._qb
    # 先关机一轮：这一步同时探测「这套 qB 支不支持 addTags」，置 _hold_tag_ok。
    # 真实使用里必然是「先关过才停得下种」，所以顺序与线上一致。
    brush._cfg["enabled"] = False
    brush._apply_engine_switch({
        "x": {"progress": 0.1, "state": "downloading", "tags": "brush"},
    })
    check("探测到 tag 可用", brush._hold_tag_ok is True, brush._hold_tag_ok)
    brush._cfg["enabled"] = True
    qb.resumed.clear()
    brush._state["items"] = {}
    alive = {
        "mine": {"progress": 0.30, "state": "stoppedDL", "tags": "brush, brushpaused"},
        "user": {"progress": 0.30, "state": "stoppedDL", "tags": "brush"},
    }
    r = brush._apply_engine_switch(alive)
    check("只恢复 1 个", r.get("resumed") == 1, r)
    check("恢复的是引擎停的那个", qb.resumed == ["mine"], qb.resumed)
    check("用户手动暂停的保持暂停", "user" not in qb.resumed, qb.resumed)

    print("\n[4] 暂停期间免费期过掉的种不恢复（再下要全额计费）")
    reset()
    qb = brush._qb
    brush._cfg["enabled"] = False
    brush._apply_engine_switch({"x": {"progress": 0.1, "state": "downloading",
                                      "tags": "brush"}})
    brush._cfg["enabled"] = True
    brush._state["items"] = {"free": {"free_end": time.time() - 3600}}
    r = brush._apply_engine_switch({
        "free": {"progress": 0.45, "state": "stoppedDL", "tags": "brush, brushpaused"},
    })
    check("记为 held", r.get("held") == 1, r)
    check("没有 resume", "free" not in qb.resumed, qb.resumed)
    check("记录里标了 free_over",
          (brush._state["items"]["free"] or {}).get("hold") == "free_over",
          brush._state["items"].get("free"))

    print("\n[5] 冻结期 clean() 一条都不删，只对账")
    reset()
    qb = FakeQB(rows={
        "se1": {"hash": "se1", "name": "old", "progress": 1.0, "state": "uploading",
                "save_path": "/data/brush", "tags": "brush"},
    })
    brush._qb = qb
    brush._cfg["enabled"] = False
    brush._cfg["keep_hours"] = 6
    brush._state["items"] = {
        "se1": {"name": "old", "size": 10 ** 10, "dir": "/data/brush",
                "added": time.time() - 48 * 3600},
    }
    dropped = []
    real_drop = brush._drop
    brush._drop = lambda h, reason="", **k: dropped.append((h, reason)) or 1
    try:
        n = brush.clean()
    finally:
        brush._drop = real_drop
    check("acted=0", n == 0, n)
    check("没有调用 _drop", not dropped, dropped)
    check("记录还在（只对账不删）", "se1" in brush._state["items"],
          list(brush._state["items"]))

    print("\n[6] _is_dead() 不把暂停中的种判死")
    it = {"added": time.time() - 12 * 3600}
    paused = {"progress": 0.0, "dlspeed": 0, "availability": 0.0,
              "state": "stoppedDL"}
    dead = dict(paused)
    dead["state"] = "downloading"
    check("暂停态 → 不判死", brush._is_dead(it, paused, time.time()) is False)
    check("同参数但在下载 → 判死", brush._is_dead(it, dead, time.time()) is True)

    print("\n[7] 代码层约束（静态）")
    check("有 _apply_engine_switch", "def _apply_engine_switch(" in src)
    check("认 qB 5.x 的 stoppedDL", '"stoppedDL"' in src and '"pausedDL"' in src)
    check("用 tag 区分「引擎停的」", 'HOLD_TAG = "brushpaused"' in src)
    check("clean 有关机冻结标记", 'frozen = not _cfg.get("enabled")' in src)
    check("冻结在四条删除规则之前", src.index('if frozen:\n            # 停机')
          < src.index('_drop(h, "做种到期")'))
    check("冻结也在配额删除之前", src.index('if frozen:\n        # 配额删除同样冻结')
          < src.index('_drop(h, "超出磁盘配额")'))
    check("_is_dead 先排除暂停态",
          src.index('in _PAUSED_STATES:\n        return False')
          < src.index('return (age_h > float(_cfg["dead_grace_h"])'))
    check("_loop 每轮先收敛", "_apply_engine_switch()" in src.split("def _loop")[1])
    check("set_config 改开关后立刻收敛",
          '_apply_engine_switch()' in src.split('if "enabled" in changed:')[1][:400])
    check("关机时手动加种会立刻暂停", '已加入（刷流已关闭，已暂停）' in src)
    check("status 透出 frozen / paused_count",
          '"frozen":' in src and '"paused_count":' in src)

    print("\n[8] 前端把「停止」的真实含义写清楚")
    # 文案两件事缺一不可：①下载真的停了（不是「不加新种」）；②已下完的还在传、
    # 且不会被自动删（否则用户以为关了就等于清空）
    check("开关文案讲明下载已暂停", "未下完的下载已暂停" in html)
    check("开关文案讲明不加新种", "不加新种" in html)
    check("开关文案讲明不会自动删除", "不自动删除" in html)
    check("条目行显示「已暂停」", "已暂停 " in html)
    check("免费已过的标黄", "免费已过·未恢复" in html)
    check("进度条有 paused 态", ".brprog i.paused" in html)
    check("toast 说明已下完的继续做种", "已下完的继续做种上传" in html)

    print("\n%s（通过 %d，失败 %d）" % ("全部通过" if not fail else "有失败项", ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
