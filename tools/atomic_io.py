# -*- coding: utf-8 -*-
"""统一的原子文件写盘工具（兼容 Windows Docker 挂载卷 / 9P 文件系统偶发文件锁）。

问题背景：
  在 Windows Docker Desktop / 9P 挂载卷上，短时间内高频 `os.replace(tmp, path)`
  偶发触发 `PermissionError: [WinError 32] 另一个程序正在使用此文件` 或 `[WinError 5]`。
  统一通过指数退避重试 + 自动清理临时文件，彻底消除偶发状态写盘失败与 `.tmp` 残留。
"""

import json
import os
import threading
import time

_RETRY_DELAYS = (0.02, 0.05, 0.12, 0.25)


def atomic_replace(src: str, dst: str, retries: int = 4) -> None:
    """带短退避重试的原子替换 os.replace(src, dst)。"""
    n = max(0, int(retries))
    last_exc = None
    for attempt in range(n + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt >= n:
                raise
            delay = _RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)]
            time.sleep(delay)
    if last_exc:
        raise last_exc


def atomic_write_text(path: str, text: str, encoding: str = "utf-8", retries: int = 4) -> None:
    """先写入同目录唯一临时文件并 flush，再带重试原子替换目标文件。"""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
    try:
        with open(tmp, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
        atomic_replace(tmp, path, retries=retries)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def atomic_write_json(path: str, obj, indent: int = 2, retries: int = 4) -> None:
    """原子写入 JSON 文件（UTF-8，保留中文，带 Windows/9P 写锁重试）。"""
    payload = json.dumps(obj, ensure_ascii=False, indent=indent)
    atomic_write_text(path, payload, encoding="utf-8", retries=retries)
