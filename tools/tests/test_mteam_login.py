#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""馒头保活登录：协议、状态、排班（纯离线，假 transport，不放真凭据）。

背景（2026-11-12）：
    馒头规则是「连续 40 天不活跃删号」，判据只看**网页登录**
    （`memberStatus.lastLogin`）。本项目刷流引擎天天打馒头 API，账号的
    `lastLogin` 却停在 14 天前 —— 也就是说「天天在用它」并不能阻止被删号。
    于是加了 `tools/mteam_login.py`：每天真的调一次 `/api/login`。

本测试锁住：
  1. 签名 = Base64(HMAC_SHA1("METHOD&/api/登录路径&毫秒", secret))，路径带 /api；
  2. 请求头齐全（ts / version / webVersion=2000 / visitorId）且**不发明空头**；
  3. code=0 → 成功；用返回的 JWT 读一次资料确认账号对得上；
  4. code=1001（两步验证）→ 没配 MTEAM_TOTP 时说清楚怎么配，配了就带 6 位码重试；
  5. code=1002（邮箱验证）→ 人话；业务错误 → 人话（账号/密码分开提示）；
  6. 网络失败 → 记 fails、last_error 保留、退避时间变长；
  7. 手动连点有 60 秒冷却；没配账号时一个请求都不发；
  8. 排班：今天这班登过了 → 推到明天；
  9. 落盘只有时间和原因，**绝不出现密码或令牌**。

跑法：python tools/tests/test_mteam_login.py
"""

import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

_TMP = tempfile.mkdtemp(prefix="mpj_mlogin_")
os.environ["STATE_DIR"] = _TMP
os.environ["MTEAM_USER"] = "probe_user"
os.environ["MTEAM_PASS"] = "probe_pass_123"
os.environ["MTEAM_TOTP"] = ""
os.environ["MTEAM_LOGIN"] = "1"

import mteam_login                                              # noqa: E402

PASSED = []
FAILED = []


def check(cond, msg, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + msg + (f"  {detail}" if detail else ""))
    (PASSED if cond else FAILED).append(msg)


class Fake(object):
    """假 transport：按顺序吐出预置响应，并记下每次请求。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, path, payload=None, token="", timeout=None, extra=None):
        self.calls.append({"path": path, "payload": dict(payload or {}),
                           "token": token})
        if not self.replies:
            raise mteam_login.LoginError("假 transport 没有更多响应了")
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        hdrs, data = item
        return hdrs, data


def reset(last_try=0.0):
    """清掉一次登录留下的节流/状态，让下个场景从干净处开始。"""
    mteam_login._state["last_try_ts"] = last_try
    mteam_login._state["fails"] = 0
    mteam_login._state["last_error"] = ""


def run(replies, totp="", code=""):
    fake = Fake(replies)
    old_post = mteam_login._post
    old_totp = mteam_login.MTEAM_TOTP
    mteam_login._post = fake
    mteam_login.MTEAM_TOTP = totp
    try:
        res = mteam_login.login(reason="t", email_code=code)
    finally:
        mteam_login._post = old_post
        mteam_login.MTEAM_TOTP = old_totp
    return res, fake.calls


PROFILE = ({"authorization": "jwt.abc"}, {"code": "0", "data": {
    "username": "probe_user",
    "memberStatus": {"lastLogin": "2026-11-13 03:00:05"},
}})


