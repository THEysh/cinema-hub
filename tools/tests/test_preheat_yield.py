# -*- coding: utf-8 -*-
"""播放预热把 qB 让路（tools/preheat.py 的 QBYielder）—— 2026-11-25 的四个缺陷。

这条链最坏的失效方式都是**静默的**：预热照跑、qB 照抢 IO，或者反过来 qB 被永久
降级成 1 个并发下载而没人知道。所以这里钉的都是「哪一步失败之后还剩下什么」。

实测到的现状（qB 5.3.0 / linuxserver 5.3.0_v2.1.2-ls485）：
  · 登录成功 → **204 + 空 body**（只有 4.x 才回 "Ok."），旧代码只认 "Ok"，
    于是每次都判成「登录被拒」，qB 从不让路；
  · 凭据错 → 401（旧代码把它当成「连接不上」）。
另外两个是自己的逻辑：
  · recover() 在 qB 还没启动时就把「原本是多少」的记录删了 → 永久停在 1；
  · restore() 失败后把 original 丢掉 → 下一轮把「已被压低的值」当原值记下来。
"""
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
BASE = Path(tempfile.mkdtemp(prefix="mpj_preheat_"))
sys.path.insert(0, TOOLS)

import preheat as P                                             # noqa: E402

PASSED, FAILED = [], []
LOGS = []


def check(cond, msg, extra=""):
    if cond:
        PASSED.append(msg)
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg + ("  " + str(extra) if extra != "" else ""))


class FakeReq(object):
    def __init__(self, url, data=None, headers=None, method=None):
        self.full_url = url
        self.data = data
        self.headers = dict(headers or {})
        self.method = method


class FakeResp(object):
    def __init__(self, status, body):
        self.status = status
        self._body = body or b""

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeQB(object):
    """尽可能贴近真 qB 的应答：204 空 body 才算登录成功。"""

    def __init__(self):
        self.login_status = 204
        self.login_body = b""
        self.login_reqs = []
        self.prefs = {"max_active_downloads": 5}
        self.sets = []
        self.set_fails = 0
        self.unreachable = False

    def opener(self):
        qb = self

        class Op(object):
            def open(self, url, data=None, timeout=None):
                u = url if isinstance(url, str) else url.full_url
                if data is None and not isinstance(url, str):
                    data = getattr(url, "data", None)          # 请求体在 Request 里
                if qb.unreachable:
                    raise urllib.error.URLError("connection refused")
                if u.endswith("/api/v2/auth/login"):
                    qb.login_reqs.append(data)
                    if qb.login_status >= 400:
                        raise urllib.error.HTTPError(u, qb.login_status, "x", {}, None)
                    return FakeResp(qb.login_status, qb.login_body)
                if u.endswith("/api/v2/app/preferences"):
                    return FakeResp(200, json.dumps(qb.prefs).encode())
                if u.endswith("/api/v2/app/setPreferences"):
                    if qb.set_fails > 0:
                        qb.set_fails -= 1
                        raise urllib.error.URLError("boom on setPreferences")
                    payload = json.loads(urllib.parse.parse_qs(data.decode("utf-8"))["json"][0])
                    qb.prefs.update(payload)
                    qb.sets.append(payload)
                    return FakeResp(200, b"")
                raise AssertionError("意外的请求：" + u)

        return Op()


class Shim(object):
    """把 preheat 模块里的 urllib 换掉（只换这一份引用，不动全局 urllib）。"""

    def __init__(self, qb):
        outer = self

        class _Request(object):
            def __init__(self, *a, **k):
                self.req = FakeReq(*a, **k)
                self.full_url = self.req.full_url
                self.data = self.req.data
                self.headers = self.req.headers
                self.method = self.req.method

        class request(object):
            Request = _Request

            @staticmethod
            def build_opener(*handlers):
                return qb.opener()

            @staticmethod
            def HTTPCookieProcessor(jar):
                return None

        class parse(object):
            urlencode = staticmethod(urllib.parse.urlencode)
            unquote = staticmethod(urllib.parse.unquote)
            parse_qs = staticmethod(urllib.parse.parse_qs)

        class error(object):
            HTTPError = urllib.error.HTTPError
            URLError = urllib.error.URLError

        self.request = request
        self.parse = parse
        self.error = error
        outer._keep = (request, parse, error)


