#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归测试：运行时配置持久化（settings_store）、热重载、连通性测试与目录浏览。"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import settings_store as ss


class _MockServiceHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A002
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace")
        if self.path == "/api/v2/auth/login":
            if "username=admin&password=secret123" in body:
                self.send_response(200)
                self.send_header("Set-Cookie", "SID=mock_cookie; Path=/")
                self.end_headers()
                self.wfile.write(b"Ok.")
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Fails.")
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self):
        if self.path == "/api/v2/app/version":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"v5.0.3")
            return
        if self.path == "/System/Info/Public":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps({"ServerName": "HomeNAS", "ProductName": "Jellyfin Server", "Version": "10.10.3"}).encode()
            )
            return
        if self.path == "/System/Info":
            auth = self.headers.get("Authorization") or ""
            if 'Token="jf-good-key"' in auth or self.headers.get("X-Emby-Token") == "jf-good-key":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"ServerName": "HomeNAS", "Version": "10.10.3"}).encode())
                return
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/api/v1/indexer":
            if self.headers.get("X-Api-Key") == "prw-good-key":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps([{"enable": True}, {"enable": False}]).encode())
                return
            self.send_response(401)
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cinema_settings_")
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("QB_PASS", "JELLYFIN_API_KEY", "TMDB_API_KEY", "MTEAM_API_KEY",
                      "PROWLARR_API_KEY", "FINDER_USER", "FINDER_PASS", "QB_URL")
        }
        for k in self._saved_env:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_needs_setup_logic(self):
        # 全新空白环境（即使内置了公共默认 TMDB Key）-> 仍需弹出首次开机向导
        self.assertTrue(ss.needs_setup(self.tmp))
        vals0, srcs0, _ = ss.effective_values(self.tmp)
        self.assertEqual(vals0["tmdb_api_key"], ss.DEFAULT_PUBLIC_TMDB_KEY)
        self.assertEqual(srcs0["tmdb_api_key"], "default")

        # 全新状态目录若 .env 已配任意核心密钥 -> 首次一次性迁移入 settings.json，老用户不打扰
        with tempfile.TemporaryDirectory() as tmp_env:
            os.environ["QB_PASS"] = "env-pass"
            self.assertFalse(ss.needs_setup(tmp_env))
            os.environ.pop("QB_PASS", None)

        # 跳过向导后不再弹出
        snap = ss.update_settings({"skip_setup": True}, self.tmp)
        self.assertFalse(snap["needs_setup"])
        self.assertTrue(snap["setup_completed"])

    def test_secret_masking_and_preserve(self):
        os.environ["TMDB_API_KEY"] = "env_tmdb_key_123456"
        snap0 = ss.public_snapshot(self.tmp)
        self.assertEqual(snap0["values"]["tmdb_api_key"], "")
        self.assertTrue(snap0["secrets"]["tmdb_api_key"]["is_set"])
        self.assertEqual(snap0["secrets"]["tmdb_api_key"]["source"], "file")
        self.assertNotIn("123456", snap0["secrets"]["tmdb_api_key"]["masked"])

        # 保存新密钥并掩码显示
        snap1 = ss.update_settings({
            "values": {
                "qb_url": "http://192.168.1.10:8080/",
                "qb_pass": "super_secret_qb",
                "tmdb_api_key": "",  # 留空表示不覆盖已有 env
            }
        }, self.tmp)
        self.assertEqual(snap1["values"]["qb_url"], "http://192.168.1.10:8080")
        self.assertEqual(snap1["values"]["qb_pass"], "")
        self.assertTrue(snap1["secrets"]["qb_pass"]["is_set"])
        self.assertEqual(snap1["secrets"]["qb_pass"]["source"], "file")
        self.assertNotIn("super_secret", snap1["secrets"]["qb_pass"]["masked"])

        # 二次提交空密码不清空已保存密码
        ss.update_settings({"values": {"qb_user": "myadmin", "qb_pass": ""}}, self.tmp)
        vals, _src, _raw = ss.effective_values(self.tmp)
        self.assertEqual(vals["qb_user"], "myadmin")
        self.assertEqual(vals["qb_pass"], "super_secret_qb")

        # 显式 clear_secrets 才清空
        ss.update_settings({"values": {}, "clear_secrets": ["qb_pass"]}, self.tmp)
        vals2, _src2, _raw2 = ss.effective_values(self.tmp)
        self.assertEqual(vals2["qb_pass"], "")

    def test_validation_guards(self):
        # 禁止半套管理员认证
        with self.assertRaises(ValueError):
            ss.update_settings({"values": {"finder_user": "admin", "finder_pass": ""}}, self.tmp)
        # 禁止非法 URL 协议
        with self.assertRaises(ValueError):
            ss.update_settings({"values": {"qb_url": "file:///etc/passwd"}}, self.tmp)
        # 禁止路径穿越
        with self.assertRaises(ValueError):
            ss.update_settings({"values": {"dl_dir": "/data/../../etc"}}, self.tmp)
        # 禁止跨卷子目录（会破坏硬链接与做种）
        with self.assertRaises(ValueError):
            ss.update_settings({"values": {"movie_dir": "/tmp/movies"}}, self.tmp)
        # 禁止 Docker 容器内保存 localhost 服务地址
        old_in_docker = ss._in_docker
        ss._in_docker = lambda: True
        try:
            with self.assertRaises(ValueError):
                ss.update_settings({"values": {"jellyfin_url": "http://localhost:26296"}}, self.tmp)
        finally:
            ss._in_docker = old_in_docker

    def test_runtime_hot_reload(self):
        class DummyQB:
            def __init__(self):
                self.dropped = 0

            def _drop_session(self):
                self.dropped += 1

        class DummyServer:
            QB_URL = "http://qbittorrent:8080"
            QB_USER = "admin"
            QB_PASS = ""
            QB_PUBLIC_URL = ""
            SAVE_PATH = "/data/downloads"
            FINDER_USER = ""
            FINDER_PASS = ""
            JELLYFIN_PUBLIC_URL = ""
            PROWLARR_URL = "http://prowlarr:9696"
            PROWLARR_KEY = ""
            STREAM_INTERNAL = "http://streamer:8900"
            TMDB_PROXY = ""
            MTEAM_API_KEY = ""
            MTEAM_HOSTS = ["api2.m-team.cc"]
            QB_CLIENT = DummyQB()

            @staticmethod
            def _mteam_host_list(raw):
                return [x.strip() for x in raw.split(",") if x.strip()]

        class DummyOrg:
            JF_URL = "http://jellyfin:8096"
            JF_KEY = ""
            JF_MEDIA_ROOT = "/media"
            TMDB_KEYS = []
            TMDB_API_KEY = ""
            TMDB_PROXY = ""
            DL_DIR = "/data/downloads"
            KIND_DIRS = {"movies": "/data/media/movies", "tv": "/data/media/tv", "adult": "/data/media/adult"}
            ADULT_DEFAULT_SUB = "里番"
            _TMDB_KEY_STATE = {"old": {"until": 999}}

            @staticmethod
            def _parse_tmdb_keys(raw):
                return [x.strip() for x in raw.split(",") if x.strip()]

        ss.update_settings({
            "values": {
                "qb_url": "http://192.168.1.20:8080",
                "qb_pass": "newpass",
                "jellyfin_url": "http://192.168.1.20:8096",
                "jellyfin_api_key": "jfkey123",
                "tmdb_api_key": "k1,k2",
                "movie_dir": "/data/media/films",
            }
        }, self.tmp)

        srv, org = DummyServer(), DummyOrg()
        ss.apply_to_runtime(srv, org, self.tmp)
        self.assertEqual(srv.QB_URL, "http://192.168.1.20:8080")
        self.assertEqual(srv.QB_PASS, "newpass")
        self.assertEqual(srv.QB_CLIENT.dropped, 1)
        self.assertEqual(org.JF_URL, "http://192.168.1.20:8096")
        self.assertEqual(org.JF_KEY, "jfkey123")
        self.assertEqual(org.TMDB_KEYS, ["k1", "k2"])
        self.assertEqual(org.KIND_DIRS["movies"], "/data/media/films")
        self.assertEqual(org._TMDB_KEY_STATE, {})

    def test_connection_testers(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockServiceHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base = f"http://127.0.0.1:{port}"
        try:
            r_qb = ss.test_connection("qb", {"qb_url": base, "qb_user": "admin", "qb_pass": "secret123"}, self.tmp)
            self.assertTrue(r_qb["ok"], r_qb)
            self.assertEqual(r_qb["version"], "v5.0.3")

            r_qb_bad = ss.test_connection("qb", {"qb_url": base, "qb_user": "admin", "qb_pass": "wrong"}, self.tmp)
            self.assertFalse(r_qb_bad["ok"])

            r_jf = ss.test_connection("jellyfin", {"jellyfin_url": base, "jellyfin_api_key": "jf-good-key"}, self.tmp)
            self.assertTrue(r_jf["ok"], r_jf)
            self.assertEqual(r_jf["server_name"], "HomeNAS")

            # 禁止非 http/https 协议
            r_ssrf = ss.test_connection("jellyfin", {"jellyfin_url": "file:///etc/passwd", "jellyfin_api_key": "x"}, self.tmp)
            self.assertFalse(r_ssrf["ok"])

            # Docker 内 localhost 连接失败时，给出明确原因和 suggested_url
            import socket as _sk
            _s = _sk.socket()
            _s.bind(("127.0.0.1", 0))
            unused_port = _s.getsockname()[1]
            _s.close()
            r_loop = ss.test_connection("jellyfin", {"jellyfin_url": f"http://localhost:{unused_port}", "jellyfin_api_key": "jf-good-key"}, self.tmp)
            self.assertFalse(r_loop["ok"])
            self.assertIn("localhost", r_loop.get("error", ""))
            self.assertTrue(r_loop.get("suggested_url"), r_loop)
            self.assertEqual(r_loop.get("suggested_field"), "jellyfin_url")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_safe_directory_browser(self):
        root = tempfile.mkdtemp(prefix="cinema_browse_")
        os.makedirs(os.path.join(root, "downloads"), exist_ok=True)
        os.makedirs(os.path.join(root, "media", "movies"), exist_ok=True)
        os.makedirs(os.path.join(root, ".hidden"), exist_ok=True)

        res = ss.browse_dirs(root, extra_roots=[root])
        self.assertTrue(res["ok"])
        names = [d["name"] for d in res["dirs"]]
        self.assertIn("downloads", names)
        self.assertIn("media", names)
        self.assertNotIn(".hidden", names)

        # 越界浏览应被拒绝
        outside = tempfile.mkdtemp(prefix="cinema_outside_")
        with self.assertRaises(PermissionError):
            ss.browse_dirs(outside, extra_roots=[root])

    def test_detect_jellyfin_and_safe_host(self):
        self.assertTrue(ss._is_safe_scan_host("192.168.1.50"))
        self.assertTrue(ss._is_safe_scan_host("10.0.0.8"))
        self.assertTrue(ss._is_safe_scan_host("host.docker.internal"))
        self.assertTrue(ss._is_safe_scan_host("jellyfin"))
        self.assertFalse(ss._is_safe_scan_host("169.254.169.254"))
        self.assertFalse(ss._is_safe_scan_host("example.com"))

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockServiceHandler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        old_in_docker = ss._in_docker
        old_ports = ss._COMMON_JF_PORTS
        ss._in_docker = lambda: False
        ss._COMMON_JF_PORTS = (port,)
        try:
            res = ss.detect_jellyfin_services(hint_url=f"http://127.0.0.1:{port}", override_state_dir=self.tmp, timeout=1.0)
            self.assertTrue(res["ok"])
            self.assertTrue(len(res["found"]) >= 1, res)
            self.assertEqual(res["found"][0]["url"], f"http://127.0.0.1:{port}")
            self.assertEqual(res["found"][0]["server_name"], "HomeNAS")
            self.assertEqual(res["found"][0]["version"], "10.10.3")
        finally:
            ss._in_docker = old_in_docker
            ss._COMMON_JF_PORTS = old_ports
            srv.shutdown()
            srv.server_close()

    def test_detect_deploy_mode(self):
        old_in_docker = ss._in_docker
        old_fp = ss._fingerprint_jellyfin
        try:
            ss._in_docker = lambda: True
            ss._fingerprint_jellyfin = lambda url, timeout=1.0: {"url": url, "server_name": "BuiltIn", "is_builtin": True}
            r1 = ss.detect_deploy_mode(timeout=0.5)
            self.assertEqual(r1["mode"], "fullstack")
            self.assertTrue(r1["has_builtin_jellyfin"])

            ss._fingerprint_jellyfin = lambda url, timeout=1.0: None
            r2 = ss.detect_deploy_mode(timeout=0.5)
            self.assertEqual(r2["mode"], "existing")
            self.assertFalse(r2["has_builtin_jellyfin"])
        finally:
            ss._in_docker = old_in_docker
            ss._fingerprint_jellyfin = old_fp

    def test_detect_local_proxies(self):
        import socket as _sk

        # 开一个临时监听端口 + 找一个未监听端口
        listener = _sk.socket(_sk.AF_INET, _sk.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        open_port = listener.getsockname()[1]

        closed_sk = _sk.socket(_sk.AF_INET, _sk.SOCK_STREAM)
        closed_sk.bind(("127.0.0.1", 0))
        closed_port = closed_sk.getsockname()[1]
        closed_sk.close()

        old_in_docker = ss._in_docker
        old_ports = ss._COMMON_PROXY_PORTS
        ss._in_docker = lambda: False
        ss._COMMON_PROXY_PORTS = ((open_port, "MockProxy"), (closed_port, "ClosedProxy"))
        try:
            res = ss.detect_local_proxies(timeout=0.5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["scanned"], 2)
            self.assertEqual(len(res["found"]), 1)
            self.assertEqual(res["found"][0]["port"], open_port)
            self.assertEqual(res["found"][0]["label"], "MockProxy")
            self.assertEqual(res["found"][0]["url"], f"http://127.0.0.1:{open_port}")
        finally:
            ss._in_docker = old_in_docker
            ss._COMMON_PROXY_PORTS = old_ports
            listener.close()

    def test_mteam_login_tester(self):
        import mteam_login as mtl

        # 1. 缺少账号密码
        r_empty = ss.test_connection("mteam_login", {"mteam_user": "", "mteam_pass": ""}, self.tmp)
        self.assertFalse(r_empty["ok"])
        self.assertIn("用户名和密码", r_empty["error"])

        # 2. 误填 6 位数字验证码而非 Base32 密钥 → 本地直接拦截
        r_6d = ss.test_connection("mteam_login", {
            "mteam_user": "alice", "mteam_pass": "secret", "mteam_totp": "123456"
        }, self.tmp)
        self.assertFalse(r_6d["ok"])
        self.assertIn("Base32", r_6d["error"])

        # 3. 模拟 2FA/TOTP 两轮登录成功 + 邮箱验证码提示
        old_post = mtl._post
        old_prof = mtl._profile
        seen_payloads = []

        def fake_post(path, payload):
            seen_payloads.append(dict(payload))
            if not payload.get("otpCode"):
                return {}, {"code": 1001, "data": ["otp"]}
            return {"authorization": "mock-jwt-token"}, {"code": 0, "data": {}}

        def fake_prof(token):
            return {"username": "alice", "memberStatus": {"lastLogin": "2026-12-20 22:00:00"}}

        mtl._post = fake_post
        mtl._profile = fake_prof
        try:
            r_ok = ss.test_connection("mteam_login", {
                "mteam_user": "alice",
                "mteam_pass": "secret",
                "mteam_totp": "JBSWY3DPEHPK3PXP",
            }, self.tmp)
            self.assertTrue(r_ok["ok"], r_ok)
            self.assertTrue(r_ok["used_totp"])
            self.assertEqual(r_ok["username"], "alice")
            self.assertEqual(len(seen_payloads), 2)
            self.assertTrue(seen_payloads[1].get("otpCode", "").isdigit())

            # 邮箱验证码场景
            mtl._post = lambda path, payload: ({}, {"code": 1001, "data": ["email"]})
            r_mail = ss.test_connection("mteam_login", {
                "mteam_user": "alice", "mteam_pass": "secret", "mteam_totp": ""
            }, self.tmp)
            self.assertFalse(r_mail["ok"])
            self.assertTrue(r_mail.get("need_code"))
            self.assertIn("邮箱验证码", r_mail["error"])
        finally:
            mtl._post = old_post
            mtl._profile = old_prof


if __name__ == "__main__":
    unittest.main()
