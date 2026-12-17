"""夸克网盘 API 客户端（逆向接口，接口挂了改这里）。

只做这几件事：列目录、建目录、重命名、移动、删除、解析分享链接并转存。
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request

BASE = "https://drive-pc.quark.cn/1/clouddrive"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".ts", ".m2ts", ".avi", ".mov", ".wmv", ".flv", ".rmvb", ".webm", ".iso"}
SUB_EXT = {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt"}


class QuarkError(RuntimeError):
    pass


def parse_share_link(url: str) -> tuple[str, str]:
    """从分享链接里取 (pwd_id, passcode)。支持 ?pwd=xxx 和 '提取码：xxx'。"""
    m = re.search(r"pan\.quark\.cn/s/([0-9a-zA-Z]+)", url)
    if not m:
        raise QuarkError(f"不是夸克分享链接: {url}")
    pwd_id = m.group(1)
    passcode = ""
    m2 = re.search(r"[?&]pwd=([0-9a-zA-Z]{4})", url)
    if m2:
        passcode = m2.group(1)
    else:
        m3 = re.search(r"(?:提取码|密码)\s*[:：]?\s*([0-9a-zA-Z]{4})", url)
        if m3:
            passcode = m3.group(1)
    return pwd_id, passcode


def is_video(name: str) -> bool:
    return any(name.lower().endswith(e) for e in VIDEO_EXT)


def is_sub(name: str) -> bool:
    return any(name.lower().endswith(e) for e in SUB_EXT)


class Quark:
    def __init__(self, cookie: str):
        self.cookie = cookie
        self._dir_cache: dict[str, list[dict]] = {}

    # ---------- 基础请求 ----------
    def _req(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        q = {"pr": "ucpro", "fr": "pc"}
        if params:
            q.update({k: v for k, v in params.items() if v is not None})
        url = f"{BASE}{path}?{urllib.parse.urlencode(q, doseq=True)}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Cookie": self.cookie,
            "Referer": "https://pan.quark.cn/",
            "User-Agent": UA,
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:  # noqa: PERF203
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
            if e.code == 400 and "23008" in body:
                raise QuarkError("同名文件已存在") from e
            if e.code == 403 and "sharepage" in path:
                raise QuarkError("分享打不开（需要提取码、已失效或被和谐）") from e
            if e.code == 401:
                raise QuarkError("夸克登录态失效（Cookie 过期）") from e
            raise QuarkError(f"夸克接口 HTTP {e.code}: {path} {body}") from e
        try:
            d = json.loads(raw)
        except json.JSONDecodeError as e:
            raise QuarkError(f"夸克接口返回非 JSON: {path} {raw[:200]}") from e
        code = d.get("code")
        if code not in (0, 200) or d.get("status") not in (None, 200):
            msg = str(d.get("message") or "")
            if code in (31001, 31002, 14102) or "登录" in msg or "login" in msg.lower():
                raise QuarkError("夸克登录态失效（Cookie 过期）：去浏览器重新复制 Cookie 更新 QUARK_COOKIE")
            raise QuarkError(f"夸克接口错误 {path}: code={code} message={msg}")
        return d

    # ---------- 目录 ----------
    def list_dir(self, fid: str, refresh: bool = False) -> list[dict]:
        if not refresh and fid in self._dir_cache:
            return self._dir_cache[fid]
        items: list[dict] = []
        page = 1
        while True:
            d = self._req("GET", "/file/sort", {
                "pdir_fid": fid, "_page": page, "_size": 100, "_fetch_total": 1,
                "_sort": "file_type:asc,file_name:asc",
            })
            data = d.get("data") or {}
            batch = data.get("list") or []
            items.extend(batch)
            total = int((data.get("metadata") or {}).get("_total") or 0)
            if not batch or len(items) >= total or len(batch) < 100:
                break
            page += 1
        self._dir_cache[fid] = items
        return items

    def find_child(self, parent_fid: str, name: str, refresh: bool = False) -> dict | None:
        for it in self.list_dir(parent_fid, refresh=refresh):
            if it["file_name"] == name:
                return it
        return None

    def mkdir(self, parent_fid: str, name: str) -> str:
        d = self._req("POST", "/file", body={
            "pdir_fid": parent_fid, "file_name": name, "dir_path": "", "dir_init_lock": False,
        })
        fid = ((d.get("data") or {}).get("fid"))
        if not fid:
            raise QuarkError(f"建目录失败: {name} {d}")
        self._dir_cache.pop(parent_fid, None)
        return fid

    def ensure_dir(self, parent_fid: str, name: str) -> str:
        it = self.find_child(parent_fid, name, refresh=True)
        if it and it.get("dir"):
            return it["fid"]
        return self.mkdir(parent_fid, name)

    def rename(self, fid: str, new_name: str) -> None:
        self._req("POST", "/file/rename", body={"fid": fid, "file_name": new_name})
        self._dir_cache.clear()

    def move(self, fids: list[str], to_fid: str) -> str | None:
        d = self._req("POST", "/file/move", body={
            "filelist": fids, "to_pdir_fid": to_fid, "action_type": 1,
        })
        self._dir_cache.clear()
        return (d.get("data") or {}).get("task_id")

    def delete(self, fids: list[str]) -> str | None:
        d = self._req("POST", "/file/delete", body={
            "filelist": fids, "action_type": 2, "exclude_fids": [],
        })
        self._dir_cache.clear()
        return (d.get("data") or {}).get("task_id")

    # ---------- 任务 ----------
    def wait_task(self, task_id: str | None, timeout: int = 300) -> None:
        if not task_id:
            return
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self._req("GET", "/task", {"task_id": task_id, "retry_index": 0})
            data = d.get("data") or {}
            status = data.get("status")
            if status == 2:
                return
            if status not in (0, 1, None) and status != 2:
                raise QuarkError(f"任务失败 task={task_id}: {data.get('message') or data}")
            time.sleep(1.5)
        raise QuarkError(f"任务超时 task={task_id}")

    # ---------- 分享 ----------
    def share_token(self, pwd_id: str, passcode: str = "") -> str:
        d = self._req("POST", "/share/sharepage/token", body={"pwd_id": pwd_id, "passcode": passcode})
        stoken = (d.get("data") or {}).get("stoken")
        if not stoken:
            raise QuarkError(f"取分享 token 失败（链接失效或提取码不对）: {d}")
        return stoken

    def share_detail(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> list[dict]:
        d = self._req("GET", "/share/sharepage/detail", {
            "pwd_id": pwd_id, "stoken": stoken, "pdir_fid": pdir_fid, "force": 0,
            "_page": 1, "_size": 200, "_fetch_banner": 0, "_fetch_share": 0, "_fetch_total": 1,
            "_sort": "file_type:asc,file_name:asc",
        })
        return (d.get("data") or {}).get("list") or []

    def share_save(self, pwd_id: str, stoken: str, items: list[dict], to_fid: str) -> str | None:
        fid_list = [it["fid"] for it in items]
        token_list = [it.get("share_fid_token") or it.get("fid_token") for it in items]
        d = self._req("POST", "/share/sharepage/save", body={
            "fid_list": fid_list,
            "fid_token_list": token_list,
            "to_pdir_fid": to_fid,
            "pwd_id": pwd_id,
            "stoken": stoken,
            "pdir_fid": "0",
            "scene": "link",
        })
        return (d.get("data") or {}).get("task_id")