def fresh(qb, state_file=None, clear=True):
    """每个用例一个干净的 QBYielder 环境。clear=False 用于「启动时已有遗留记录」的场景。"""
    LOGS.clear()
    P.urllib = Shim(qb)
    P.QB_BASE = "http://qb.test"
    P.QB_STATE_FILE = str(state_file or (BASE / "state_yield.json"))
    P.QB_YIELD_DOWNLOADS = 1
    P.QB_USER, P.QB_PASS = "admin", "secret"
    P.log = lambda msg: LOGS.append(str(msg))
    if clear:
        try:
            os.remove(P.QB_STATE_FILE)
        except OSError:
            pass
    return P.QBYielder(True)


def main():
    print("[1] 登录判据：4.x 的 Ok. 与 5.x 的 204 空 body 都算成功")
    check(P.QBYielder._login_ok(204, b"") is True, "204 + 空 body（qB 5.x）→ 成功")
    check(P.QBYielder._login_ok(200, b"Ok.") is True, "200 + 'Ok.'（qB 4.x）→ 成功")
    check(P.QBYielder._login_ok(200, b"Fails.") is False, "'Fails.' → 失败")
    check(P.QBYielder._login_ok(401, b"") is False, "401 → 失败")
    check(P.QBYielder._login_ok(200, b"banned") is False, "'banned' → 失败")

    print()
    print("[2] 真机行为的 _ensure：不再把空 body 当成「登录被拒」")
    qb = FakeQB()
    y = fresh(qb)
    check(y._ensure() is True, "204 空 body 时 _ensure 判定成功", LOGS)
    check(not [m for m in LOGS if "登录被拒" in m], "日志里没有「登录被拒」")
    body = urllib.parse.parse_qs(qb.login_reqs[0].decode("utf-8"))
    check(body.get("username") == ["admin"] and body.get("password") == ["secret"],
          "登录请求带上了 .env 里的账号密码", body)

    qb2 = FakeQB()
    qb2.login_status, qb2.login_body = 200, b"Ok."
    y2 = fresh(qb2)
    check(y2._ensure() is True, "200 + 'Ok.' 也成功")

    qb3 = FakeQB()
    qb3.login_status, qb3.login_body = 200, b"Fails."
    y3 = fresh(qb3)
    check(y3._ensure() is False, "凭据错（4.x 风格）→ 失败")
    check(any("登录被拒" in m for m in LOGS), "日志说清了是「被拒」", LOGS)

    qb4 = FakeQB()
    qb4.login_status = 401
    y4 = fresh(qb4)
    check(y4._ensure() is False, "401 → 失败")
    check(any("401" in m for m in LOGS), "401 被单独说成「被拒」而不是「连不上」", LOGS)

    qb5 = FakeQB()
    qb5.unreachable = True
    y5 = fresh(qb5)
    check(y5._ensure() is False and any("连接不上" in m for m in LOGS),
          "真连不上才说「连接不上」", LOGS)

    print()
    print("[3] yield_io：记下原值再压低，且只记一次")
    qb = FakeQB()
    y = fresh(qb)
    y.yield_io()
    check(qb.prefs["max_active_downloads"] == 1, "同时下载 5 → 1", qb.prefs)
    saved = json.loads(Path(P.QB_STATE_FILE).read_text(encoding="utf-8"))
    check(saved == {"max_active_downloads": 5}, "原值落盘（崩溃后能还原）", saved)
    check(len(qb.sets) == 1, "只改了一次")
    y.yield_io()
    check(len(qb.sets) == 1, "第二次调用不重复改")
    check(y.original == {"max_active_downloads": 5}, "original 仍是 5")

    qb = FakeQB()
    qb.prefs = {"max_active_downloads": 1}
    y = fresh(qb)
    y.yield_io()
    check(not qb.sets, "本来就已经是 1 → 不动它")
    check(not Path(P.QB_STATE_FILE).exists(), "也不写原值记录（没什么可还原的）")

    print()
    print("[4] restore：成功后清记录，失败时保留记录并重试")
    qb = FakeQB()
    y = fresh(qb)
    y.yield_io()
    y.restore()
    check(qb.prefs["max_active_downloads"] == 5, "恢复成 5", qb.prefs)
    check(not Path(P.QB_STATE_FILE).exists(), "记录文件已删")
    check(y.original is None, "original 清空")

    qb = FakeQB()
    y = fresh(qb)
    y.yield_io()
    qb.set_fails = 1
    y.restore()
    check(qb.prefs["max_active_downloads"] == 1, "这一轮恢复失败（qB 还在 1）")
    check(y.original == {"max_active_downloads": 5}, "original 没有被丢掉", y.original)
    check(Path(P.QB_STATE_FILE).exists(), "记录文件还在")
    y.yield_io()
    check(len([s for s in qb.sets if s.get("max_active_downloads") == 1]) == 1,
          "失败后不会再「把已压低的值当原值记一遍」", qb.sets)
    y.restore()
    check(qb.prefs["max_active_downloads"] == 5, "下一轮恢复成功", qb.prefs)
    check(not Path(P.QB_STATE_FILE).exists(), "记录文件这次删掉了")

    print()
    print("[5] recover：启动时还原上次的遗留，还原不了就不许删记录")
    st = BASE / "rec.json"
    st.write_text(json.dumps({"max_active_downloads": 5}), encoding="utf-8")
    qb = FakeQB()
    qb.prefs = {"max_active_downloads": 1}
    fresh(qb, state_file=st, clear=False)
    check(qb.prefs["max_active_downloads"] == 5, "启动即还原成 5", qb.prefs)
    check(not st.exists(), "还原成功后删掉记录")

    st = BASE / "rec2.json"
    st.write_text(json.dumps({"max_active_downloads": 5}), encoding="utf-8")
    qb = FakeQB()
    qb.unreachable = True
    fresh(qb, state_file=st, clear=False)
    check(st.exists(), "qB 没起来 → 记录必须留着（以前会被删掉，qB 永久停在 1）")
    check(json.loads(st.read_text(encoding="utf-8"))["max_active_downloads"] == 5,
          "记录内容没被动过")

    st = BASE / "rec3.json"
    st.write_text(json.dumps({"max_active_downloads": 5}), encoding="utf-8")
    qb = FakeQB()
    qb.set_fails = 1
    fresh(qb, state_file=st, clear=False)
    check(st.exists(), "还原设置失败 → 记录也留着")

    st = BASE / "rec4.json"
    st.write_text("{半截", encoding="utf-8")
    qb = FakeQB()
    fresh(qb, state_file=st, clear=False)                     # 不该抛异常
    check(True, "坏 JSON 不崩（安静跳过）")

    qb = FakeQB()
    y = fresh(qb)
    y.recover()                                               # 文件不存在
    check(not qb.sets, "没有遗留记录 → 不去碰 qB")

    print()
    print("[6] 关掉让路（--no-qb）时一个请求都不发")
    qb = FakeQB()
    LOGS.clear()
    P.QB_STATE_FILE = str(BASE / "none.json")
    P.log = lambda msg: LOGS.append(str(msg))
    P.urllib = Shim(qb)
    y = P.QBYielder(False)
    y.yield_io()
    y.restore()
    check(not qb.login_reqs and not qb.sets, "enabled=False → 不登录、不改设置")


try:
    main()
finally:
    import shutil
    shutil.rmtree(BASE, ignore_errors=True)

print()
if FAILED:
    print("ok=0 fail=%d" % len(FAILED))
    print("失败项：%r" % (FAILED,))
    sys.exit(1)
print("ok=%d fail=0" % len(PASSED))
