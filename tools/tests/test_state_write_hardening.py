#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B4c：organized.json 落盘加固（fsync + 读回校验 + 原子替换 + sha256 sidecar）。

背景（2026-11-26 双盘事故）：`_atomic_json` 原来只做「写临时文件 + os.replace」，
既没 fsync 也没读回校验。而那块 USB 盘的失效模式恰好是**写进去的字节被静默改坏**
（同一份代码写 F: 完好、写 I: 时 1021/1024 个 1MB 块读回不一致）。
一次这样的写坏会把「全项目唯一不可重建的文件」原子地盖上，事后还看不出来
（JSON 照样能解析，只是少了几条记录）。

所以这一轮加三件事：
1. `fsync`（flush 只到内核，fsync 才要求设备落盘）；
2. **读回校验**：临时文件读回来比 sha256，对不上就不替换（旧文件原样留着）；
3. `.sha256` sidecar：事后 doctor / state_restore 能验「内容有没有被改过」。

跑法：python tools/tests/test_state_write_hardening.py
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)

fails = []


def check(cond, name, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        fails.append(name)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    tmp = tempfile.mkdtemp(prefix="stateh-")
    os.environ["STATE_DIR"] = tmp
    os.environ["FINDER_DISKS"] = tmp
    os.environ.setdefault("STATE_FSYNC", "1")
    os.environ.setdefault("STATE_VERIFY_WRITE", "1")
    import organizer as O

    target = os.path.join(tmp, "organized.json")

    print("[1] 正常写入：文件对、sidecar 对、统计加一")
    ok = O._atomic_json(target, {"organized": {"a": {"files": []}}})
    check(ok is True, "写入成功", ok)
    check(json.load(io.open(target, encoding="utf-8"))["organized"]["a"]["files"] == [],
          "内容读得回来", "")
    side = target + ".sha256"
    check(os.path.exists(side), "写了 .sha256 sidecar", side)
    want = io.open(side, encoding="utf-8").read().split()[0]
    check(want == sha(target), "sidecar 与主文件一致", want[:12])
    check(O._SAVE_STATS["ok"] >= 1, "统计记了 ok", O._SAVE_STATS)

    print("[2] 读回校验不符 → 不替换，旧文件原样留着")
    before = sha(target)
    real_sha = O._sha256_file
    O._sha256_file = lambda p: "0" * 64          # 模拟「写进去被改坏」
    try:
        ok = O._atomic_json(target, {"organized": {"b": {}}})
    finally:
        O._sha256_file = real_sha
    check(ok is False, "校验不符时返回 False（不静默成功）", ok)
    check(sha(target) == before, "旧文件一个字节都没动", "")
    check(json.load(io.open(target, encoding="utf-8"))["organized"].get("b") is None,
          "坏内容没被写进去", "")
    check(O._SAVE_STATS["verify_bad"] >= 1, "统计记了 verify_bad", O._SAVE_STATS)
    check(O._SAVE_FAIL.get("error"), "失败原因记进 _SAVE_FAIL", O._SAVE_FAIL)

    print("[3] 关掉校验开关就退回老行为（能写、但不再拦）")
    O.STATE_VERIFY_WRITE = False
    O._sha256_file = lambda p: "0" * 64
    try:
        ok = O._atomic_json(target, {"organized": {"c": {}}})
    finally:
        O._sha256_file = real_sha
        O.STATE_VERIFY_WRITE = True
    check(ok is True, "关掉校验后能写进去", ok)
    check("c" in json.load(io.open(target, encoding="utf-8"))["organized"], "内容已更新", "")

    print("[4] fsync 真的被调用（否则断电会留空文件）")
    called = {"n": 0}
    real_fsync = os.fsync

    def _fsync(fd):
        called["n"] += 1
        return real_fsync(fd)

    os.fsync = _fsync
    real_fsync_attr = O.os.fsync
    O.os.fsync = _fsync
    try:
        O._atomic_json(target, {"organized": {"d": {}}})
    finally:
        os.fsync = real_fsync
        O.os.fsync = real_fsync_attr
    check(called["n"] >= 1, "写了 fsync", called)

    print("[5] sidecar 缺失 / 不匹配时的判定（doctor 用的就是它）")
    st = O.state_sha_status(target)
    check(st["ok"] is True, "一致时 ok=True", st)
    os.remove(target + ".sha256")
    st = O.state_sha_status(target)
    check(st["ok"] is None and "校验文件" in st["why"], "没有 sidecar → ok=None", st)
    O._write_state_sha(target, "f" * 64)
    st = O.state_sha_status(target)
    check(st["ok"] is False and "不符" in st["why"], "对不上 → ok=False（真故障）", st)
    st = O.state_sha_status(os.path.join(tmp, "nope.json"))
    check(st["ok"] is None, "文件不存在 → ok=None（不是坏了）", st)

    print("[6] 代理对（qB 非 UTF-8 文件名）照样能落盘，且能读回原串")
    weird = "/data/downloads/tv/\udc80\udc81"
    ok = O._atomic_json(target, {"organized": {weird: {"files": []}}})
    check(ok is True, "能写", ok)
    back = json.load(io.open(target, encoding="utf-8"))
    check(weird in back["organized"], "读回原串一字不差", list(back["organized"])[:1])
    check(O.state_sha_status(target)["ok"] is True, "sidecar 仍然一致", "")

    print("[7] doctor 会把「内容被改坏」报成 FAIL")
    import doctor as D
    items = D.check_state(tmp)
    names = [i.get("label") for i in items]
    check("入库记录校验" in names, "doctor 有这一条", names)
    ok_item = [i for i in items if i.get("label") == "入库记录校验"][0]
    check(ok_item.get("level") == D.OK, "此刻是 OK", ok_item)

    O._write_state_sha(target, "e" * 64)          # 人为把 sidecar 改错
    items = D.check_state(tmp)
    bad = [i for i in items if i.get("label") == "入库记录校验"][0]
    check(bad.get("level") == D.FAIL, "对不上时 doctor 报 FAIL", bad)
    check("恢复" in (bad.get("detail") or ""), "FAIL 文案给出下一步", bad.get("detail"))

    print("[8] 服务端 / 前端契约：统计与判定都能从接口拿到")
    srv = io.open(os.path.join(TOOLS, "server.py"), encoding="utf-8").read()
    check('"/api/state/write"' in srv, "server 有 /api/state/write 入口", "")
    check("organizer.save_stats()" in srv, "接口回落盘统计", "")
    check("organizer.state_sha_status(" in srv, "接口回 sha256 判定", "")
    idx = io.open(os.path.join(TOOLS, "index.html"), encoding="utf-8").read()
    check("resDoctorPoll" in idx, "前端有 doctor 轮询（校验失败会露出来）", "")

    shutil.rmtree(tmp, ignore_errors=True)

    if fails:
        print("\nFAILED %d 项" % len(fails))
        print("失败项：%r" % (fails,))
        return 1
    print("\nOK 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
