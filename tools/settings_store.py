#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行时配置持久化与连通性测试（去 .env 化核心模块）。

职责：
  1. 将 Web 首次开机向导 / 管理中心系统设置持久化到 `<STATE_DIR>/settings.json`；
  2. 遵循「UI 保存项 > 环境变量默认值」的优先级，对老用户的 `.env` 零破坏；
  3. 对敏感凭据（密码、API Key）实行读取打码、空提交保留原值、显式 clear_secrets 才清空；
  4. 提供热重载 `apply_to_runtime()`，改完配置立刻生效，无需重启容器；
  5. 提供一键连通性测试（qBittorrent / Jellyfin / TMDB / M-Team）与
     安全目录浏览（仅限已挂载数据根目录，防路径穿越）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

_LOCK = threading.RLock()

# 公共体验 Key（来自开源项目 MoviePilot 默认配置）：零 .env 启动即可正常展示海报与热榜
DEFAULT_PUBLIC_TMDB_KEY = "db55323b8d3e4154498498a75642b381"

# 配置字段元数据：(key, env_name, default_value, is_secret, kind)
# kind: 'str' | 'url' | 'path'
FIELD_SPECS: List[Tuple[str, str, str, bool, str]] = [
    # 1. 访问安全
    ("finder_user", "FINDER_USER", "", False, "str"),
    ("finder_pass", "FINDER_PASS", "", True, "str"),
    # 2. qBittorrent
    ("qb_url", "QB_URL", "http://host.docker.internal:8080", False, "url"),
    ("qb_user", "QB_USER", "admin", False, "str"),
    ("qb_pass", "QB_PASS", "", True, "str"),
    ("qb_public_url", "QB_PUBLIC_URL", "", False, "url"),
    ("save_path", "SAVE_PATH", "/data/downloads", False, "path"),
    # 3. Jellyfin
    ("jellyfin_url", "JELLYFIN_URL", "http://jellyfin:8096", False, "url"),
    ("jellyfin_api_key", "JELLYFIN_API_KEY", "", True, "str"),
    ("jellyfin_public_url", "JELLYFIN_PUBLIC_URL", "", False, "url"),
    ("jf_media_root", "JF_MEDIA_ROOT", "/media", False, "path"),
    # 4. 片源与刮削
    ("tmdb_api_key", "TMDB_API_KEY", DEFAULT_PUBLIC_TMDB_KEY, True, "str"),
    ("tmdb_proxy", "TMDB_PROXY", "", False, "url"),
    ("mteam_api_key", "MTEAM_API_KEY", "", True, "str"),
    ("mteam_base", "MTEAM_BASE", "api2.m-team.cc", False, "str"),
    ("mteam_user", "MTEAM_USER", "", False, "str"),
    ("mteam_pass", "MTEAM_PASS", "", True, "str"),
    ("mteam_totp", "MTEAM_TOTP", "", True, "str"),
    ("jav_scrape", "JAV_SCRAPE", "1", False, "str"),
    # 5. 存储目录与边下边播
    ("dl_dir", "DL_DIR", "/data/downloads", False, "path"),
    ("movie_dir", "MOVIE_DIR", "/data/media/movies", False, "path"),
    ("tv_dir", "TV_DIR", "/data/media/tv", False, "path"),
    ("adult_dir", "ADULT_DIR", "/data/media/adult", False, "path"),
    ("adult_default_sub", "ADULT_DEFAULT_SUB", "里番", False, "str"),
    ("streamer_url", "STREAM_INTERNAL", "http://streamer:8900", False, "url"),
    # 6. 字幕补全（OpenSubtitles）
    ("os_api_key", "OS_API_KEY", "", True, "str"),
    # 7. 多通道消息通知推送（PushPlus / Server酱 / 企微·钉钉·飞书 Webhook / Bark）
    ("notify_bark_url", "NOTIFY_BARK_URL", "", True, "url"),
    ("notify_webhook_url", "NOTIFY_WEBHOOK_URL", "", True, "url"),
    ("notify_sckey", "NOTIFY_SCKEY", "", True, "str"),
    ("notify_on_organize", "NOTIFY_ON_ORGANIZE", "1", False, "str"),
    ("notify_on_ratio_block", "NOTIFY_ON_RATIO_BLOCK", "1", False, "str"),
    ("notify_on_throttle", "NOTIFY_ON_THROTTLE", "1", False, "str"),
    ("notify_on_daily_ul_cap", "NOTIFY_ON_DAILY_UL_CAP", "1", False, "str"),
    # 8. 内容分级锁（6 位数字 PIN 码，L1 纯净模式 ↔ L2 完整模式）
    ("adult_pin", "ADULT_PIN", "", True, "str"),
]

FIELD_MAP = {k: (env, default, secret, kind) for k, env, default, secret, kind in FIELD_SPECS}
SECRET_KEYS = {k for k, _env, _default, secret, _kind in FIELD_SPECS if secret}

# 记录进程启动时原始环境变量快照，避免热重载写 os.environ 后丢失原始 env 来源判断
_BOOT_ENV: Dict[str, str] = {
    env: (os.environ.get(env) or "").strip()
    for _k, env, _d, _s, _kind in FIELD_SPECS
}


def state_dir(override: Optional[str] = None) -> str:
    if override:
        return override
    return os.environ.get("STATE_DIR") or "/data/.finder"


def settings_path(override_state_dir: Optional[str] = None) -> str:
    return os.path.join(state_dir(override_state_dir), "settings.json")


def _mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "••••"
    if len(s) <= 8:
        return s[:1] + "••••" + s[-1:]
    return s[:3] + "••••" + s[-3:]


def _validate_url(val: str, allow_empty: bool = True) -> str:
    s = (val or "").strip().rstrip("/")
    if not s:
        if allow_empty:
            return ""
        raise ValueError("地址不能为空")
    p = urllib.parse.urlparse(s)
    if p.scheme.lower() not in ("http", "https") or not p.netloc:
        raise ValueError(f"地址格式无效（需以 http:// 或 https:// 开头）：{s}")
    return s


def _in_docker() -> bool:
    return os.path.exists("/.dockerenv")


def _validate_service_url(key: str, val: str) -> str:
    s = _validate_url(val, allow_empty=True)
    if s and _in_docker() and key in ("qb_url", "jellyfin_url", "streamer_url"):
        if _is_loopback_url(s):
            svc_map = {
                "qb_url": "http://qbittorrent:8080",
                "jellyfin_url": "http://jellyfin:8096",
                "streamer_url": "http://streamer:8900",
            }
            host_hint = _replace_url_host(s, "host.docker.internal")
            raise ValueError(
                f"禁止在 Docker 容器内保存 localhost/127.0.0.1 地址（保存后会直接导致连接中断）。"
                f"同套 Docker 请填 {svc_map[key]}，宿主机服务请填 {host_hint} 或局域网 IP。"
            )
    return s


def _validate_data_subdir(key: str, val: str) -> str:
    s = _validate_path(val, allow_empty=True)
    if s and key in ("dl_dir", "save_path", "movie_dir", "tv_dir", "adult_dir"):
        if not (s == "/data" or s.startswith("/data/")):
            raise ValueError(
                f"{key} 必须位于 /data 挂载卷下（当前：{s}），否则下载区与媒体库跨卷将导致硬链接失效和双倍空间占用"
            )
    return s


