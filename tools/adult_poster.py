"""成人合集（里番/YYYY年M月）封面维护：让每个合集像 05 月那样有封面。

★ 只解决一件事：**图放对位置**。不猜剧情、不改文件名、不动视频。

为什么需要它（2026-11-01 实测，Jellyfin 12.3.0）：
  1. Jellyfin **没有「合集封面」概念**。文件夹里没有本地 `poster/folder/cover` 时，
     它会**从该目录连子目录一起随手挑一张图**当 Primary —— 05 月挑到的是
     `06月预告/1LDK…第5話.png`、06 月挑到的是 `07月预告/1LDK…第8話.webp`，
     挂的都是**别的月份/预告**的图，看着莫名其妙。
  2. 一张都挑不到就**自动抽一帧视频画面**当封面（连字幕一起截），`CHS/CHT/RAW`
     三层那批 75~145KB 的 `poster.jpg` 全是这种截图。
  3. 想让「这一集」有正确封面，唯一可靠的做法是**把封面图放在视频旁边、同名**：
     `<视频基名>.png`（`.chs.mp4` 对应 `.chs.png`）。Jellyfin 认这个。
  4. 想让「这个合集」有正确封面，放 `合集根/folder.jpg`（**不是 poster.jpg**，
     后者在目录里存在 `<某集>.png` 时会被无视）。

所以本模块做两件事，都是幂等的：
  A. 合集根没有 `folder.jpg`（或它比最新的封面图旧）→ 用封面图拼一张 3/4 列九宫格。
  B. 视频旁边没有同名图 → 从封面目录 `NN月海报/` 或根目录里找同名/高相似的那张，
     建**硬链接**（不占空间，删链接也不伤原图）。

不做的：识别番号、改元数据、删任何文件。匹配不确定就**跳过**（宁可留着抽帧图）。

匹配规则（三条，缺一必错）：
  1. 去前缀 `[YYMMDD][组名]`、去后缀 `.chs/.cht/.raw`，再 NFKC + 去空白。
  2. `difflib` 相似度 ≥ 0.80；一方是另一方子串时加分（发布组常把标题截短，
     比如 `ラブはギャルから…` 的封面图只写了 `はギャルから…`）。
  3. **尾号必须一致**：`＃1` vs `＃2`、`第1巻` vs `第2巻`、`第7話` 这类，
     两边都有尾号且不等就否决 —— 否则「田舎 ＃1」的封面会盖到「＃2」上。
"""

from __future__ import annotations

import difflib
import errno
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------- 可调参数

ADULT_ROOT = Path(os.environ.get("ADULT_MEDIA_ROOT", "/data/media/adult"))
JF_ROOT = os.environ.get("ADULT_JF_ROOT", "/media/adult")   # Jellyfin 眼里的成人库根
SUBLIB = os.environ.get("ADULT_POSTER_SUBLIB", "里番")     # 只维护这个子库

# 零宽空格这类字符肉眼看不见，但目录名里就是不一样的两个名字。配置里写不出来，
# 所以按归一化名字去盘上认（与 tools/organizer.py 的 adult_sub_dir 同一口径）。
_INVISIBLE = "​‌‍⁠﻿ "


def bare_name(name):
    s = name or ""
    for ch in _INVISIBLE:
        s = s.replace(ch, "")
    return s.strip().casefold()


def sublib_dir() -> Path:
    """配置的子库在盘上的真实名字（容忍不可见字符；有歧义就照配置拼）。"""
    want = (SUBLIB or "").strip("/").strip()
    if not want:
        return ADULT_ROOT
    try:
        cands = [p for p in ADULT_ROOT.iterdir()
                 if p.is_dir() and not p.name.startswith(".")]
    except OSError:
        return ADULT_ROOT / want
    same = [p for p in cands if bare_name(p.name) == bare_name(want)]
    return same[0] if len(same) == 1 else ADULT_ROOT / want
# ★ 必须是 **folder.jpg**，不能是 poster.jpg：实测（2026-11-01）目录里同时有
#   `<某集>.png` 时，`poster.jpg` **抢不过**这些图，会被无视；`folder.jpg` 才优先。
#   05/06/07 用 poster.jpg 看着也行，只是因为它们根目录**没有竞争图**（正片图都在
#   `NN月海报/` 子目录），属于巧合。8/9 月根目录全是 `<某集>.png`，就露馅了：
#   poster.jpg 完全没生效，封面还是随手挑的那张。
POSTER_NAME = os.environ.get("ADULT_POSTER_NAME", "folder.jpg")
LEGACY_POSTER = "poster.jpg"                              # 早期名字，自动迁移
SWEEP_SEC = float(os.environ.get("ADULT_POSTER_SEC", "600"))  # 轮询间隔

