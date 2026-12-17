"""TMDb 只读查询：拿官方季/集列表，用来把本地文件对齐到正确的 SxxExx。"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

from . import config

TMDB_IMG = "https://image.tmdb.org/t/p/w300"


def _get(path: str, **params) -> dict:
    params.setdefault("language", "zh-CN")
    params["api_key"] = config.TMDB_API_KEY
    url = f"{config.TMDB_BASE_URL.rstrip('/')}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)


def search_series(name: str, year: int | None = None) -> dict | None:
    params = {"query": name}
    if year:
        params["first_air_date_year"] = year
    d = _get("/search/tv", **params)
    results = d.get("results") or []
    return results[0] if results else None


def series_id_from_jellyfin(title: str) -> int | None:
    """从 Jellyfin 库里查这部剧的 TMDb id（Jellyfin 自己就是这么配的）。"""
    if not config.JELLYFIN_API_KEY:
        return None
    url = (f"{config.JELLYFIN_ADDR.rstrip('/')}/Items?"
           + urllib.parse.urlencode({"searchTerm": title, "Recursive": "true",
                                     "IncludeItemTypes": "Series", "Fields": "ProviderIds",
                                     "api_key": config.JELLYFIN_API_KEY}))
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            items = (json.load(r).get("Items") or [])
    except Exception:
        return None
    for it in items:
        if (it.get("Name") or "").strip() == title.strip():
            tid = (it.get("ProviderIds") or {}).get("Tmdb")
            if tid:
                try:
                    return int(tid)
                except ValueError:
                    return None
    return None


def backdrops(tv_id: int) -> list[dict]:
    """优先要无语言标记和中文的大图，按分辨率从大到小。"""
    d = _get(f"/tv/{tv_id}/images", include_image_language="zh,en,null")
    imgs = [b for b in (d.get("backdrops") or []) if (b.get("width") or 0) >= 1280]
    imgs.sort(key=lambda b: (b.get("width") or 0) * (b.get("height") or 0), reverse=True)
    return imgs


def original_language(tmdb_id: int, media_type: str = "movie") -> str:
    try:
        return (_get(f"/{media_type}/{tmdb_id}") or {}).get("original_language") or ""
    except Exception:
        return ""


def poster_candidates(tmdb_id: int, media_type: str = "movie") -> list[dict]:
    """候选海报：先大陆版，再原版，永远不含港台。"""
    try:
        d = _get(f"/{media_type}/{tmdb_id}/images", include_image_language="zh,en,null")
    except Exception:
        return []
    ps = [p for p in (d.get("posters") or []) if (p.get("width") or 0) >= 500]
    cn = sorted([p for p in ps if p.get("iso_639_1") == "zh" and p.get("iso_3166_1") == "CN"],
                key=lambda p: (p.get("vote_average") or 0,
                               (p.get("width") or 0) * (p.get("height") or 0)), reverse=True)
    orig = original_language(tmdb_id, media_type)
    classic = sorted([p for p in ps
                      if (p.get("iso_639_1") or "") not in ("zh",)
                      and p.get("iso_3166_1") not in ("TW", "HK")],
                     key=lambda p: ((p.get("iso_639_1") or "") == orig,
                                    (p.get("iso_639_1") or "") == "",
                                    p.get("vote_average") or 0), reverse=True)
    return cn + classic


def logo_candidates(tmdb_id: int, media_type: str = "movie") -> list[dict]:
    try:
        d = _get(f"/{media_type}/{tmdb_id}/images", include_image_language="zh,en,null")
    except Exception:
        return []
    ls = [l for l in (d.get("logos") or []) if (l.get("width") or 0) >= 300]
    cn = sorted([l for l in ls if l.get("iso_639_1") == "zh" and l.get("iso_3166_1") == "CN"],
                key=lambda l: (l.get("vote_average") or 0, l.get("width") or 0), reverse=True)
    orig = original_language(tmdb_id, media_type)
    classic = sorted([l for l in ls
                      if (l.get("iso_639_1") or "") not in ("zh",)
                      and l.get("iso_3166_1") not in ("TW", "HK")],
                     key=lambda l: ((l.get("iso_639_1") or "") == orig,
                                    (l.get("iso_639_1") or "") == "",
                                    l.get("vote_average") or 0), reverse=True)
    return cn + classic


def pick_poster(tmdb_id: int, media_type: str = "movie") -> dict | None:
    """规则：有大简体（zh/CN）就用；没有就用原版；绝不使用繁体（TW/HK）。"""
    try:
        d = _get(f"/{media_type}/{tmdb_id}/images", include_image_language="zh,en,null")
    except Exception:
        return None
    ps = [p for p in (d.get("posters") or []) if (p.get("width") or 0) >= 500]
    if not ps:
        return None
    cn = [p for p in ps if p.get("iso_639_1") == "zh" and p.get("iso_3166_1") == "CN"]
    if cn:
        return max(cn, key=lambda p: (p.get("vote_average") or 0,
                                      (p.get("width") or 0) * (p.get("height") or 0)))
    orig = original_language(tmdb_id, media_type)
    classic = [p for p in ps
               if (p.get("iso_639_1") or "") not in ("zh",)
               and p.get("iso_3166_1") not in ("TW", "HK")]
    if not classic:
        return None
    return max(classic, key=lambda p: ((p.get("iso_639_1") or "") == orig,
                                       (p.get("iso_639_1") or "") == "",
                                       p.get("vote_average") or 0,
                                       (p.get("width") or 0) * (p.get("height") or 0)))


def pick_logo(tmdb_id: int, media_type: str = "movie") -> dict | None:
    """规则同上：zh/CN 优先；没有就返回 None（调用方会删掉繁体艺术字）。"""
    try:
        d = _get(f"/{media_type}/{tmdb_id}/images", include_image_language="zh,en,null")
    except Exception:
        return None
    ls = [l for l in (d.get("logos") or []) if (l.get("width") or 0) >= 300]
    if not ls:
        return None
    cn = [l for l in ls if l.get("iso_639_1") == "zh" and l.get("iso_3166_1") == "CN"]
    if cn:
        return max(cn, key=lambda l: (l.get("vote_average") or 0, l.get("width") or 0))
    orig = original_language(tmdb_id, media_type)
    classic = [l for l in ls
               if (l.get("iso_639_1") or "") not in ("zh",)
               and l.get("iso_3166_1") not in ("TW", "HK")]
    if not classic:
        return None
    return max(classic, key=lambda l: ((l.get("iso_639_1") or "") == orig,
                                       (l.get("iso_639_1") or "") == "",
                                       l.get("vote_average") or 0, l.get("width") or 0))


def images_url(size: str, path: str) -> str:
    return f"https://image.tmdb.org/t/p/{size}{path}"


def episodes(tv_id: int) -> list[dict]:
    """返回所有季的所有集：[{season, episode, name, air_date}]"""
    detail = _get(f"/tv/{tv_id}")
    out: list[dict] = []
    for s in detail.get("seasons") or []:
        sn = s.get("season_number")
        if sn is None:
            continue
        try:
            sd = _get(f"/tv/{tv_id}/season/{sn}")
        except Exception:
            continue
        for e in sd.get("episodes") or []:
            out.append({
                "season": int(e.get("season_number") or sn),
                "episode": int(e.get("episode_number") or 0),
                "name": e.get("name") or "",
                "air_date": e.get("air_date") or "",
            })
    return out