def _validate_path(val: str, allow_empty: bool = True) -> str:
    s = (val or "").strip().replace("\\", "/")
    if not s:
        if allow_empty:
            return ""
        raise ValueError("目录路径不能为空")
    if "\x00" in s or ".." in [seg for seg in s.split("/") if seg]:
        raise ValueError(f"目录路径包含非法字符：{s}")
    return s.rstrip("/") or "/"


def load_raw(override_state_dir: Optional[str] = None) -> Dict[str, Any]:
    """读取 settings.json 原文（不存在或损坏时返回空结构）。"""
    path = settings_path(override_state_dir)
    with _LOCK:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {"values": {}, "setup_completed": False, "updated_at": 0}


def _save_raw(data: Dict[str, Any], override_state_dir: Optional[str] = None) -> None:
    path = settings_path(override_state_dir)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{time.time_ns()}"
    with _LOCK:
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            import atomic_io
            atomic_io.atomic_replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            raise


def _migrate_env_once(raw: Dict[str, Any], override_state_dir: Optional[str] = None) -> Dict[str, Any]:
    """一次性迁移：仅在首次升级到纯系统设置模式（无 env_migrated 标记）时，
    把当前容器环境变量里已配好的凭据落盘进 settings.json，之后彻底脱离 .env，
    所有配置（包括清空恢复默认）完全由系统设置页面自由控制。
    """
    if raw.get("env_migrated"):
        return raw
    saved = dict(raw.get("values") or {})
    changed = False
    for key, env_name, _default, _is_secret, kind in FIELD_SPECS:
        if key in saved and saved[key] is not None and str(saved[key]).strip() != "":
            continue
        ev = (os.environ.get(env_name) or "").strip()
        if ev:
            saved[key] = ev.rstrip("/") if kind == "url" else ev
            changed = True
    raw["values"] = saved
    raw["env_migrated"] = True
    if changed or not raw.get("updated_at"):
        raw["updated_at"] = int(time.time())
    try:
        _save_raw(raw, override_state_dir)
    except OSError:
        pass
    return raw


def effective_values(override_state_dir: Optional[str] = None) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, Any]]:
    """计算所有配置项的生效值与来源（file / default / unset），不再回退 .env。"""
    raw = _migrate_env_once(load_raw(override_state_dir), override_state_dir)
    saved = raw.get("values") if isinstance(raw.get("values"), dict) else {}
    vals: Dict[str, str] = {}
    sources: Dict[str, str] = {}
    for key, _env_name, default, _is_secret, kind in FIELD_SPECS:
        if key in saved and saved[key] is not None:
            v = str(saved[key]).strip()
            if kind == "url":
                v = v.rstrip("/")
            if v:
                vals[key] = v
                sources[key] = "file"
                continue
        if default:
            vals[key] = default
            sources[key] = "default"
        else:
            vals[key] = ""
            sources[key] = "unset"
    return vals, sources, raw


def needs_setup(override_state_dir: Optional[str] = None) -> bool:
    """是否需要自动弹出首次开机配置向导。

    规则：
      - 若用户已在向导中完成/跳过（setup_completed=True），不再自动弹出；
      - 若系统设置（settings.json）尚未填写任何核心服务凭据，返回 True，打开平台自动引导用户配置。
    """
    vals, sources, raw = effective_values(override_state_dir)
    if raw.get("setup_completed"):
        return False
    core_keys = ("qb_pass", "jellyfin_api_key", "tmdb_api_key", "mteam_api_key")
    if any(bool(vals.get(k)) and sources.get(k) == "file" for k in core_keys):
        return False
    return True


def public_snapshot(override_state_dir: Optional[str] = None) -> Dict[str, Any]:
    """返回可安全下发给前端的配置视图（所有密钥字段均脱敏，绝不下发明文）。"""
    vals, sources, raw = effective_values(override_state_dir)
    out_vals: Dict[str, str] = {}
    secrets_meta: Dict[str, Dict[str, Any]] = {}
    for key, _env, _default, is_secret, _kind in FIELD_SPECS:
        v = vals.get(key, "")
        if is_secret:
            out_vals[key] = ""
            secrets_meta[key] = {
                "is_set": bool(v),
                "masked": _mask_secret(v),
                "source": sources.get(key, "unset"),
            }
        else:
            out_vals[key] = v
    return {
        "ok": True,
        "needs_setup": needs_setup(override_state_dir),
        "setup_completed": bool(raw.get("setup_completed")),
        "updated_at": int(raw.get("updated_at") or 0),
        "values": out_vals,
        "sources": sources,
        "secrets": secrets_meta,
    }


