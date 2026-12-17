"""探测网盘文件的真实画面信息（分辨率/码率/时长），用于给电影多版本起名。

文件名可能是防和谐乱码，所以版本标签只看真实探测结果。
"""
from __future__ import annotations

import json
import subprocess
from urllib.parse import quote

from . import config


def openlist_url(path: str) -> str:
    """/夸克网盘/电影/xxx/a.mkv -> http://host:5244/d/..."""
    return f"{config.OPENLIST_ADDR.rstrip('/')}/d{quote(path, safe='/')}"


def probe(path: str, timeout: int = 60) -> dict | None:
    url = openlist_url(path)
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_entries", "stream=codec_type,codec_name,width,height,bit_rate",
             "-show_entries", "format=duration,size",
             "-rw_timeout", str(timeout * 1000000), url],
            capture_output=True, timeout=timeout + 20,
        )
        d = json.loads(out.stdout or b"{}")
    except Exception:
        return None
    if not d:
        return None
    video = next((s for s in d.get("streams") or [] if s.get("codec_type") == "video"), {})
    fmt = d.get("format") or {}
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    duration = float(fmt.get("duration") or 0) or 0
    size = int(fmt.get("size") or 0) or 0
    bitrate = int(video.get("bit_rate") or 0) or (int(size * 8 / duration) if duration else 0)
    if not width:
        return None
    return {"width": width, "height": height, "duration": round(duration),
            "size": size, "bitrate": bitrate, "codec": video.get("codec_name") or ""}


def resolution_label(width: int, height: int) -> str:
    """按长边判断（宽银幕 3840x1608 也算 4K）。"""
    long_edge = max(width, height)
    if long_edge >= 3000:
        return "4K"
    if long_edge >= 1700:
        return "1080P"
    if long_edge >= 1200:
        return "720P"
    return f"{long_edge}P" if long_edge else ""
