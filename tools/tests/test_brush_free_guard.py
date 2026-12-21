#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：刷流免费期防计费止损（提前 5 分钟暂停 + 汇报 + 删除，含魔力商城免费与时区对齐）。"""

import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import brush  # noqa: E402


class _FakeQB:
    def __init__(self, alive_map=None, delete_ok=True):
        self.alive_map = dict(alive_map or {})
        self.delete_ok = delete_ok
        self.ops = []

    def pause(self, hashes):
        self.ops.append(("pause", hashes))
        return True

    def resume(self, hashes):
        self.ops.append(("resume", hashes))
        return True

    def call(self, path, data=None):
        self.ops.append(("call", path, dict(data or {})))
        if path.startswith("/api/v2/torrents/info?hashes="):
            h = path.split("hashes=", 1)[1]
            row = self.alive_map.get(h)
            import json
            return json.dumps([row] if row else [])
        if path == "/api/v2/torrents/info?tag=brush":
            import json
            return json.dumps(list(self.alive_map.values()))
        return "Ok."

    def delete_hashes(self, hashes, delete_files=True):
        self.ops.append(("delete", list(hashes), delete_files))
        if not self.delete_ok:
            raise RuntimeError("qB busy")
        for h in hashes:
            self.alive_map.pop(h, None)
        return True

    def add_brush_file(self, raw, filename, target_dir, info_hash="", dl_limit=0):
        self.ops.append(("add", info_hash, target_dir))
        return True


