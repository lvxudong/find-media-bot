#!/usr/bin/env python3
"""strm 同步服务：OpenList 页面按钮的回调 + 每晚定时全量同步。

POST /sync {"path": "/夸克网盘/电视剧/某剧"}  -> 后台同步该目录，同一时间只跑一个任务
GET  /status                                  -> {"running", "current", "progress", "last"}
每天 SYNC_AT 时刻                              -> 全量同步 SYNC_PAIRS 中的所有目录

每个任务：同步 strm（复用 sync.py 的 walk/prune，列目录走 OpenList 缓存）
→ 运行 Jellyfin「扫描媒体库」计划任务并等待完成（只读本地 strm，不访问网盘）
→ 核对 Jellyfin 中对应的条目（识别结果、集数）

环境变量（另见 sync.py）：
  SYNC_PAIRS         同 sync.py，用于把 OpenList 路径映射到本地目录
  SYNC_AT            每晚全量同步时间，如 04:00（容器时区）；留空则关闭
  PRUNE_MAX          全量同步时单个目录待删除数量上限（按钮同步不限制）
  JELLYFIN_ADDR      如 http://jellyfin:8096
  JELLYFIN_API_KEY
  JELLYFIN_STRM_ROOT Jellyfin 容器内 strm 根目录（默认 /media/strm），对应本地 LOCAL_STRM_ROOT
  LOCAL_STRM_ROOT   本地 strm 根目录（默认 /strm）
  HOOK_PORT         监听端口（默认 8098）
"""
import json
import os
import posixpath
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sync

PAIRS = [tuple(x.strip().rstrip("/") for x in p.split("=", 1)) for p in os.environ["SYNC_PAIRS"].split(";") if p.strip()]
SYNC_AT = os.environ.get("SYNC_AT", "").strip()
PRUNE_MAX = int(os.environ.get("PRUNE_MAX", "0"))
JELLYFIN_ADDR = os.environ["JELLYFIN_ADDR"].rstrip("/")
JELLYFIN_API_KEY = os.environ["JELLYFIN_API_KEY"]
JELLYFIN_STRM_ROOT = os.environ.get("JELLYFIN_STRM_ROOT", "/media/strm")
LOCAL_STRM_ROOT = os.environ.get("LOCAL_STRM_ROOT", "/strm").rstrip("/")
HOOK_PORT = int(os.environ.get("HOOK_PORT", "8098"))
SCAN_TIMEOUT = 1800  # 等待 Jellyfin 扫描的最长秒数

lock = threading.Lock()
state = {"running": False, "current": None, "phase": None, "progress": None, "last": None}


def log(msg):
    print(f"[hook] {datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n", end="", flush=True)  # 单次写入，避免多线程输出交错


def to_local(remote):
    for r, l in PAIRS:
        if remote == r or remote.startswith(r + "/"):
            return l + remote[len(r):]
    return None


