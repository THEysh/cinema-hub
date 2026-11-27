# -*- coding: utf-8 -*-
"""下载出错时「继续」：自动 + 手动两条路。

为什么要有这个模块
------------------
qB 里偶尔会有种子掉进 `error`（tracker 抽风、磁盘瞬时读错、临时 4xx、校验没通过…），
表现是「下载停在那儿不动」。qB 自己的做法是让用户点「继续」或「强制继续」——
本模块就是替你把这一下点掉，并且**只在这件事上有权力**：

  · 只认 `error` 这一个状态。`missingFiles`（文件被删/被挪）不是「继续」能解决的，
    一律只列出来，提示你去点「重下」或「三项删除」；
  · 不碰刷流种（`tag=brush`）：它们的暂停/恢复由 `brush.py` 排班，两处一起动会打架；
  · 不碰你自己暂停的（`pausedDL` / `stoppedDL` / `pausedUP` / `stoppedUP`）——
    「暂停」是你的意图，不是故障；
  · 不删任何东西、不 recheck（recheck 会把进度归零，那是「重下」按钮的事）。

退避与止损
----------
同一颗种子连续继续不成功，间隔按 60s → 5m → 15m → 1h 拉长；第
`AUTO_RESUME_FORCE_FROM`（默认 2）次起改用「强制继续」（`setForceStart` + 开始，
绕开队列与限速）；到 `AUTO_RESUME_MAX`（默认 4）次还没恢复就**停手 6 小时**
（`AUTO_RESUME_PARK_SEC`），并在界面上写清「连续 N 次没恢复，先别管它了」。

只做「继续」这件事，就别在这里长别的本事。
"""
import os
import threading
import time
from collections import deque

# ---------------------------------------------------------------- 配置
ON = (os.environ.get("AUTO_RESUME") or "1").strip().lower() not in ("0", "false", "no", "off")
EVERY = max(20, int(os.environ.get("AUTO_RESUME_SEC") or "60"))
MAX_TRIES = max(1, int(os.environ.get("AUTO_RESUME_MAX") or "4"))
FORCE_FROM = max(1, int(os.environ.get("AUTO_RESUME_FORCE_FROM") or "2"))
PARK_SEC = max(600, int(os.environ.get("AUTO_RESUME_PARK_SEC") or str(6 * 3600)))
PER_TICK = max(1, int(os.environ.get("AUTO_RESUME_PER_TICK") or "5"))
BACKOFF = (60, 300, 900, 3600)

ERR_STATE = "error"            # 自动「继续」只处理这一个
NEED_HUMAN = ("missingFiles",)  # 只列出来，叫人决定
SKIP_TAGS = ("brush",)         # 刷流种归 brush.py 管

_QB = [None]
_LOCK = threading.Lock()
_MEM = {}            # hash -> {"tries", "next", "parked", "why", "name", "last_at"}
_LOG = deque(maxlen=60)
_LAST = {"at": 0.0, "ok": True, "error": "", "acted": 0, "survey_at": 0.0}
_SURVEY = {"at": 0.0, "val": None}
SURVEY_TTL = 5.0


def configure(qb):
    """由 server 注入 QB_CLIENT（模块不反向 import server）。"""
    _QB[0] = qb


def _qb():
    if _QB[0] is None:
        raise RuntimeError("resumer 还没拿到 qB 客户端（server 启动时要 configure）")
    return _QB[0]


def _log(msg):
    line = time.strftime("%m-%d %H:%M ") + msg
    _LOG.append(line)
    print("[auto-resume] " + msg, flush=True)


def enabled():
    return ON


def set_on(on):
    """运行时开关（重启回到 .env 的 AUTO_RESUME）。"""
    global ON
    ON = bool(on)
    _log("自动继续已%s" % ("打开" if ON else "关闭"))
    return ON


# ---------------------------------------------------------------- 读 qB
def _raw_list():
    """qB 全部种子（原始字段）。qB 不可达时抛异常，调用方决定怎么降级。"""
    raw = _qb().call("/api/v2/torrents/info")
    data = raw
    if isinstance(raw, str):
        import json
        data = json.loads(raw or "[]")
    if not isinstance(data, list):
        raise ValueError("qB 回的不是种子列表（%s）" % type(data).__name__)
    return data


