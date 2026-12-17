"""OpenList 目录缓存刷新 + 触发 strm-hook 同步到 Jellyfin。"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

from . import config


def _post(url: str, payload: dict, token: str = "") -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = token
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


class OpenList:
    def __init__(self) -> None:
        self.addr = config.OPENLIST_ADDR.rstrip("/")
        self.token = ""

    def login(self) -> None:
        user = config.OPENLIST_ADMIN_USER or config.OPENLIST_USER
        pwd = config.OPENLIST_ADMIN_PASS or config.OPENLIST_PASS
        d = _post(f"{self.addr}/api/auth/login", {"username": user, "password": pwd})
        self.token = (d.get("data") or {}).get("token") or ""
        if not self.token:
            raise RuntimeError(f"OpenList 登录失败: {d}")

    def refresh_dir(self, path: str) -> int:
        """强制刷新（绕过缓存）并返回条目数。"""
        d = _post(f"{self.addr}/api/fs/list",
                  {"path": path, "per_page": 0, "refresh": True}, self.token)
        if d.get("code") != 200:
            raise RuntimeError(f"刷新目录失败 {path}: {d.get('message')}")
        return len((d.get("data") or {}).get("content") or [])

    def path_to_openlist(self, quark_path_parts: list[str]) -> str:
        """/电影/xxx -> /夸克网盘/电影/xxx"""
        return "/".join([config.OPENLIST_MOUNT.rstrip("/")] + [p.strip("/") for p in quark_path_parts])


def trigger_sync(openlist_path: str, timeout: int | None = None) -> str:
    """调 strm-hook 同步某个目录（同步完成后它会自己触发 Jellyfin 扫描）。"""
    timeout = timeout or config.SYNC_TIMEOUT
    addr = config.STRM_HOOK_ADDR.rstrip("/")
    d = _post(f"{addr}/sync", {"path": openlist_path})
    if "accepted" not in d:
        raise RuntimeError(f"触发同步失败: {d}")

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(3)
        try:
            with urllib.request.urlopen(f"{addr}/status", timeout=15) as r:
                st = json.load(r)
        except Exception:
            continue
        if not st.get("running"):
            last = st.get("last") or {}
            summary = last.get("summary") or ""
            if not last.get("ok", True):
                raise RuntimeError(f"同步失败: {summary}")
            return summary
    raise RuntimeError("同步超时，去 strm-hook 日志看下")