def main():
    print("[1] 签名与请求头")
    want = mteam_login._sign("POST", "/api/login", 1700000000000)
    import base64
    import hashlib
    import hmac
    exp = base64.b64encode(hmac.new(mteam_login.SIGN_SECRET.encode(),
                                    b"POST&/api/login&1700000000000",
                                    hashlib.sha1).digest()).decode()
    check(want == exp, "签名 = Base64(HMAC_SHA1('POST&/api/login&毫秒'))", want)
    check(len(base64.b64decode(want)) == 20, "签名字节数 20（SHA1）")
    check(mteam_login._sign("POST", "/api/login", 1700000000001) != want,
          "毫秒不同 → 签名不同")
    h = mteam_login._headers("")
    check(h.get("version") == "2.0.0", "version 头 = 2.0.0", h.get("version"))
    check(h.get("webVersion") == "2000", "webVersion = 版本去点补 0", h.get("webVersion"))
    check("visitorId" in h and h["visitorId"] == "", "visitorId 头存在（可空）")
    check("authorization" not in h, "没令牌时不发空 authorization 头")
    check("did" not in h, "不知道设备号时不发 did 头")
    check(mteam_login._headers("tok")["authorization"] == "tok", "有令牌时带上")
    mteam_login._state["did"] = "dev-1"
    check(mteam_login._headers("")["did"] == "dev-1", "知道设备号时带 did")
    mteam_login._state["did"] = ""

    print("\n[2] 登录成功（code=0）")
    reset()
    res, calls = run([({"authorization": "jwt.first"}, {"code": 0, "data": None}),
                      PROFILE])
    check(res.get("ok") is True, "返回 ok", str(res.get("msg"))[:60])
    check(len(calls) == 2 and calls[0]["path"] == "/api/login",
          "先打 /api/login，再用 JWT 读一次资料", str([c["path"] for c in calls]))
    body = calls[0]["payload"]
    check(body.get("username") == "probe_user" and body.get("password") == "probe_pass_123",
          "body 带账号密码")
    check(body.get("turnstile") == "", "turnstile 空串（未开人机验证时前端也发这个）")
    signed = mteam_login._signed({"username": "u"}, "/api/login")
    check(isinstance(signed.get("_timestamp"), int) and signed["_timestamp"] > 10 ** 12,
          "_timestamp 是毫秒")
    check(bool(signed.get("_sgin")), "_sgin 有值")
    check(signed["_sgin"] == mteam_login._sign("POST", "/api/login",
                                               signed["_timestamp"]),
          "签名绑定的是这一毫秒 + 这个路径")
    check(calls[1]["token"] == "jwt.first", "读资料用的是响应头里的 JWT")
    check(mteam_login._state["last_ok_ts"] > 0, "记下成功时间")
    check(mteam_login._state["fails"] == 0, "失败计数归零")
    check(mteam_login._state["server_last_login"] == "2026-11-13 03:00:05",
          "抄下站方的 lastLogin（人眼可核对）")

    print("\n[3] 落盘：只有时间和原因，没有密码/令牌")
    with io.open(mteam_login.STATE_FILE, encoding="utf-8") as fh:
        raw = fh.read()
    disk = json.loads(raw)
    check("probe_pass_123" not in raw, "文件里没有密码")
    check("jwt.first" not in raw and "jwt.abc" not in raw, "状态文件里没有 JWT")
    # 令牌单独存一个文件（B30 站方统计要用它读账号级 uploaded）；共享的状态快照
    # 会被任何进程整份覆盖，放里面会莫名丢失（2026-11-27 实测被定时登录线程抹掉一次）。
    tok_disk = ""
    try:
        with io.open(mteam_login.TOKEN_FILE, encoding="utf-8") as fh:
            tok_disk = str(json.load(fh).get("token") or "")
    except (OSError, ValueError):
        tok_disk = ""
    check(tok_disk == "jwt.first", "JWT 落到了独立文件 mteam_token.json", tok_disk[:12])
    check("jwt.first" not in raw, "状态快照里仍然没有 JWT（两条通道分开）")
    check(isinstance(disk.get("last_ok_ts"), float), "last_ok_ts 落盘")

    print("\n[4] 两步验证（code=1001）")
    reset()
    res, calls = run([({"authorization": ""},
                       {"code": 1001, "data": ["otp"], "message": "need otp"})])
    check(res.get("ok") is False, "没配 TOTP → 失败")
    check("MTEAM_TOTP" in res.get("msg", ""), "提示去 .env 填 MTEAM_TOTP",
          res.get("msg", "")[:60])
    check(len(calls) == 1, "只发一次，不瞎重试")

    reset()
    secret = "JBSWY3DPEHPK3PXP"          # 例子密钥（base32）
    res, calls = run([({"authorization": ""}, {"code": 1001, "data": ["otp"]}),
                      ({"authorization": "jwt.2fa"}, {"code": 0, "data": None}),
                      PROFILE], totp=secret)
    check(res.get("ok") is True, "配了 TOTP → 第二次成功", str(res.get("msg"))[:50])
    code = str(calls[1]["payload"].get("otpCode") or "")
    check(len(code) == 6 and code.isdigit(), "重试带 6 位数字验证码", code)
    check(calls[1]["payload"].get("username") == "probe_user",
          "重试仍带账号（前端也是把上次的表单原样再发一次）")

    print("\n[5] 其它响应码说人话")
    reset()
    old_mail = mteam_login.MTEAM_EMAIL
    mteam_login.MTEAM_EMAIL = "probe@example.com"
    try:
        res, calls = run([({"authorization": ""}, {"code": 1002, "message": "verify"}),
                          ({}, {"code": 0, "message": "ok"})])
    finally:
        mteam_login.MTEAM_EMAIL = old_mail
    check(res.get("need_code") is True, "1002 → 要邮箱验证码（不是死路）",
          res.get("msg", "")[:50])
    check(calls[-1]["path"] == "/api/member/sendLoginEmailVerifyCode",
          "自动去请站方发码", calls[-1]["path"])
    check(calls[-1]["payload"].get("email") == "probe@example.com",
          "发码带 email", str(calls[-1]["payload"].get("email")))

    reset()
    res, _ = run([({"authorization": ""},
                   {"code": 1, "message": "此帳號不存在，請核對輸入是否正確"}),
                  ])
    check("MTEAM_USER" in res.get("msg", ""), "账号不存在 → 指向 MTEAM_USER",
          res.get("msg", "")[:60])

    reset()
    res, _ = run([({"authorization": ""}, {"code": 1, "message": "密碼錯誤"})])
    check("MTEAM_PASS" in res.get("msg", ""), "密码错误 → 指向 MTEAM_PASS",
          res.get("msg", "")[:60])

    reset()
    res, _ = run([({"authorization": ""},
                   {"code": 1, "message": "請求過於頻繁，請稍後再試"})])
    check("频繁" in res.get("msg", "") or "頻繁" in res.get("msg", ""),
          "限流 → 让人等，不要连着点", res.get("msg", "")[:50])

    print("\n[6] 网络失败 → 失败计数 + 退避")
    reset()
    mteam_login._state["last_ok_ts"] = 0      # 从没成功过，才看得到退避
    res, _ = run([mteam_login.LoginError("连不上馒头（timed out）")])
    check(res.get("ok") is False, "返回失败")
    check(mteam_login._state["fails"] == 1, "fails=1")
    check("连不上" in mteam_login._state["last_error"], "last_error 记下原因",
          mteam_login._state["last_error"][:40])
    # ★ 排班依赖墙钟（每天 LOGIN_HOUR 点那一班），必须在**固定时刻**上断言，
    #   否则「凌晨 0~3 点跑」和「晚上跑」结论不同（2026-11-17 00:42 就是这样红的）：
    #   凌晨时今天这一班还在未来，退避会被 min(…, 今天 03:00) 夹平。
    noon = time.mktime((2030, 1, 2, 12, 0, 0, 0, 0, -1))    # 假设现在是这天 12:00
    mteam_login._state["last_try_ts"] = noon - 60
    due1 = mteam_login._due_ts(noon)
    # ★ fails 不能取 FAIL_LIMIT(3)：到上限会走「今天不再重试」那条分支，
    #   和平滑退避不是一个逻辑，用 2 验「翻倍」才准。
    mteam_login._state["fails"] = 2
    due3 = mteam_login._due_ts(noon)
    check(due3 > due1, "失败越多退避越久", "%d < %d" % (due1, due3))
    # 到上限就停：今天不再自己重试（一天十几次失败登录才是真会被风控的行为）
    mteam_login._state["fails"] = mteam_login.FAIL_LIMIT
    mteam_login._state["fail_day"] = "2030-01-02"      # 今天已经试过
    check(mteam_login._due_ts(noon) > noon + 3600,
          "连续失败到上限 → 今天不再重试", "FAIL_LIMIT=%d" % mteam_login.FAIL_LIMIT)
    mteam_login._state["fail_day"] = "2000-01-01"      # 换了一天
    check(mteam_login._due_ts(noon) <= noon + 60,
          "换了一天 → 再给一次机会（网络抖动不能把功能永久停掉）")
    # 凌晨（今天这一班还在未来）不硬塞「立刻重试」，而是等今天的 03:00 ——
    # 半夜连着打登录接口更容易撞风控。
    midnight = time.mktime((2030, 1, 2, 0, 42, 0, 0, 0, -1))
    due_mid = mteam_login._due_ts(midnight)
    check(due_mid == time.mktime((2030, 1, 2, mteam_login.LOGIN_HOUR,
                                 mteam_login.LOGIN_MIN, 0, 0, 0, -1)),
          "凌晨不抢跑：排到今天这一班（%.0f）" % due_mid)
    reset()

    print("\n[7] 没配账号 / 连点冷却")
    old_u, old_p = mteam_login.MTEAM_USER, mteam_login.MTEAM_PASS
    mteam_login.MTEAM_USER, mteam_login.MTEAM_PASS = "", ""
    fake = Fake([])
    old_post = mteam_login._post
    mteam_login._post = fake
    try:
        res = mteam_login.login(reason="t")
    finally:
        mteam_login._post = old_post
        mteam_login.MTEAM_USER, mteam_login.MTEAM_PASS = old_u, old_p
    check(res.get("ok") is False and "MTEAM_USER" in res.get("msg", ""),
          "没配账号 → 直接说清楚，不发请求", res.get("msg", "")[:40])
    check(len(fake.calls) == 0, "一个请求都没发")

    reset(last_try=time.time())
    res, calls = run([({"authorization": "x"}, {"code": 0, "data": None}), PROFILE])
    check(res.get("ok") is False and res.get("code") == -3, "60 秒内再点 → 拒绝")
    check(len(calls) == 0, "冷却期内不发请求")
    reset()

    print("\n[8] TOTP 算法（RFC 6238 已知向量）")
    # 密钥 "12345678901234567890" 的 base32；t=59s → 6 位 287082
    b32 = base64.b32encode(b"12345678901234567890").decode()
    check(mteam_login._totp(b32, ts=59) == "287082", "t=59 → 287082",
          mteam_login._totp(b32, ts=59))
    check(mteam_login._totp(b32, ts=1111111109) == "081804", "t=1111111109 → 081804",
          mteam_login._totp(b32, ts=1111111109))
    check(mteam_login._totp("") == "", "空密钥 → 空（调用方据此报错）")
    check(len(mteam_login._totp(b32)) == 6, "默认 6 位")

    print("\n[9] 排班：今天登过就推到明天")
    # ★ 用固定的「中午」当基准：拿真实墙钟的话，凌晨 0~3 点跑这一项时
    #   「今天这一班」只剩几十分钟，`due > now + 3600` 必然红。
    now = time.mktime((2030, 1, 2, 12, 0, 0, 0, 0, -1))
    mteam_login._state["last_ok_ts"] = now
    due = mteam_login._due_ts(now)
    check(due > now + 3600, "今天已成功 → 下次在明天", "%.1f 小时后" % ((due - now) / 3600))
    check(due <= now + 86400 + 60, "不超过一天的跨度")
    mteam_login._state["last_ok_ts"] = 0
    due0 = mteam_login._due_ts(now)
    check(due0 <= now + 86400, "从没登过 → 落在最近一班")

    print("\n[10] status() 对外视图")
    mteam_login._state["last_ok_ts"] = now - 3600
    mteam_login._state["last_ok_human"] = "2026-11-12 22:00:00"
    st = mteam_login.status()
    for k in ("enabled", "configured", "user", "last_ok", "next", "next_in",
              "fails", "busy", "last_error"):
        check(k in st, "字段 " + k)
    blob = json.dumps(st, ensure_ascii=False)
    check("probe_pass_123" not in blob, "status 里没有密码")
    check(st.get("user") == "probe_user", "显示用户名（方便核对登的是谁）")
    check(st.get("next_in") >= 0, "next_in 不为负")
    check("due" in st and "auto_paused" in st, "有「待登录 / 自动重试已暂停」标记")
    mteam_login._state["fails"] = mteam_login.FAIL_LIMIT
    check(mteam_login.status().get("auto_paused") is True,
          "到上限 → status 说自动重试已暂停")
    mteam_login._state["fails"] = 0

    print("\n[11] 请求体必须是 form 数据（JSON 会被读成空账号）")
    body, ctype = mteam_login._multipart([("username", "u1"), ("password", "p1")])
    check(ctype.startswith("multipart/form-data; boundary="), "Content-Type 是 multipart",
          ctype[:40])
    check(b'name="username"' in body and b"u1" in body, "body 里有 username 字段")
    check(b'name="password"' in body and b"p1" in body, "body 里有 password 字段")
    check(body.endswith(b"--\r\n"), "以结束边界收尾")
    check(mteam_login._multipart([("a", 1)], boundary="B")[1].endswith("boundary=B"),
          "边界可指定（测试/复现用）")

    print("\n[12] 邮箱验证码：抠码 / 打码 / 手输提交")
    check(mteam_login._code_from_text("您的驗證碼：483920，10 分鐘內有效") == "483920",
          "抠关键字后面的 6 位")
    check(mteam_login._code_from_text("verification code 771234") == "771234",
          "英文关键字也认")
    check(mteam_login._code_from_text("no digits here") == "", "没有数字 → 空")
    check(mteam_login._code_from_text("订单号 1234567") == "", "7 位数字不算验证码")
    check(mteam_login._mask("user123456@example.com") == "use***@example.com", "邮箱打码",
          mteam_login._mask("user123456@example.com"))
    check(mteam_login._mask("") == "（未知邮箱）", "没邮箱时给个说明")

    # 手输验证码 → 直接带 emailCode 重登成功（不再走「发码」）
    reset()
    old_mail = mteam_login.MTEAM_EMAIL
    mteam_login.MTEAM_EMAIL = "probe@example.com"
    try:
        res, calls = run([({"authorization": "jwt.code"}, {"code": 0, "data": None}),
                          PROFILE], code="123456")
    finally:
        mteam_login.MTEAM_EMAIL = old_mail
    check(res.get("ok") is True, "带验证码登录成功", str(res.get("msg"))[:40])
    check(calls[0]["payload"].get("emailCode") == "123456", "第一次就把码带上")
    check(all(c["path"] != "/api/member/sendLoginEmailVerifyCode" for c in calls),
          "手里有码时不再去请站方发码")

    # 冷却期里带码提交要放行（它是「同一次登录的下半场」）
    reset(last_try=time.time())
    res, calls = run([({"authorization": "jwt.c"}, {"code": 0, "data": None}), PROFILE],
                     code="654321")
    check(res.get("ok") is True, "60 秒内带码提交不被冷却拦住", str(res.get("msg"))[:40])

    print("\n[13] 不让「发码失败」计入账号失败数")
    reset()
    old_mail = mteam_login.MTEAM_EMAIL
    mteam_login.MTEAM_EMAIL = "probe@example.com"
    try:
        res, _ = run([({"authorization": ""}, {"code": 1002, "message": "verify"}),
                      ({}, {"code": 1, "message": "請求過於頻繁"})])
    finally:
        mteam_login.MTEAM_EMAIL = old_mail
    check(res.get("ok") is False, "发码被限流 → 失败")
    check(mteam_login._state["fails"] == 0, "但不算账号失败（fails 仍是 0）",
          str(mteam_login._state["fails"]))
    reset()

    print("\n[14] 入口级故障要换下一个入口（2026-11-17 线上踩过）")
    import email.message
    import http.client

    real_urlopen = mteam_login.urllib.request.urlopen

    def mkhdr(items):
        h = http.client.HTTPMessage()
        for k, v in items:
            h[k] = v
        return h

    class Resp(object):
        def __init__(self, body, headers):
            self._body = body.encode("utf-8")
            self.headers = mkhdr(headers)

        def read(self, n=-1):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def make_open(plan):
        """plan: {host: "ok" | "region" | (code, message)}，返回假 urlopen 与调用记录。"""
        seen = []

        def _open(req, timeout=None):
            url = req.full_url
            host = url.split("://", 1)[1].split("/")[0]
            seen.append(host)
            act = plan.get(host, "ok")
            if act == "region":
                raise mteam_login.urllib.error.HTTPError(
                    url, 403, "Forbidden", mkhdr([]),
                    io.BytesIO(b"<h1>403 Forbidden</h1>"
                               b"<p>The region has been denied.</p>"))
            if isinstance(act, tuple):
                code, msg = act
                return Resp(json.dumps({"code": code, "message": msg}),
                            [("did", "")])
            return Resp(json.dumps({"code": "0", "data": {"ok": 1}}), [("did", "")])

        return _open, seen

    try:
        # A. 第一个入口 403 地区拦截 → 自动换下一个，并记住能用的那个
        mteam_login._state["host"] = ""
        mteam_login._HOSTS = ["api2.m-team.cc", "api.m-team.io"]
        op, seen = make_open({"api2.m-team.cc": "region"})
        mteam_login.urllib.request.urlopen = op
        _hdrs, data = mteam_login._post("/api/login", {"a": 1})
        check(str(data.get("code")) == "0", "被地区拦截后换到下一个入口并成功", str(seen))
        check(seen == ["api2.m-team.cc", "api.m-team.io"],
              "按顺序试、只多打一个请求", str(seen))
        check(mteam_login._state["host"] == "api.m-team.io",
              "记住能用的是哪个入口", mteam_login._state["host"])
        check(mteam_login.status().get("host") == "api.m-team.io",
              "状态接口把入口也报出来（页面排错用）")

        # B. 记住之后，下次只打这一个
        op, seen = make_open({})
        mteam_login.urllib.request.urlopen = op
        mteam_login._post("/api/login", {"a": 1})
        check(seen == ["api.m-team.io"], "记住的入口排最前，不再重撞坏的那个", str(seen))

        # C. 全部入口都被拒 → 人话 + 不算账号密码错
        mteam_login._state["host"] = ""
        mteam_login._HOSTS = ["api2.m-team.cc", "api.m-team.io"]
        op, seen = make_open({"api2.m-team.cc": "region",
                              "api.m-team.io": "region"})
        mteam_login.urllib.request.urlopen = op
        err = None
        try:
            mteam_login._post("/api/login", {"a": 1})
        except mteam_login.LoginError as exc:
            err = exc
        check(err is not None and "地区" in err.msg, "全灭时说清楚是「地区被拒」",
              err.msg if err else "没抛")
        check(getattr(err, "nofail", False) is True,
              "入口不通不计入「账号密码错了」的失败数")
        check(len(seen) == 2, "两个入口都试过了", str(seen))

        # D. 业务错误（code!=0）是站方结论，不该再换入口
        mteam_login._state["host"] = ""
        mteam_login._HOSTS = ["api2.m-team.cc", "api.m-team.io"]
        op, seen = make_open({"api2.m-team.cc": (1, "此帳號不存在")})
        mteam_login.urllib.request.urlopen = op
        _h, data = mteam_login._post("/api/login", {"a": 1})
        check(data.get("message") == "此帳號不存在", "业务错误原样返回给调用方判")
        check(seen == ["api2.m-team.cc"], "业务错误不换入口（换了也是同一句）", str(seen))
    finally:
        mteam_login.urllib.request.urlopen = real_urlopen
        mteam_login._state["host"] = ""
        mteam_login._HOSTS = ["api.m-team.cc", "api.m-team.io", "api2.m-team.cc"]
    reset()

    print("\n[15] 等验证码期间不要每分钟重试（会重复发邮件）")
    reset()
    old_mail = mteam_login.MTEAM_EMAIL
    mteam_login.MTEAM_EMAIL = "probe@example.com"
    try:
        # 站方要码、IMAP 没配 → 只能等人填
        res, calls = run([({"authorization": ""}, {"code": 1002, "message": "verify"}),
                          ({"authorization": ""},
                           {"code": 0, "message": "SUCCESS"})])
    finally:
        mteam_login.MTEAM_EMAIL = old_mail
    check(res.get("need_code") is True, "停在「等验证码」", str(res)[:60])
    sent = [c for c in calls if c["path"] == "/api/member/sendLoginEmailVerifyCode"]
    check(len(sent) == 1, "这一次只要了一封", len(sent))
    nc = float(mteam_login._state.get("need_code_ts") or 0)
    check(nc > 0, "need_code_ts 落下了（重启后也知道在等码）", nc)
    check(mteam_login._PENDING.get("sent") is True, "记着「这一封已经发出去了」")

    # 排班：等码期间 _due_ts 不该是「现在」
    now = time.time()
    check(mteam_login._due_ts(now) >= now + mteam_login.CODE_WAIT - 5,
          "等码期间不排「现在就登」", mteam_login._due_ts(now) - now)
    # 超过等待窗口之后，等码这道门就该放开 —— 具体排到哪一刻由正常排班决定
    # （今天这一班还没到就排今天那班，过了就排明天），所以断言的是「不再被
    # CODE_WAIT 压着」，而不是「立刻重试」。
    # ★ 2026-11-21（第五十四轮）：原来这里写的是 `_due_ts(now) <= now + 1`
    #   （等价于「马上就要重试」），只在「今天这班已过、且 fails 已到上限」这种
    #   特定状态 + 特定时刻下才成立 —— 半夜 00:27 跑就报 +9137 秒。
    keep_ok = mteam_login._state["last_ok_ts"]
    mteam_login._state["last_ok_ts"] = 0
    mteam_login._state["need_code_ts"] = now - mteam_login.CODE_WAIT - 1
    base = max(mteam_login._slot_ts(now), now)      # 正常排班最晚就是这一刻
    due = mteam_login._due_ts(now)
    check(due <= base + 1, "等太久没填 → 回到正常排班（不再被等码窗口压着）",
          "%.0fs（正常排班 %.0fs）" % (due - now, base - now))
    mteam_login._state["last_ok_ts"] = keep_ok
    # 手填验证码不受这个门影响
    mteam_login._state["need_code_ts"] = now
    reset()
    res2, calls2 = run([({"authorization": "jwt.z"}, {"code": 0, "data": None}), PROFILE],
                       code="246810")
    check(res2.get("ok") is True, "等码期间手动填码照样能登录",
          str(res2.get("msg"))[:40])
    check(mteam_login._state["need_code_ts"] == 0, "登录成功把「等码」状态清掉",
          mteam_login._state["need_code_ts"])
    reset()

    # ---- [16] 「等验证码」不许每 15 分钟重发一封（2026-11-22 实测一天 6 封）
    print("\n[16] 等码状态下不重复要码")
    sent = []
    real_send = mteam_login._send_email_code

    def fake_send():
        sent.append(1)
        return "a@b.com"

    mteam_login._send_email_code = fake_send
    mteam_login.IMAP_ON = False
    try:
        today = time.strftime("%Y-%m-%d")
        mteam_login._state["code_sends"] = {"day": today, "n": 0}
        mteam_login._PENDING["sent"] = False
        mteam_login._PENDING["ts"] = 0.0
        mteam_login._state["need_code_ts"] = 0.0
        got = mteam_login._take_email_code()
        check(len(sent) == 1 and got == "", "配额没用完：要一封、读不到就返回空",
              "%d 封 / %r" % (len(sent), got))

        # 用完配额之后，即便 CODE_TTL 早过了也不再发
        mteam_login._state["code_sends"] = {"day": today, "n": mteam_login.CODE_SENDS_MAX}
        mteam_login._PENDING["sent"] = False
        mteam_login._PENDING["ts"] = 0.0
        mteam_login._state["need_code_ts"] = 0.0
        before = len(sent)
        got2 = mteam_login._take_email_code()
        check(len(sent) == before and got2 == "", "配额用完：一封都不发，直接返回空",
              "%d -> %d 封" % (before, len(sent)))
        check(mteam_login._code_sends_exhausted() is True, "配额判定为「用完」")
        check(mteam_login._code_sends_today() == mteam_login.CODE_SENDS_MAX,
              "今天的计数读得对", mteam_login._code_sends_today())

        # _due_ts：配额用完 → 排到「明天这一班」，不再 15 分钟空转
        now2 = time.mktime((2030, 3, 5, 12, 0, 0, 0, 0, -1))
        mteam_login._state["last_ok_ts"] = 0.0
        mteam_login._state["fails"] = 0
        mteam_login._state["last_try_ts"] = 0.0
        mteam_login._state["need_code_ts"] = now2 - 10      # 刚发完码
        due_wait = mteam_login._due_ts(now2)
        check(due_wait >= now2 + mteam_login.CODE_WAIT - 15, "刚发完码：排到等码窗口之后",
              "%.0f 秒后（CODE_WAIT=%d）" % (due_wait - now2, mteam_login.CODE_WAIT))
        mteam_login._state["need_code_ts"] = now2 - mteam_login.CODE_WAIT - 5   # 窗口已过
        due_park = mteam_login._due_ts(now2)
        nxt = time.mktime((2030, 3, 6, mteam_login.LOGIN_HOUR, mteam_login.LOGIN_MIN,
                           0, 0, 0, -1))
        check(abs(due_park - nxt) < 2, "配额用完：直接排到明天那一班",
              "%.0f vs %.0f" % (due_park, nxt))

        # 站方要求哪种验证，得在日志里留下痕迹（email / otp）
        import contextlib
        buf = io.StringIO()
        reset()
        with contextlib.redirect_stdout(buf):
            run([({"authorization": "jwt.z"}, {"code": 1001, "data": ["email"]})], code="")
        out = buf.getvalue()
        check("站点要求验证方式：email" in out, "日志里记下站方要求的验证方式",
              out.strip().splitlines()[-1][:60] if out.strip() else "(空)")
    finally:
        mteam_login._send_email_code = real_send
        mteam_login._state["code_sends"] = {}
        mteam_login._state["need_code_ts"] = 0.0
        mteam_login._PENDING["sent"] = False
        mteam_login._PENDING["ts"] = 0.0
        reset()

    print("\n" + (f"全部通过（通过 {len(PASSED)}，失败 0）" if not FAILED
                  else f"失败 {len(FAILED)} 项（通过 {len(PASSED)}）"))
    for m in FAILED:
        print("   ✗ " + m)
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
