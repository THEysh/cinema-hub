"""organizer 的两条数据安全回归测试（不碰生产 data，全程在临时目录里跑）。

跑法：  python tools/tests/test_organizer_conflict.py

覆盖两个曾经会造成数据损失的 bug：

1. **重名冲突被当成「自己的文件」**（P0）
   同一个剧集/电影被下过两次时，两条记录会算出同一个库内路径。hardlink()
   发现目标已存在**且 inode 不同**时返回 "conflict" —— 一个字节都没建。
   旧代码仍然把它写进 files/target，等于替别人认领了这份文件；之后删本条
   记录会 os.remove 掉那条记录的库文件，target 随即消失、_detect_stale 判
   "gone"，再把那条的种子和下载源一起删掉。现在 conflict 一律不进 files、
   不当 target。

2. **失败记录永久挡住自己重试**（P1）
   入库失败时记录被写进 organized；下一轮 organize_entry 看到「这条路径
   已有记录」就转 _topup_entry，而失败记录没有 files/kind/dest，
   _topup_flat 找不到根目录直接 return None —— 一次瞬时失败就让这条下载
   永久不入库，面板还显示「没有待入库」。现在失败记录带 next_try，到点重试。
"""

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import organizer as o                                          # noqa: E402

FAILED = []


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILED.append(msg)


def setup_sandbox(tmp):
    """把所有「盘根 / 库根 / 状态文件」重定向到临时目录。"""
    dl = os.path.join(tmp, "downloads")
    media = os.path.join(tmp, "media")
    o.DISKS[:] = [{"id": "d1", "root": tmp, "label": "d1"}]
    o.DISK_DL.clear()
    o.DISK_DL["d1"] = dl
    o.DISK_TEMP.clear()
    o.DISK_TEMP["d1"] = os.path.join(tmp, "temp_dl")
    for k in list(o.KIND_DIRS):
        o.KIND_DIRS[k] = os.path.join(media, k)
    o.DL_DIR = dl
    o.STATE_FILE = os.path.join(tmp, "organized.json")
    o._state = {"organized": {}, "jf_ts": 0, "ignored": set()}
    # _entry_ready 要求文件 mtime 静置 SETTLE_SECONDS 秒（默认 45）才算写完，
    # 测试里把静置期设成 0，否则每个用例都要空等 45 秒。
    o.SETTLE_SECONDS = 0
    # 断网：不让识别链真的去打 TMDB / qB，否则测试结果不确定
    o._tmdb_movie = lambda name: None
    o.tmdb_show = lambda name: None
    o.entry_hash = lambda name: ""
    return dl, media


def make_entry(dl, name):
    d = os.path.join(dl, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name + ".mkv")
    # 内容要带真容器的头：入库前的「容器魔数闸门」会把头认不出来的文件挡在库外，
    # 用纯 filler 会得到「文件头不对」而不是走到本文件要测的逻辑。
    with open(p, "wb") as fh:
        fh.write(b"\x1a\x45\xdf\xa3" + b"A" * 1020)
    return d, p


def test_conflict_not_claimed(tmp):
    print("\n[1] 目标路径已被别的条目占用 → 不得认领")
    dl, media = setup_sandbox(tmp)
    entry, _src = make_entry(dl, "Test.Movie.2020")

    # 别人的库文件已经占住了这个目标名（不同 inode = 真冲突）
    other_dir = os.path.join(media, "movies", "Test.Movie.2020")
    os.makedirs(other_dir, exist_ok=True)
    occupied = os.path.join(other_dir, "Test.Movie.2020.mkv")
    with open(occupied, "wb") as fh:
        fh.write(b"B" * 2048)

    rec = o.organize_entry(entry, "movies", infer_kind=False)

    check(rec is not None, "返回了记录")
    if not rec:
        return
    check(rec.get("ok") is False, "记为失败（ok=False），不是假成功")
    check("占用" in (rec.get("error") or ""), "错误信息说明是重名冲突")
    check(not rec.get("files"), "files 为空 —— 没有把别人的文件记成自己的")
    check(rec.get("next_try", 0) > 0, "带 next_try，到点会重试")

    with open(occupied, "rb") as fh:
        still = fh.read()
    check(still == b"B" * 2048, "别人的库文件内容没被改动")
    check(sorted(os.listdir(other_dir)) == ["Test.Movie.2020.mkv"],
          "没有在目标目录里多建出带序号的文件")

    # 记录里绝不能出现这个路径，否则删除时会连带删掉别人的片子
    claimed = {f.get("to") for f in (rec.get("files") or [])}
    check(occupied not in claimed, "占用的路径不在本条记录的 files 里")