JF_URL = os.environ.get("JELLYFIN_URL", "http://jellyfin:8096").rstrip("/")
JF_KEY = os.environ.get("JELLYFIN_API_KEY", "")

IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mkv", ".ts", ".avi", ".mov", ".m4v", ".wmv", ".rmvb", ".webm"}

COVER_DIR_RE = re.compile(r"^\d{1,2}月海报$")      # 正片封面目录
PREVIEW_DIR_RE = re.compile(r"预告")               # 下月预告：**不是**本集封面
CELL = (400, 560)                                  # 单格，2:3
MIN_SCORE = 0.80

_LOCK = threading.Lock()
# 还没刷新成功的合集（绝对路径）。★ 2026-11-25：刷新失败/Jellyfin 临时连不上
# 以前等于**永久放弃**——下一轮只有文件有变化才会再碰这个合集，而封面早建好了，
# 文件不会再变。现在记在这里，下一轮无条件补一次。
_PENDING: set[str] = set()
_state = {"last": 0.0, "report": {}}


# ---------------------------------------------------------------- 小工具

def _nkey(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"[\s　]+", "", s)


def _tail_no(s: str) -> str:
    """取标题尾号（＃5 / 第7話 / 第1巻 → '5' / '7' / '1'），没有就空串。"""
    s = _nkey(s)
    m = re.search(r"(?:#|第)?(\d+)(?:話|话|巻|卷|期|集)?$", s)
    return m.group(1) if m else ""


def video_stem(path: Path) -> str:
    """`[260626][魔人]○○交配 第十一話….chs.mp4` → `○○交配 第十一話…`"""
    s = path.stem
    s = re.sub(r"^\[\d{6}\]", "", s)
    s = re.sub(r"^\[[^\]]*\]", "", s)
    s = re.sub(r"\.(chs|cht|raw|jpn|sc|tc|big5)$", "", s, flags=re.I)
    return s.strip()


def _match_score(a: str, b: str) -> tuple[float, bool]:
    """返回 (分数, 尾号是否兼容)。"""
    ka, kb = _nkey(a), _nkey(b)
    ta, tb = _tail_no(a), _tail_no(b)
    if ta and tb and ta != tb:
        return 0.0, False
    r = difflib.SequenceMatcher(None, ka, kb).ratio()
    if ka and kb and (ka in kb or kb in ka):
        short, long_ = min(len(ka), len(kb)), max(len(ka), len(kb))
        r = max(r, 0.86 + 0.14 * short / max(1, long_))
    return r, True


def _hardlink(src: Path, dst: Path, dry: bool) -> bool:
    """把封面图硬链接到视频旁边。只在**真正跨卷**时才复制。

    ★ 2026-11-21（第 45 轮）：这里原来对任何 `OSError` 都退到 `shutil.copy2`，实测两个坑：
      ①竞态 —— `dst.exists()` 检查通过之后别人（另一个合集/用户自己）刚把同名文件建好，
         `os.link` 抛 `FileExistsError`，`copy2` 会把**别人的图覆盖掉**；
      ②权限/占用（杀软扫刚写的文件、Windows 上 `os.link` 可能抛 `PermissionError`）也被
         当成「跨盘」，于是静默复制一份 —— 体积翻倍，还把真实问题藏起来。
    `tools/organizer.py::hardlink()` 早就只对 EXDEV 复制，这里对齐：
    """
    if dst.exists():
        return False
    if dry:
        return True
    try:
        os.link(src, dst)               # 同一块盘 → 不占空间
        return True
    except FileExistsError:
        return False                    # 竞态：别人刚建好，一个字节都不许动
    except OSError as exc:
        cross = getattr(exc, "errno", None) == errno.EXDEV or \
            getattr(exc, "winerror", None) == 17
        if not cross:
            print(f"[adult-poster] 建链接失败（{type(exc).__name__}: {exc}），"
                  f"不复制：{dst.name}", flush=True)
            return False
        try:
            shutil.copy2(src, dst)      # 真跨盘（不同 USB 盘之间）才复制
        except OSError:
            return False
    return True


# ---------------------------------------------------------------- 发现与匹配

def collections() -> list[Path]:
    root = sublib_dir()
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def cover_pool(coll: Path) -> list[Path]:
    """候选封面图：优先取 `NN月海报/`；没有就取根目录里除 poster.jpg 的图。"""
    sub = []
    for d in coll.iterdir():
        if d.is_dir() and COVER_DIR_RE.match(d.name):
            sub += [p for p in d.iterdir()
                    if p.is_file() and p.suffix.lower() in IMG_EXT]
    if sub:
        return sorted(sub)
    return sorted(p for p in coll.iterdir()
                  if p.is_file() and p.suffix.lower() in IMG_EXT
                  and p.name not in (POSTER_NAME, LEGACY_POSTER))


