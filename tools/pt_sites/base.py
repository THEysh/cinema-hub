#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""可扩展多 PT 站点抽象基类与统一数据模型。

设计目标：
  - 彻底解耦搜片、订阅、取种与具体站点实现；
  - 后续接入新 PT 站（如 NexusPHP / UNIT3D / Gazelle 站点）只需继承 PTSiteAdapter
    并在 PTSiteRegistry 中注册即可，无需改动 server.py 路由与前端搜片/订阅框架。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class SiteConfigField:
    """声明站点所需的配置字段（可用于自动渲染设置项与连通性测试）。"""
    key: str
    env_name: str
    label: str
    secret: bool = False
    default: str = ""
    placeholder: str = ""


@dataclass
class SiteSourceEntry:
    """暴露给 /api/sources 的单个可选搜索源条目（一个站点可暴露普通区与成人区两个源）。"""
    id: str
    name: str
    private: bool = True
    adult: bool = False
    site_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "private": self.private,
        }
        if self.adult:
            d["adult"] = True
        if self.site_id:
            d["site_id"] = self.site_id
        return d


class PTSiteAdapter(ABC):
    """所有 PT 站点适配器的统一抽象基类。"""

    site_id: str = ""
    display_name: str = ""
    supports_adult: bool = False
    supports_imdb_search: bool = False

    @abstractmethod
    def is_enabled(self) -> bool:
        """当前站点是否已配置凭据并处于启用状态。"""

    @abstractmethod
    def source_entries(self) -> List[SiteSourceEntry]:
        """返回该站点暴露给前端/订阅系统的搜索源列表（未启用时返回空列表）。"""

    def owns_source(self, source_id: str) -> bool:
        """判断指定 source_id（如 'mteam' / 'mteam_adult'）是否归属本站点。"""
        return any(s.id == source_id for s in self.source_entries())

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        source_id: Optional[str] = None,
        imdb_id: str = "",
        mode: str = "normal",
        page_size: int = 100,
    ) -> List[Dict[str, Any]]:
        """执行关键字或 IMDb 检索，返回统一格式的种子字典列表。"""

    def test_connection(self, config: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """连通性测试，返回 {ok, target, message/error, ...}。"""
        return {"ok": False, "target": self.site_id, "error": "该站点未实现连通性测试"}

    def config_fields(self) -> List[SiteConfigField]:
        """声明该站点需要的配置字段元数据。"""
        return []
