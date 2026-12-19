#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PT 站点注册中心（PTSiteRegistry）。

所有 PT 站点适配器统一注册在此：
  - /api/sources 通过 list_sources() 动态下发可用源；
  - 搜片与订阅通过 resolve_source(source_id) 路由到对应适配器；
  - 新增 PT 站只需实现 PTSiteAdapter 并调用 PT_REGISTRY.register(...)。
"""

from __future__ import annotations

import threading
from typing import Dict, List, Optional, Tuple

from .base import PTSiteAdapter, SiteSourceEntry


class PTSiteRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: Dict[str, PTSiteAdapter] = {}

    def register(self, adapter: PTSiteAdapter) -> None:
        if not adapter.site_id:
            raise ValueError("PTSiteAdapter.site_id 不能为空")
        with self._lock:
            self._adapters[adapter.site_id] = adapter

    def unregister(self, site_id: str) -> None:
        with self._lock:
            self._adapters.pop(site_id, None)

    def get(self, site_id: str) -> Optional[PTSiteAdapter]:
        with self._lock:
            return self._adapters.get(site_id)

    def all_adapters(self) -> List[PTSiteAdapter]:
        with self._lock:
            return list(self._adapters.values())

    def enabled_adapters(self) -> List[PTSiteAdapter]:
        return [a for a in self.all_adapters() if a.is_enabled()]

    def list_sources(self) -> List[Dict[str, object]]:
        """返回所有已启用站点的源列表（直接对应 /api/sources 的 items）。"""
        out: List[Dict[str, object]] = []
        for adapter in self.all_adapters():
            if not adapter.is_enabled():
                continue
            for entry in adapter.source_entries():
                out.append(entry.to_dict())
        return out

    def resolve_source(self, source_id: str) -> Optional[Tuple[PTSiteAdapter, SiteSourceEntry]]:
        """根据前端/订阅传入的 source_id（如 'mteam' / 'mteam_adult'）查找对应适配器。"""
        sid = str(source_id or "").strip()
        if not sid:
            return None
        for adapter in self.all_adapters():
            for entry in adapter.source_entries():
                if entry.id == sid:
                    return adapter, entry
        return None


PT_REGISTRY = PTSiteRegistry()
