#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for tools/disk_manager.py (multi-disk UI config, slot immutability, safe removal)."""

import os
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import disk_manager


class TestDiskManager(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sd = self.tmp.name
        self.running = [
            {"id": "d1", "root": "/data", "label": "I盘"},
            {"id": "d2", "root": "/data2", "label": "H盘"},
        ]
        self.hosts = ["I:/lib", "H:/lib"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_disk_id_stable(self):
        self.assertEqual(disk_manager.parse_disk_id_from_root("/data"), "d1")
        self.assertEqual(disk_manager.parse_disk_id_from_root("/data2"), "d2")
        self.assertEqual(disk_manager.parse_disk_id_from_root("/data3"), "d3")
        self.assertEqual(disk_manager.parse_disk_id_from_root("/data/d4"), "d4")

    def test_path_validation(self):
        self.assertEqual(disk_manager.normalize_host_path(r"j:\lib\\"), "J:/lib")
        self.assertEqual(disk_manager.normalize_host_path("/mnt/disk3/lib/"), "/mnt/disk3/lib")
        with self.assertRaises(ValueError):
            disk_manager.normalize_host_path("J:/")
        with self.assertRaises(ValueError):
            disk_manager.normalize_host_path("J:/a/../b")
        with self.assertRaises(ValueError):
            disk_manager.normalize_host_path("relative/path")

    def test_bootstrap_add_remove_slot_never_renumbered(self):
        cfg = disk_manager.load_config(self.running, self.hosts, state_dir=self.sd)
        self.assertEqual([d["id"] for d in cfg["disks"]], ["d1", "d2"])
        diff = disk_manager.compute_diff(cfg, self.running, self.hosts)
        self.assertFalse(diff["pending_restart"])

        # Add d3
        d3 = disk_manager.add_disk("J:/lib", label="J盘扩展", running_disks=self.running,
                                   host_roots=self.hosts, state_dir=self.sd)
        self.assertEqual(d3["id"], "d3")
        self.assertEqual(d3["mount"], "/data3")
        self.assertEqual(d3["jf_mount"], "/media3")

        # Duplicate path or same physical drive letter rejected
        with self.assertRaises(ValueError):
            disk_manager.add_disk("j:\\lib", running_disks=self.running,
                                  host_roots=self.hosts, state_dir=self.sd)
        with self.assertRaises(ValueError):
            disk_manager.add_disk("I:/cinema-hub", running_disks=self.running,
                                  host_roots=self.hosts, state_dir=self.sd)

        # Remove d2: d3 stays d3, next add gets d4!
        disk_manager.remove_disk("d2", running_disks=self.running,
                                 host_roots=self.hosts, state_dir=self.sd)
        d4 = disk_manager.add_disk("K:/lib", running_disks=self.running,
                                   host_roots=self.hosts, state_dir=self.sd)
        self.assertEqual(d4["id"], "d4")
        self.assertEqual(d4["mount"], "/data4")

        # Primary d1 cannot be removed
        with self.assertRaises(ValueError):
            disk_manager.remove_disk("d1", running_disks=self.running,
                                     host_roots=self.hosts, state_dir=self.sd)

        # Diff reflects changes
        cfg2 = disk_manager.load_config(self.running, self.hosts, state_dir=self.sd)
        diff2 = disk_manager.compute_diff(cfg2, self.running, self.hosts)
        self.assertTrue(diff2["pending_restart"])
        self.assertEqual(diff2["pending_by_id"]["d2"], "remove")
        self.assertEqual(diff2["pending_by_id"]["d3"], "add")
        self.assertEqual(diff2["pending_by_id"]["d4"], "add")

        # Revert restores running mounts cleanly
        disk_manager.revert_pending(self.running, self.hosts, state_dir=self.sd)
        cfg3 = disk_manager.load_config(self.running, self.hosts, state_dir=self.sd)
        diff3 = disk_manager.compute_diff(cfg3, self.running, self.hosts)
        self.assertFalse(diff3["pending_restart"])
        self.assertEqual([d["id"] for d in cfg3["disks"]], ["d1", "d2"])

    def test_readonly_mode_and_last_writable_guard(self):
        disk_manager.load_config(self.running, self.hosts, state_dir=self.sd)
        entry, restart = disk_manager.update_disk(
            "d2", mode="ro", running_disks=self.running,
            host_roots=self.hosts, state_dir=self.sd)
        self.assertFalse(restart)
        self.assertEqual(entry["mode"], "ro")
        self.assertFalse(disk_manager.is_disk_writable("d2", state_dir=self.sd))
        self.assertTrue(disk_manager.is_disk_writable("d1", state_dir=self.sd))

        # Cannot set last writable disk (d1) to ro
        with self.assertRaises(ValueError):
            disk_manager.update_disk("d1", mode="ro", running_disks=self.running,
                                     host_roots=self.hosts, state_dir=self.sd)

        # Live online disk path change is blocked by default to protect seeding & library
        from unittest import mock as _mock
        with _mock.patch.object(disk_manager.os.path, "isdir", return_value=True):
            with self.assertRaises(ValueError):
                disk_manager.update_disk(
                    "d1", host_path="M:/lib", running_disks=self.running,
                    host_roots=self.hosts, state_dir=self.sd)

        # Explicit allow_live_rebind=True allows controlled migration and sets restart flag
        entry2, restart2 = disk_manager.update_disk(
            "d1", host_path="M:/lib", running_disks=self.running,
            host_roots=self.hosts, state_dir=self.sd, allow_live_rebind=True)
        self.assertTrue(restart2)
        self.assertEqual(entry2["host_path"], "M:/lib")

    def test_removed_jf_roots_only_after_unmounted(self):
        disk_manager.load_config(self.running, self.hosts, state_dir=self.sd)
        disk_manager.remove_disk("d2", running_disks=self.running,
                                 host_roots=self.hosts, state_dir=self.sd)
        # While d2 is still mounted in running container, DO NOT prune Jellyfin path yet
        self.assertEqual(disk_manager.removed_jf_roots(self.running, state_dir=self.sd), [])
        # Once container restarts without d2, /media2 is eligible for safe Jellyfin pruning
        after_restart = [{"id": "d1", "root": "/data", "label": "I盘"}]
        self.assertEqual(disk_manager.removed_jf_roots(after_restart, state_dir=self.sd), ["/media2"])


if __name__ == "__main__":
    unittest.main()
