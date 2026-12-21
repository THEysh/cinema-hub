"""馒头账号保活登录（每天真登录一次，避免长期不活跃被删号）。

## 为什么需要它

馒头的规则是「连续 40 天不活跃删号」。站方判活跃只看**网页登录**
（`memberStatus.lastLogin`），拿 API key 打搜索/资料接口**不算**：

    实测示例（账号 demo_user）：
        memberStatus.lastLogin  = 2026-10-29 22:49:23   ← 真的上次登录
        memberStatus.lastBrowse = 2026-11-12 08:29:19   ← 每天都在动（刷流在搜种）

也就是说：本项目的刷流引擎天天打馒头接口，账号的 lastLogin 却停在 14 天前。
真按「40 天不登录」判，照样会被删号。所以必须有一步「真的把账号登一次」。

## 协议（2026-11-12 逆向前端 bundle + 实测确认）

    POST https://api2.m-team.cc/api/login
    body:     **multipart/form-data**（不是 JSON！）
              username / password / turnstile="" / _timestamp / _sgin
    请求头:   ts=unix 秒、visitorId=访客 ID、version=2.0.0、
              webVersion=2000（版本号去点补 0）、did=设备号、authorization=JWT

★ **体必须是 form 数据**。发 JSON 时站方的 body 解析器读不到 username，
  于是不管密码对不对都回「此帳號不存在」—— 这一条坑了半天（2026-11-12），
  和本项目早前 `genDlToken` 必须 form-urlencoded 是同一个病根。

签名 = `Base64(HMAC_SHA1(f"{METHOD}&{path}&{ms}", secret))`，path **带** `/api`
前缀（`/login` → `/api/login`）。secret 与版本号写死在前端 bundle 里
（`kp.m-team.cc` 的 main.js，模块 72289），站点改版要跟着改 —— 见下面的
`MTEAM_SIGN_SECRET` / `MTEAM_WEB_VERSION`，都能用环境变量覆盖。

响应：
    code=0    成功，JWT 在**响应头** `authorization` 里（不在 body 里）
    code=1001 要两步验证，`data` 是数组，元素 ∈ `otp` / `email` / `tg`。
              `["email"]` 时要先调 `/api/member/sendLoginEmailVerifyCode`
              （body 带 email + username），再去登录时带上 `emailCode`
    code=1002 要邮箱验证（同上）
    其它      code + message 是业务错误（「此帳號不存在」「密碼錯誤」…）

    ★ 实测这个账号的登录**经常要求邮箱验证码**（手机浏览器登录也一样），
      所以「无人值守登录」还需要能读到那个验证码：配了 IMAP 就自动读，
      没配就在卡片上手输 6 位。

## 边界（这个文件只做一件事）

* 只登录，不签到、不搜索、不下载 —— 多余请求只会额外踩站方限流。
* **不存密码、不存 JWT**：落盘的只有上次成功时间、失败原因、设备号 did。
* 一天最多一次（默认本地 03:00 那一班），失败按 10 分钟 → 6 小时退避重试。
* 手动「立即登录」有 60 秒冷却，避免手抖连点把账号送进风控。
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.request
import uuid

import organizer            # 只读用：STATE_DIR

STATE_FILE = os.path.join(organizer.STATE_DIR, "mteam_login.json")

# 前端 bundle 里写死的两样东西（站点改版会变，所以留了环境变量口子）
SIGN_SECRET = (os.environ.get("MTEAM_SIGN_SECRET") or "HLkPcWmycL57mfJt").strip()
WEB_VERSION = (os.environ.get("MTEAM_WEB_VERSION") or "2.0.0").strip()
# webVersion = 版本号去掉点再补个 0：2.0.0 → 2000
WEB_VERSION_NUM = WEB_VERSION.replace(".", "") + "0"

MTEAM_USER = (os.environ.get("MTEAM_USER") or "").strip()
MTEAM_PASS = (os.environ.get("MTEAM_PASS") or "").strip()
# 两步验证的 TOTP 密钥（base32）。账号开了 2FA 才需要填。
MTEAM_TOTP = (os.environ.get("MTEAM_TOTP") or "").strip().replace(" ", "")
# 登录要发邮箱验证码时，验证码寄到哪个邮箱（留空就现场用 API key 读资料拿）
MTEAM_EMAIL = (os.environ.get("MTEAM_EMAIL") or "").strip()
# 设备号：浏览器 F12 里那个 `did` 请求头。留空则由站方在登录成功后下发并记住，
# 下次登录复用同一个 did（换了新 did 大概率又要邮箱验证一次）。
MTEAM_DID = (os.environ.get("MTEAM_DID") or "").strip()

# 读验证码用的邮箱（IMAP）。配了就能全自动；不配则卡片上手输 6 位。
# QQ 邮箱：imap.qq.com:993 + 「授权码」（不是登录密码）。
IMAP_HOST = (os.environ.get("MTEAM_IMAP_HOST") or "").strip()
IMAP_PORT = int(os.environ.get("MTEAM_IMAP_PORT") or "993")
IMAP_USER = (os.environ.get("MTEAM_IMAP_USER") or "").strip()
IMAP_PASS = (os.environ.get("MTEAM_IMAP_PASS") or "").strip()
IMAP_ON = bool(IMAP_HOST and IMAP_USER and IMAP_PASS)
# 每天几点登录（本地时区，容器 TZ=Asia/Shanghai）。0~23。
LOGIN_HOUR = max(0, min(23, int(os.environ.get("MTEAM_LOGIN_HOUR") or "3")))
LOGIN_MIN = max(0, min(59, int(os.environ.get("MTEAM_LOGIN_MIN") or "0")))
# 总开关：填了账号密码就默认开，MTEAM_LOGIN=0 可以关掉。
LOGIN_ON = (os.environ.get("MTEAM_LOGIN") or "1").strip().lower() not in (
    "0", "false", "no", "off")

# 站方限流很凶（连续 8~9 次就开始「請求過於頻繁」），登录请求必须能等。
TIMEOUT = float(os.environ.get("MTEAM_LOGIN_TIMEOUT") or "25")
MANUAL_GAP = float(os.environ.get("MTEAM_LOGIN_GAP") or "60")     # 手动连点冷却
FAIL_BASE = 600.0        # 首次失败等 10 分钟
FAIL_CAP = 6 * 3600.0    # 最长 6 小时
# ★ 连续失败到这么多次就**停到明天**，不再自己重试。
#   密码填错时如果一直按退避重试，一天能打十几次失败登录 —— 那才是真会被风控/锁号
#   的行为。失败是配置问题（人得去改 .env），自动重试救不回来。
FAIL_LIMIT = max(1, int(os.environ.get("MTEAM_LOGIN_FAIL_MAX") or "3"))
# 等用户把验证码填进来期间，别每 60 秒重试一次（每次重试都会再要一封验证码邮件）。
# 2026-11-20 实测：卡在「等验证码」时 3 分钟里连发 2 封邮件、登录尝试每分钟一次。
CODE_WAIT = max(60, int(os.environ.get("MTEAM_CODE_WAIT") or "900"))
# 一天最多主动要几封验证码邮件：站方「发码」有频控，而"等码"这种状态如果
# 每 15 分钟重来一次，一天能发出近百封（2026-11-22 实测一天 6 封、还撞过
# 「请求太频繁」）。到上限就停到明天，用户手动填码不受影响。
CODE_SENDS_MAX = max(1, int(os.environ.get("MTEAM_CODE_SENDS_MAX") or "2"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# ★ 站方 SPA 的 `_APIHOSTS` 是 `api.m-team.cc / api.m-team.io / api2.m-team.cc`，
#   三个入口的能力**不一样**：2026-11-13 起 `api2.m-team.cc` 对本机出口 IP 直接回
#   `403 Forbidden / The region has been denied.`（CDN 地区拦截，不是限流、不是签名错），
#   而另外两个入口同一时刻 200 正常。以前这里只写死 api2，于是每日登录连续 8 次 403。
#   现在三个都试，并且记住「上次成功的那个」放在最前面，正常时只打一个。
_HOSTS = ["api.m-team.cc", "api.m-team.io", "api2.m-team.cc"]
_busy = threading.Lock()
_started = False
_lock = threading.RLock()
_state = {
    "last_ok_ts": 0.0,        # 上次登录成功
    "last_ok_human": "",
    "last_try_ts": 0.0,       # 上次尝试（成功失败都算）
    "last_error": "",
    "fails": 0,               # 连续失败次数（成功后归零）
    "server_last_login": "",  # 站方记的 lastLogin（登录后能读到）
    "did": MTEAM_DID,         # 设备号：第一次登录时站方下发，之后每次都带
    "fail_day": "",           # 最近一次失败的日期（YYYY-mm-dd，按天限流用）
    "need_code_ts": 0.0,      # 最近一次「站方要邮箱验证码」的时间
    "email": MTEAM_EMAIL,     # 验证码寄到哪（站方资料里读到也会存进来）
    "host": "",               # 上次成功的入口域名（下次直接用它）
    "log": [],
}

# 待完成的邮箱验证：站方刚发过码，等 6 位数字回来就能继续。只在内存里放。
_PENDING = {"ts": 0.0, "sent": False}
CODE_TTL = 600.0             # 验证码窗口（站方一般 10 分钟有效）


class LoginError(Exception):
    """带中文话术的登录失败。"""

    def __init__(self, msg, code=0, nofail=False):
        Exception.__init__(self, msg)
        self.msg = msg
        self.code = code
        # nofail = 这不是「账号密码错了」，别计入连续失败（否则会白白触发退避停）
        self.nofail = nofail


def configure(hosts=None):
    """server.py 把自己的馒头主机列表注入进来（主域名 + 备用域名）。

    ★ 注入的是「顺序偏好」，不是「只准用这些」：三个入口的可用性会随站方 CDN 策略
      变化（2026-11-13 api2 对本机出口回 403 地区拦截），漏掉一个就等于哪天突然全灭。
      所以注入后仍把默认的三个补齐。
    """
    global _HOSTS
    hs = [str(h).strip() for h in (hosts or []) if str(h).strip()]
    for h in ["api.m-team.cc", "api.m-team.io", "api2.m-team.cc"]:
        if h not in hs:
            hs.append(h)
    if hs:
        _HOSTS = hs


# ---------------------------------------------------------------- 持久化
def _atomic_json(path, obj):
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(obj, fh, ensure_ascii=False, indent=1)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception as exc:      # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        print(f"[mteam-login] 写状态失败：{type(exc).__name__}: {exc}", flush=True)


def _load():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for k in ("last_ok_ts", "last_try_ts"):
        try:
            _state[k] = float(data.get(k) or 0)
        except (TypeError, ValueError):
            _state[k] = 0.0
    try:
        _state["fails"] = max(0, int(data.get("fails") or 0))
    except (TypeError, ValueError):
        _state["fails"] = 0
    try:
        _state["need_code_ts"] = float(data.get("need_code_ts") or 0)
    except (TypeError, ValueError):
        _state["need_code_ts"] = 0.0
    for k in ("last_ok_human", "last_error", "server_last_login", "did", "fail_day",
              "email", "host"):
        v = data.get(k)
        if isinstance(v, str):
            _state[k] = v
    if MTEAM_DID:                 # .env 里指定了 did 就优先用它
        _state["did"] = MTEAM_DID
    log = data.get("log")
    if isinstance(log, list):
        _state["log"] = [str(x) for x in log][-40:]


def _save():
    with _lock:
        snap = dict(_state)
        snap["log"] = list(_state["log"])[-40:]
    _atomic_json(STATE_FILE, snap)


TOKEN_TTL = float(os.environ.get("MTEAM_TOKEN_TTL") or "21600")   # 6 小时
# ★ 令牌单独存：mteam_login.json 是「多进程共享的状态快照」，任何进程 _save() 都会整份覆盖
#   （实测 2026-11-27：exec 进程刚存进去的 JWT，被定时登录线程的下一次保存抹掉）。
TOKEN_FILE = os.path.join(organizer.STATE_DIR, "mteam_token.json")


def _save_token(token, at=None, username=""):
    if not token:
        return
    _atomic_json(TOKEN_FILE, {"token": token,
                              "token_at": float(at or time.time()),
                              "username": username or ""})


def _load_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return "", 0.0
    if not isinstance(d, dict):
        return "", 0.0
    try:
        return str(d.get("token") or ""), float(d.get("token_at") or 0)
    except (TypeError, ValueError):
        return str(d.get("token") or ""), 0.0


def current_token(max_age=None):
    """拿「最近一次真登录」留下的 JWT（过期就不用）。

    为什么要有它：站方的 `/api/member/profile` 带 JWT 才给账号级统计
    （uploaded / downloaded / bonus / shareRate），带 API key 会 Access Denied。
    本模块每天真登录一次顺手把 JWT 记下来，站方统计交叉验证就用它，
    不必为了看一眼数字再登录一次（登录有频率限制，还会消耗验证码名额）。
    """
    ttl = TOKEN_TTL if max_age is None else float(max_age)
    tok, at = _load_token()
    if not tok or not at:
        return ""
    if ttl > 0 and (time.time() - at) > ttl:
        return ""
    return tok


def _log(msg):
    line = "%s %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
    with _lock:
        _state["log"].append(line)
        if len(_state["log"]) > 40:
            del _state["log"][:len(_state["log"]) - 40]
    print("[mteam-login] " + msg, flush=True)


# ---------------------------------------------------------------- 签名与请求
def _sign(method, path, ms):
    """Base64(HMAC_SHA1("METHOD&path&毫秒", secret))，path 带 /api 前缀。"""
    msg = ("%s&%s&%d" % (method.upper(), path, ms)).encode()
    return base64.b64encode(
        hmac.new(SIGN_SECRET.encode(), msg, hashlib.sha1).digest()).decode()


def _headers(token="", ctype="application/json"):
    hdrs = {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": ctype,
        "Origin": "https://kp.m-team.cc",
        "Referer": "https://kp.m-team.cc/",
        "ts": str(int(time.time())),
        "visitorId": "",
        "version": WEB_VERSION,
        "webVersion": WEB_VERSION_NUM,
    }
    # 空值不要发：多一个空 authorization 头，站方可能直接判「未登录」而不是「没带令牌」
    if token:
        hdrs["authorization"] = token
    did = _state.get("did") or ""
    if did:
        hdrs["did"] = did
    return hdrs


def _hget(headers, name):
    """响应头不区分大小写，`HTTPMessage` 其实支持，但 dict 不一定。"""
    try:
        v = headers.get(name)
    except Exception:      # noqa: BLE001
        v = None
    if v:
        return v
    low = name.lower()
    for k, val in (headers.items() if hasattr(headers, "items") else []):
        if str(k).lower() == low:
            return val
    return ""


def _signed(payload, path):
    """给 body 补上 `_timestamp`（毫秒）和 `_sgin`。签名绑定「方法 + 路径 + 毫秒」。"""
    body = dict(payload or {})
    body["_timestamp"] = int(time.time() * 1000)
    body["_sgin"] = _sign("POST", path, body["_timestamp"])
    return body


def _multipart(fields, boundary=None):
    """拼 multipart/form-data 体（标准库没有现成的，手搓 20 行比引依赖划算）。"""
    b = boundary or ("----WebKitFormBoundary" + uuid.uuid4().hex[:16])
    out = []
    for k, v in fields:
        out.append("--" + b)
        out.append('Content-Disposition: form-data; name="%s"' % k)
        out.append("")
        out.append("" if v is None else str(v))
    out.append("--" + b + "--")
    out.append("")
    return "\r\n".join(out).encode("utf-8"), "multipart/form-data; boundary=" + b


def _host_list():
    """要试的入口：上次成功的排最前，其余按 _HOSTS 顺序。"""
    good = str(_state.get("host") or "").strip()
    out = []
    if good:
        out.append(good)
    for h in _HOSTS:
        if h not in out:
            out.append(h)
    return out


def _host_error(host, exc):
    """把「这个入口为什么不能用」翻成人话，并判断值不值得换下一个入口。

    返回 (说明, 是否换下一个)。★ 只有**入口级**故障才换：地区拦截（403）、
    5xx、连不上、回的不是 JSON。业务错误（code!=0）是站方给的结论，换了也一样。
    """
    if isinstance(exc, urllib.error.HTTPError):
        try:
            raw = exc.read()[:2000] or b""
        except Exception:      # noqa: BLE001
            raw = b""
        text = raw.decode("utf-8", "replace")
        low = text.lower()
        if exc.code == 403 and ("region has been denied" in low
                                or "the region" in low):
            return ("%s 把本机出口的地区拒了（403 The region has been denied）" % host,
                    True)
        if exc.code == 403:
            return ("%s 返回 403（多半被判风控）" % host, True)
        if exc.code >= 500:
            return ("%s 返回 HTTP %s" % (host, exc.code), True)
        # 404/405/429 这类：接口层问题，换入口通常也一样，但也不值得直接判死
        return ("%s 返回 HTTP %s" % (host, exc.code), exc.code != 429)
    if isinstance(exc, (urllib.error.URLError, OSError)):
        reason = getattr(exc, "reason", exc)
        return ("连不上 %s（%s）" % (host, reason), True)
    return (str(exc), False)


_NO_PERSIST = threading.local()


def _post(path, payload=None, token="", timeout=None, extra=None):
    """POST 到一个 /api 路径，返回 (响应头, JSON dict)。

    ★ body 用 **multipart/form-data**：站方的 body 解析器只认 form 数据，
      发 JSON 会把 username/password 读成空 → 一律回「此帳號不存在」。
      这是 2026-11-12 拿浏览器真实请求对齐后才定位到的（前端也是 form-data）。

    ★ 入口要挨个试（2026-11-17）：`api2.m-team.cc` 对本机出口回过
      `403 The region has been denied`，而 `api.m-team.cc` / `api.m-team.io`
      同时正常。写死一个入口时，每日登录会连续 403 失败到自动暂停。
      成功一次就把这个入口记进状态，下次直接用它（正常时只打一个请求）。
    """
    ctx = None
    try:
        from pt_sites.http_client import create_tls_context
        ctx = create_tls_context()
    except Exception:          # noqa: BLE001
        ctx = None
    body, ctype = _multipart(_signed(payload, path).items())
    tried = []
    for host in _host_list():
        url = "https://" + host + path
        hdrs = _headers(token, ctype)
        if extra:
            hdrs.update(extra)
        req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or TIMEOUT, context=ctx) as resp:
                raw = resp.read(65536)
                head = resp.headers
                try:
                    data = json.loads(raw.decode("utf-8", "replace") or "{}")
                except ValueError:
                    tried.append("%s 回的不是 JSON（可能被代理/Cloudflare 拦了）" % host)
                    continue
                if not isinstance(data, dict):
                    tried.append("%s 回的格式看不懂（%s）"
                                 % (host, type(data).__name__))
                    continue
                if not getattr(_NO_PERSIST, "active", False):
                    did = _hget(head, "did")
                    if did:
                        _state["did"] = did
                    if _state.get("host") != host:
                        _state["host"] = host
                        _save()
                return head, data
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
            why, again = _host_error(host, exc)
            tried.append(why)
            if not again:
                break
            continue
    # nofail：入口不通是「网络/出口地区」的问题，不是账号密码错了。
    # 计入连续失败会让卡片显示「改好账号密码后点立即登录」——那是误导，
    # 而且失败到上限会把自动重试停掉，明明换个入口就好了。
    if len(tried) == 1:
        raise LoginError(tried[0] + "，稍后再试", nofail=True)
    raise LoginError("馒头所有入口都不通（%s）" % "；".join(tried), nofail=True)


def _profile(token="", extra=None):
    """读账号资料。带 JWT 时校验的是登录态，带 API key 时是只读资料。"""
    hdrs, data = _post("/api/member/profile", {}, token=token, extra=extra)
    if int(data.get("code") or 0) != 0:
        raise LoginError(str(data.get("message") or "读资料失败"))
    prof = data.get("data")
    return prof if isinstance(prof, dict) else {}


# ---------------------------------------------------------------- 邮箱验证码
def _mask(addr):
    """user123456@example.com → use***@example.com（页面上能看清是哪个邮箱，又不全暴露）。"""
    a = str(addr or "")
    if "@" not in a:
        return a or "（未知邮箱）"
    name, _, dom = a.partition("@")
    return (name[:3] + "***@" + dom) if len(name) > 3 else (name[:1] + "***@" + dom)


def _email_of_quiet():
    """不发请求的邮箱推断：.env → 状态里存的 → 空。"""
    if MTEAM_EMAIL:
        return MTEAM_EMAIL
    with _lock:
        return str(_state.get("email") or "")


def _email_of():
    """验证码该发到哪：.env → 状态 → 用 API key 读一次站方资料。"""
    e = _email_of_quiet()
    if e:
        return e
    key = (os.environ.get("MTEAM_API_KEY") or "").strip()
    if not key:
        return ""
    try:
        prof = _profile(extra={"x-api-key": key})
    except LoginError:
        return ""
    e = str(prof.get("email") or "")
    if e:
        with _lock:
            _state["email"] = e
    return e


def _code_sends_today():
    """今天已经主动要过几封验证码邮件。"""
    d = _state.get("code_sends") or {}
    if not isinstance(d, dict) or d.get("day") != time.strftime("%Y-%m-%d"):
        return 0
    try:
        return max(0, int(d.get("n") or 0))
    except (TypeError, ValueError):
        return 0


def _code_sends_exhausted():
    """今天的「主动要码」配额用完了没有。"""
    return _code_sends_today() >= CODE_SENDS_MAX


def _send_email_code():
    """让站方把 6 位验证码发到邮箱（和浏览器点「发送验证码」是同一个接口）。"""
    email = _email_of()
    if not email:
        raise LoginError("馒头要邮箱验证码，但不知道发到哪个邮箱："
                         "请在 .env 里填 MTEAM_EMAIL")
    hdrs, data = _post("/api/member/sendLoginEmailVerifyCode",
                       {"email": email, "username": MTEAM_USER})
    code = int(data.get("code") or 0)
    if code != 0:
        raise LoginError("请馒头发验证码失败：%s" % _friendly(data.get("message")),
                         code=code, nofail=True)
    now = time.time()
    with _lock:
        _state["email"] = email
        _state["need_code_ts"] = now
    _PENDING["ts"] = now
    _PENDING["sent"] = True
    n = _code_sends_today() + 1
    _state["code_sends"] = {"day": time.strftime("%Y-%m-%d"), "n": n}
    _save()
    _log("馒头已把验证码发到 %s（今天第 %d/%d 封）" % (_mask(email), n, CODE_SENDS_MAX))
    return email


def _code_from_text(text):
    """从邮件正文里抠 6 位验证码：先找关键字后面的，再退回全文最后一个。"""
    t = str(text or "")
    for kw in ("驗證碼", "验证码", "認證碼", "安全碼", "verification code", "code"):
        for m in re.finditer(kw, t, re.I):
            hit = re.search(r"(?<!\d)(\d{6})(?!\d)", t[m.end():m.end() + 160])
            if hit:
                return hit.group(1)
    hits = re.findall(r"(?<!\d)(\d{6})(?!\d)", t)
    return hits[-1] if hits else ""


def _imap_code(since_ts=0.0, scan=12):
    """读邮箱里最新的一封「含 6 位码」的邮件（IMAP + 授权码）。读不到返回 ""。"""
    if not IMAP_ON:
        return ""
    import email as _emailmod          # 只在真用时导入，容器里不配 IMAP 就不碰
    import imaplib
    since = time.strftime("%d-%b-%Y", time.localtime(min(since_ts or time.time(),
                                                        time.time()) - 86400))
    box = None
    try:
        box = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=20)
        box.login(IMAP_USER, IMAP_PASS)
        box.select("INBOX", readonly=True)
        typ, data = box.search(None, 'SINCE', since)
        ids = (data[0] or b"").split() if typ == "OK" else []
        for num in reversed(ids[-scan:]):
            typ, msg = box.fetch(num, "(RFC822)")
            if typ != "OK" or not msg or not msg[0]:
                continue
            raw = msg[0][1] if isinstance(msg[0], tuple) else b""
            parsed = _emailmod.message_from_bytes(raw)
            # 过滤发件人/主题与时间，防止抓到银行/快递等无关邮件或旧验证码
            from_hdr = str(parsed.get("From") or "").lower()
            subj_hdr = ""
            try:
                from email.header import decode_header
                parts = []
                for seg, enc in decode_header(parsed.get("Subject") or ""):
                    if isinstance(seg, bytes):
                        parts.append(seg.decode(enc or "utf-8", "replace"))
                    else:
                        parts.append(str(seg))
                subj_hdr = "".join(parts).lower()
            except Exception:      # noqa: BLE001
                subj_hdr = str(parsed.get("Subject") or "").lower()
            hdr_comb = f"{from_hdr} {subj_hdr}"
            if not any(k in hdr_comb for k in ("m-team", "mteam", "饅頭", "馒头", "kp.m-team")):
                continue
            if since_ts and parsed.get("Date"):
                try:
                    from email.utils import parsedate_to_datetime
                    dt_mail = parsedate_to_datetime(parsed.get("Date"))
                    if dt_mail is not None and dt_mail.timestamp() < float(since_ts) - 120.0:
                        continue
                except Exception:  # noqa: BLE001
                    pass
            body = []
            if parsed.is_multipart():
                for part in parsed.walk():
                    if part.get_content_maintype() == "text":
                        try:
                            body.append(part.get_payload(decode=True).decode(
                                part.get_content_charset() or "utf-8", "replace"))
                        except (AttributeError, UnicodeDecodeError):
                            continue
            else:
                try:
                    body.append(parsed.get_payload(decode=True).decode(
                        parsed.get_content_charset() or "utf-8", "replace"))
                except (AttributeError, UnicodeDecodeError):
                    body.append(str(parsed.get_payload()))
            got = _code_from_text("\n".join(body))
            if got:
                return got
    except Exception as exc:       # noqa: BLE001 —— 读不到就是读不到，不能拖垮登录
        _log("读邮箱失败：%s: %s" % (type(exc).__name__, exc))
    finally:
        try:
            if box is not None:
                box.logout()
        except Exception:          # noqa: BLE001
            pass
    return ""


def _take_email_code():
    """要邮箱验证时的完整动作：发码 → 尽量自动读回来。读不到返回 ""。"""
    now = time.time()
    # 站方「发验证码」也有频控：一分钟内重复要就是「請求過於頻繁」。
    # 进程重启后 _PENDING 是空的，所以这里还要看落盘的 need_code_ts。
    recent = max(float(_PENDING.get("ts") or 0),
                 float(_state.get("need_code_ts") or 0))
    if not _PENDING.get("sent") or now - float(_PENDING.get("ts") or 0) > CODE_TTL:
        if _code_sends_exhausted():
            _log("今天已经主动要过 %d 次验证码了，不再发新的："
                 "要么在卡片里手填，要么等明天" % CODE_SENDS_MAX)
            return ""
        if now - recent >= 60:
            _send_email_code()
        else:
            _PENDING["ts"] = recent
            _PENDING["sent"] = True
    if not IMAP_ON:
        return ""
    for i in range(3):
        got = _imap_code(since_ts=_PENDING.get("ts") or now)
        if got:
            _PENDING["sent"] = False
            _log("已从邮箱读到验证码 %s，继续登录" % got)
            return got
        if i < 2:
            time.sleep(4)          # 邮件到得比接口慢几秒，给它两轮机会
    return ""


# ---------------------------------------------------------------- 两步验证
def _totp(secret, ts=None, step=30, digits=6):
    """RFC 6238（SHA1）6 位验证码。secret 是 base32（大小写/空格都不计较）。"""
    s = (secret or "").strip().replace(" ", "").replace("-", "").upper()
    if not s:
        return ""
    pad = (-len(s)) % 8
    key = base64.b32decode(s + "=" * pad, casefold=True)
    counter = int((time.time() if ts is None else ts) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    num = struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF
    return ("%0" + str(digits) + "d") % (num % (10 ** digits))


# ---------------------------------------------------------------- 登录
def _friendly(msg):
    """把站方话术翻译成「下一步该干什么」。"""
    m = str(msg or "")
    if "不存在" in m:
        return ("馒头说「此帳號不存在」：请核对 .env 里的 MTEAM_USER —— "
                "这里要填**登录用的用户名**（不是站点昵称，也不是邮箱除非你平时就用邮箱登录）")
    if "密碼" in m or "密码" in m:
        return "馒头说密码不对：请更新 .env 里的 MTEAM_PASS 后重启 finder"
    if "頻繁" in m or "频繁" in m:
        return "馒头说请求太频繁：等几分钟让它自己的窗口过去，别连着点"
    if "封" in m:
        return "馒头提示账号被封：%s" % m
    return m or "登录失败（馒头没给原因）"


def login(reason="manual", email_code=""):
    """真的登一次。返回 {"ok": bool, "msg": str, "code": int}。

    串行化（同一时刻只允许一次），避免定时任务和手动点击撞在一起。
    """
    if not _busy.acquire(False):
        return {"ok": False, "msg": "上一次登录还没结束，等几秒再看", "code": -2}
    try:
        return _login_inner(reason, email_code)
    finally:
        _busy.release()


def _login_inner(reason, email_code=""):
    if not MTEAM_USER or not MTEAM_PASS:
        return {"ok": False, "code": -1, "msg":
                "还没配置馒头账号密码：请在 .env 里填 MTEAM_USER / MTEAM_PASS，"
                "然后 docker compose up -d --no-deps finder"}
    now = time.time()
    with _lock:
        gap = now - float(_state["last_try_ts"] or 0)
    if reason != "daily" and not email_code and gap < MANUAL_GAP:
        # 带验证码回来提交算「同一次登录的下半场」，不该被 60 秒冷却拦住
        return {"ok": False, "code": -3, "msg":
                "刚试过了，%d 秒后再来（连点容易触发站方风控）"
                % max(1, int(MANUAL_GAP - gap))}
    with _lock:
        _state["last_try_ts"] = now
    _log("开始登录（%s）" % ("每日定时" if reason == "daily" else "手动"))
    payload = {"username": MTEAM_USER, "password": MTEAM_PASS, "turnstile": ""}
    if email_code:                       # 页面上手输的那 6 位，直接用
        payload["emailCode"] = email_code
    try:
        hdrs, data = {}, {}
        for _round in range(3):          # 最多三轮：原样 → 带 otp/emailCode 重发
            hdrs, data = _post("/api/login", payload)
            code = int(data.get("code") or 0)
            if code == 0:
                break
            types = data.get("data") or []
            if isinstance(types, str):
                types = [types]
            types = [str(x) for x in types]
            _log("站点要求验证方式：%s" % ("/".join(types) or "未知"))
            if code == 1001 and "otp" in types:
                if not MTEAM_TOTP:
                    raise LoginError(
                        "馒头要求两步验证（验证器 6 位码）：请在 .env 里填 MTEAM_TOTP "
                        "（验证器里那串 base32 密钥，不是 6 位数字）", code=code)
                payload["otpCode"] = _totp(MTEAM_TOTP)
                if not payload["otpCode"]:
                    raise LoginError("MTEAM_TOTP 解不出验证码，检查密钥是否填对", code=code)
                _log("带验证器验证码重试")
                continue
            # 邮箱验证（1001 的 email 或 1002）：站方发码 → 能读邮箱就自动填
            if code in (1001, 1002):
                got = email_code if not payload.get("emailCode") else payload["emailCode"]
                if not got:
                    got = _take_email_code()
                if not got:
                    # 不算失败：账号密码是对的，只差「人把邮件里的码填进来」
                    with _lock:
                        _state["last_try_ts"] = 0.0     # 放开 60 秒冷却，方便马上提交
                        # 记牢「这一封已经发出去了」：下一次尝试（或在别的入口）
                        # 在 CODE_TTL 内不该再要一封。
                        _state["need_code_ts"] = float(_state.get("need_code_ts") or time.time())
                        _PENDING["ts"] = _state["need_code_ts"]
                        _PENDING["sent"] = True
                        # 上一条错误（比如旧入口的 403）不该挂在这张卡上：现在
                        # 卡在「等验证码」，页面上写个旧错会把人带偏
                        _state["last_error"] = ""
                    _save()
                    mail = _mask(_email_of_quiet())
                    return {"ok": False, "code": 1001, "need_code": True,
                            "email": mail,
                            "msg": ("馒头要邮箱验证码（已发到 %s）："
                                    "请在这张卡里输入 6 位数字" % mail)}
                payload["emailCode"] = got
                _log("带邮箱验证码重试")
                continue
            raise LoginError(_friendly(data.get("message")), code=code)
        else:
            raise LoginError("馒头反复要求验证（otp/邮箱），先到浏览器里登录一次再回来",
                             code=1001)
        token = _hget(hdrs, "authorization")
        # 校验：拿 JWT 读一次资料，用户名对得上才算真登录（SPA 也是这么确认的）
        who = ""
        server_last = ""
        prof_email = ""
        try:
            prof = _profile(token)
            who = str(prof.get("username") or "")
            prof_email = str(prof.get("email") or "")
            ms = prof.get("memberStatus")
            if isinstance(ms, dict):
                server_last = str(ms.get("lastLogin") or "")
        except LoginError as exc:
            # 登录本身成功了，只是读资料没成功（限流/网络），不当失败
            _log("登录成功，但读资料失败：%s" % exc.msg)
        if who and who.lower() != MTEAM_USER.lower():
            _log("★ 登录到的账号是 %s，和 .env 里的 MTEAM_USER 不一致，请核对" % who)
        ok_ts = time.time()
        with _lock:
            _state["last_ok_ts"] = ok_ts
            _state["last_ok_human"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                                    time.localtime(ok_ts))
            _state["last_error"] = ""
            _state["fails"] = 0
            if server_last:
                _state["server_last_login"] = server_last
            if prof_email:
                _state["email"] = prof_email
            _state["need_code_ts"] = 0.0
        _PENDING["sent"] = False
        _PENDING["ts"] = 0.0
        if token:
            try:
                _save_token(token, ok_ts, who)
            except Exception as exc:            # noqa: BLE001 —— 存令牌失败不该算登录失败
                print("[mteam-login] 存令牌失败：%s: %s" % (type(exc).__name__, exc), flush=True)
        _save()
        _log("登录成功%s" % ("（账号 %s）" % who if who else ""))
        return {"ok": True, "code": 0, "user": who or MTEAM_USER,
                "msg": "登录成功%s" % ("，站方记录的上次登录：" + server_last
                                      if server_last else "")}
    except LoginError as exc:
        with _lock:
            if not getattr(exc, "nofail", False):
                _state["fails"] = int(_state["fails"] or 0) + 1
                _state["fail_day"] = time.strftime("%Y-%m-%d")
            _state["last_error"] = exc.msg
        _save()
        _log("登录失败：%s" % exc.msg)
        return {"ok": False, "code": exc.code, "msg": exc.msg}
    except Exception as exc:      # noqa: BLE001 —— 定时线程不能死
        msg = "登录异常：%s: %s" % (type(exc).__name__, exc)
        with _lock:
            _state["fails"] = int(_state["fails"] or 0) + 1
            _state["last_error"] = msg
            _state["fail_day"] = time.strftime("%Y-%m-%d")
        _save()
        _log(msg)
        return {"ok": False, "code": -9, "msg": msg}


def test_login(username, password, totp="", hosts=None):
    """用给定（或草稿）凭据实测一次馒头账号保活登录（含 2FA/TOTP 校验，不落盘密码）。"""
    u = str(username or "").strip()
    p = str(password or "").strip()
    t_secret = str(totp or "").strip().replace(" ", "").replace("-", "")
    if not u or not p:
        return {"ok": False, "error": "请先填写馒头登录用户名和密码"}
    # 若填了二级验证密钥，先在本地校验 Base32 格式，避免误填 6 位数字白耗一次登录请求
    if t_secret:
        if re.fullmatch(r"\d{6}", t_secret):
            return {
                "ok": False,
                "error": "二级验证密钥不能填 6 位动态数字，请填验证器绑定时的 Base32 密钥（字母+数字串）",
            }
        try:
            if not _totp(t_secret):
                raise ValueError("empty")
        except Exception:        # noqa: BLE001
            return {
                "ok": False,
                "error": "二级验证密钥（2FA/TOTP）Base32 格式无效，请检查是否多拷了空格或特殊字符",
            }
    if not _busy.acquire(False):
        return {"ok": False, "error": "上一次保活登录正在进行中，请稍等几秒再测"}
    t0 = time.time()
    old_hosts = list(_HOSTS)
    _NO_PERSIST.active = True
    try:
        if hosts:
            configure(hosts)
        payload = {"username": u, "password": p, "turnstile": ""}
        used_totp = False
        hdrs, data = {}, {}
        for _round in range(2):
            hdrs, data = _post("/api/login", payload)
            code = int(data.get("code") or 0)
            if code == 0:
                break
            types = data.get("data") or []
            if isinstance(types, str):
                types = [types]
            types = [str(x) for x in types]
            if code == 1001 and "otp" in types:
                if not t_secret:
                    return {
                        "ok": False,
                        "error": "账号密码正确，但馒头要求两步验证（2FA）：请在下方填入「动态验证码二级验证密钥（Base32）」后再测",
                        "latency_ms": int((time.time() - t0) * 1000),
                    }
                if used_totp:
                    return {
                        "ok": False,
                        "error": "账号密码正确，但二级验证（2FA/TOTP）未通过：请核对 Base32 密钥或检查容器系统时间",
                        "latency_ms": int((time.time() - t0) * 1000),
                    }
                payload["otpCode"] = _totp(t_secret)
                used_totp = True
                continue
            if code in (1001, 1002):
                return {
                    "ok": False,
                    "need_code": True,
                    "error": "账号密码已验证通过，但馒头要求「邮箱验证码」完成新设备授权：请先保存设置，再到刷流中心「馒头防删号保活」卡片点「立即保活登录」并填入 6 位邮箱验证码",
                    "latency_ms": int((time.time() - t0) * 1000),
                }
            return {
                "ok": False,
                "error": _friendly(data.get("message")),
                "latency_ms": int((time.time() - t0) * 1000),
            }
        else:
            return {
                "ok": False,
                "error": "馒头反复要求验证（OTP/邮箱），请先在浏览器登录一次后再试",
                "latency_ms": int((time.time() - t0) * 1000),
            }

        token = _hget(hdrs, "authorization")
        who = u
        server_last = ""
        if token:
            try:
                prof = _profile(token)
                who = str(prof.get("username") or u)
                ms_obj = prof.get("memberStatus")
                if isinstance(ms_obj, dict):
                    server_last = str(ms_obj.get("lastLogin") or "")
            except Exception:    # noqa: BLE001
                pass
            # 若测试账号与当前已配账号一致，顺手保存最新 JWT 与保活时间，避免重复登录
            if MTEAM_USER and u.lower() == MTEAM_USER.lower():
                ok_ts = time.time()
                with _lock:
                    _state["last_ok_ts"] = ok_ts
                    _state["last_ok_human"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ok_ts))
                    _state["last_error"] = ""
                    _state["fails"] = 0
                    if server_last:
                        _state["server_last_login"] = server_last
                try:
                    _save_token(token, ok_ts, who)
                    _save()
                except Exception:  # noqa: BLE001
                    pass
        ms = int((time.time() - t0) * 1000)
        parts = [f"馒头登录测试通过！账号 {who}"]
        if used_totp:
            parts.append("2FA 动态验证已通过")
        if server_last:
            parts.append(f"最近登录 {server_last}")
        return {
            "ok": True,
            "username": who,
            "used_totp": used_totp,
            "server_last_login": server_last,
            "latency_ms": ms,
            "message": "（".join([parts[0], "，".join(parts[1:]) + f"，{ms}ms）"]) if len(parts) > 1 else f"{parts[0]}（{ms}ms）",
        }
    except LoginError as exc:
        return {"ok": False, "error": exc.msg, "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as exc:      # noqa: BLE001
        return {"ok": False, "error": f"登录测试异常：{type(exc).__name__}: {exc}", "latency_ms": int((time.time() - t0) * 1000)}
    finally:
        _NO_PERSIST.active = False
        _HOSTS[:] = old_hosts
        _busy.release()


def start_login(reason="manual", email_code=""):
    """后台线程登录，立刻返回。

    页面按钮不能占着请求等 25 秒（馒头慢的时候 25 秒都算短的，还要算上重试），
    所以这里只负责「点火」，结果是状态卡片下一次轮询刷出来的。
    """
    if not MTEAM_USER or not MTEAM_PASS:
        return {"ok": False, "code": -1, "msg":
                "还没配置馒头账号密码：请在 .env 里填 MTEAM_USER / MTEAM_PASS，"
                "然后 docker compose up -d --no-deps finder"}
    if _busy.locked():
        return {"ok": False, "code": -2, "msg": "上一次登录还没结束，等几秒再看"}
    if time.time() - float(_state["last_try_ts"] or 0) < MANUAL_GAP:
        return {"ok": False, "code": -3, "msg":
                "刚试过了，%d 秒后再来（连点容易触发站方风控）"
                % max(1, int(MANUAL_GAP - (time.time() - _state["last_try_ts"])))}
    threading.Thread(target=login, kwargs={"reason": reason,
                                           "email_code": email_code},
                     daemon=True).start()
    return {"ok": True, "started": True, "msg": "已开始登录，几秒后看下面的结果"}


# ---------------------------------------------------------------- 排班
def _slot_ts(now=None):
    """今天这一班（本地 LOGIN_HOUR:LOGIN_MIN）的时间戳；已过就取明天。"""
    now = time.time() if now is None else now
    lt = time.localtime(now)
    slot = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                        LOGIN_HOUR, LOGIN_MIN, 0, 0, 0, -1))
    if slot <= now:
        slot += 86400
    return slot


def code_sends_exhausted_flag():
    """_due_ts 用：今天「主动要码」配额用完了。"""
    return _code_sends_exhausted()


def _due_ts(now=None):
    """下一次该动手的时间点：今天这班过了还没登录 → 现在；否则下一班。"""
    now = time.time() if now is None else now
    lt = time.localtime(now)
    slot = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                        LOGIN_HOUR, LOGIN_MIN, 0, 0, 0, -1))   # 今天这一班
    if _state["last_ok_ts"] >= slot:
        return _slot_ts(now)                    # 今天已经登过 → 明天
    # ★ 「等验证码」也是一种在途状态：这时候每分钟再登一次只会重复发邮件
    #   （站方也未必受得了）。等 CODE_WAIT 之后再说，用户手动填码不受影响
    #   （`submit_code()` 走的是另一条路，不看这个门）。
    nc = float(_state.get("need_code_ts") or 0)
    if nc and now - nc < CODE_WAIT:
        return max(slot, nc + CODE_WAIT)
    if nc and code_sends_exhausted_flag():
        # 今天该发的码都发完了、用户也没手填：别每 15 分钟再空转一次，
        # 直接排到明天这一班（手填走 submit_code，不看这里）。
        return _slot_ts(now)
    if int(_state["fails"] or 0) >= FAIL_LIMIT:
        # 已经停了自动重试。每天只放一次机会：既给「网络抖动 / 站方临时故障」
        # 留活路，也让「密码填错」最多一天一个失败请求（宁可少，不能打成风控）。
        if _state.get("fail_day") == time.strftime("%Y-%m-%d", lt):
            return _slot_ts(now)                # 今天试过了 → 明天
        return max(slot, now)                   # 今天还没试 → 现在就试
    if _state["fails"] and _state["last_try_ts"]:
        back = min(FAIL_CAP, FAIL_BASE * (2 ** (int(_state["fails"]) - 1)))
        return min(max(slot, _state["last_try_ts"] + back), _slot_ts(now))
    return slot


def _enabled():
    return bool(LOGIN_ON and MTEAM_USER and MTEAM_PASS)


def start():
    """启动每日登录线程。没配账号就什么都不做（返回 False）。"""
    global _started
    if _started:
        return False
    if not _enabled():
        return False
    _load()
    _started = True
    threading.Thread(target=_loop, name="mteam-login", daemon=True).start()
    return True


def _loop():
    time.sleep(30)           # 让 organizer / 刷流先就绪，别抢启动期的网络
    while True:
        try:
            now = time.time()
            if _enabled() and now >= _due_ts(now) and now - _state["last_try_ts"] >= 60:
                login(reason="daily")
        except Exception as exc:      # noqa: BLE001 —— 线程不能死
            print("[mteam-login] 循环异常：%s: %s" % (type(exc).__name__, exc),
                  flush=True)
        time.sleep(60)


# ---------------------------------------------------------------- 对外视图
def status():
    """页面卡片用。不含密码、不含令牌。"""
    now = time.time()
    due = _due_ts(now)
    last_ok = float(_state["last_ok_ts"] or 0)
    return {
        "enabled": _enabled(),
        "auto_on": bool(LOGIN_ON),
        "configured": bool(MTEAM_USER and MTEAM_PASS),
        "user": MTEAM_USER,
        "totp": bool(MTEAM_TOTP),
        "code_sends": _code_sends_today(),
        "code_sends_max": CODE_SENDS_MAX,
        "hour": LOGIN_HOUR,
        "minute": LOGIN_MIN,
        "last_ok_ts": int(last_ok),
        "last_ok": _state["last_ok_human"],
        "last_ok_age_h": round((now - last_ok) / 3600.0, 1) if last_ok else 0,
        "last_try_ts": int(float(_state["last_try_ts"] or 0)),
        "last_error": _state["last_error"],
        "fails": int(_state["fails"] or 0),
        "server_last_login": _state["server_last_login"],
        "next_ts": int(due),
        "next_in": max(0, int(due - now)),
        "next": time.strftime("%m-%d %H:%M", time.localtime(due)),
        # due = 现在就该登（今天这班已经过了，但还没登成功）
        "due": due <= now + 1,
        # auto_paused = 连续失败到上限，自动重试已经停下等人来修
        "auto_paused": int(_state["fails"] or 0) >= FAIL_LIMIT,
        "fail_limit": FAIL_LIMIT,
        # 站方要邮箱验证码、且还没输进来（页面据此显示输入框）
        "need_code": bool(_PENDING.get("sent")
                          and now - float(_PENDING.get("ts") or 0) <= CODE_TTL),
        "code_left": max(0, int(CODE_TTL - (now - float(_PENDING.get("ts") or 0))))
                     if _PENDING.get("sent") else 0,
        "email": _mask(_email_of_quiet()),
        "host": _state.get("host") or "",
        "imap": IMAP_ON,
        "busy": _busy.locked(),
        "running": _started,
        "log": list(_state["log"][-8:]),
    }


def submit_code(code):
    """页面上手输 6 位邮箱验证码后继续登录（后台线程，立刻返回）。"""
    c = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(c) != 6:
        return {"ok": False, "code": -4, "msg": "验证码是 6 位数字，你填的是「%s」"
                % str(code or "")[:20]}
    if _busy.locked():
        return {"ok": False, "code": -2, "msg": "上一次登录还没结束，等几秒"}
    if not MTEAM_USER or not MTEAM_PASS:
        return {"ok": False, "code": -1, "msg": "还没配置馒头账号密码（.env）"}
    threading.Thread(target=login, kwargs={"reason": "code", "email_code": c},
                     daemon=True).start()
    return {"ok": True, "started": True, "msg": "已提交验证码，几秒后看结果"}


def load_state():
    """server.py 启动时显式加载一次（status() 不读盘）。"""
    _load()


if __name__ == "__main__":
    import sys
    if "--status" in sys.argv:
        load_state()
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    else:
        load_state()
        res = login(reason="cli")
        print(json.dumps(res, ensure_ascii=False, indent=1))
        st = status()
        print("上次成功：%s　下次：%s" % (st["last_ok"] or "从未", st["next"]))
