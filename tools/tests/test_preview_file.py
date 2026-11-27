#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""`preview_start()` / `preview_status()` / `preview_image()` 单元测试（Phase 4）。

背景（用户 m21923）：Phase 2 的同步「下载这一张后预览」有两个毛病——
① 前端 fetch 挂 90 秒干等，没有任何进度反馈；② 会把种子下到正式 downloads 目录
（`QB_CLIENT.add(url, "other", …)`），污染下载目录，还占住 infoHash 挡住后续正式下载。

Phase 4：异步 + 进度轮询 + 下到 `temp_dl/preview/<hash>` + 下完**不删**（保留预览）。

锁住的行为：
  1. preview_start 立刻返回 task（不阻塞），下载在后台线程跑；
  2. 刚加入的种子先「其余全设 0」再「这一张设 1」（否则 qB 默认全下 → 整包十几 GB）；
  3. 已在 qB 的种子绝不碰其它文件优先级；
  4. 我们临时加的种子下完**不删**（图留在 temp_dl/preview，用户能反复预览）；
   真正释放 infoHash 是「下载整包」那一刻（_preview_clear_hash）或闲置兜底清理；
  5. 非图片 / 序号不存在 / 磁力没 hash → 400/404，不发任何写操作。

跑法：python tools/tests/test_preview_file.py
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

STATE = tempfile.mkdtemp(prefix="pv-state-")
D1 = tempfile.mkdtemp(prefix="pv-d1-")
os.environ.update({
    "STATE_DIR": STATE, "D1_ROOT": D1, "D2_ROOT": "", "FINDER_DISKS": D1,
    "SETTLE_SECONDS": "0", "SCAN_INTERVAL": "3600", "STALE_GRACE": "0",
    "TMDB_API_KEY": "", "QB_URL": "http://127.0.0.1:1",
    "JELLYFIN_URL": "http://127.0.0.1:1", "RECLAIM_ON_DELETE": "0", "RECON_WARM_SEC": "0",
})
import server as S  # noqa: E402

FAILED = []
H = "a" * 40


def check(cond, msg, extra=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (("  " + str(extra)) if extra != "" else ""))
    if not cond:
        FAILED.append(msg)


QBFILES = [
    {"index": 0, "name": "Pack/a.jpg", "size": 100, "priority": 1, "progress": 1.0},
    {"index": 1, "name": "Pack/b.png", "size": 200, "priority": 1, "progress": 1.0},
    {"index": 2, "name": "Pack/c.jpg", "size": 300, "priority": 0, "progress": 0.0},
    {"index": 3, "name": "Pack/d.mkv", "size": 400, "priority": 1, "progress": 0.5},
]


