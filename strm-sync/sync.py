#!/usr/bin/env python3
"""从 OpenList 递归生成 strm 媒体库。

视频文件 -> 同名 .strm，内容为 OpenList 的 /d/ 直链（HTTPStrm，供 MediaWarp 302 重定向）
  注：Jellyfin 12 不解析内容为本地路径的 strm，因此不能用 AlistStrm 模式
字幕文件 -> 下载到本地同目录（体积小，便于 Jellyfin/Infuse 识别外挂字幕）

环境变量：
  OPENLIST_ADDR        OpenList API 地址（容器内可用 http://openlist:5244）
  OPENLIST_PUBLIC_ADDR 写进 strm 的地址（客户端能访问，如 http://<LAN_IP>:5244），默认同 OPENLIST_ADDR
  OPENLIST_USER / OPENLIST_PASS  OpenList 账号
  SYNC_PAIRS           "OpenList路径=本地目录" 列表，分号分隔
  PRUNE                1 = 删除网盘上已不存在的本地 strm/字幕
  PRUNE_MAX            单个目录待删除数量上限，超过则跳过删除（默认 0 = 不限制）
  LIST_INTERVAL        每次列目录前的间隔秒数（默认 2），避免触发网盘 API 限频
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".ts", ".m2ts", ".avi", ".mov", ".wmv", ".flv", ".rmvb", ".webm", ".iso"}
SUB_EXT = {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt"}

ADDR = os.environ["OPENLIST_ADDR"].rstrip("/")
PUBLIC_ADDR = os.environ.get("OPENLIST_PUBLIC_ADDR", ADDR).rstrip("/")
TOKEN = ""
LIST_INTERVAL = float(os.environ.get("LIST_INTERVAL", "2"))
stats = {"dirs": 0, "strm_new": 0, "strm_same": 0, "sub_new": 0, "pruned": 0, "errors": 0}


def api(path, payload, retries=3):
    for i in range(retries):
        try:
            req = urllib.request.Request(
                ADDR + path,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "Authorization": TOKEN},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            if d["code"] != 200:
                raise RuntimeError(d["message"])
            return d["data"]
        except Exception as e:
            if i == retries - 1:
                raise
            print(f"  重试 {path} {payload.get('path', '')}: {e}", flush=True)
            time.sleep(2 * (i + 1))


def make_url(base, rpath, sign):
    url = f"{base}/d{urllib.parse.quote(rpath)}"
    return url + "?sign=" + sign if sign else url


def download_url(rpath, sign):
    """写进 strm 的地址（客户端可访问）。"""
    return make_url(PUBLIC_ADDR, rpath, sign)


def walk(remote, local, keep):
    time.sleep(LIST_INTERVAL)
    stats["dirs"] += 1
    try:
        data = api("/api/fs/list", {"path": remote, "per_page": 0})
    except Exception as e:
        print(f"[错误] 列目录失败 {remote}: {e}", flush=True)
        stats["errors"] += 1
        return
    os.makedirs(local, exist_ok=True)
    for item in data.get("content") or []:
        name = item["name"]
        rpath = f"{remote}/{name}"
        if item["is_dir"]:
            if name.upper() in {"BDMV", "CERTIFICATE"}:  # 原盘目录结构不做 strm
                print(f"[跳过] 原盘目录 {rpath}", flush=True)
                continue
            walk(rpath, os.path.join(local, name), keep)
            continue
        stem, ext = os.path.splitext(name)
        ext = ext.lower()
        if ext in VIDEO_EXT:
            if "sample" in stem.lower() and item["size"] < 500 * 1024 * 1024:
                continue
            target = os.path.join(local, stem + ".strm")
            content = download_url(rpath, item.get("sign"))
            keep.add(target)
            if os.path.exists(target):
                with open(target, encoding="utf-8") as f:
                    if f.read() == content:
                        stats["strm_same"] += 1
                        continue
            with open(target, "w", encoding="utf-8") as f:
                f.write(content)
            stats["strm_new"] += 1
            print(f"[strm] {target}", flush=True)
        elif ext in SUB_EXT:
            target = os.path.join(local, name)
            keep.add(target)
            if os.path.exists(target) and os.path.getsize(target) == item["size"]:
                continue
            try:
                with urllib.request.urlopen(make_url(ADDR, rpath, item.get("sign")), timeout=120) as r, open(target + ".part", "wb") as f:
                    f.write(r.read())
                os.replace(target + ".part", target)
                stats["sub_new"] += 1
                print(f"[字幕] {target}", flush=True)
            except Exception as e:
                print(f"[错误] 下载字幕失败 {rpath}: {e}", flush=True)
                stats["errors"] += 1


def prune(local, keep, max_delete=0):
    # max_delete > 0 时，待删数量超过上限则整体跳过，防止 OpenList 异常返回空列表导致误删整个库
    stale = [
        os.path.join(root, fn)
        for root, _, files in os.walk(local)
        for fn in files
        if os.path.splitext(fn)[1].lower() in SUB_EXT | {".strm"} and os.path.join(root, fn) not in keep
    ]
    if max_delete and len(stale) > max_delete:
        print(f"[错误] 待删除 {len(stale)} 个文件，超过上限 {max_delete}，已跳过删除，请人工确认", flush=True)
        stats["errors"] += 1
        return
    for p in stale:
        os.remove(p)
        stats["pruned"] += 1
        print(f"[删除] {p}", flush=True)
    for root, _, _ in os.walk(local, topdown=False):
        if root != local and not os.listdir(root):
            os.rmdir(root)


def main():
    global TOKEN
    TOKEN = api("/api/auth/login", {"username": os.environ["OPENLIST_USER"], "password": os.environ["OPENLIST_PASS"]})["token"]
    pairs = [p.split("=", 1) for p in os.environ["SYNC_PAIRS"].split(";") if p.strip()]
    for remote, local in pairs:
        remote, local = remote.strip().rstrip("/"), local.strip()
        print(f"== 同步 {remote} -> {local}", flush=True)
        keep = set()
        walk(remote, local, keep)
        if os.environ.get("PRUNE") == "1" and stats["errors"] == 0:
            prune(local, keep, int(os.environ.get("PRUNE_MAX", "0")))
    print("完成:", json.dumps(stats, ensure_ascii=False), flush=True)
    sys.exit(1 if stats["errors"] else 0)


if __name__ == "__main__":
    main()