class TestBrushFreeGuard(unittest.TestCase):
    def setUp(self):
        self._saved_cfg = dict(brush._cfg)
        self._saved_items = dict(brush._state["items"])
        self._saved_keeps = dict(brush._keeps)
        self._saved_qb = brush._qb
        self._saved_detail = brush._detail
        self._saved_torrent = brush._torrent
        self._saved_cand = dict(brush._LAST_CAND)
        self._saved_cand_all = dict(brush._LAST_CAND_ALL)
        brush._state["items"] = {}
        brush._keeps = {}
        brush._LAST_CAND = {"ts": 0.0, "rows": []}
        brush._LAST_CAND_ALL = {"ts": 0.0, "rows": []}
        brush._cfg["enabled"] = True
        brush._cfg["brush_mode"] = "recycle"
        brush._cfg["proxy_guard"] = False

    def tearDown(self):
        brush._cfg.clear()
        brush._cfg.update(self._saved_cfg)
        brush._state["items"] = self._saved_items
        brush._keeps = self._saved_keeps
        brush._qb = self._saved_qb
        brush._detail = self._saved_detail
        brush._torrent = self._saved_torrent
        brush._LAST_CAND = self._saved_cand
        brush._LAST_CAND_ALL = self._saved_cand_all

    def test_extract_free_info_mall_single_free_and_utc8_tz(self):
        """魔力商城单种免费（discountEndTime 为空）必须精准解析 mallSingleFree.endDate，绝不当永久免费。"""
        now_cn = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        row = {
            "status": {
                "discount": "NORMAL",
                "discountEndTime": None,
                "mallSingleFree": {
                    "status": "ONGOING",
                    "endDate": "2026-12-21 16:00:00",
                },
            }
        }
        fi = brush._extract_free_info(row, now_ts=now_cn.timestamp())
        self.assertTrue(fi["is_free"])
        self.assertIsNotNone(fi["free_end"])
        self.assertAlmostEqual(fi["free_end"] - now_cn.timestamp(), 3600.0, delta=1.0)

        # UTC+8 时区解析校验：相同字符串与 UTC 07:00 比较应为 +1 小时而非 +9 小时
        utc_now = datetime(2026, 12, 21, 7, 0, 0, tzinfo=timezone.utc)
        dt = brush._parse_dt("2026-12-21 16:00:00")
        self.assertAlmostEqual((dt - utc_now).total_seconds(), 3600.0, delta=1.0)

    def test_clean_stops_and_drops_5min_before_free_end_in_archive_mode(self):
        """刷流并入库模式下，未下完且距免费结束不足 5 分钟：必须先 pause → reannounce → delete。"""
        h = "a" * 40
        now = time.time()
        fake_qb = _FakeQB(
            alive_map={
                h: {
                    "hash": h,
                    "name": "Test.Free.Archive",
                    "progress": 0.65,
                    "state": "downloading",
                    "save_path": "/data/d1/brush",
                    "content_path": "/data/d1/brush/Test.Free.Archive",
                    "size": 10 * 1024 ** 3,
                    "tags": "brush",
                }
            }
        )
        brush._qb = fake_qb
        brush._cfg["enabled"] = True
        brush._cfg["brush_mode"] = "archive"
        brush._state["items"][h] = {
            "hash": h,
            "tid": "10001",
            "name": "Test.Free.Archive",
            "size": 10 * 1024 ** 3,
            "save_path": "/data/d1/brush/Test.Free.Archive",
            "dir": "/data/d1/brush",
            "added": now - 1800,
            "free_end": now + 240.0,  # 仅剩 4 分钟（< 5 分钟安全缓冲）
            "mode": "normal",
        }

        with mock.patch.object(brush, "_on_brush_root", return_value=True), \
             mock.patch.object(brush, "_save"), \
             mock.patch.object(brush, "_rm_path", return_value=0), \
             mock.patch.object(brush, "_prune_dirs"):
            acted = brush.clean()

        self.assertEqual(acted, 1)
        self.assertNotIn(h, brush._state["items"])
        # 验证顺序：先在活动态 reannounce 结算免费流量，再 pause 止血，最后 delete
        op_names = [op[0] for op in fake_qb.ops if op[0] in ("pause", "delete") or (op[0] == "call" and "reannounce" in op[1])]
        self.assertEqual(op_names, ["call", "pause", "delete"])

    def test_clean_pauses_even_when_frozen_and_keeps_bypass(self):
        """冻结态（enabled=False）下未保留种距免费结束不足 5 分钟仍须强停；已手动保留（_keeps）不受影响。"""
        h_free = "b" * 40
        h_keep = "c" * 40
        now = time.time()
        fake_qb = _FakeQB(
            alive_map={
                h_free: {
                    "hash": h_free,
                    "name": "Frozen.Leaking",
                    "progress": 0.4,
                    "state": "downloading",
                    "save_path": "/data/d1/brush",
                    "content_path": "/data/d1/brush/Frozen.Leaking",
                    "size": 5 * 1024 ** 3,
                    "tags": "brush",
                },
                h_keep: {
                    "hash": h_keep,
                    "name": "User.Kept.Movie",
                    "progress": 0.4,
                    "state": "downloading",
                    "save_path": "/data/d1/brush",
                    "content_path": "/data/d1/brush/User.Kept.Movie",
                    "size": 5 * 1024 ** 3,
                    "tags": "brush",
                },
            }
        )
        brush._qb = fake_qb
        brush._cfg["enabled"] = False
        brush._keeps[h_keep] = {"hash": h_keep, "state": "claiming", "cat": "movies"}
        brush._state["items"][h_free] = {
            "hash": h_free, "tid": "10002", "name": "Frozen.Leaking",
            "save_path": "/data/d1/brush/Frozen.Leaking", "dir": "/data/d1/brush",
            "added": now - 1000, "free_end": now + 120.0,
        }
        brush._state["items"][h_keep] = {
            "hash": h_keep, "tid": "10003", "name": "User.Kept.Movie",
            "save_path": "/data/d1/brush/User.Kept.Movie", "dir": "/data/d1/brush",
            "added": now - 1000, "free_end": now - 60.0,
        }

        with mock.patch.object(brush, "_save"):
            acted = brush.clean()

        self.assertEqual(acted, 1)
        paused_hashes = [op[1] for op in fake_qb.ops if op[0] == "pause"]
        deleted_hashes = [op[1] for op in fake_qb.ops if op[0] == "delete"]
        self.assertEqual(paused_hashes, [h_free])
        self.assertEqual(deleted_hashes, [])
        self.assertEqual(brush._state["items"][h_free].get("hold"), "free_over")

    def test_manual_add_rejects_non_free_or_expiring_torrent(self):
        """手动按 tid 加种不在候选池时，必须实查详情并拦截非免费种或剩余不足 5 分钟的种子。"""
        brush._qb = _FakeQB()
        brush._torrent = lambda tid: {"raw": b"d4:infod4:name4:teste", "info_hash": "d" * 40, "name": "test"}

        # 1) 非免费种直接拦截
        brush._detail = lambda tid: {"id": tid, "name": "Paid.Movie", "size": 1024 ** 3, "status": {"discount": "NORMAL"}}
        ok, msg = brush.add("999001", by="manual")
        self.assertFalse(ok)
        self.assertIn("不是免费种", msg)

        # 2) 免费剩余不足 5 分钟直接拦截
        exp_str = (brush._now_cn() + timedelta(seconds=180)).strftime("%Y-%m-%d %H:%M:%S")
        brush._detail = lambda tid: {
            "id": tid, "name": "Almost.Expired", "size": 1024 ** 3,
            "status": {"discount": "FREE", "discountEndTime": exp_str},
        }
        ok2, msg2 = brush.add("999002", by="manual")
        self.assertFalse(ok2)
        self.assertIn("不足 5 分钟", msg2)


if __name__ == "__main__":
    unittest.main()