def update_settings(
    payload: Dict[str, Any],
    override_state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """校验并保存配置，返回保存后的脱敏视图与是否涉及认证变更标志。"""
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")

    vals_before, _src_before, raw = effective_values(override_state_dir)
    saved: Dict[str, Any] = dict(raw.get("values") or {})

    # 支持仅跳过向导
    if payload.get("skip_setup"):
        raw["setup_completed"] = True
        raw["updated_at"] = int(time.time())
        raw["values"] = saved
        _save_raw(raw, override_state_dir)
        snap = public_snapshot(override_state_dir)
        snap["auth_changed"] = False
        return snap

    incoming = payload.get("values") if isinstance(payload.get("values"), dict) else payload
    clear_secrets = set(payload.get("clear_secrets") or [])

    for key, _env, _default, is_secret, kind in FIELD_SPECS:
        if key in clear_secrets and is_secret:
            saved[key] = ""
            continue
        if key not in incoming:
            continue
        raw_val = incoming.get(key)
        if raw_val is None:
            continue
        s = str(raw_val).strip()
        if is_secret and not s:
            # 密钥框留空 = 保持原值（不覆盖）；要清空需通过 clear_secrets
            continue
        if kind == "url":
            s = _validate_service_url(key, s)
            if not s and key in ("jellyfin_public_url", "qb_public_url", "tmdb_proxy"):
                # 清空可选 URL 时删除键，完全恢复默认（局域网同源 / 公网派生）
                saved.pop(key, None)
                continue
        elif kind == "path":
            s = _validate_data_subdir(key, s)
        elif key == "adult_default_sub":
            s = s.strip("/")
        elif key == "adult_pin":
            if s and (len(s) != 6 or not s.isdigit()):
                raise ValueError("分级 PIN 码必须是 6 位纯数字")
        saved[key] = s

    # 校验管理员认证完整性：防止只填用户名或只填密码导致整个服务进入 503 broken 状态
    eff_user = saved["finder_user"] if "finder_user" in saved else vals_before.get("finder_user", "")
    eff_pass = saved["finder_pass"] if "finder_pass" in saved else vals_before.get("finder_pass", "")
    if bool(eff_user) != bool(eff_pass):
        raise ValueError("管理员账号和密码必须同时填写，或同时留空（留空表示不开启登录保护）")

    auth_changed = (
        eff_user != vals_before.get("finder_user", "")
        or eff_pass != vals_before.get("finder_pass", "")
    )

    raw["values"] = saved
    if payload.get("complete_setup", True):
        raw["setup_completed"] = True
    raw["updated_at"] = int(time.time())
    _save_raw(raw, override_state_dir)

    snap = public_snapshot(override_state_dir)
    snap["auth_changed"] = auth_changed
    return snap


def apply_to_runtime(
    server_mod: Any,
    organizer_mod: Any,
    override_state_dir: Optional[str] = None,
) -> Dict[str, str]:
    """将当前生效配置热加载到 server / organizer / brush / mteam_login 等运行模块。"""
    vals, sources, _raw = effective_values(override_state_dir)

    def _has_override(k: str) -> bool:
        return sources.get(k) == "file"

    # ---- server.py 全局变量 ----
    # 注意：不要用 _has_override() 拦截可清空的配置项！
    # 用户把已设置的 jellyfin_public_url / qb_public_url / tmdb_proxy 等清空保存后，
    # sources[k] 会从 "file" 退回 "env"/"default"，若用 _has_override 判断会导致
    # 内存里一直卡着旧值、必须重启容器才生效。
    if server_mod is not None:
        qb_changed = False
        if vals["qb_url"] and getattr(server_mod, "QB_URL", "") != vals["qb_url"]:
            qb_changed = True
            server_mod.QB_URL = vals["qb_url"]
        if getattr(server_mod, "QB_USER", "") != vals["qb_user"]:
            qb_changed = True
            server_mod.QB_USER = vals["qb_user"]
        if getattr(server_mod, "QB_PASS", "") != vals["qb_pass"]:
            qb_changed = True
            server_mod.QB_PASS = vals["qb_pass"]
        if qb_changed and hasattr(server_mod, "QB_CLIENT"):
            try:
                server_mod.QB_CLIENT._drop_session()
            except Exception:  # noqa: BLE001
                pass
        server_mod.QB_PUBLIC_URL = (vals["qb_public_url"] or "").strip().rstrip("/")
        if vals["save_path"]:
            server_mod.SAVE_PATH = vals["save_path"]

        server_mod.FINDER_USER = vals["finder_user"]
        server_mod.FINDER_PASS = vals["finder_pass"]

        server_mod.JAV_SCRAPE = vals["jav_scrape"]
        if organizer_mod is not None:
            organizer_mod.JAV_SCRAPE = vals["jav_scrape"]

        server_mod.JELLYFIN_PUBLIC_URL = (vals["jellyfin_public_url"] or "").strip().rstrip("/")

        if vals["streamer_url"]:
            server_mod.STREAM_INTERNAL = vals["streamer_url"]

        if getattr(server_mod, "TMDB_PROXY", "") != vals["tmdb_proxy"]:
            server_mod.TMDB_PROXY = vals["tmdb_proxy"]
            try:
                server_mod.TMDB_OPENER = _http_opener(vals["tmdb_proxy"])
            except Exception:  # noqa: BLE001
                pass

        if getattr(server_mod, "MTEAM_API_KEY", "") != vals["mteam_api_key"] or _has_override("mteam_api_key"):
            server_mod.MTEAM_API_KEY = vals["mteam_api_key"]
            os.environ["MTEAM_API_KEY"] = vals["mteam_api_key"]
            if hasattr(server_mod, "brush"):
                try:
                    if vals["mteam_api_key"]:
                        server_mod.brush.configure(
                            server_mod.QB_CLIENT,
                            server_mod.mteam_brush_search,
                            server_mod.mteam_torrent,
                            server_mod.mteam_throttle_state,
                            detail=getattr(server_mod, "mteam_torrent_detail", None),
                        )
                        server_mod.brush.start()
                    else:
                        # 清空 M-Team Key 时自动暂停刷流，避免后台持续请求报错
                        server_mod.brush.update_config({"enabled": False})
                except Exception:  # noqa: BLE001
                    pass

        if _has_override("mteam_base") and vals["mteam_base"]:
            if hasattr(server_mod, "_mteam_host_list"):
                hosts = server_mod._mteam_host_list(vals["mteam_base"]) or ["api2.m-team.cc"]
                for _h in ("api2.m-team.cc", "api.m-team.io", "api.m-team.cc"):
                    if _h not in hosts:
                        hosts.append(_h)
                server_mod.MTEAM_HOSTS = hosts
                if hasattr(server_mod, "mteam_login"):
                    try:
                        server_mod.mteam_login.configure(hosts)
                    except Exception:  # noqa: BLE001
                        pass

        # 馒头防删号保活凭据热重载（账号 / 密码 / 2FA TOTP 二级验证密钥）
        if hasattr(server_mod, "mteam_login"):
            ml = server_mod.mteam_login
            ml_u = (vals.get("mteam_user") or "").strip()
            ml_p = (vals.get("mteam_pass") or "").strip()
            ml_totp = (vals.get("mteam_totp") or "").strip().replace(" ", "")
            changed_ml = (
                getattr(ml, "MTEAM_USER", "") != ml_u
                or getattr(ml, "MTEAM_PASS", "") != ml_p
                or getattr(ml, "MTEAM_TOTP", "") != ml_totp
            )
            ml.MTEAM_USER = ml_u
            ml.MTEAM_PASS = ml_p
            ml.MTEAM_TOTP = ml_totp
            os.environ["MTEAM_USER"] = ml_u
            os.environ["MTEAM_PASS"] = ml_p
            os.environ["MTEAM_TOTP"] = ml_totp
            if changed_ml and ml_u and ml_p:
                try:
                    ml.configure(getattr(server_mod, "MTEAM_HOSTS", ["api2.m-team.cc"]))
                    ml.start()
                except Exception:  # noqa: BLE001
                    pass

    # ---- organizer.py 全局变量 ----
    if organizer_mod is not None:
        jf_changed = False
        if vals["jellyfin_url"] and getattr(organizer_mod, "JF_URL", "") != vals["jellyfin_url"]:
            organizer_mod.JF_URL = vals["jellyfin_url"]
            jf_changed = True
        if getattr(organizer_mod, "JF_KEY", "") != vals["jellyfin_api_key"]:
            organizer_mod.JF_KEY = vals["jellyfin_api_key"]
            os.environ["JELLYFIN_API_KEY"] = vals["jellyfin_api_key"]
            jf_changed = True
        if jf_changed and server_mod is not None:
            if hasattr(server_mod, "_jf_lib_invalidate"):
                try:
                    server_mod._jf_lib_invalidate()
                except Exception:  # noqa: BLE001
                    pass
        if vals["jf_media_root"]:
            organizer_mod.JF_MEDIA_ROOT = vals["jf_media_root"]

        keys = organizer_mod._parse_tmdb_keys(vals["tmdb_api_key"])
        if not keys:
            keys = [DEFAULT_PUBLIC_TMDB_KEY]
        if getattr(organizer_mod, "TMDB_KEYS", None) != keys:
            organizer_mod.TMDB_KEYS = keys
            organizer_mod.TMDB_API_KEY = keys[0] if keys else ""
            if hasattr(organizer_mod, "_TMDB_KEY_STATE"):
                organizer_mod._TMDB_KEY_STATE.clear()
        organizer_mod.TMDB_PROXY = vals["tmdb_proxy"]

        if vals["dl_dir"]:
            organizer_mod.DL_DIR = vals["dl_dir"]
        if vals["movie_dir"]:
            organizer_mod.KIND_DIRS["movies"] = vals["movie_dir"]
        if vals["tv_dir"]:
            organizer_mod.KIND_DIRS["tv"] = vals["tv_dir"]
        if vals["adult_dir"]:
            organizer_mod.KIND_DIRS["adult"] = vals["adult_dir"]
        organizer_mod.ADULT_DEFAULT_SUB = (vals["adult_default_sub"] or "").strip("/")

        # 字幕凭据热加载：subtitle_fetch.creds_from_env() 读 OS_API_KEY；
        # 无论新增还是清空都同步更新 os.environ，并清掉 organizer 的「没凭据」闸门。
        if _has_override("os_api_key") or os.environ.get("OS_API_KEY", "") != vals["os_api_key"]:
            os.environ["OS_API_KEY"] = vals["os_api_key"]
            if hasattr(organizer_mod, "_SUB_NO_CRED"):
                organizer_mod._SUB_NO_CRED[0] = False

    # ---- 消息通知推送与内容分级锁热加载（直接同步到 os.environ，保存即生效） ----
    for _k, _env in (
        ("notify_bark_url", "NOTIFY_BARK_URL"),
        ("notify_webhook_url", "NOTIFY_WEBHOOK_URL"),
        ("notify_sckey", "NOTIFY_SCKEY"),
        ("notify_on_organize", "NOTIFY_ON_ORGANIZE"),
        ("notify_on_ratio_block", "NOTIFY_ON_RATIO_BLOCK"),
        ("notify_on_throttle", "NOTIFY_ON_THROTTLE"),
        ("notify_on_daily_ul_cap", "NOTIFY_ON_DAILY_UL_CAP"),
        ("adult_pin", "ADULT_PIN"),
    ):
        os.environ[_env] = vals.get(_k, "")

    return vals


# ---------------------------------------------------------------- 一键连通性测试
def _http_opener(proxy: str = "") -> urllib.request.OpenerDirector:
    handlers: List[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _friendly_net_err(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        body = ""
        try:
            body = exc.read(512).decode("utf-8", "ignore").strip()
        except Exception:  # noqa: BLE001
            pass
        low = body.lower()
        if exc.code == 403:
            if any(k in low for k in ("banned", "封禁", "too many failed", "失败次数过多")):
                return "本机 IP 已被 qBittorrent 临时封禁（此前认证失败次数过多），请先核对 qB 密码后再重启 qBittorrent 客户端即可立刻解封"
            if any(k in low for k in ("host", "csrf", "unauthorized")):
                return "qBittorrent 拒绝了跨主机访问（Host / CSRF 保护拦截），请在 qB 设置 → Web UI 关闭「启用 Host header 属性验证」或添加白名单子网"
            return "账号密码或 API Key 不正确，请核对后重新填写"
        if exc.code == 401:
            return "账号密码或 API Key 不正确，请核对后重新填写"
        return f"服务端返回错误（HTTP {exc.code}）"
    if isinstance(exc, urllib.error.URLError):
        reason = str(getattr(exc, "reason", exc))
        low = reason.lower()
        if "timed out" in low or "timeout" in low:
            return "连接超时（请检查地址、端口、防火墙或代理）"
        if "refused" in low or "10061" in low:
            return "目标端口拒绝连接（请确认服务已启动且端口正确）"
        if "name or service not known" in low or "getaddrinfo" in low or "nodename" in low:
            return "域名或容器名无法解析（若是宿主机/NAS 服务请填局域网 IP）"
        return f"无法连接：{reason[:120]}"
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
        return host in ("localhost", "127.0.0.1", "::1")
    except Exception:  # noqa: BLE001
        return False


def _replace_url_host(url: str, new_host: str) -> str:
    p = urllib.parse.urlparse(url)
    port_part = f":{p.port}" if p.port else ""
    return urllib.parse.urlunparse((p.scheme, f"{new_host}{port_part}", p.path, "", "", "")).rstrip("/")


def _docker_fallback_candidates(target: str, orig_url: str) -> List[str]:
    """当用户在 Docker 容器内误填 localhost/127.0.0.1 时，生成智能探测候选地址。"""
    cands: List[str] = []
    if _is_loopback_url(orig_url):
        cands.append(_replace_url_host(orig_url, "host.docker.internal"))
    svc_defaults = {
        "jellyfin": "http://jellyfin:8096",
        "qb": "http://qbittorrent:8080",
    }
    if target in svc_defaults:
        cands.append(svc_defaults[target])
    seen = {orig_url.rstrip("/")}
    out: List[str] = []
    for c in cands:
        cc = c.rstrip("/")
        if cc and cc not in seen:
            seen.add(cc)
            out.append(cc)
    return out


def _expected_qb_save_path(qb_url: str) -> str:
    """根据运行环境与 D1_ROOT 计算 qB 应使用的下载目录（供向导一致性校验与一键对齐）。"""
    d1 = (os.environ.get("D1_ROOT") or "").strip().replace("\\", "/").rstrip("/")
    qb_host = (urllib.parse.urlparse(qb_url or "").hostname or "").lower()
    if qb_host == "qbittorrent":
        return "/data/downloads"
    is_win_drive = bool(re.match(r"^[A-Za-z]:/", d1))
    if d1 and d1 not in (".", "./data", "data", "/data") and (qb_host == "host.docker.internal" or is_win_drive):
        return f"{d1}/downloads"
    return "/data/downloads"


def _norm_cmp_path(p: str) -> str:
    return (p or "").strip().replace("\\", "/").rstrip("/").lower()


def _probe_qb(url: str, user: str, pwd: str, timeout: float = 8.0) -> Dict[str, Any]:
    t0 = time.time()
    op = _http_opener()
    body = urllib.parse.urlencode({"username": user, "password": pwd}).encode("utf-8")
    req = urllib.request.Request(
        url + "/api/v2/auth/login",
        data=body,
        headers={"Referer": url, "Origin": url, "Content-Type": "application/x-www-form-urlencoded"},
    )
    with op.open(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        txt = resp.read().decode("utf-8", "replace").strip()
        cookies = resp.headers.get_all("Set-Cookie") or []
    if status != 204 and txt.lower() != "ok." and not cookies:
        return {
            "ok": False,
            "target": "qb",
            "reachable": True,
            "error": "qBittorrent 账号或密码不正确（返回：" + txt[:40] + "）",
            "latency_ms": int((time.time() - t0) * 1000),
        }
    cookie_hdr = "; ".join(c.split(";", 1)[0].strip() for c in cookies if "=" in c)
    ver = ""
    qb_save_path = ""
    try:
        vreq = urllib.request.Request(
            url + "/api/v2/app/version",
            headers={"Referer": url, "Cookie": cookie_hdr},
        )
        with op.open(vreq, timeout=min(6.0, timeout)) as vresp:
            ver = vresp.read().decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        pass
    try:
        preq = urllib.request.Request(
            url + "/api/v2/app/preferences",
            headers={"Referer": url, "Cookie": cookie_hdr},
        )
        with op.open(preq, timeout=min(6.0, timeout)) as presp:
            prefs = json.loads(presp.read().decode("utf-8", "replace") or "{}")
            if isinstance(prefs, dict):
                qb_save_path = str(prefs.get("save_path") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    expected_sp = _expected_qb_save_path(url)
    sp_match = True
    if qb_save_path:
        sp_match = _norm_cmp_path(qb_save_path) == _norm_cmp_path(expected_sp)
    ms = int((time.time() - t0) * 1000)
    return {
        "ok": True,
        "target": "qb",
        "version": ver,
        "qb_save_path": qb_save_path,
        "expected_save_path": expected_sp,
        "save_path_match": sp_match,
        "latency_ms": ms,
        "message": f"连接成功！qBittorrent {ver or 'WebUI'}（{ms}ms）",
    }


def sync_qb_save_path(
    draft: Optional[Dict[str, Any]] = None,
    override_state_dir: Optional[str] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """一键将 qBittorrent 的默认保存路径对齐到当前数据盘的 downloads 目录。"""
    vals, _s, _r = effective_values(override_state_dir)
    d = draft if isinstance(draft, dict) else {}

    def pick(k: str) -> str:
        if k in d and str(d[k] or "").strip():
            return str(d[k]).strip()
        return vals.get(k, "")

    url = _validate_url(pick("qb_url"), allow_empty=False)
    user = pick("qb_user") or "admin"
    pwd = pick("qb_pass")
    target_path = str(d.get("save_path") or "").strip() or _expected_qb_save_path(url)
    op = _http_opener()
    body = urllib.parse.urlencode({"username": user, "password": pwd}).encode("utf-8")
    req = urllib.request.Request(
        url + "/api/v2/auth/login",
        data=body,
        headers={"Referer": url, "Origin": url, "Content-Type": "application/x-www-form-urlencoded"},
    )
    with op.open(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200)
        txt = resp.read().decode("utf-8", "replace").strip()
        cookies = resp.headers.get_all("Set-Cookie") or []
    if status != 204 and txt.lower() != "ok." and not cookies:
        return {"ok": False, "error": "qBittorrent 登录失败，请先确认账号密码正确"}
    cookie_hdr = "; ".join(c.split(";", 1)[0].strip() for c in cookies if "=" in c)
    set_body = urllib.parse.urlencode({"json": json.dumps({"save_path": target_path})}).encode("utf-8")
    sreq = urllib.request.Request(
        url + "/api/v2/app/setPreferences",
        data=set_body,
        headers={"Referer": url, "Origin": url, "Cookie": cookie_hdr, "Content-Type": "application/x-www-form-urlencoded"},
    )
    with op.open(sreq, timeout=timeout) as sresp:
        sresp.read()
    return {
        "ok": True,
        "save_path": target_path,
        "message": f"已将 qB 默认保存路径对齐为 {target_path}",
    }


def _probe_jellyfin(url: str, key: str, timeout: float = 8.0) -> Dict[str, Any]:
    t0 = time.time()
    op = _http_opener()
    # Jellyfin 10.10+ / 12.x 统一要求 Authorization: MediaBrowser Token="..."（X-Emby-Token 已废弃返回 401）
    req = urllib.request.Request(
        url + "/System/Info",
        headers={
            "Authorization": f'MediaBrowser Token="{key}"',
            "Accept": "application/json",
        },
    )
    with op.open(req, timeout=timeout) as resp:
        info = json.loads(resp.read().decode("utf-8", "replace"))
    name = info.get("ServerName") or "Jellyfin"
    ver = info.get("Version") or ""
    ms = int((time.time() - t0) * 1000)
    return {
        "ok": True,
        "target": "jellyfin",
        "server_name": name,
        "version": ver,
        "latency_ms": ms,
        "message": f"连接成功！{name} v{ver}（{ms}ms）",
    }


def _try_docker_fallbacks(
    target: str,
    field_name: str,
    orig_url: str,
    probe_fn: Any,
    orig_exc: Exception,
    t0: float,
) -> Dict[str, Any]:
    """当原地址连接失败且为 localhost/127.0.0.1 时，自动探测 Docker 内网/宿主机地址。"""
    base_err = _friendly_net_err(orig_exc)
    if not _is_loopback_url(orig_url):
        return {"ok": False, "target": target, "error": base_err, "latency_ms": int((time.time() - t0) * 1000)}

    best_reachable = ""
    for cand in _docker_fallback_candidates(target, orig_url):
        try:
            r = probe_fn(cand, 3.0)
            if r.get("ok"):
                return {
                    "ok": False,
                    "target": target,
                    "suggested_url": cand,
                    "suggested_field": field_name,
                    "suggested_message": r.get("message") or "",
                    "latency_ms": int((time.time() - t0) * 1000),
                    "error": (
                        f"容器内的 localhost 指向容器自身，无法访问宿主机端口。"
                        f"已自动探测到可用地址：{cand}（{r.get('message') or '连接正常'}）"
                    ),
                }
            if r.get("reachable") and not best_reachable:
                best_reachable = cand
        except urllib.error.HTTPError as he:
            if he.code in (401, 403) and not best_reachable:
                best_reachable = cand
        except Exception:  # noqa: BLE001
            continue

    if best_reachable:
        return {
            "ok": False,
            "target": target,
            "suggested_url": best_reachable,
            "suggested_field": field_name,
            "latency_ms": int((time.time() - t0) * 1000),
            "error": (
                f"容器内无法通过 localhost 访问宿主机；已探测到 {best_reachable} 可达，但账号密码或 API Key 鉴权失败。"
            ),
        }

    svc_hint = {"jellyfin": "http://jellyfin:8096", "qb": "http://qbittorrent:8080"}.get(target, "")
    host_hint = _replace_url_host(orig_url, "host.docker.internal")
    return {
        "ok": False,
        "target": target,
        "suggested_url": svc_hint or host_hint,
        "suggested_field": field_name,
        "latency_ms": int((time.time() - t0) * 1000),
        "error": (
            f"容器内的 localhost 指向容器自身（{base_err}）。"
            f"同套 Docker 请填 {svc_hint or host_hint}，宿主机/NAS 服务请填 {host_hint} 或局域网 IP。"
        ),
    }


def test_connection(
    target: str,
    draft: Optional[Dict[str, Any]] = None,
    override_state_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """测试单个上游服务的连通性与凭据有效性（不落盘）。"""
    t = (target or "").strip().lower()
    draft = draft if isinstance(draft, dict) else {}
    cur_vals, _src, _raw = effective_values(override_state_dir)

    def _origin_of(u: str) -> str:
        s = (u or "").strip()
        if not s:
            return ""
        if "://" not in s:
            s = "https://" + s
        p = urllib.parse.urlparse(s)
        return f"{p.scheme.lower()}://{(p.netloc or '').lower()}"

    def pick(key: str) -> str:
        if key in draft and draft[key] is not None:
            v = str(draft[key]).strip()
            if v or key not in SECRET_KEYS:
                return v
        return cur_vals.get(key, "")

    def pick_secret(key: str, bound_url_key: Optional[str] = None) -> str:
        """安全读取密钥：若调用方把服务 URL 改成了与已存配置不同的主机，绝不自动回退发送已存生产密钥（防 SSRF 窃密）。"""
        if key in draft and draft[key] is not None:
            v = str(draft[key]).strip()
            if v:
                return v
        if bound_url_key and bound_url_key in draft and draft[bound_url_key] is not None:
            draft_u = str(draft[bound_url_key]).strip()
            saved_u = str(cur_vals.get(bound_url_key) or "").strip()
            if draft_u and saved_u and _origin_of(draft_u) != _origin_of(saved_u):
                return ""
        return cur_vals.get(key, "")

    t0 = time.time()
    try:
        if t == "qb":
            url = _validate_url(pick("qb_url"), allow_empty=False)
            user = pick("qb_user") or "admin"
            pwd = pick_secret("qb_pass", "qb_url")
            try:
                return _probe_qb(url, user, pwd, 8.0)
            except urllib.error.HTTPError:
                raise
            except Exception as exc:  # noqa: BLE001
                return _try_docker_fallbacks("qb", "qb_url", url, lambda u, tm: _probe_qb(u, user, pwd, tm), exc, t0)

        if t == "jellyfin":
            url = _validate_url(pick("jellyfin_url"), allow_empty=False)
            key = pick_secret("jellyfin_api_key", "jellyfin_url")
            if not key:
                return {"ok": False, "target": t, "error": "请先填写 Jellyfin API Key（更改地址时需重新输入密钥）"}
            try:
                return _probe_jellyfin(url, key, 8.0)
            except urllib.error.HTTPError:
                raise
            except Exception as exc:  # noqa: BLE001
                return _try_docker_fallbacks("jellyfin", "jellyfin_url", url, lambda u, tm: _probe_jellyfin(u, key, tm), exc, t0)

        if t == "tmdb":
            raw_keys = pick_secret("tmdb_api_key", "tmdb_proxy")
            keys = [k for k in re.split(r"[\s,;]+", raw_keys) if k]
            if not keys:
                return {"ok": False, "target": t, "error": "请先填写 TMDB API Key"}
            proxy = _validate_url(pick("tmdb_proxy"), allow_empty=True)
            op = _http_opener(proxy)
            url = f"https://api.themoviedb.org/3/configuration?api_key={urllib.parse.quote(keys[0])}"
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "CinemaHub/2.0"})
            with op.open(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            if "images" not in data:
                return {"ok": False, "target": t, "error": "TMDB 响应异常（缺少 images 字段）"}
            ms = int((time.time() - t0) * 1000)
            is_pub = len(keys) == 1 and keys[0] == DEFAULT_PUBLIC_TMDB_KEY
            extra_tip = "（当前为内置公共体验 Key）" if is_pub else f"（共 {len(keys)} 把 Key）"
            return {
                "ok": True,
                "target": t,
                "key_count": len(keys),
                "latency_ms": ms,
                "message": f"TMDB 验证通过{extra_tip}，耗时 {ms}ms",
            }

        if t == "mteam":
            key = pick_secret("mteam_api_key", "mteam_base")
            if not key:
                return {"ok": False, "target": t, "error": "请先填写 M-Team API Key（更改域名时需重新输入密钥）"}
            base_raw = pick("mteam_base") or "api2.m-team.cc"
            hosts: List[str] = []
            for piece in re.split(r"[\s,;]+", base_raw):
                h = piece.strip().replace("https://", "").replace("http://", "").split("/", 1)[0]
                if h and re.match(r"^[a-zA-Z0-9._:-]+$", h) and h not in hosts:
                    hosts.append(h)
            if not hosts:
                return {"ok": False, "target": t, "error": f"M-Team 域名格式无效：{base_raw}"}
            # 与 server.py _mteam_post 保持一致：主入口若遇地区 403/网络超时自动切备用入口
            for fb in ("api2.m-team.cc", "api.m-team.io", "api.m-team.cc"):
                if fb not in hosts:
                    hosts.append(fb)

            op = _http_opener()
            ua = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
            last_err = ""
            tried: List[str] = []
            for host in hosts:
                tried.append(host)
                req = urllib.request.Request(
                    f"https://{host}/api/member/profile",
                    data=b"{}",
                    method="POST",
                    headers={
                        "x-api-key": key,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": ua,
                    },
                )
                try:
                    with op.open(req, timeout=8) as resp:
                        data = json.loads(resp.read().decode("utf-8", "replace"))
                except urllib.error.HTTPError as he:
                    # 403 且响应体为 HTML 通常是 Cloudflare/地区拦截，换下一个入口继续试
                    raw_err = ""
                    try:
                        raw_err = he.read().decode("utf-8", "replace")[:200]
                    except Exception:  # noqa: BLE001
                        pass
                    if he.code == 403 and ("<html" in raw_err.lower() or "forbidden" in raw_err.lower()):
                        last_err = f"{host} 返回地区/WAF 403 拦截"
                        continue
                    if he.code == 401:
                        return {
                            "ok": False,
                            "target": t,
                            "error": f"M-Team API Key 无效（{host} 返回 HTTP 401）",
                            "latency_ms": int((time.time() - t0) * 1000),
                        }
                    last_err = f"{host} 返回 HTTP {he.code}"
                    continue
                except Exception as exc:  # noqa: BLE001
                    last_err = f"{host} {_friendly_net_err(exc)}"
                    continue

                code = str(data.get("code", ""))
                if code != "0":
                    return {
                        "ok": False,
                        "target": t,
                        "error": f"M-Team 校验未通过：{data.get('message') or 'code=' + code}",
                        "latency_ms": int((time.time() - t0) * 1000),
                    }
                prof = data.get("data") if isinstance(data.get("data"), dict) else {}
                uname = prof.get("username") or ""
                ms = int((time.time() - t0) * 1000)
                via = f"入口 {host}" + ("" if host == hosts[0] else "（主入口受限已自动切换）")
                return {
                    "ok": True,
                    "target": t,
                    "username": uname,
                    "host": host,
                    "latency_ms": ms,
                    "message": f"M-Team 连接成功！账号 {uname or '已验证'}（{via}，{ms}ms）",
                }

            return {
                "ok": False,
                "target": t,
                "error": f"已尝试 {', '.join(tried)} 均未连通：{last_err}",
                "latency_ms": int((time.time() - t0) * 1000),
            }

        if t == "mteam_login":
            import mteam_login as _mtl

            user = pick("mteam_user")
            pwd = pick("mteam_pass")
            totp = pick("mteam_totp")
            base_raw = pick("mteam_base") or "api2.m-team.cc"
            hosts = []
            for piece in re.split(r"[\s,;]+", base_raw):
                h = piece.strip().replace("https://", "").replace("http://", "").split("/", 1)[0]
                if h and re.match(r"^[a-zA-Z0-9._:-]+$", h) and h not in hosts:
                    hosts.append(h)
            res = _mtl.test_login(user, pwd, totp, hosts=hosts or None)
            res["target"] = t
            return res

        return {"ok": False, "target": t, "error": f"不支持的测试目标：{t}"}
    except ValueError as exc:
        return {"ok": False, "target": t, "error": str(exc), "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "target": t, "error": _friendly_net_err(exc), "latency_ms": int((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- qBittorrent 自动检测
_COMMON_QB_PORTS: Tuple[int, ...] = (8080, 8081, 8085, 8090, 8999, 6363, 9090, 9091, 39990, 8888, 18080)


def _is_safe_scan_host(host: str) -> bool:
    """仅允许扫描本机、私有局域网 IP 或 Docker 服务名，防止扫描公网或云元数据地址。"""
    import ipaddress

    h = (host or "").strip().lower()
    if not h:
        return False
    if h in ("localhost", "127.0.0.1", "host.docker.internal", "jellyfin", "qbittorrent"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return False
        return ip.is_private or ip.is_loopback
    except ValueError:
        pass
    # 允许单段 Docker 服务名（不含点）或 .local / .lan 局域网域名
    if "." not in h and re.match(r"^[a-z0-9][a-z0-9_-]{0,62}$", h):
        return True
    if h.endswith((".local", ".lan", ".home", ".internal")):
        return True
    return False


def _fingerprint_qb(url: str, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    """探测单个 URL 是否为 qBittorrent WebUI（严格指纹校验，避免误认其他 Web 服务）。"""
    t0 = time.time()
    op = _http_opener()
    ver_url = url.rstrip("/") + "/api/v2/app/version"
    try:
        req = urllib.request.Request(ver_url, headers={"User-Agent": "CinemaHub/2.2"})
        with op.open(req, timeout=timeout) as resp:
            body = resp.read(128).decode("utf-8", "replace").strip()
            if resp.status == 200 and re.match(r"^v?\d+\.\d+", body):
                return {
                    "url": url.rstrip("/"),
                    "version": body,
                    "needs_auth": False,
                    "latency_ms": int((time.time() - t0) * 1000),
                }
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            # qBittorrent WebUI 未登录访问 /api/v2/app/version 固定回 403 Forbidden；
            # 再拉首页确认包含 qBittorrent 指纹，杜绝把其他 403 服务误判成 qB。
            try:
                req_root = urllib.request.Request(url.rstrip("/") + "/", headers={"User-Agent": "CinemaHub/2.2"})
                with op.open(req_root, timeout=timeout) as r2:
                    html = r2.read(8192).decode("utf-8", "replace").lower()
                    if "qbittorrent" in html:
                        return {
                            "url": url.rstrip("/"),
                            "version": "",
                            "needs_auth": True,
                            "latency_ms": int((time.time() - t0) * 1000),
                        }
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return None


def detect_qb_services(
    hint_url: str = "",
    extra_ports: Optional[List[int]] = None,
    override_state_dir: Optional[str] = None,
    timeout: float = 1.5,
) -> Dict[str, Any]:
    """并发扫描常见宿主机/容器地址与端口，自动发现正在运行的 qBittorrent WebUI。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    t0 = time.time()
    hosts: List[str] = []
    ports: List[int] = []

    def add_host(h: str) -> None:
        hh = (h or "").strip()
        if hh and _is_safe_scan_host(hh) and hh not in hosts:
            hosts.append(hh)

    def add_port(p: Any) -> None:
        try:
            pi = int(p)
        except (TypeError, ValueError):
            return
        if 1 <= pi <= 65535 and pi not in ports:
            ports.append(pi)

    # 1. 优先加入当前已填 / 已保存 URL 中的主机与端口
    for raw_u in (hint_url, effective_values(override_state_dir)[0].get("qb_url", "")):
        if raw_u:
            try:
                pu = urllib.parse.urlparse(raw_u)
                if pu.hostname and not (_in_docker() and _is_loopback_url(raw_u)):
                    add_host(pu.hostname)
                if pu.port:
                    add_port(pu.port)
            except ValueError:
                pass

    # 2. 按运行环境补充候选主机
    if _in_docker():
        add_host("host.docker.internal")
        add_host("qbittorrent")
    else:
        add_host("127.0.0.1")

    # 3. 环境变量端口 + 用户额外端口 + 常见端口
    for env_k in ("QB_WEBUI_PORT", "HOST_PORT_QB"):
        add_port(os.environ.get(env_k))
    for ep in (extra_ports or []):
        add_port(ep)
    for cp in _COMMON_QB_PORTS:
        add_port(cp)

    candidates = [f"http://{h}:{p}" for h in hosts for p in ports]
    found: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(16, max(4, len(candidates)))) as pool:
        futs = {pool.submit(_fingerprint_qb, u, timeout): u for u in candidates}
        for fut in as_completed(futs):
            try:
                hit = fut.result()
                if hit:
                    found.append(hit)
            except Exception:  # noqa: BLE001
                pass

    found.sort(key=lambda x: (x.get("latency_ms", 9999), x.get("url", "")))
    return {
        "ok": True,
        "found": found,
        "scanned": len(candidates),
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


# ---------------------------------------------------------------- Jellyfin / 部署模式 / 本地代理自动检测
_COMMON_JF_PORTS: Tuple[int, ...] = (8096, 8920, 26296, 8097, 8098, 18096, 8099)
_COMMON_PROXY_PORTS: Tuple[Tuple[int, str], ...] = (
    (10808, "v2rayN"),
    (10809, "v2rayN HTTP"),
    (7890, "Clash / Mihomo"),
    (7897, "Clash Verge"),
    (20171, "v2rayA"),
    (1081, "HTTP 代理"),
    (8118, "Privoxy / HTTP 代理"),
)


def _fingerprint_jellyfin(url: str, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    """通过免鉴权公开接口 /System/Info/Public 精准识别 Jellyfin 服务（零误报）。"""
    t0 = time.time()
    op = _http_opener()
    try:
        req = urllib.request.Request(
            url.rstrip("/") + "/System/Info/Public",
            headers={"Accept": "application/json", "User-Agent": "CinemaHub/2.3"},
        )
        with op.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            info = json.loads(resp.read(8192).decode("utf-8", "replace") or "{}")
            if isinstance(info, dict) and info.get("Version") and (info.get("ServerName") or info.get("ProductName")):
                return {
                    "url": url.rstrip("/"),
                    "server_name": str(info.get("ServerName") or info.get("ProductName") or "Jellyfin"),
                    "version": str(info.get("Version") or ""),
                    "is_builtin": url.rstrip("/") == "http://jellyfin:8096",
                    "latency_ms": int((time.time() - t0) * 1000),
                }
    except Exception:  # noqa: BLE001
        pass
    return None


def detect_jellyfin_services(
    hint_url: str = "",
    extra_ports: Optional[List[int]] = None,
    override_state_dir: Optional[str] = None,
    timeout: float = 1.5,
) -> Dict[str, Any]:
    """并发扫描容器内网与宿主机常见端口，自动发现正在运行的 Jellyfin 服务。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    t0 = time.time()
    hosts: List[str] = []
    ports: List[int] = []

    def add_host(h: str) -> None:
        hh = (h or "").strip()
        if hh and _is_safe_scan_host(hh) and hh not in hosts:
            hosts.append(hh)

    def add_port(p: Any) -> None:
        try:
            pi = int(p)
        except (TypeError, ValueError):
            return
        if 1 <= pi <= 65535 and pi not in ports:
            ports.append(pi)

    if _in_docker():
        add_host("jellyfin")
        add_host("host.docker.internal")
    else:
        add_host("127.0.0.1")

    for raw_u in (hint_url, effective_values(override_state_dir)[0].get("jellyfin_url", "")):
        if raw_u:
            try:
                pu = urllib.parse.urlparse(raw_u)
                if pu.hostname and not (_in_docker() and _is_loopback_url(raw_u)):
                    add_host(pu.hostname)
                if pu.port:
                    add_port(pu.port)
            except ValueError:
                pass

    for env_k in ("JELLYFIN_PORT", "HOST_PORT_JELLYFIN"):
        add_port(os.environ.get(env_k))
    for ep in (extra_ports or []):
        add_port(ep)
    for cp in _COMMON_JF_PORTS:
        add_port(cp)

    candidates: List[str] = []
    for h in hosts:
        if h == "jellyfin":
            candidates.append("http://jellyfin:8096")
        else:
            for p in ports:
                candidates.append(f"http://{h}:{p}")

    found: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(16, max(4, len(candidates)))) as pool:
        futs = {pool.submit(_fingerprint_jellyfin, u, timeout): u for u in candidates}
        for fut in as_completed(futs):
            try:
                hit = fut.result()
                if hit:
                    found.append(hit)
            except Exception:  # noqa: BLE001
                pass

    # 内置 jellyfin:8096 排最前，其次按延迟排序
    found.sort(key=lambda x: (0 if x.get("is_builtin") else 1, x.get("latency_ms", 9999), x.get("url", "")))
    return {
        "ok": True,
        "found": found,
        "has_builtin_jellyfin": any(bool(x.get("is_builtin")) for x in found),
        "scanned": len(candidates),
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


def detect_deploy_mode(timeout: float = 1.0) -> Dict[str, Any]:
    """自动识别当前是模式一（3 容器内置 Jellyfin）还是模式二（2 容器轻量接入）。"""
    builtin = _fingerprint_jellyfin("http://jellyfin:8096", timeout=timeout) if _in_docker() else None
    mode = "fullstack" if builtin else "existing"
    return {
        "ok": True,
        "mode": mode,
        "has_builtin_jellyfin": bool(builtin),
        "jellyfin": builtin,
    }


def detect_local_proxies(timeout: float = 0.8) -> Dict[str, Any]:
    """并发探测宿主机常见本地代理端口（v2rayN 10808 / Clash 7890 / 7897 等）。"""
    import socket
    from concurrent.futures import ThreadPoolExecutor, as_completed

    t0 = time.time()
    host = "host.docker.internal" if _in_docker() else "127.0.0.1"

    def probe(port: int, label: str) -> Optional[Dict[str, Any]]:
        pt0 = time.time()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return {
                    "url": f"http://{host}:{port}",
                    "host": host,
                    "port": port,
                    "label": label,
                    "latency_ms": int((time.time() - pt0) * 1000),
                }
        except OSError:
            return None

    found: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=len(_COMMON_PROXY_PORTS)) as pool:
        futs = {pool.submit(probe, p, lbl): (p, lbl) for p, lbl in _COMMON_PROXY_PORTS}
        for fut in as_completed(futs):
            try:
                hit = fut.result()
                if hit:
                    found.append(hit)
            except Exception:  # noqa: BLE001
                pass

    order = {p: idx for idx, (p, _l) in enumerate(_COMMON_PROXY_PORTS)}
    found.sort(key=lambda x: (order.get(int(x.get("port") or 0), 99), x.get("latency_ms", 9999)))
    return {
        "ok": True,
        "found": found,
        "scanned": len(_COMMON_PROXY_PORTS),
        "elapsed_ms": int((time.time() - t0) * 1000),
    }


# ---------------------------------------------------------------- 安全目录浏览
def _allowed_browse_roots(organizer_mod: Any = None, extra_roots: Optional[List[str]] = None) -> List[str]:
    cands: List[str] = []
    if organizer_mod is not None:
        for d in getattr(organizer_mod, "DISKS", []) or []:
            r = str(d.get("root") or "").strip().rstrip("/")
            if r:
                cands.append(r)
    for prefix in ("/data", "/media", "/mnt", "/vol", "/downloads"):
        cands.append(prefix)
    for i in range(2, 17):
        cands.append(f"/data{i}")
        cands.append(f"/media{i}")
    for r in extra_roots or []:
        if r:
            cands.append(str(r).strip())

    seen = set()
    roots: List[str] = []
    for c in cands:
        try:
            rp = os.path.realpath(c)
        except OSError:
            continue
        if rp in seen or not os.path.isdir(rp):
            continue
        # 拒绝根目录或系统敏感目录
        if rp in ("/", "/etc", "/proc", "/sys", "/root", "/var", "/state", "/app"):
            continue
        seen.add(rp)
        roots.append(rp)
    return roots


def _is_within(path: str, roots: List[str]) -> bool:
    rp = os.path.realpath(path)
    for r in roots:
        if rp == r or rp.startswith(r + os.sep):
            return True
    return False


def browse_dirs(
    req_path: str = "",
    organizer_mod: Any = None,
    extra_roots: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """安全浏览容器已挂载的数据目录，供向导与系统设置点选路径。"""
    roots = _allowed_browse_roots(organizer_mod, extra_roots=extra_roots)
    root_items = []
    for r in roots:
        free_b, total_b = 0, 0
        try:
            u = shutil.disk_usage(r)
            free_b, total_b = int(u.free), int(u.total)
        except OSError:
            pass
        root_items.append({
            "path": r.replace("\\", "/"),
            "name": os.path.basename(r) or r,
            "free_bytes": free_b,
            "total_bytes": total_b,
            "writable": os.access(r, os.W_OK),
        })

    if not roots:
        return {"ok": True, "path": "", "parent": "", "roots": [], "dirs": []}

    target = (req_path or "").strip()
    if not target:
        target = roots[0]
    else:
        if "\x00" in target:
            raise ValueError("路径包含非法字符")
        if not os.path.exists(target):
            # 若目标尚不存在（例如 /data/media/movies 尚未创建），回退到最近存在的父目录
            probe = target
            while probe and probe != os.path.dirname(probe) and not os.path.exists(probe):
                probe = os.path.dirname(probe)
            target = probe if (probe and _is_within(probe, roots)) else roots[0]

    rp = os.path.realpath(target)
    if not _is_within(rp, roots):
        raise PermissionError("仅允许浏览已挂载的数据目录")
    if not os.path.isdir(rp):
        rp = os.path.dirname(rp)

    parent_rp = os.path.dirname(rp)
    parent = parent_rp.replace("\\", "/") if (parent_rp != rp and _is_within(parent_rp, roots)) else ""

    dirs: List[Dict[str, Any]] = []
    try:
        entries = sorted(os.listdir(rp), key=lambda x: x.lower())
    except OSError as exc:
        raise OSError(f"读取目录失败：{exc}") from exc

    for name in entries:
        if name.startswith("."):
            continue
        full = os.path.join(rp, name)
        try:
            if not os.path.isdir(full):
                continue
            dirs.append({
                "name": name,
                "path": full.replace("\\", "/"),
                "writable": os.access(full, os.W_OK),
            })
        except OSError:
            continue

    return {
        "ok": True,
        "path": rp.replace("\\", "/"),
        "parent": parent,
        "roots": root_items,
        "dirs": dirs[:200],
    }