def _is_brush(t):
    tags = [x.strip() for x in (str(t.get("tags") or "")).split(",")]
    return any(x in SKIP_TAGS for x in tags)


def _skip_reason(t):
    """返回「为什么不管它」；空串表示这是个该管的出错种子。"""
    st = str(t.get("state") or "")
    if _is_brush(t):
        return "brush"
    if st in NEED_HUMAN:
        return "need-human"
    if st != ERR_STATE:
        return "not-error"
    return ""


def survey(fresh=False, now=None):
    """当前状况：出错的种子、需要你决定的种子，以及每颗种子的重试进度。"""
    now = time.time() if now is None else now
    if not fresh and _SURVEY["val"] is not None and now - _SURVEY["at"] < SURVEY_TTL:
        return _SURVEY["val"]
    out = {"ok": True, "on": ON, "every": EVERY, "max_tries": MAX_TRIES,
           "force_from": FORCE_FROM, "park_sec": PARK_SEC,
           "at": int(now), "errors": [], "need_human": [], "skipped": 0,
           "error": "", "log": list(_LOG)[-20:], "acted": _LAST["acted"]}
    try:
        items = _raw_list()
    except Exception as exc:                     # qB 不可达：如实报，别假装没事
        out.update({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
        _SURVEY.update({"at": now, "val": out})
        return out
    for t in items:
        why = _skip_reason(t)
        if why == "not-error":
            continue
        if why in ("brush",):
            out["skipped"] += 1
            continue
        h = str(t.get("hash") or "").lower()
        rec = _MEM.get(h) or {}
        row = {
            "hash": h,
            "name": str(t.get("name") or ""),
            "state": str(t.get("state") or ""),
            "progress": round(float(t.get("progress") or 0) * 100, 1),
            "size": int(t.get("size") or 0),
            "dlspeed": int(t.get("dlspeed") or 0),
            "save_path": str(t.get("save_path") or ""),
            "tries": int(rec.get("tries") or 0),
            "next_in": max(0, int(float(rec.get("next") or 0) - now)),
            "parked_in": max(0, int(float(rec.get("parked") or 0) - now)),
            "why": str(rec.get("why") or ""),
            "force": bool(rec.get("tries") and int(rec.get("tries") or 0) >= FORCE_FROM),
        }
        if why == "need-human":
            row["why"] = "文件不在了：继续没用，得点「重下」（重新校验，进度归零）或「三项删除」"
            out["need_human"].append(row)
        else:
            out["errors"].append(row)
    out["errors"].sort(key=lambda r: -r["tries"])
    _SURVEY.update({"at": now, "val": out})
    return out


# ---------------------------------------------------------------- 动作
def _start(hashes, force=False):
    if force:
        # 强制继续：先置「强制开始」，再 start。顺序反了 qB 会把它当普通排队。
        _qb().call("/api/v2/torrents/setForceStart",
                   {"hashes": hashes, "value": "true"})
    _qb().call("/api/v2/torrents/start", {"hashes": hashes})


def act(hashes=None, all_=False, force=False, reason="manual", now=None):
    """手动「继续」。`all_=True` 处理当前所有 error 种子；手动动作不看退避/停手状态。"""
    now = time.time() if now is None else now
    hs = []
    if all_:
        for row in survey(fresh=True, now=now)["errors"]:
            hs.append(row["hash"])
    else:
        for h in (hashes or []):
            h = str(h or "").strip().lower()
            if len(h) == 40:
                hs.append(h)
    if not hs:
        return {"ok": False, "error": "没有要处理的种子（给 40 位 hash，或 all=true）"}
    done, failed = [], []
    for h in hs:
        try:
            _start(h, force=force)
            done.append(h)
            with _LOCK:
                rec = _MEM.setdefault(h, {})
                rec.update({"tries": 0, "next": 0.0, "parked": 0.0, "why": "",
                            "last_at": now})
            _log("手动继续 %s（%s）" % (h[:8], "强制" if force else "普通"))
        except Exception as exc:                 # noqa: BLE001
            failed.append({"hash": h, "error": "%s: %s" % (type(exc).__name__, exc)})
            _log("手动继续 %s 失败：%s: %s" % (h[:8], type(exc).__name__, exc))
    _SURVEY.update({"at": 0.0, "val": None})
    return {"ok": bool(done), "done": done, "failed": failed,
            "msg": "已继续 %d 个种子" % len(done) if done else "一个都没继续成功"}


def tick(now=None):
    """自动巡检一次：返回这轮实际动作了几个种子（0 表示没事可做）。

    由 server 的后台线程按 EVERY 秒调用；关掉开关时立刻返回 0，一颗都不动。
    """
    now = time.time() if now is None else now
    if not ON:
        return 0
    try:
        data = survey(fresh=True, now=now)
    except Exception as exc:                     # noqa: BLE001
        _LAST.update({"at": now, "ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
        return 0
    if not data.get("ok"):
        _LAST.update({"at": now, "ok": False, "error": data.get("error") or ""})
        return 0
    _LAST.update({"at": now, "ok": True, "error": ""})
    acted = 0
    for row in data["errors"]:
        if acted >= PER_TICK:
            break
        h = row["hash"]
        with _LOCK:
            rec = _MEM.setdefault(h, {"tries": 0, "next": 0.0, "parked": 0.0, "why": ""})
            if rec.get("parked") and now < float(rec["parked"]):
                continue                          # 已经停手，等它自己过期
            if now < float(rec.get("next") or 0):
                continue                          # 还在退避窗口里
            tries = int(rec.get("tries") or 0) + 1
            force = tries >= FORCE_FROM
            name = (row.get("name") or h[:8])[:60]
            try:
                _start(h, force=force)
            except Exception as exc:              # noqa: BLE001
                rec.update({"tries": tries, "last_at": now, "name": name,
                            "why": "继续失败：%s" % type(exc).__name__,
                            "next": now + BACKOFF[min(tries - 1, len(BACKOFF) - 1)]})
                _log("自动继续 %s 失败：%s" % (h[:8], type(exc).__name__))
                acted += 1
                continue
            gap = BACKOFF[min(tries - 1, len(BACKOFF) - 1)]
            rec.update({"tries": tries, "last_at": now, "name": name, "why": "",
                        "next": now + gap})
            if tries >= MAX_TRIES:
                rec["parked"] = now + PARK_SEC
                rec["why"] = "连续 %d 次没恢复，先放 %d 分钟不管它" % (tries, PARK_SEC // 60)
                _log("%s 连续 %d 次没恢复，先停手 %d 分钟"
                     % (h[:8], tries, PARK_SEC // 60))
            else:
                _log("%s 第 %d 次自动继续（%s），%d 秒后复看"
                     % (h[:8], tries, "强制" if force else "普通", gap))
            _LAST["acted"] = int(_LAST.get("acted") or 0) + 1
            acted += 1
    # 已经恢复的种子把计数清掉（下次再出错从头算）
    live = {r["hash"] for r in data["errors"]}
    with _LOCK:
        for h in list(_MEM.keys()):
            if h not in live and _MEM[h].get("tries"):
                _MEM.pop(h, None)
    _SURVEY.update({"at": 0.0, "val": None})
    return acted


def status():
    """给 /api/ping 用的轻量摘要（不读 qB，读缓存）。"""
    val = _SURVEY["val"] or {}
    return {
        "on": ON,
        "every": EVERY,
        "max_tries": MAX_TRIES,
        "force_from": FORCE_FROM,
        "park_min": PARK_SEC // 60,
        "last_at": int(_LAST.get("at") or 0),
        "last_ok": bool(_LAST.get("ok", True)),
        "last_error": str(_LAST.get("error") or ""),
        "acted": int(_LAST.get("acted") or 0),
        "errors": len(val.get("errors") or []),
        "need_human": len(val.get("need_human") or []),
    }


def reset_memory():
    """测试与「重启后从头算」用。"""
    with _LOCK:
        _MEM.clear()
    _SURVEY.update({"at": 0.0, "val": None})
