# -*- coding: utf-8 -*-
"""播放会话遇到「跨卷搬移」时的连续性（长期测试第 46 轮）。

qB 下载完成会把文件从 `temp_dl` 搬到 `downloads`（跨卷是 copy+delete，能持续几分钟），
而用户往往正在播。这条链上有四个必须成立的性质：

  1. 搬完切句柄：`refresh()` 把 fd 换到新路径，同一偏移读到的字节一致；
  2. 半成品不切：新路径大小对不上（正在复制）时**不许**切过去 —— 切了就是读到半截；
  3. 失败了不断流：新路径不可用时继续用旧句柄读（旧 inode 还活着），把这一集播完；
  4. 真没了才报错，而且要说清是「没落盘/正在搬」还是「种子没了」（后者 404）。

另外钉住「同一状态连刷不刷屏」：位置变化的日志 60 秒内只记一行。

★ 为什么第 3 条在 Windows 上是「跳过」而不是「断言」：Windows 不允许删除/改名
  正在被打开的文件，所以「文件被删掉但句柄还活着」这个状态在宿主上造不出来
  （容器里是 Linux，可以照常验）。这一条在容器里跑 `docker exec` 时是实测通过的。

跑法：python tools/tests/test_session_move.py
（`os.pread` 是 Unix-only，Windows 上用 lseek+read 垫片，其余断言完全一致。）
"""

import os
import shutil
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.path.insert(0, TOOLS)

if not hasattr(os, "pread"):                    # Windows 上没有 pread
    _PLOCK = threading.Lock()

    def _pread(fd, n, off):
        with _PLOCK:
            os.lseek(fd, off, 0)
            return os.read(fd, n)
    os.pread = _pread

import streamerlib.sources as S                 # noqa: E402

ok = 0
bad = 0


def check(cond, msg):
    global ok, bad
    if cond:
        ok += 1
        print("  ✓ %s" % msg)
    else:
        bad += 1
        print("  ✗ %s" % msg)


TMP = tempfile.mkdtemp(prefix="mpj_move_")
A = os.path.join(TMP, "temp_dl", "Pack")
B = os.path.join(TMP, "downloads", "tv", "Pack")
SIZE = 4096
CONTENT = bytes(range(256)) * (SIZE // 256)


def write(p, data=CONTENT, trunc=None):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data[:trunc] if trunc else data)
    t = time.time() - 600
    os.utime(p, (t, t))


STATE = {"cp": os.path.join(A, "ep.mkv")}


class FakeQB:
    def torrent(self, h):
        d = os.path.dirname(STATE["cp"])
        return {"hash": h, "name": "Pack", "content_path": STATE["cp"],
                "save_path": d, "download_path": d}

    def files(self, h):
        return [{"name": "ep.mkv", "size": SIZE, "progress": 1.0, "priority": 1}]

    def japi(self, path):
        return {"piece_size": 1024}


class NoTorrent(FakeQB):
    def torrent(self, h):
        return None


S.QB = FakeQB()
S.log = lambda *a, **k: None
H = "a" * 40


def main():
    write(os.path.join(A, "ep.mkv"))

    # ---- [1] 起点：文件还在临时目录
    s = S.Session(H, 0)
    check(s.path == os.path.join(A, "ep.mkv"), "[1] 初始路径在 temp_dl")
    check(s.pread(100, 16) == CONTENT[100:116], "[1] 首次读取内容正确")

    # ---- [2] 搬移完成：新位置就位 → 切句柄，偏移语义不变
    write(os.path.join(B, "ep.mkv"))
    STATE["cp"] = os.path.join(B, "ep.mkv")
    s.refresh()
    check(s.path == os.path.join(B, "ep.mkv"), "[2] refresh 后路径切到新位置")
    check(s.moved == 1, "[2] moved 计数 +1")
    check(s.pread(100, 16) == CONTENT[100:116], "[2] 切换后同一偏移字节一致")
    check(s.pread(SIZE - 40, 16) == CONTENT[SIZE - 40:SIZE - 24], "[2] 尾部读取也正常")
    os.remove(os.path.join(A, "ep.mkv"))        # 此时已经没人读旧路径了
    os.rmdir(A)

    # ---- [3] 半成品窗口：新位置大小不对 → 不许切
    write(os.path.join(B, "ep.mkv2"), trunc=1024)
    STATE["cp"] = os.path.join(B, "ep.mkv2")
    before = s.path
    s.refresh()
    check(s.path == before, "[3] 新路径大小不符时不切")
    check(s.pread(100, 16) == CONTENT[100:116], "[3] 仍从原句柄读出正确内容")
    STATE["cp"] = os.path.join(B, "ep.mkv")
    s.refresh()

    # ---- [4] 文件被外部删掉、但句柄还活着 → 继续播完（Windows 造不出这个状态）
    if os.name == "nt":
        print("  - [4] 跳过：Windows 不能删除正被打开的文件（容器里是实测通过的）")
    else:
        os.remove(os.path.join(B, "ep.mkv"))
        s.refresh()
        check(s.pread(100, 16) == CONTENT[100:116], "[4] 路径没了但句柄还在 → 仍能读")

    # ---- [5] 真没了：没句柄时必须抛 FileNotFoundError，且说清原因
    s.close()
    if os.path.exists(os.path.join(B, "ep.mkv")):
        os.remove(os.path.join(B, "ep.mkv"))
    s.fd = -1
    try:
        s.refresh()
        check(False, "[5] 没句柄且文件不在 → 应抛 FileNotFoundError")
    except FileNotFoundError as exc:
        msg = str(exc)
        check(("还没落到磁盘上" in msg) or ("搬过来" in msg),
              "[5] 报错说清「还没落盘 / 正在搬」")
    except LookupError as exc:
        check(False, "[5] 抛了 LookupError（%s）" % exc)

    # ---- [6] 种子都没了 → 404（LookupError），不是 500
    S.QB = NoTorrent()
    try:
        S.Session(H, 0)          # 构造时就 refresh(initial=True)
        check(False, "[6] 种子没了应抛 LookupError")
    except LookupError:
        check(True, "[6] 种子没了抛 LookupError（页面上是 404）")

    # ---- [7] 「还没搬完」的日志不许刷屏
    S.QB = FakeQB()
    write(os.path.join(B, "ep.mkv"))          # 重新放一个完好文件，好让会话建得起来
    STATE["cp"] = os.path.join(B, "ep.mkv")
    logs = []
    S.log = lambda m, *a, **k: logs.append(m)
    s3 = S.Session(H, 0)
    write(os.path.join(B, "ep.mkv.wrong"), trunc=512)
    STATE["cp"] = os.path.join(B, "ep.mkv.wrong")
    for _ in range(5):
        s3.refresh()
    check(len(logs) <= 1, "[7] 同一状态连刷 5 轮只记 1 行（实际 %d）" % len(logs))

    print("\n%d 项通过，%d 项失败" % (ok, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        S.log = lambda *a, **k: None
        for _s in list(getattr(S, "SESSIONS", {}).values()):
            try:
                _s.close()
            except Exception:                   # noqa: BLE001
                pass
        shutil.rmtree(TMP, ignore_errors=True)
