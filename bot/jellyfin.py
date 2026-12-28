"""读 Jellyfin 库：判断某部片/剧是否已存在、已有哪些集。

比看夸克目录更可靠——Jellyfin 里的是「实际入库」的结果，不受目录改名影响。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

from . import config


def _get(path: str, **params) -> dict:
    params["api_key"] = config.JELLYFIN_API_KEY
    url = f"{config.JELLYFIN_ADDR.rstrip('/')}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.load(r)


def _norm(s: str) -> str:
    s = re.sub(r"[（(]\s*(?:19|20)\d{2}\s*[）)]", "", s or "")
    # 去掉所有标点和空白（「哈利·波特」和「哈利波特」应视为同一部）
    return re.sub(r"[\W_]+", "", s, flags=re.UNICODE).lower()


def _find(include_type: str, title: str) -> dict | None:
    if not config.JELLYFIN_API_KEY:
        return None
    try:
        d = _get("/Items", searchTerm=title, Recursive="true",
                 IncludeItemTypes=include_type, Fields="ProviderIds,Path,BackdropImageTags")
    except Exception:
        return None
    items = d.get("Items") or []
    for it in items:
        if (it.get("Name") or "").strip() == title.strip():
            return it
    want = _norm(title)
    for it in items:
        if _norm(it.get("Name")) == want:
            return it
    # Jellyfin 的搜索对「哈利·波特」和「哈利波特」不互通：搜不到时拉全量再按归一化片名比对
    try:
        all_items = _get("/Items", Recursive="true", IncludeItemTypes=include_type,
                         Fields="ProviderIds,Path,BackdropImageTags").get("Items") or []
    except Exception:
        all_items = []
    for it in all_items:
        if _norm(it.get("Name")) == want:
            return it
    return None


def series(title: str) -> dict | None:
    """返回 {id, name, episodes:[{season, episode, name, path}]}，库里没有则 None。"""
    it = _find("Series", title)
    if not it:
        return None
    try:
        eps = _get(f"/Shows/{it['Id']}/Episodes", Fields="Path,PremiereDate").get("Items") or []
    except Exception:
        eps = []
    return {
        "id": it["Id"],
        "tmdb": (it.get("ProviderIds") or {}).get("Tmdb"),
        "backdrops": len(it.get("BackdropImageTags") or []),
        "name": it.get("Name") or title,
        "episodes": [{"id": e.get("Id"),
                      "season": int(e.get("ParentIndexNumber") or 0),
                      "episode": int(e.get("IndexNumber") or 0),
                      "name": e.get("Name") or "",
                      "date": (e.get("PremiereDate") or "")[:10],
                      "path": e.get("Path") or ""} for e in eps],
    }


def _post(path: str, payload: dict) -> dict:
    import urllib.request
    params = {"api_key": config.JELLYFIN_API_KEY}
    sep = "&" if "?" in path else "?"
    url = f"{config.JELLYFIN_ADDR.rstrip('/')}{path}{sep}{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else {}


def apply_series_match(series_id: str, name: str, tmdb_id: int, year: int | None = None) -> bool:
    """把剧集纠正到指定的 TMDb 条目（防止文件夹名带年份被误匹配）。"""
    info = {"Name": name, "ProviderIds": {}}
    if year:
        info["Year"] = year
    try:
        cands = _post("/Items/RemoteSearch/Series", {"SearchInfo": info})
    except Exception:
        return False
    pick = next((c for c in cands if str((c.get("ProviderIds") or {}).get("Tmdb")) == str(tmdb_id)), None)
    if not pick:
        return False
    try:
        _post(f"/Items/RemoteSearch/Apply/{series_id}?ReplaceAllImages=true", pick)
        return True
    except Exception:
        return False


def all_series() -> list[dict]:
    return all_items("Series")


def all_items(item_type: str) -> list[dict]:
    if not config.JELLYFIN_API_KEY:
        return []
    try:
        d = _get("/Items", Recursive="true", IncludeItemTypes=item_type, Fields="ProviderIds")
    except Exception:
        return []
    out = []
    for i in (d.get("Items") or []):
        tid = (i.get("ProviderIds") or {}).get("Tmdb")
        out.append({"id": i["Id"], "name": i.get("Name") or "",
                    "tmdb": int(tid) if str(tid or "").isdigit() else None})
    return out


def items_without_tmdb(include_type: str) -> list[dict]:
    if not config.JELLYFIN_API_KEY:
        return []
    try:
        d = _get("/Items", Recursive="true", IncludeItemTypes=include_type,
                 Fields="ProviderIds")
    except Exception:
        return []
    return [{"id": i["Id"], "name": i.get("Name") or "", "year": i.get("ProductionYear")}
            for i in (d.get("Items") or []) if not (i.get("ProviderIds") or {}).get("Tmdb")]


def remote_search(kind: str, name: str, year: int | None = None) -> list[dict]:
    info = {"Name": name, "ProviderIds": {}}
    if year:
        info["Year"] = year
    try:
        return _post(f"/Items/RemoteSearch/{kind}", {"SearchInfo": info}) or []
    except Exception:
        return []


def apply_search_result(item_id: str, result: dict) -> bool:
    try:
        _post(f"/Items/RemoteSearch/Apply/{item_id}?ReplaceAllImages=true", result)
        return True
    except Exception:
        return False


def items_missing_backdrop(include_type: str = "Series") -> list[dict]:
    if not config.JELLYFIN_API_KEY:
        return []
    try:
        d = _get("/Items", Recursive="true", IncludeItemTypes=include_type,
                 Fields="BackdropImageTags,ProviderIds")
    except Exception:
        return []
    return [{"id": i["Id"], "name": i.get("Name") or "",
             "tmdb": (i.get("ProviderIds") or {}).get("Tmdb")}
            for i in (d.get("Items") or []) if not i.get("BackdropImageTags")]


def write_backdrop(item_id: str, data: bytes) -> bool:
    """直接写进 Jellyfin 的 metadata 目录，扫描后即可识别。"""
    import os
    folder = os.path.join(config.JELLYFIN_METADATA, "library", item_id[:2].lower(),
                          item_id.replace("-", "").lower())
    try:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "backdrop.jpg"), "wb") as f:
            f.write(data)
        return True
    except Exception:
        return False


_admin_id: str = ""


def admin_user_id() -> str:
    global _admin_id
    if _admin_id:
        return _admin_id
    try:
        users = _get("/Users") or []
        if isinstance(users, dict):
            users = users.get("Items") or []
        _admin_id = next((u["Id"] for u in users if (u.get("Policy") or {}).get("IsAdministrator")), "")
    except Exception:
        _admin_id = ""
    return _admin_id


def set_episode_name(item_id: str, name: str) -> bool:
    """改剧集标题并锁定，避免被 TMDb 的占位标题（“第 8 集”）覆盖。"""
    import urllib.parse
    uid = admin_user_id()
    if not uid:
        return False
    try:
        sep = "&" if "?" in f"/Items/{item_id}" else "?"
        url = (f"{config.JELLYFIN_ADDR.rstrip('/')}/Items/{item_id}"
               f"{sep}userId={uid}&api_key={config.JELLYFIN_API_KEY}")
        with urllib.request.urlopen(url, timeout=15) as r:
            item = json.load(r)
        item["Name"] = name
        # 只锁「名称」这一项，别把简介/图片也一起锁死
        item["LockedFields"] = list({*(item.get("LockedFields") or []), "Name"})
        item["LockData"] = False
        urllib.request.urlopen(
            urllib.request.Request(url, data=json.dumps(item).encode(),
                                   headers={"Content-Type": "application/json"}, method="POST"),
            timeout=20).read()
        return True
    except Exception:
        return False


def set_primary_image(item_id: str, data: bytes, content_type: str = "image/jpeg") -> bool:  # noqa: D401
    """直接给条目设置封面。"""
    if not config.JELLYFIN_API_KEY:
        return False
    try:
        url = (f"{config.JELLYFIN_ADDR.rstrip('/')}/Items/{item_id}/Images/Primary"
               f"?api_key={config.JELLYFIN_API_KEY}")
        import base64
        # Jellyfin 的图片接口要 base64 编码的请求体，Content-Type 仍写 image/*
        urllib.request.urlopen(
            urllib.request.Request(url, data=base64.b64encode(data),
                                   headers={"Content-Type": content_type}, method="POST"),
            timeout=60).read()
        return True
    except Exception:
        return False


def delete_image(item_id: str, kind: str) -> bool:
    """删掉某个图片（例如只有繁体艺术字时，宁可不显示）。"""
    if not config.JELLYFIN_API_KEY:
        return False
    try:
        url = (f"{config.JELLYFIN_ADDR.rstrip('/')}/Items/{item_id}/Images/{kind}"
               f"?api_key={config.JELLYFIN_API_KEY}")
        urllib.request.urlopen(urllib.request.Request(url, method="DELETE"), timeout=30).read()
        return True
    except Exception:
        return False


def set_logo(item_id: str, data: bytes, content_type: str = "image/png") -> bool:
    return set_image(item_id, "Logo", data, content_type)


def set_image(item_id: str, kind: str, data: bytes, content_type: str = "image/png") -> bool:
    if not config.JELLYFIN_API_KEY:
        return False
    try:
        import base64
        url = (f"{config.JELLYFIN_ADDR.rstrip('/')}/Items/{item_id}/Images/{kind}"
               f"?api_key={config.JELLYFIN_API_KEY}")
        urllib.request.urlopen(
            urllib.request.Request(url, data=base64.b64encode(data),
                                   headers={"Content-Type": content_type}, method="POST"),
            timeout=60).read()
        return True
    except Exception:
        return False


def merge_movie_versions(key: str) -> int:
    """同一部电影的多个清晰度文件合并成一个条目的多版本（key 可以是 folder 名或 TMDb id）。"""
    if not config.JELLYFIN_API_KEY:
        return 0
    try:
        d = _get("/Items", Recursive="true", IncludeItemTypes="Movie", Fields="ProviderIds,Path")
    except Exception:
        return 0
    items = []
    for i in (d.get("Items") or []):
        tid = str((i.get("ProviderIds") or {}).get("Tmdb") or "")
        path = i.get("Path") or ""
        if (key.isdigit() and tid == key) or (not key.isdigit() and key in path):
            items.append(i)
    if len(items) < 2:
        return 0
    try:
        _post("/Videos/MergeVersions?ids=" + ",".join(i["Id"] for i in items), {})
        return len(items)
    except Exception:
        return 0


def scan_library() -> bool:
    """触发一次媒体库扫描。"""
    try:
        _post("/Library/Refresh", {})
        return True
    except Exception:
        return False


def movie(title: str) -> dict | None:
    return _find("Movie", title)


def item_in_folder(folder: str, include_type: str = "Movie") -> dict | None:
    """按云盘目录名找条目（片名和目录名不一致时用）。"""
    if not config.JELLYFIN_API_KEY:
        return None
    try:
        d = _get("/Items", Recursive="true", IncludeItemTypes=include_type, Fields="ProviderIds,Path")
    except Exception:
        return None
    for it in d.get("Items") or []:
        if folder and folder in (it.get("Path") or ""):
            return it
    return None