def videos(coll: Path) -> list[Path]:
    """合集直属 + 一级子目录（CHS/CHT/RAW）里的视频，不往深处钻。"""
    out = [p for p in coll.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    for d in coll.iterdir():
        if not d.is_dir() or PREVIEW_DIR_RE.search(d.name) or COVER_DIR_RE.match(d.name):
            continue
        out += [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT]
    return sorted(out)


def match_episodes(coll: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    """→ ([(视频, 封面图)], [没匹配上的标题])。

    ★ **按标题分组、不是 1:1**：同一部片在 CHS/CHT/RAW 各有一份，一个封面要喂给
    三份。早先写成全局一对一贪心，结果 9 张封面只配了 9 个视频，另外 18 个全被
    判成「没配上」。
    """
    pool = cover_pool(coll)
    groups: dict[str, list[Path]] = {}
    for v in videos(coll):
        if any(v.with_suffix(e).exists() for e in (".png", ".jpg", ".webp")):
            continue                     # 旁边已经有图，别动
        groups.setdefault(_nkey(video_stem(v)), []).append(v)
    if not pool or not groups:
        return [], sorted({video_stem(v) for vs in groups.values() for v in vs})

    pairs, missed = [], []
    for vs in groups.values():
        stem = video_stem(vs[0])
        best = max(((_match_score(stem, c.stem)[0], c) for c in pool),
                   key=lambda x: x[0])
        if best[0] < MIN_SCORE or not _match_score(stem, best[1].stem)[1]:
            missed.append(stem)
            continue
        for v in vs:
            pairs.append((v, best[1]))
    return pairs, missed


# ---------------------------------------------------------------- 拼图

def _migrate_poster(coll: Path, dry: bool) -> bool:
    """老名字 `poster.jpg` → `folder.jpg`（一次性，幂等）。"""
    old, new = coll / LEGACY_POSTER, coll / POSTER_NAME
    if not old.exists():
        return False
    if dry:
        return True
    if not new.exists():
        os.replace(old, new)
    else:
        old.unlink(missing_ok=True)     # 新版已生成，旧的留着一份多余
    return True


def _build_poster(coll: Path, covers: list[Path], dry: bool, force: bool = False) -> bool:
    """用封面图拼一张九宫格当 folder.jpg；已是最新则不动。"""
    out = coll / POSTER_NAME
    if not covers:
        return False
    newest = max(c.stat().st_mtime for c in covers)
    if out.exists() and not force and out.stat().st_mtime >= newest:
        return False
    if dry:
        return True
    try:
        from PIL import Image
    except ImportError:
        print("[adult-poster] 缺 Pillow，跳过拼图（见 tools/requirements.txt）")
        return False

    # 拼图上限：JPEG 单边上限 65500px，且几百张图全拼成超长条毫无意义还吃满 CPU/9P。
    # 超过 16 张时均匀抽样 16 张（4×4 = 1600×2240），清晰、快、永不超限。
    MAX_MOSAIC = 16
    if len(covers) > MAX_MOSAIC:
        step = len(covers) / MAX_MOSAIC
        picked = [covers[int(i * step)] for i in range(MAX_MOSAIC)]
    else:
        picked = list(covers)

    n = len(picked)
    cols = 3 if n <= 9 else 4
    rows = (n + cols - 1) // cols
    cw, ch = CELL
    canvas = Image.new("RGB", (cols * cw, rows * ch), (16, 16, 16))
    for i, p in enumerate(picked):
        try:
            im = Image.open(p)
            im = im.convert("RGB")
        except Exception:      # noqa: BLE001  坏图别拖垮整张
            continue
        im.thumbnail(CELL, Image.LANCZOS)
        r, c = divmod(i, cols)
        in_row = min(cols, n - r * cols)          # 末行不满时整行居中
        x = (cols - in_row) * cw // 2 + c * cw + (cw - im.width) // 2
        y = r * ch + (ch - im.height) // 2
        canvas.paste(im, (x, y))
    tmp = out.with_suffix(".tmp.jpg")
    canvas.save(tmp, "JPEG", quality=88, optimize=True)
    os.replace(tmp, out)
    return True


# ---------------------------------------------------------------- Jellyfin

def _jf(path: str) -> dict:
    req = urllib.request.Request(
        JF_URL + path,
        headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    return json.loads(raw.decode("utf-8", "ignore")) if raw.strip() else {}


def _jf_post(path: str) -> int:
    req = urllib.request.Request(
        JF_URL + path, data=b"", method="POST",
        headers={"Authorization": f'MediaBrowser Token="{JF_KEY}"'},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status
    except Exception as exc:      # noqa: BLE001
        return getattr(exc, "code", 0) or 0


def _jf_paths() -> dict[str, str]:
    """`/media/adult/里番/xxx` → item id（只取 Folder，够用）。"""
    if not JF_KEY:
        return {}
    try:
        libs = _jf("/Library/VirtualFolders")
        lib = next((x["ItemId"] for x in libs
                    if "/media/adult" in (x.get("Locations") or [])), None)
        if not lib:
            return {}
        out: dict[str, str] = {}
        start = 0
        # ★ 2026-11-25：原来只取一页（Limit=500 且不翻页），合集一旦超过 500 个，
        #   多出来的目录**静默**拿不到 id —— 图建好了、Jellyfin 里却永远还是老图。
        for _ in range(40):                     # 上限 2 万个子目录，够用了
            data = _jf(f"/Items?ParentId={lib}&Recursive=true"
                       f"&IncludeItemTypes=Folder&Fields=Path&Limit=500&StartIndex={start}")
            items = data.get("Items") or []
            for it in items:
                if it.get("Path"):
                    out[it["Path"]] = it["Id"]
            if len(items) < 500:
                break
            start += len(items)
    except Exception:      # noqa: BLE001  Jellyfin 不可达就别刷，下次再说
        return {}
    return out


def _jf_side(p: Path) -> str:
    """容器里的 /data/media/adult/… → Jellyfin 眼里的 /media/adult/…

    ★ 两条路径**不是同一个前缀**：finder 挂的是 `./data:/data`，Jellyfin 挂的是
    `./data/media:/media`。混用会导致 `ids.get(path)` 全部落空、刷新静默不发生
    （表面现象就是「文件都建好了，Jellyfin 里却还是老图」）。
    """
    try:
        rel = p.relative_to(ADULT_ROOT)
    except ValueError:
        return str(p)
    return str(Path(JF_ROOT) / rel).replace("\\", "/")


def _refresh(coll: Path, ids: dict[str, str], dry: bool) -> tuple[list[str], list[str]]:
    """合集根：让 folder.jpg 生效；子目录：replaceAllImages 才能顶掉抽帧图。

    返回 (刷新成功的, 刷新失败的)。★ 2026-11-25：以前把 `_jf_post` 的返回值直接
    丢掉、无条件记成「刷新了」—— Jellyfin 回 500 也算成功，报告里一片绿，用户在
    Jellyfin 里看到的还是老封面，而且**下一轮什么都不会再发生**（没人重试）。
    """
    hits: list[str] = []
    bad: list[str] = []
    if dry:
        return hits, bad

    def _do(item_id: str, label: str, replace: bool) -> None:
        q = "metadataRefreshMode=None&imageRefreshMode=FullRefresh"
        if replace:
            q += "&replaceAllImages=true"
        code = _jf_post(f"/Items/{item_id}/Refresh?{q}")
        if 200 <= code < 300:
            hits.append(label)
        else:
            bad.append(f"{label}（HTTP {code or '连不上'}）")

    iid = ids.get(_jf_side(coll))
    if iid:
        _do(iid, coll.name, False)
    for d in coll.iterdir():
        if not d.is_dir():
            continue
        sid = ids.get(_jf_side(d))
        if sid:
            _do(sid, f"{coll.name}/{d.name}", True)
    return hits, bad


# ---------------------------------------------------------------- 主流程

def sync_all(dry: bool = False, refresh_all: bool = False) -> dict:
    """扫一遍里番下所有合集，补齐封面与同名图，必要时刷新 Jellyfin。"""
    if not _LOCK.acquire(blocking=False):      # 上一轮还没跑完，直接跳过
        return {"skipped": "busy"}
    try:
        report = {"collections": 0, "poster": [], "links": 0, "missed": {}, "refresh": []}
        # ★ 第 45 轮：盘没挂上时 `collections()` 只会回一个空列表，与「真的没有合集」
        #   一模一样（红线 R2：读不到不许当成 0）。这里明写出来。
        if not ADULT_ROOT.is_dir():
            report["missing"] = str(ADULT_ROOT)
            report["refresh_skipped"] = "成人媒体库根不在（盘没挂上）"
            report["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _state["last"] = time.time()
            _state["report"] = report
            return report
        sublib = sublib_dir()
        if not sublib.is_dir():
            report["missing"] = str(sublib)
            report["refresh_skipped"] = f"子库目录不在：{SUBLIB}"
            report["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _state["last"] = time.time()
            _state["report"] = report
            return report
        touched = []
        cols = collections()
        for coll in cols:                        # 上轮没刷新成功的，这轮无条件补
            if str(coll) in _PENDING:
                touched.append(coll)
        for coll in cols:
            report["collections"] += 1
            if _migrate_poster(coll, dry) and coll not in touched:
                touched.append(coll)
            pool = cover_pool(coll)
            if _build_poster(coll, pool, dry, force=refresh_all):
                report["poster"].append(coll.name)
                touched.append(coll)
            elif refresh_all and coll not in touched:
                touched.append(coll)
            pairs, missed = match_episodes(coll)
            for v, c in pairs:
                if _hardlink(c, v.with_suffix(c.suffix), dry):
                    report["links"] += 1
                    if coll not in touched:
                        touched.append(coll)
            if missed:
                report["missed"][coll.name] = missed
        if touched and not dry:
            ids = _jf_paths()
            if not ids:
                # 图都建好了却不刷新，用户在 Jellyfin 里看不到变化 —— 必须说清为什么
                report["refresh_skipped"] = ("没配 JELLYFIN_API_KEY" if not JF_KEY
                                             else "Jellyfin 连不上（或库根 /media/adult 找不到）")
            for coll in touched:
                ok, bad = _refresh(coll, ids, dry)
                report["refresh"] += ok
                if bad:
                    report.setdefault("refresh_failed", []).extend(bad)
                    _PENDING.add(str(coll))      # 失败了下一轮必须重试
                else:
                    _PENDING.discard(str(coll))
            if not ids:                          # Jellyfin 侧 id 全没拿到
                _PENDING.update(str(c) for c in touched)
        report["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _state["last"] = time.time()
        _state["report"] = report
        return report
    finally:
        _LOCK.release()


def status() -> dict:
    r = dict(_state["report"])
    r["age"] = round(time.time() - _state["last"], 1) if _state["last"] else None
    return r


def brief_missed(missed: dict, per: int = 4) -> str:
    """把「没配上的」压成一行：每个合集最多列 per 个，再给总数。

    ★ 这一行原来把整个 dict 原样打印 —— 实测一次 6 KB（几百个文件名），
      日志直接没法读，真正的异常反而被淹掉。
    """
    out = []
    for name in list(missed or {}):
        items = list(missed.get(name) or [])
        head = "、".join(str(x)[:40] for x in items[:per])
        more = f" 等 {len(items)} 个" if len(items) > per else ""
        out.append(f"{str(name)[:40]}：{head}{more}")
    if len(out) > 6:
        out = out[:6] + [f"…共 {len(missed)} 个合集"]
    return "；".join(out)


def start(interval: float | None = None) -> bool:
    """常驻线程：新月份丢进 media 后，10 分钟内自动补封面。"""
    sec = float(interval or SWEEP_SEC)

    last_missing = [None]

    def loop():
        while True:
            try:
                rep = sync_all()
                miss = rep.get("missing")
                # ★ 2026-11-25：子库不存在时 sync_all 会立刻返回（红线 R2 的正确做法），
                #   但以前**一个字都不打**——这台机器上 里番 子库根本没有，于是这个
                #   线程每 10 分钟空转一次，谁也不知道它其实什么都没做。状态变了才说。
                if miss != last_missing[0]:
                    last_missing[0] = miss
                    if miss:
                        print(f"[adult-poster] 没在跑：{rep.get('refresh_skipped') or miss}"
                              f"（建好目录后自动开始）")
                    else:
                        print("[adult-poster] 子库出现了，开始维护封面")
                if rep.get("poster") or rep.get("links"):
                    print(f"[adult-poster] 补图：封面 {rep['poster']}，"
                          f"同名图 {rep['links']} 个")
                if rep.get("missed"):
                    print(f"[adult-poster] 没配上的（保留抽帧图）：{brief_missed(rep['missed'])}")
                if rep.get("refresh_failed"):
                    print(f"[adult-poster] Jellyfin 刷新失败（下一轮会重试）："
                          f"{rep['refresh_failed'][:3]}")
            except Exception as exc:      # noqa: BLE001
                print(f"[adult-poster] 异常 {type(exc).__name__}: {exc}")
            time.sleep(sec)

    threading.Thread(target=loop, name="adult-poster", daemon=True).start()
    return True


if __name__ == "__main__":
    import sys
    dry = "--dry" in sys.argv
    rep = sync_all(dry=dry, refresh_all="--refresh" in sys.argv)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
