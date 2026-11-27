"""站方统计交叉验证：**PT 站有没有把我的上传记到账上**。

## 为什么要这个东西

本轮之前，L3（`resource_sync.check_pt`）判断「做种正常」只看两样东西：

    qB 的状态      stalledUP / uploading（本机认为我在做种）
    qB 的 tracker   tracker 回「Working」（本机连得上 tracker）

这两样都可能是「自己跟自己说话」：tracker 连得上、状态显示做种，但**站方统计里
一个字节都没记到你账上**（种被站方判无效、被标成未完成、tracker 记的是别人），
本机看起来一切正常，实际上白做种、白占带宽。

所以做一次**跨系统对账**：同一段时间里

    站方口径：`/api/member/profile` → `memberCount.uploaded`（账号累计上传字节）
    本机口径：qB 里这些种的 `uploaded` 之和

两边涨的应该差不多。站方不涨而本机在涨 = tracker 没给你记账（真问题，值得报警）；
站方涨得明显少 = 站方统计有延迟或只认了部分种（提醒，不是故障）。

## 为什么用 JWT 而不是 API key

`/api/member/profile` 带 **API key** 一律 `Access Denied`；带**网页登录拿到的 JWT**
才给账号级统计（2026-11-27 实测：code=0，含 uploaded/downloaded/bonus/shareRate）。
JWT 由 `mteam_login` 每天真登录时顺手存下（`current_token()`，默认 6 小时有效），
本模块不自己登录 —— 登录有频率限制，还会消耗邮箱验证码名额。

## 拿不到的就不猜

没 token、网络不通、站方改字段 → 一律 `unknown`，并在 `msg` 里写清原因。
**绝不把「查不到」写成「做种异常」**（这条红线在 L3 的 `seed_state` 上已经踩过一次）。
"""

import json
import os
import time

import organizer                      # 只读用：STATE_DIR

STATE_FILE = os.path.join(organizer.STATE_DIR, "pt_stats.json")

HISTORY_MAX = 240                     # 约 240 个采样点（默认 10 分钟一个 ≈ 40 小时）
DEFAULT_MIN_GAP = 600.0               # 两次采样最小间隔（秒）
QB_IDLE_BYTES = 5 << 20               # 本机这段不到 5 MB 就算「没在传」，不做判断
LAG_RATIO = 0.5                       # 站方记账 < 本机 50% 判「只认了一部分」

VERDICTS = ("counted", "lagging", "no_credit", "idle", "reset", "unknown")

_LABEL = {
    "counted": "站方记账正常",
    "lagging": "站方只认了一部分",
    "no_credit": "站方没记账",
    "idle": "这段时间没在上传",
    "reset": "站方累计变小了",
    "unknown": "证据不足",
}


def human_bytes(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024 or unit == "PB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % int(n))
        n /= 1024.0
    return "—"


def human_hours(sec):
    try:
        sec = float(sec)
    except (TypeError, ValueError):
        return "—"
    if sec < 60:
        return "不到 1 分钟"
    if sec < 3600:
        return "%d 分钟" % int(sec / 60)
    if sec < 86400:
        return "%.1f 小时" % (sec / 3600.0)
    return "%.1f 天" % (sec / 86400.0)


# ------------------------------------------------------------------ 存储
def _load():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"history": []}
    if not isinstance(data, dict):
        return {"history": []}
    hist = data.get("history")
    if not isinstance(hist, list):
        hist = []
    out = {"history": []}
    for row in hist:
        if isinstance(row, dict):
            out["history"].append(row)
    return out


def _save(data):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
    except OSError as exc:
        print("[pt-stats] 写状态失败：%s: %s" % (type(exc).__name__, exc), flush=True)


def history(n=48):
    """最近的采样点（旧的在后）。"""
    rows = _load()["history"]
    try:
        n = max(1, int(n))
    except (TypeError, ValueError):
        n = 48
    return rows[-n:]


def last():
    rows = _load()["history"]
    return rows[-1] if rows else None


# ------------------------------------------------------------------ 取数
class PtStatsError(Exception):
    pass


