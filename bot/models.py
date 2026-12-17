"""搜索结果的数据结构（搜索源与 pipeline 共用）。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SearchHit:
    text: str
    url: str
    raw: str = ""


@dataclass
class SearchResult:
    messages: list[str] = field(default_factory=list)
    hits: list[SearchHit] = field(default_factory=list)
    details: list[str] = field(default_factory=list)
