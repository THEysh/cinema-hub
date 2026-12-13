#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量为 adult/movies 下所有已刮削影片预先生成 8×8（64帧）时间轴拼图缓存。

用法（容器内）：
    docker exec finder python3 /app/pregen_adult_previews.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jav_meta
import server


def main():
    res = server.adult_movies_list(force=True)
    items = res.get("items") or []
    total = len(items)
    print(f"[pregen] 共发现 {total} 部成人影片，开始批量预生成 8×8（64帧）拼图…", flush=True)

    done = 0
    skipped = 0
    failed = 0
    t_all = time.time()

    for idx, it in enumerate(items, 1):
        code = it.get("code") or it.get("name") or "?"
        vids = it.get("videos") or []
        if not vids:
            skipped += 1
            continue
        rel = vids[0].get("rel") or ""
        fpath = server._adult_resolve_file(rel)
        if not fpath or not os.path.isfile(fpath):
            failed += 1
            print(f"[{idx}/{total}] {code}: 文件不存在 ({rel})", flush=True)
            continue

        # 已有缓存直接秒过
        if jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=False):
            skipped += 1
            continue

        t0 = time.time()
        info = jav_meta.get_preview_sheet(fpath, cols=8, rows=8, generate=True)
        dt = time.time() - t0
        if info and info.get("img_path") and os.path.isfile(info["img_path"]):
            done += 1
            kb = os.path.getsize(info["img_path"]) / 1024.0
            print(
                f"[{idx}/{total}] {code}: 完成 ({dt:.1f}s, {kb:.0f} KB, "
                f"{info.get('cols', 8) * info.get('cell_w', 320)}x{info.get('rows', 8) * info.get('cell_h', 180)})",
                flush=True,
            )
        else:
            failed += 1
            print(f"[{idx}/{total}] {code}: 生成失败 ({dt:.1f}s)", flush=True)

    elapsed = time.time() - t_all
    print(
        f"[pregen] 全部完成！耗时 {elapsed:.1f}s | 新生成 {done} | 已有缓存跳过 {skipped} | 失败 {failed}",
        flush=True,
    )


if __name__ == "__main__":
    main()
