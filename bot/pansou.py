"""PanSou 网盘搜索 API（聚合 TG 频道），作为 Telegram userbot 的替代搜索源。

自建（github.com/fish2018/pansou）后在 PANSOU_ADDR 配置地址；也可指向公共实例。
"""
from __future__ import annotations

import json
import urllib.request

from . import config
from .models import SearchHit, SearchResult


def _post(addr: str, keyword: str) -> dict:
    body = json.dumps({"kw": keyword, "res": "merge", "src": "all"}).encode()
    last: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(f"{addr}/api/search", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=config.PANSOU_TIMEOUT) as r:
                return json.load(r)
        except Exception as e:  # 公开实例偶尔会卡住，重试一次
            last = e
    raise RuntimeError(f"PanSou 请求失败（{config.PANSOU_ADDR}）：{last}")


TYPE_LABEL = {
    "quark": "夸克网盘", "baidu": "百度网盘", "aliyun": "阿里云盘", "xunlei": "迅雷网盘",
    "uc": "UC网盘", "115": "115网盘", "pikpak": "PikPak", "tianyi": "天翼云盘",
    "mobile": "移动云盘", "123": "123网盘", "guangya": "光鸭云盘", "magnet": "磁力",
    "ed2k": "电驴", "others": "其他",
}


def search_all(keyword: str, addr: str | None = None) -> dict[str, list[dict]]:
    """返回所有网盘类型的结果：{类型: [{title, url, password, datetime}]}"""
    addr = (addr or config.PANSOU_ADDR).rstrip("/")
    d = _post(addr, keyword)
    merged = ((d.get("data") or {}).get("merged_by_type") or {})
    out: dict[str, list[dict]] = {}
    for typ, items in merged.items():
        rows = []
        for it in items or []:
            url = (it.get("url") or "").strip()
            if not url:
                continue
            rows.append({"title": (it.get("note") or "").strip(),
                         "url": url,
                         "password": (it.get("password") or "").strip(),
                         "datetime": it.get("datetime") or ""})
        if rows:
            out[typ] = rows
    return out


def search(keyword: str, addr: str | None = None) -> SearchResult:
    addr = (addr or config.PANSOU_ADDR).rstrip("/")
    d = _post(addr, keyword)

    res = SearchResult()
    merged = ((d.get("data") or {}).get("merged_by_type") or {})
    for it in (merged.get("quark") or []):
        url = it.get("url") or ""
        pwd = (it.get("password") or "").strip()
        if url and pwd and "pwd=" not in url:
            url = f"{url}?pwd={pwd}"
        note = it.get("note") or ""
        if url:
            res.hits.append(SearchHit(text=note, url=url, raw=note))
            res.messages.append(note)
    return res
