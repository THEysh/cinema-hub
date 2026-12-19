#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M-Team（馒头）PT 站点适配器实现。

通过回调绑定 server.py 中成熟的馒头搜索与凭据状态，避免循环导入，
同时让 M-Team 成为 PTSiteRegistry 的首个标准站点实现。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from .base import PTSiteAdapter, SiteConfigField, SiteSourceEntry


class MTeamAdapter(PTSiteAdapter):
    site_id = "mteam"
    display_name = "馒头"
    supports_adult = True
    supports_imdb_search = True

    def __init__(
        self,
        *,
        is_enabled_fn: Callable[[], bool],
        search_fn: Callable[..., List[Dict[str, Any]]],
    ) -> None:
        self._is_enabled_fn = is_enabled_fn
        self._search_fn = search_fn

    def is_enabled(self) -> bool:
        try:
            return bool(self._is_enabled_fn())
        except Exception:  # noqa: BLE001
            return False

    def source_entries(self) -> List[SiteSourceEntry]:
        if not self.is_enabled():
            return []
        return [
            SiteSourceEntry(id="mteam", name="馒头", private=True, adult=False, site_id=self.site_id),
            SiteSourceEntry(id="mteam_adult", name="馒头·成人", private=True, adult=True, site_id=self.site_id),
        ]

    def search(
        self,
        query: str,
        *,
        source_id: Optional[str] = None,
        imdb_id: str = "",
        mode: str = "normal",
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        eff_mode = "adult" if (source_id == "mteam_adult" or mode == "adult") else "normal"
        return self._search_fn(query, mode=eff_mode, imdb=imdb_id, page_size=page_size)

    def config_fields(self) -> List[SiteConfigField]:
        return [
            SiteConfigField(
                key="mteam_api_key",
                env_name="MTEAM_API_KEY",
                label="M-Team API Key",
                secret=True,
                placeholder="粘贴馒头 x-api-key",
            ),
            SiteConfigField(
                key="mteam_base",
                env_name="MTEAM_BASE",
                label="API 域名",
                default="api2.m-team.cc",
                placeholder="api2.m-team.cc",
            ),
        ]