class FakeQB:
    def __init__(self, in_qb=False, files=None, auto_complete=True,
                 ready_delay=0, reset_rest=False):
        self.in_qb = in_qb
        self.files = files if files is not None else [dict(x) for x in QBFILES]
        self.calls = []
        self.paused = False
        self.added = []
        self.deleted = []
        self.auto_complete = auto_complete
        # ready_delay：add 后前 N 次查 info 返回空（模拟 qB 异步加入，种子还没进列表）
        self.ready_delay = ready_delay
        # reset_rest：启用「第一次设 0 后被 qB 异步初始化刷回 1」的模拟（只刷一次，
        # 重设之后 qB 就稳定了）。
        self.reset_left = 1 if reset_rest else 0
        self._arm_reset = False

    def call(self, path, form=None, retry=True):
        self.calls.append((path, dict(form or {})))
        if path.startswith("/api/v2/torrents/files"):
            if self._arm_reset:
                for f in self.files:
                    f["priority"] = 1
                self._arm_reset = False
            return json.dumps(self.files)
        if path.startswith("/api/v2/torrents/info"):
            if self.ready_delay > 0:
                self.ready_delay -= 1
                return "[]"
            if self.in_qb:
                return json.dumps([{"hash": H, "state": "pausedDL" if self.paused else "stalledUP",
                                    "progress": 1.0, "name": "Pack", "save_path": "/data/temp_dl/preview/"+H}])
            return "[]"
        if path == "/api/v2/torrents/filePrio":
            want = int((form or {}).get("priority") or 0)
            for i in (form or {}).get("id", "").split("|"):
                for f in self.files:
                    if str(f["index"]) == i:
                        f["priority"] = want
                        if want == 1 and self.auto_complete:
                            f["progress"] = 1.0
            if want == 0 and self.reset_left > 0:
                self.reset_left -= 1
                self._arm_reset = True
            return ""
        if path == "/api/v2/torrents/stop":
            self.paused = True
            return ""
        if path == "/api/v2/torrents/start":
            self.paused = False
            return ""
        if path == "/api/v2/torrents/add":
            self.added.append(dict(form or {}))
            self.in_qb = True
            return ""
        if path == "/api/v2/torrents/delete":
            self.deleted.append(dict(form or {}))
            self.in_qb = False
            return ""
        return ""

    def one(self, hash_):
        if not self.in_qb:
            return {}
        return {"hash": H, "paused": self.paused, "state": "pausedDL" if self.paused else "stalledUP"}

    def add_preview_file(self, raw, filename, save_path, info_hash=""):
        self.added.append({"file": filename, "save_path": save_path, "paused": True})
        self.in_qb = True
        return True

    def add_preview_url(self, url, save_path):
        self.added.append({"urls": url, "save_path": save_path, "paused": True})
        self.in_qb = True
        return True

    def delete_hashes(self, hashes, delete_files=True):
        self.deleted.append({"hashes": hashes, "delete_files": delete_files})
        self.in_qb = False

    def resume(self, hashes):
        self.paused = False

    def prios(self):
        return [(p, f) for p, f in self.calls if p == "/api/v2/torrents/filePrio"]