def _site_stats(token=""):
    """向站方要账号级统计。返回 {uploaded, downloaded, bonus, share_rate, username}。"""
    if not token:
        raise PtStatsError("没有可用的登录态（JWT 过期或还没登录过）")
    try:
        import mteam_login as M
    except Exception as exc:                        # noqa: BLE001
        raise PtStatsError("mteam_login 不可用：%s: %s" % (type(exc).__name__, exc))
    try:
        _head, data = M._post("/api/member/profile", {}, token=token, timeout=25)
    except Exception as exc:                        # noqa: BLE001
        raise PtStatsError("问站方失败：%s: %s" % (type(exc).__name__, str(exc)[:120]))
    if int(data.get("code") or 0) != 0:
        raise PtStatsError("站方拒绝：%s" % (data.get("message") or data.get("code")))
    d = data.get("data") or {}
    mc = d.get("memberCount") if isinstance(d.get("memberCount"), dict) else {}
    try:
        uploaded = int(float(mc.get("uploaded") or 0))
    except (TypeError, ValueError):
        raise PtStatsError("站方返回里没有 uploaded 字段")
    try:
        downloaded = int(float(mc.get("downloaded") or 0))
    except (TypeError, ValueError):
        downloaded = 0
    try:
        bonus = float(mc.get("bonus") or 0)
    except (TypeError, ValueError):
        bonus = 0.0
    try:
        share_rate = float(mc.get("shareRate") or 0)
    except (TypeError, ValueError):
        share_rate = 0.0
    return {"uploaded": uploaded, "downloaded": downloaded, "bonus": bonus,
            "share_rate": share_rate, "username": str(d.get("username") or "")}


def _qb_uploaded(qb_client):
    """本机 qB 里这些种的上传量之和（只算馒头几个 tracker 的种）。

    ★ 不限定站点的话，公开站的种也会算进来，比值就没意义了。
    """
    if qb_client is None:
        return 0, 0
    try:
        rows = json.loads(qb_client.call("/api/v2/torrents/info"))
    except Exception as exc:                        # noqa: BLE001
        raise PtStatsError("问 qB 失败：%s: %s" % (type(exc).__name__, str(exc)[:120]))
    if not isinstance(rows, list):
        raise PtStatsError("qB 返回的种子列表格式看不懂")
    total = 0
    n = 0
    for t in rows:
        if not isinstance(t, dict):
            continue
        tr = str(t.get("tracker") or "").lower()
        if "m-team" not in tr:
            continue
        try:
            total += int(t.get("uploaded") or 0)
        except (TypeError, ValueError):
            pass
        n += 1
    return total, n


def snapshot(qb_client=None, token=None, now=None):
    """取一次两边的数（不落盘）。取不到就抛 PtStatsError。"""
    now = time.time() if now is None else float(now)
    tok = token
    if tok is None:
        try:
            import mteam_login as M
            tok = M.current_token()
        except Exception:                          # noqa: BLE001
            tok = ""
    site = _site_stats(tok)
    qb_up, qb_n = _qb_uploaded(qb_client)
    return {"at": int(now), "site_uploaded": site["uploaded"],
            "site_downloaded": site["downloaded"], "bonus": site["bonus"],
            "share_rate": site["share_rate"], "username": site["username"],
            "qb_uploaded": qb_up, "qb_torrents": qb_n}


# ------------------------------------------------------------------ 判读
def assess(prev, cur):
    """两个采样点 → (verdict, msg)。纯函数，好测。"""
    if not prev or not cur:
        return "unknown", "只有一次采样，等下一轮才有对比"
    need = ("at", "site_uploaded", "qb_uploaded")
    for row in (prev, cur):
        if any(k not in row for k in need):
            return "unknown", "采样点字段残缺（缺 %s），没法比" % "、".join(
                k for k in need if k not in row)
    try:
        s0 = int(prev.get("site_uploaded") or 0)
        s1 = int(cur.get("site_uploaded") or 0)
        q0 = int(prev.get("qb_uploaded") or 0)
        q1 = int(cur.get("qb_uploaded") or 0)
        t0 = float(prev.get("at") or 0)
        t1 = float(cur.get("at") or 0)
    except (TypeError, ValueError):
        return "unknown", "采样点字段残缺，没法比"
    if t1 <= t0:
        return "unknown", "采样时间没往前走，没法比"
    ds = s1 - s0
    dq = q1 - q0
    span = human_hours(t1 - t0)
    if ds < 0:
        return "reset", ("站方累计上传变小了（%s → %s），可能站点重置或换了统计口径"
                         % (human_bytes(s0), human_bytes(s1)))
    if dq <= QB_IDLE_BYTES:
        if ds > 0:
            return "idle", ("这 %s 本机没怎么上传（%s），站方却记了 %s —— 可能别的客户端在传"
                            % (span, human_bytes(dq), human_bytes(ds)))
        return "idle", "这 %s 本机没在上传，站方也没涨，正常" % span
    if ds <= 0:
        return "no_credit", ("这 %s 本机传了 %s，站方一分没记 —— tracker 没把上传记到你账上"
                            "（检查种子是否被站方判无效、passkey 是否对应本账号）"
                            % (span, human_bytes(dq)))
    ratio = float(ds) / float(dq) if dq else 0.0
    if ratio < LAG_RATIO:
        return "lagging", ("这 %s 本机传了 %s，站方只记了 %s（%.0f%%，通常站方统计有延迟、"
                           "或部分种没被计入）" % (span, human_bytes(dq), human_bytes(ds),
                                                ratio * 100.0))
    return "counted", ("这 %s 本机传了 %s，站方记了 %s（%.0f%%），记账正常"
                       % (span, human_bytes(dq), human_bytes(ds), min(ratio, 9.99) * 100.0))