def test_failed_record_retries(tmp):
    print("\n[2] 失败记录不再永久挡住自己重试")
    dl, media = setup_sandbox(tmp)
    entry, src = make_entry(dl, "Retry.Movie.2021")

    other_dir = os.path.join(media, "movies", "Retry.Movie.2021")
    os.makedirs(other_dir, exist_ok=True)
    occupied = os.path.join(other_dir, "Retry.Movie.2021.mkv")
    with open(occupied, "wb") as fh:
        fh.write(b"C" * 512)

    rec1 = o.organize_entry(entry, "movies")
    check(rec1 and rec1.get("ok") is False, "第一次：冲突，失败")
    # 模拟 scan_once 把失败记录写进 organized（真实流程就是这样）
    o._state["organized"][entry] = dict(rec1 or {}, next_try=0)

    # 退避期内不重跑
    o._state["organized"][entry]["next_try"] = 9e9
    check(o.organize_entry(entry, "movies") is None, "退避期内直接跳过（不刷日志）")

    # 障碍消失 + 退避到期 → 必须能真正入库
    os.remove(occupied)
    o._state["organized"][entry]["next_try"] = 0
    rec2 = o.organize_entry(entry, "movies")
    check(rec2 is not None and rec2.get("ok") is True, "障碍消失后重试成功")
    if rec2:
        tgt = rec2.get("target") or ""
        check(tgt and os.path.exists(tgt), "target 指向真实存在的库文件")
        check(os.path.getsize(tgt) == 1024, "库文件内容完整（1024 字节）")


def test_normal_organize(tmp):
    print("\n[3] 无冲突时照常入库（确认改动没把正常路径搞坏）")
    dl, media = setup_sandbox(tmp)
    entry, src = make_entry(dl, "Normal.Movie.2022")

    rec = o.organize_entry(entry, "movies")
    check(rec is not None and rec.get("ok") is True, "入库成功")
    if not rec:
        return
    tgt = rec.get("target") or ""
    check(tgt.endswith("Normal.Movie.2022.mkv"), "target 指向视频文件")
    check(os.path.exists(tgt), "文件真的落盘了")
    check(os.path.samefile(src, tgt), "是硬链接（同 inode），不是复制")


def test_single_episode_sidecar_names(tmp):
    print("\n[4] 单集剧集：多语言字幕不能被改成同一个主干名")
    dl, media = setup_sandbox(tmp)
    d = os.path.join(dl, "Show.S01E01.1080p")
    os.makedirs(d, exist_ok=True)
    for fn in ("Show.S01E01.1080p.mkv", "Show.S01E01.1080p.chs.srt",
               "Show.S01E01.1080p.cht.srt"):
        # 视频要给真魔数（入库前的魔数闸门会挡纯填充），字幕是纯文本不查
        head = b"\x1a\x45\xdf\xa3" if fn.endswith(".mkv") else b""
        with open(os.path.join(d, fn), "wb") as fh:
            fh.write(head + b"A" * (512 - len(head)))

    rec = o.organize_entry(d, "tv")
    check(rec is not None and rec.get("ok") is True, "入库成功")
    if not rec:
        return
    names = sorted(os.path.basename(f.get("to") or "") for f in rec["files"])
    print("     落库文件名：", names)
    check(any(n.endswith(" S01E01.mkv") for n in names), "主视频统一命名")
    chs = [n for n in names if n.endswith(".chs.srt")]
    cht = [n for n in names if n.endswith(".cht.srt")]
    check(len(chs) == 1 and chs[0].startswith("Show S01E01"),
          "简中字幕保留 .chs 且主干与视频一致（Jellyfin 能关联上）")
    check(len(cht) == 1 and cht[0].startswith("Show S01E01"),
          "繁中字幕保留 .cht（两个语言各自独立，不再撞名）")


