"""可扩展的后端接口：存储（网盘）与搜索源。

当前内置：
  - 存储：quark（夸克网盘，见 quark.py）
  - 搜索：pansou（PanSou 搜索 API，见 pansou.py）

接入其他网盘时，实现与 Quark 相同的方法集合即可（list_dir / find_child / ensure_dir /
move / rename / delete / wait_task / share_token / share_detail / share_save），
并在 STORAGE_PROVIDERS 里注册；搜索源实现 search(keyword) -> SearchResult。
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from .models import SearchResult


@runtime_checkable
class StorageProvider(Protocol):
    def list_dir(self, fid: str, refresh: bool = False) -> list[dict]: ...

    def find_child(self, parent_fid: str, name: str, refresh: bool = False) -> dict | None: ...

    def ensure_dir(self, parent_fid: str, name: str) -> str: ...

    def move(self, fids: list[str], to_fid: str) -> Any: ...

    def rename(self, fid: str, name: str) -> Any: ...

    def delete(self, fids: list[str]) -> Any: ...

    def wait_task(self, task: Any, timeout: int = 120) -> Any: ...

    def share_token(self, pwd_id: str, passcode: str = "") -> str: ...

    def share_detail(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> list[dict]: ...

    def share_save(self, pwd_id: str, stoken: str, fids: list[str], to_fid: str) -> Any: ...


@runtime_checkable
class SearchProvider(Protocol):
    def search(self, keyword: str) -> SearchResult: ...


def get_storage(name: str | None = None, quark_cls: Any = None) -> StorageProvider:
    """按 STORAGE_PROVIDER 创建存储后端（当前只内置 quark）。"""
    from . import config

    name = (name or config.STORAGE_PROVIDER or "quark").strip().lower()
    if name in ("quark", "夸克"):
        if quark_cls is None:
            from .quark import Quark
            quark_cls = Quark
        return quark_cls(config.QUARK_COOKIE)
    raise ValueError(f"不支持的存储后端: {name}（在 bot/providers.py 中注册新的网盘实现）")


def get_search(name: str | None = None) -> SearchProvider:
    """按 SEARCH_PROVIDER 创建搜索源（当前只内置 pansou）。"""
    from . import config

    name = (name or config.SEARCH_PROVIDER or "pansou").strip().lower()
    if name in ("pansou", ""):
        from . import pansou
        return pansou
    raise ValueError(f"不支持的搜索源: {name}（在 bot/providers.py 中注册新的搜索实现）")
