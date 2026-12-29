#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""updater.py 版本比较、GitHub 更新检测与安全降级模式单元测试。"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import updater


class TestUpdater(unittest.TestCase):
    def setUp(self):
        self._saved_ver = os.environ.pop("APP_VERSION", None)
        with updater._LOCK:
            updater._CHECK_CACHE.clear()
            updater._UPDATE_JOB.update({
                "state": "idle",
                "target_version": "",
                "message": "",
                "error": "",
                "started_at": 0,
                "updated_at": 0,
            })

    def tearDown(self):
        updater._CANCEL_EV.clear()
        if self._saved_ver is not None:
            os.environ["APP_VERSION"] = self._saved_ver
        else:
            os.environ.pop("APP_VERSION", None)

    def test_current_version_reads_version_file_and_env(self):
        self.assertEqual(updater.current_version(), "2.10.10")
        os.environ["APP_VERSION"] = "v2.4.1"
        os.environ["APP_VERSION_OVERRIDE"] = "1"
        try:
            self.assertEqual(updater.current_version(), "2.4.1")
        finally:
            os.environ.pop("APP_VERSION_OVERRIDE", None)

    def test_semver_comparison(self):
        self.assertTrue(updater.is_newer("2.2.1", "2.2.0"))
        self.assertTrue(updater.is_newer("v2.3.0", "2.2.9"))
        self.assertFalse(updater.is_newer("2.2.0", "2.2.0"))
        self.assertFalse(updater.is_newer("2.1.4", "2.2.0"))
        self.assertFalse(updater.is_newer("invalid", "2.2.0"))

    def test_check_update_detects_newer_github_release(self):
        fake_release = {
            "latest_version": "9.9.9",
            "latest_tag": "v9.9.9",
            "release_name": "v9.9.9",
            "release_notes": "- 新特性 A\n- 修复 B",
            "release_url": "https://github.com/THEysh/cinema-hub/releases/tag/v9.9.9",
            "published_at": "2026-12-20T00:00:00Z",
            "source": "release",
        }
        with mock.patch.object(updater, "_fetch_latest_from_github", return_value=fake_release):
            res = updater.check_update(force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["current_version"], "2.10.10")
        self.assertEqual(res["latest_version"], "9.9.9")
        self.assertTrue(res["has_update"])
        self.assertIn("9.9.9", res["update_cmd"])

    def test_trigger_update_without_docker_sock_returns_manual_cmd(self):
        with mock.patch.object(updater, "docker_sock_available", return_value=False):
            res = updater.trigger_update("2.3.0")
        self.assertFalse(res["ok"])
        self.assertEqual(res["mode"], "manual")
        self.assertIn("docker compose pull finder", res["update_cmd"])

    def test_pull_with_retry_recovers_from_transient_eof(self):
        calls = {"n": 0}

        def fake_pull(repo, tag, timeout=600.0, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError('failed to copy: httpReadSeeker: failed open: Get "https://pkg-containers.githubusercontent.com/blob?sig=secret": EOF')

        with mock.patch.object(updater, "_rank_pull_candidates", side_effect=updater._candidate_pull_repos), \
             mock.patch.object(updater, "_docker_pull_with_progress", side_effect=fake_pull), \
             mock.patch.object(updater.time, "sleep"):
            ref = updater._pull_with_retry("ghcr.io/theysh/cinema-hub", "2.3.9", attempts=3)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(ref, "ghcr.io/theysh/cinema-hub:2.3.9")

    def test_pull_with_retry_falls_back_to_ghcr_mirror_and_retags(self):
        pulled_repos = []

        def fake_pull(repo, tag, timeout=600.0, **kwargs):
            pulled_repos.append(repo)
            if repo.startswith("ghcr.io/"):
                raise RuntimeError('failed to copy: httpReadSeeker: failed open: Get "https://pkg-containers.githubusercontent.com/blob?sig=x": EOF')

        with mock.patch.object(updater, "_rank_pull_candidates", side_effect=updater._candidate_pull_repos), \
             mock.patch.object(updater, "_docker_pull_with_progress", side_effect=fake_pull), \
             mock.patch.object(updater, "_retag_image", return_value=True) as mock_retag, \
             mock.patch.object(updater.time, "sleep"):
            ref = updater._pull_with_retry("ghcr.io/theysh/cinema-hub", "2.3.9", attempts=1)
        self.assertEqual(pulled_repos[0], "ghcr.io/theysh/cinema-hub")
        self.assertTrue(pulled_repos[1].startswith("ghcr.nju.edu.cn/"))
        mock_retag.assert_called_once_with("ghcr.nju.edu.cn/theysh/cinema-hub:2.3.9", "ghcr.io/theysh/cinema-hub", "2.3.9")
        self.assertEqual(ref, "ghcr.io/theysh/cinema-hub:2.3.9")

    def test_rank_pull_candidates_prefers_fastest_source_by_rtt(self):
        fake_rtts = {
            "ghcr.io": 1.2,
            "ghcr.nju.edu.cn": 0.08,
            "ghcr.m.daocloud.io": 0.25,
        }
        with mock.patch.object(updater, "_probe_registry_rtt", side_effect=lambda h, timeout=2.5: fake_rtts.get(h)):
            ranked = updater._rank_pull_candidates("ghcr.io/theysh/cinema-hub")
        self.assertEqual(ranked[0][0], "ghcr.nju.edu.cn/theysh/cinema-hub")
        self.assertEqual(ranked[1][0], "ghcr.m.daocloud.io/theysh/cinema-hub")
        self.assertEqual(ranked[2][0], "ghcr.io/theysh/cinema-hub")

    def test_pull_with_retry_switches_immediately_on_slow_pull(self):
        pulled = []

        def fake_pull(repo, tag, timeout=600.0, **kwargs):
            pulled.append((repo, kwargs.get("allow_slow_abort")))
            if repo.startswith("ghcr.io/"):
                raise updater._SlowPullError("too slow")

        with mock.patch.object(updater, "_rank_pull_candidates", side_effect=updater._candidate_pull_repos), \
             mock.patch.object(updater, "_docker_pull_with_progress", side_effect=fake_pull), \
             mock.patch.object(updater, "_retag_image", return_value=True):
            ref = updater._pull_with_retry("ghcr.io/theysh/cinema-hub", "2.6.2", attempts=2)
        # SlowPullError should immediately switch without retrying the same slow source
        self.assertEqual(len(pulled), 2)
        self.assertEqual(pulled[0], ("ghcr.io/theysh/cinema-hub", True))
        self.assertEqual(pulled[1][0], "ghcr.nju.edu.cn/theysh/cinema-hub")
        self.assertEqual(ref, "ghcr.io/theysh/cinema-hub:2.6.2")

    def test_cancel_update_aborts_pulling_and_blocks_recreating(self):
        updater._set_job("pulling", "拉取中...", "", target_version="2.6.1", progress=25)
        updater._CANCEL_EV.clear()
        res = updater.cancel_update()
        self.assertTrue(res["ok"])
        self.assertEqual(updater.get_update_status()["state"], "cancelled")
        self.assertTrue(updater._CANCEL_EV.is_set())

        # During recreating, cancel must be rejected to protect container switch
        updater._set_job("recreating", "重建容器中...", "", target_version="2.6.1", progress=90)
        res2 = updater.cancel_update()
        self.assertFalse(res2["ok"])
        self.assertIn("无法取消", res2["error"])


if __name__ == "__main__":
    unittest.main()