def test_dedupe_double_link(tmp):
    """同一个源文件被链了两份 → 只留 target 那份，多余链接摘掉并记 dropped。

    真实来由：`Blades.of.the.Guardians….mkv` 先按原名平铺链了一份，识别出
    「镖人：风起大漠 (2026)」之后又链了正名那份，两份同 inode，Jellyfin 把
    同一部电影显示成两个条目。
    """
    print("[5] 同一个文件被链两份")
    dl, media = setup_sandbox(tmp)
    src_dir, src = make_entry(dl, "Blades.of.the.Guardians.2026.1080p")
    dest_dir = os.path.join(media, "movies", "镖人：风起大漠 (2026)")
    os.makedirs(dest_dir, exist_ok=True)
    ugly = os.path.join(dest_dir, os.path.basename(src))
    pretty = os.path.join(dest_dir, "镖人：风起大漠 (2026).mkv")
    for dst in (ugly, pretty):
        if os.path.exists(dst):
            os.unlink(dst)
        os.link(src, dst)

    rec = {"src": os.path.basename(src_dir), "kind": "movies", "target": pretty,
           "files": [{"from": os.path.basename(src), "to": ugly, "state": "exists"},
                     {"from": os.path.basename(src), "to": pretty, "state": "linked"}]}
    out = o._dedupe_linked(rec)
    tos = [f["to"] for f in out["files"]]
    check(len(tos) == 1, "库里只剩一份链接（%d 份）" % len(tos))
    check(tos and tos[0] == pretty, "留下的是正名那份")
    check(not os.path.exists(ugly), "原名那份已从库里摘掉")
    check(os.path.exists(pretty), "正名那份还在")
    check(os.path.exists(src), "下载区源文件没动（还要做种）")
    check(os.path.basename(src) in (out.get("dropped") or []),
          "摘掉的名字进了 dropped（否则下一轮会链回来）")
    check(out.get("target") == pretty, "target 仍指向正名那份")

    # 再加一条字幕：不该被这条规则碰到
    sub = os.path.join(dest_dir, "镖人：风起大漠 (2026).chs.srt")
    open(sub, "w", encoding="utf-8").write("1\n")
    rec2 = {"src": "x", "target": pretty,
            "files": [{"from": os.path.basename(src), "to": pretty, "state": "linked"},
                      {"from": "a.chs.srt", "to": sub, "state": "linked"}]}
    out2 = o._dedupe_linked(rec2)
    check(len(out2["files"]) == 2, "只有一份视频时不触发去重")
    check(not out2.get("dropped"), "没动过 dropped")

    # 同名但不同 inode（真的两个不同文件）：一个都不能删
    other = os.path.join(dest_dir, "另一份.mkv")
    open(other, "wb").write(b"\x1a\x45\xdf\xa3" + b"B" * 64)
    rec3 = {"src": "y", "target": pretty,
            "files": [{"from": os.path.basename(src), "to": pretty, "state": "linked"},
                      {"from": os.path.basename(src), "to": other, "state": "exists"}]}
    before = sorted(os.listdir(dest_dir))
    out3 = o._dedupe_linked(rec3)
    check(len(out3["files"]) == 2, "inode 不同的同名文件不算重复")
    check(sorted(os.listdir(dest_dir)) == before, "盘上一个文件都没动")


def main():
    for fn in (test_conflict_not_claimed, test_failed_record_retries,
               test_normal_organize, test_single_episode_sidecar_names,
               test_dedupe_double_link):
        tmp = tempfile.mkdtemp(prefix="orgtest_")
        try:
            fn(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILED:
        print("失败 %d 项：" % len(FAILED))
        for m in FAILED:
            print("  -", m)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    # 导入侧有后台 daemon 线程（TMDB hosts 刷新等），直接 sys.exit 会在解释器
    # finalize 阶段和它抢 stdout 锁而 abort（见 test_state_backup.py 的说明）。
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_rc)