def wait_state(task, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = S.preview_status(task)
        if st.get("state") in ("done", "error"):
            return st
        time.sleep(0.05)
    return S.preview_status(task)


def setup(qb, read_bytes=b"JPEG", read_ct="image/jpeg"):
    S.QB_CLIENT = qb
    S._read_preview_bytes = lambda h, i: (read_bytes, read_ct)


def teardown():
    # 清空任务表，避免跨用例污染
    S._PREV_TASKS.clear()


def main():
    print("[0] qB add 接口的暂停字段名（stopped，不是 is_paused）")
    import io as _io
    _src = _io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check("is_paused" not in _src,
          "server.py 里不许再有 is_paused（qB 5.3 静默忽略它 → 预览加种没暂停 → 下整包）")
    check("is_first_last_piece_priority" not in _src,
          "server.py 里不许再有 is_first_last_piece_priority（正确名是 firstLastPiecePrio）")
    check(_src.count('"stopped": "true"') >= 2,
          "add_preview_file/add_preview_url 用 stopped 字段暂停加种")

    print("[1] preview_start 立刻返回 task，不阻塞")
    qb = FakeQB(in_qb=True)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 2, timeout=5)
    check(code == 200 and payload.get("ok") and payload.get("task"), "200 + task：%r" % payload)
    check("hash" in payload and "index" in payload, "带回 hash/index 供前端轮询")
    st = wait_state(payload["task"])
    check(st.get("state") == "done", "后台线程下完标记 done：%r" % st)
    check(st.get("pct") == 100.0, "pct=100")
    teardown()

    print("\n[2] 只在 qB 里（没下完）：只设这一张为 1，不碰别的")
    qb = FakeQB(in_qb=True)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 2, timeout=5)
    pr = qb.prios()
    check(len(pr) == 1, "只有一次 filePrio：%d 次" % len(pr))
    check(pr and pr[0][1]["id"] == "2" and pr[0][1]["priority"] == "1",
          "只把 index=2 设为 1：%r" % (pr[0][1] if pr else None))
    st = wait_state(payload["task"])
    check(st.get("state") == "done", "done")
    check(not qb.deleted, "用户的种子不删（delete_hashes 没被调）")
    teardown()

    print("\n[3] 种子不在 qB：加到 temp_dl/preview，其余设 0，这一张设 1，下完不删")
    qb = FakeQB(in_qb=False)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 2, timeout=5)
    check(code == 200, "200")
    check(qb.added and "preview" in qb.added[0].get("save_path", ""),
          "加种落点 temp_dl/preview：%r" % qb.added)
    check(qb.added and qb.added[0].get("paused") is True, "paused 加入")
    pr = qb.prios()
    check(len(pr) == 2, "两次 filePrio（先关其余、再开这一张）：%d 次" % len(pr))
    check(pr and pr[0][1]["priority"] == "0" and pr[0][1]["id"] == "0|1|3",
          "第一次：其余 0|1|3 全设 0：%r" % (pr[0][1] if pr else None))
    st = wait_state(payload["task"])
    check(st.get("state") == "done", "done")
    check(not qb.deleted, "下完不删临时种子（图留在 temp_dl/preview，随时可再看）")
    teardown()

    print("\n[4] preview_image：done 后返回字节 + 不消费任务（可反复预览）")
    qb = FakeQB(in_qb=True)
    setup(qb, read_bytes=b"FAKEJPEG")
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 2, timeout=5)
    st = wait_state(payload["task"])
    check(st.get("state") == "done", "done")
    code, ctype, out = S.preview_image(payload["task"])
    check(code == 200 and ctype == "image/jpeg" and out == b"FAKEJPEG",
          "拿到字节：code=%d ctype=%s" % (code, ctype))
    check(S.preview_status(payload["task"]).get("ok") is True, "取走后任务仍在（可反复预览，不必重新下载）")
    teardown()

    print("\n[5] 非图片：400，不发任何写操作")
    qb = FakeQB(in_qb=True)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 3, timeout=5)
    check(code == 400, "400")
    check("不是图片" in str(payload.get("error", "")), "话术点明不是图片")
    check(not qb.prios(), "没有任何 filePrio")
    teardown()

    print("\n[6] 序号不存在 / 磁力没 hash")
    qb = FakeQB(in_qb=True)
    setup(qb)
    check(S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 99, timeout=5)[0] == 404, "404 序号不存在")
    check(S.preview_start("magnet:?dn=no-hash", 0, timeout=5)[0] == 400, "400 磁力没 hash")
    teardown()

    print("\n[7] 没源：worker 超时 → state=error")
    qb = FakeQB(in_qb=True, files=[{"index": 0, "name": "Pack/a.jpg", "size": 100,
                                     "priority": 0, "progress": 0.0}], auto_complete=False)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 0, timeout=1)
    st = wait_state(payload["task"], timeout=5)
    check(st.get("state") == "error", "state=error：%r" % st)
    teardown()

    print("\n[7] 加种后种子还没进 qB 列表：轮询等到它出现，再设优先级")
    qb = FakeQB(in_qb=False, ready_delay=2)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 0, timeout=5)
    check(code == 200, "200：%r" % payload)
    pr = qb.prios()
    check(len(pr) == 2, "两次 filePrio（等种子进来后先关其余、再开这一张）：%d 次" % len(pr))
    check(pr and pr[0][1]["priority"] == "0" and pr[0][1]["id"] == "1|2|3",
          "第一次其余设 0：%r" % (pr[0][1] if pr else None))
    check(pr and pr[1][1]["id"] == "0" and pr[1][1]["priority"] == "1",
          "第二次开这一张：%r" % (pr[1][1] if pr else None))
    p0 = sum(1 for f in qb.files if f["priority"] == 0)
    p1 = sum(1 for f in qb.files if f["priority"] == 1)
    check(p1 == 1 and p0 == 3, "只下这一张：prio1=%d prio0=%d" % (p1, p0))
    teardown()

    print("\n[8] 其余设 0 被 qB 异步初始化刷回 1：等 2 秒再设一遍")
    qb = FakeQB(in_qb=False, reset_rest=True)
    setup(qb)
    code, payload = S.preview_start("magnet:?xt=urn:btih:%s&dn=x" % H, 0, timeout=5)
    check(code == 200, "200：%r" % payload)
    pr = qb.prios()
    check(len(pr) == 3, "三次 filePrio（设 0 + 重设 0 + 开这一张）：%d 次" % len(pr))
    p0 = sum(1 for f in qb.files if f["priority"] == 0)
    p1 = sum(1 for f in qb.files if f["priority"] == 1)
    check(p1 == 1 and p0 == 3, "被刷回后重设，最终只下这一张：prio1=%d prio0=%d" % (p1, p0))
    teardown()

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