def jellyfin(path, method="GET"):
    req = urllib.request.Request(
        JELLYFIN_ADDR + path,
        method=method,
        data=b"" if method == "POST" else None,
        headers={"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"'},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data else None


def utc(s):
    return datetime.fromisoformat(s[:19]).replace(tzinfo=timezone.utc)


def scan_jellyfin():
    """运行「扫描媒体库」计划任务并等待本次运行结束，返回 (状态, 秒数)"""
    task_id = next(t["Id"] for t in jellyfin("/ScheduledTasks") if t["Key"] == "RefreshLibrary")
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    jellyfin(f"/ScheduledTasks/Running/{task_id}", "POST")  # 若扫描已在运行，Jellyfin 会排队到其后执行
    deadline = time.time() + SCAN_TIMEOUT
    while time.time() < deadline:
        time.sleep(2)
        t = jellyfin(f"/ScheduledTasks/{task_id}")
        if t["State"] != "Idle":
            state["progress"] = f"Jellyfin 扫描 {t.get('CurrentProgressPercentage') or 0:.0f}%"
            continue
        r = t.get("LastExecutionResult") or {}
        if r.get("StartTimeUtc") and utc(r["StartTimeUtc"]) >= t0:  # 是本次触发的那一轮
            return r["Status"], int((utc(r["EndTimeUtc"]) - utc(r["StartTimeUtc"])).total_seconds())
    raise TimeoutError(f"Jellyfin 扫描超过 {SCAN_TIMEOUT // 60} 分钟未结束")


def identified(item):
    ids = item.get("ProviderIds") or {}
    return any(ids.get(k) for k in ("Tmdb", "Tvdb", "Imdb"))


def verify_jellyfin(pairs):
    """核对同步目录在 Jellyfin 中对应的电影/剧集，返回摘要行"""
    items = jellyfin("/Items?Recursive=true&IncludeItemTypes=Movie,Series&Fields=Path,ProviderIds")["Items"]
    lines = []
    for _, local in pairs:
        jpath = JELLYFIN_STRM_ROOT + local[len(LOCAL_STRM_ROOT):]
        # 同步的可能是条目本身、条目内的子目录（如 某剧/4K）、或包含多个条目的上级目录
        hits = [i for i in items if i.get("Path") and (
            i["Path"] == jpath or jpath.startswith(i["Path"] + "/") or i["Path"].startswith(jpath + "/"))]
        n_strm = sum(f.endswith(".strm") for _, _, files in os.walk(local) for f in files)
        if not hits:
            lines.append(f"Jellyfin 中没有对应条目（本地 strm {n_strm} 个）" + ("，可能是文件名无法识别" if n_strm else ""))
            continue
        if len(hits) > 5:
            missing = [i["Name"] for i in hits if not identified(i)]
            line = f"{posixpath.basename(jpath)}：Jellyfin 共 {len(hits)} 部（本地 strm {n_strm} 个）"
            if missing:
                line += f"，{len(missing)} 部未匹配到元数据：" + "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
            lines.append(line)
            continue
        for i in hits:
            line = f"《{i['Name']}》"
            if i.get("ProductionYear"):
                line += f"（{i['ProductionYear']}）"
            if i["Type"] == "Series":
                eps = jellyfin(f"/Items?ParentId={i['Id']}&Recursive=true&IncludeItemTypes=Episode&Limit=0")["TotalRecordCount"]
                line += f" {eps} 集"
            line += "" if identified(i) else " ⚠ 未匹配到元数据"
            lines.append("Jellyfin：" + line)
        lines.append(f"本地 strm {n_strm} 个")
    return lines


def run_job(label, pairs, max_delete=0):
    """调用方需已持有 lock；结束时释放"""
    state.update(running=True, current=label, phase="strm", progress=None)
    log(f"开始：{label}")
    start = time.time()
    lines, ok = [], False
    try:
        for k in sync.stats:
            sync.stats[k] = 0
        sync.TOKEN = sync.api("/api/auth/login", {"username": os.environ["OPENLIST_USER"], "password": os.environ["OPENLIST_PASS"]})["token"]
        for remote, local in pairs:
            keep = set()
            sync.walk(remote, local, keep)
            if sync.stats["errors"] == 0:
                sync.prune(local, keep, max_delete)
        lines.append("strm：列目录 {dirs}，新增/更新 {strm_new}，字幕 {sub_new}，删除 {pruned}，未变 {strm_same}".format(**sync.stats))
        if sync.stats["errors"]:
            lines.append(f"strm 出错 {sync.stats['errors']} 次（详见 strm-hook 日志），已跳过删除")
        state.update(phase="jellyfin", progress="Jellyfin 扫描…")
        status, secs = scan_jellyfin()
        lines.append(f"Jellyfin 扫描{'完成' if status == 'Completed' else '失败（' + status + '）'}，用时 {secs} 秒")
        state.update(phase="verify", progress="核对 Jellyfin 条目…")
        lines += verify_jellyfin(pairs)
        ok = sync.stats["errors"] == 0 and status == "Completed"
    except Exception as e:
        lines.append(f"失败：{e}")
    state["last"] = {"label": label, "ok": ok, "summary": "\n".join(lines), "seconds": round(time.time() - start, 1),
                     "finished": f"{datetime.now():%Y-%m-%d %H:%M:%S}"}
    log(json.dumps(state["last"], ensure_ascii=False))
    state.update(running=False, current=None, phase=None, progress=None)
    lock.release()


def scheduler():
    h, m = map(int, SYNC_AT.split(":"))
    while True:
        now = datetime.now()
        nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        log(f"下次全量同步：{nxt:%Y-%m-%d %H:%M}")
        while datetime.now() < nxt:  # 分段等待：Mac 睡眠唤醒后也能及时补跑
            time.sleep(60)
        lock.acquire()  # 若按钮任务正在运行，等它结束
        run_job("每晚全量同步", PAIRS, PRUNE_MAX)


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.reply(204, {})

    def do_GET(self):
        if self.path == "/status":
            s = dict(state)
            if s["phase"] == "strm":
                s["progress"] = f"同步 strm…（已处理 {sync.stats['dirs']} 个目录）"
            return self.reply(200, s)
        if self.path == "/config":
            # 给 OpenList 注入的按钮用：告诉它哪些路径在同步范围内
            return self.reply(200, {"prefixes": [r for r, _ in PAIRS]})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/sync":
            return self.reply(404, {"error": "not found"})
        try:
            remote = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["path"]
        except Exception:
            return self.reply(400, {"error": "请求格式错误"})
        remote = posixpath.normpath("/" + remote.strip("/"))
        if posixpath.splitext(remote)[1].lower() in sync.VIDEO_EXT | sync.SUB_EXT:
            remote = posixpath.dirname(remote)  # 在文件预览页点击时，同步所在目录
        local = to_local(remote)
        if local is None:
            return self.reply(400, {"error": f"不在同步范围内: {remote}"})
        if not lock.acquire(blocking=False):
            return self.reply(409, {"error": f"正在运行「{state['current']}」，请稍后"})
        state.update(running=True, current=remote, phase="strm")  # 先置位，避免页面轮询读到上一次的结果
        threading.Thread(target=run_job, args=(remote, [(remote, local)]), daemon=True).start()
        self.reply(202, {"accepted": remote})

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    if SYNC_AT:
        threading.Thread(target=scheduler, daemon=True).start()
    log(f"listening on :{HOOK_PORT}")
    ThreadingHTTPServer(("0.0.0.0", HOOK_PORT), Handler).serve_forever()
