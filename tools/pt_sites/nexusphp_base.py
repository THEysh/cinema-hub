#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用 NexusPHP PT 站点适配基类（扩展预留骨架）。

后续若要接入其他 PT 站（如 HDHome / CHDBits / Audiences / 彩虹岛 / TTG 等）：
  1. 新建 `tools/pt_sites/<site>.py`，继承 `NexusPHPAdapter`；
  2. 填写 `site_id` / `display_name` / `default_base_url`，按站点页面结构实现
     `parse_search_html()` 与 `build_download_url()`；
  3. 在 `tools/settings_store.py` 声明对应的 cookie/passkey 字段；
  4. 在启动阶段调用 `PT_REGISTRY.register(MySiteAdapter())` 即可自动接入搜片、订阅与源列表。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import PTSiteAdapter, SiteConfigField, SiteSourceEntry


class NexusPHPAdapter(PTSiteAdapter):
    """NexusPHP 架构 PT 站的通用抽象基类，子类只需覆写站点差异点。"""

    default_base_url: str = ""
    cookie_env: str = ""
    passkey_env: str = ""

    def __init__(self, *, base_url: str = "", cookie: str = "", passkey: str = "") -> None:
        self.base_url = (base_url or self.default_base_url).rstrip("/")
        self.cookie = (cookie or "").strip()
        self.passkey = (passkey or "").strip()

    def is_enabled(self) -> bool:
        return bool(self.base_url and (self.cookie or self.passkey))

    def source_entries(self) -> List[SiteSourceEntry]:
        if not self.is_enabled():
            return []
        return [
            SiteSourceEntry(
                id=self.site_id,
                name=self.display_name or self.site_id,
                private=True,
                adult=False,
                site_id=self.site_id,
            )
        ]

    def build_download_url(self, torrent_id: str) -> str:
        if not self.passkey:
            return f"{self.base_url}/download.php?id={torrent_id}"
        return f"{self.base_url}/download.php?id={torrent_id}&passkey={self.passkey}"

    def search(
        self,
        query: str,
        *,
        source_id: Optional[str] = None,
        imdb_id: str = "",
        mode: str = "normal",
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        raise NotImplementedError(f"{self.__class__.__name__} 尚未实现 search()")

    def config_fields(self) -> List[SiteConfigField]:
        fields: List[SiteConfigField] = []
        if self.cookie_env:
            fields.append(SiteConfigField(
                key=f"{self.site_id}_cookie",
                env_name=self.cookie_env,
                label=f"{self.display_name} Cookie",
                secret=True,
            ))
        if self.passkey_env:
            fields.append(SiteConfigField(
                key=f"{self.site_id}_passkey",
                env_name=self.passkey_env,
                label=f"{self.display_name} Passkey",
                secret=True,
            ))
        return fields