def record(qb_client=None, token=None, now=None, min_gap=DEFAULT_MIN_GAP):
    """采样一次并落盘（同 `min_gap` 内不重复采）。返回 {ok, sampled, cur, prev, verdict, msg}。"""
    now = time.time() if now is None else float(now)
    data = _load()
    rows = data["history"]
    prev = rows[-1] if rows else None
    try:
        gap = float(min_gap)
    except (TypeError, ValueError):
        gap = DEFAULT_MIN_GAP
    if prev and gap > 0 and (now - float(prev.get("at") or 0)) < gap:
        v, why = assess(prev, prev)
        return {"ok": True, "sampled": False, "cur": prev, "prev": None,
                "verdict": "unknown", "msg": "距上次采样不到 %s，先不重复问" % human_hours(gap),
                "label": _LABEL["unknown"]}
    try:
        cur = snapshot(qb_client=qb_client, token=token, now=now)
    except PtStatsError as exc:
        return {"ok": False, "sampled": False, "cur": None, "prev": prev,
                "verdict": "unknown", "msg": str(exc), "label": _LABEL["unknown"]}
    verdict, msg = assess(prev, cur)
    rows.append(cur)
    if len(rows) > HISTORY_MAX:
        del rows[:len(rows) - HISTORY_MAX]
    data["history"] = rows
    _save(data)
    return {"ok": True, "sampled": True, "cur": cur, "prev": prev,
            "verdict": verdict, "msg": msg, "label": _LABEL.get(verdict, verdict)}


def check(qb_client=None, token=None, now=None, min_gap=DEFAULT_MIN_GAP):
    """给界面/体检用：优先用已有采样判读，太旧才重新采。"""
    res = record(qb_client=qb_client, token=token, now=now, min_gap=min_gap)
    if res.get("sampled") or not res.get("ok"):
        return res
    # 没采样（刚采过）：用最近两点判读
    rows = _load()["history"]
    prev = rows[-2] if len(rows) >= 2 else None
    cur = rows[-1] if rows else None
    verdict, msg = assess(prev, cur)
    res.update({"verdict": verdict, "msg": msg, "label": _LABEL.get(verdict, verdict),
                "cur": cur, "prev": prev})
    return res


def brief(res):
    """一行中文摘要（界面/体检/日志都用它）。

    ★ 别拿两个**累计数**直接对比大小：站方累计含历史上那些早就清理掉的刷流种
      （2026-11-27 实测站方 12.1 TB，而 qB 里只剩 29 个种、合计 95.2 GB），
      差得多是正常的。有意义的只有**同一段时间的增量**，所以判读只看 delta。
    """
    if not res:
        return "站方统计：没有采样"
    if not res.get("ok"):
        return "站方统计：查不到（%s）" % (res.get("msg") or "未知原因")
    cur = res.get("cur") or {}
    head = "%s ｜ 站方累计 %s ｜ 本机现有 %s（%s 个种）" % (
        res.get("label") or res.get("verdict"),
        human_bytes(cur.get("site_uploaded")),
        human_bytes(cur.get("qb_uploaded")),
        cur.get("qb_torrents") or 0)
    if (res.get("verdict") or "") == "unknown" and not res.get("prev"):
        head += "（累计数含已清理的刷流种，不比大小；下一轮起比增量）"
    return head


# ------------------------------------------------------------------ CLI
def _main(argv):
    import organizer as O                # noqa: F401  —— 触发 STATE_DIR 初始化
    try:
        import server
        qn = server.QB_CLIENT
    except Exception:                    # noqa: BLE001
        qn = None
    if len(argv) > 1 and argv[1] == "history":
        rows = history(24)
        if not rows:
            print("还没有采样记录")
            return 0
        print("%-20s %14s %14s %6s %s" % ("时间", "站方累计上传", "本机上传", "种数", "bonus"))
        for r in rows:
            print("%-20s %14s %14s %6s %s" % (
                time.strftime("%m-%d %H:%M:%S", time.localtime(float(r.get("at") or 0))),
                human_bytes(r.get("site_uploaded")), human_bytes(r.get("qb_uploaded")),
                r.get("qb_torrents") or 0, r.get("bonus")))
        return 0
    res = record(qb_client=qn)
    print(brief(res))
    if res.get("msg"):
        print("  " + str(res["msg"]))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv))
