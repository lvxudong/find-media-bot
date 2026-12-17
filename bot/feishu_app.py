"""飞书长连接机器人：收「我要看 XXX」，跑一遍完整流程，把进度和结果回消息。"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    P2ImMessageReceiveV1,
)

from . import config, jellyfin, llm, public_mode
from .quark import QuarkError
from .pipeline import Job, Pipeline

log = logging.getLogger("feishu")

HELP = """用法：
• 我要看 片名            → 自动判断电影/电视剧
• 我要看电影 片名
• 我要看剧 片名
• 直接粘夸克分享链接      → 跳过搜索，直接转存

流程：自动搜索网盘资源 → 取第一个夸克链接 → 转存到夸克「待整理」
→ 改名归档到 电影/电视剧 → 刷新网盘目录 → 同步媒体库。"""

CAPS = ("我可以帮你：\n"
        "• 我要看 片名 —— 找资源并入库\n"
        "• 片名更新了吗 —— 看有没有新集\n"
        "• 修复数据 / 补个海报 / 清理失效 —— 维护媒体库\n"
        "• 直接粘夸克分享链接 —— 转存并入库")

_handled: set[str] = set()
_lock = threading.Lock()
_busy: set[str] = set()


class Feishu:
    def __init__(self) -> None:
        self.client = (
            lark.Client.builder()
            .app_id(config.FEISHU_APP_ID)
            .app_secret(config.FEISHU_APP_SECRET)
            .build()
        )

    def send_raw(self, chat_id: str, msg_type: str, content: dict) -> bool:
        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type(msg_type)
            .content(json.dumps(content, ensure_ascii=False))
            .build()
        )
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(body)
            .build()
        )
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("发送失败 type=%s code=%s msg=%s", msg_type, resp.code, resp.msg)
            return False
        return True

    def send_card(self, chat_id: str, card: dict) -> bool:
        return self.send_raw(chat_id, "interactive", card)

    def send(self, chat_id: str, text: str) -> None:
        body = (
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        req = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(body)
            .build()
        )
        resp = self.client.im.v1.message.create(req)
        if not resp.success():
            log.error("发送失败 code=%s msg=%s", resp.code, resp.msg)


def _parse(text: str) -> tuple[str | None, str | None]:
    """返回 (类型, 关键词)。类型 None 表示自动。"""
    t = re.sub(r"@_user_\d+", "", text).strip()
    t = re.sub(r"\s+", " ", t)
    if not t:
        return None, None
    if t in {"帮助", "help", "/help", "?", "？"}:
        return "help", None
    if t in {"状态", "status"}:
        return "status", None
    for prefix, kind in (("我要看电影", "movie"), ("我要看剧", "tv"), ("我要看电视剧", "tv")):
        if t.startswith(prefix):
            return kind, t[len(prefix):].strip(" ：:，,")
    for prefix in ("我要看", "我想看", "帮我看", "看"):
        if t.startswith(prefix):
            return None, t[len(prefix):].strip(" ：:，,")
    return None, None


UPDATE_PATTERNS = [
    re.compile(r"^\s*(?:帮我看看|帮我查查|看看|查一下|我想知道|想问下)?\s*(?P<name>.+?)\s*"
               r"(?:更新了吗|更新了没|更新到哪了?|更到哪了|有没有更新|有新集吗|有新的一期吗|最新几集)\s*[?？]?\s*$"),
    re.compile(r"^\s*(?:帮我看看|帮我查查|看看|查一下)?\s*(?:有没有|有)?(?:新集|新一期|更新)\s*[:：]?\s*"
               r"(?P<name>.+?)\s*[?？]?\s*$"),
]


def detect_update(text: str) -> str | None:
    for pat in UPDATE_PATTERNS:
        m = pat.match(text)
        if m and m.group("name").strip():
            name = re.sub(r"^(?:了吗|了没|了么)\s*", "", m.group("name").strip())
            return name.strip(" ：:，,") or None
    return None


BACKDROP_RE = re.compile(r"^\s*(?:补背景图|修复背景图)\s*$")
POSTER_RE = re.compile(r"^\s*(?:修复海报|修海报|换海报|补海报)\s*$")
FIX_UNMATCHED_RE = re.compile(r"^\s*(?:修复未匹配|修复数据|修复识别|重新识别)\s*$")
TITLES_RE = re.compile(r"^\s*(?:刷新剧集标题|同步剧集标题|更新剧集标题)\s*$")

CLEAN_RE = re.compile(r"^\s*(?:清理失效|清理已删除|检查删除|同步删除|清理无效条目)\s*$")

ALIGN_RE = re.compile(r"^\s*(?:对齐|校对|修正集号|整理集号)\s*[:：]?\s*(?P<name>.+?)\s*$")

SHARE_RE = re.compile(r"https?://pan\.quark\.cn/s/[0-9a-zA-Z]+(?:\?pwd=[0-9a-zA-Z]{4})?")


def _bg_run_share(fs: Feishu, chat_id: str, url: str, kind: str | None) -> None:
    last = 0.0

    def progress(msg: str) -> None:
        nonlocal last
        now = time.time()
        if now - last > 2.5:
            last = now
            fs.send(chat_id, msg)

    try:
        out = Pipeline(progress=progress).run_share(url, kind=kind)
        text = (f"✅ {out.kind} · {out.title}\n路径：{out.target}\n文件数：{out.files}\n同步：{out.message}"
                if out.ok else f"❌ 失败：{out.message}")
    except Exception as e:  # noqa: BLE001
        log.exception("share pipeline failed")
        text = f"❌ 出错：{type(e).__name__}: {e}"
    finally:
        _release(chat_id)
    fs.send(chat_id, text)


_last_search: dict[str, float] = {}
# 公开版：记住每个人上一次搜的词和已经发过的链接，供「更多」翻页
_last_query: dict[str, dict] = {}
MORE_RE = re.compile(r"^更多\s*(?P<type>夸克|百度|阿里|迅雷|UC|115|天翼|123|移动|PikPak)?\s*$", re.I)
TYPE_ALIAS = {"夸克": "quark", "百度": "baidu", "阿里": "aliyun", "迅雷": "xunlei", "UC": "uc",
              "115": "115", "天翼": "tianyi", "123": "123", "移动": "mobile", "pikpak": "pikpak"}


def _send_public(fs: "Feishu", chat_id: str, sender: str, keyword: str,
                 only_type: str | None = None) -> None:
    grouped = public_mode.pansou.search_all(keyword)
    state = _last_query.get(sender) or {"kw": keyword, "seen": set()}
    skip = set(state["seen"]) if only_type is None or state.get("kw") == keyword else set()

    urls: list[str] = []
    if config.PUBLIC_RENDER == "card" and only_type is None:
        card = (public_mode.build_card_v2 if config.PUBLIC_CARD_V2 else public_mode.build_card)(keyword, grouped, skip=skip)
        if fs.send_card(chat_id, card):
            urls = re.findall(r"https?://[^\s)\"']+", json.dumps(card, ensure_ascii=False))
            state.update(kw=keyword, seen=skip | set(urls))
            _last_query[sender] = state
            return

    msgs, urls = public_mode.build_batch(keyword, grouped, skip=skip, only_type=only_type)
    for m in msgs:
        fs.send(chat_id, m)
    state.update(kw=keyword, seen=skip | set(urls))
    _last_query[sender] = state
    if len(_last_query) > 1000:          # 防止无限增长
        for k in list(_last_query)[:200]:
            _last_query.pop(k, None)


def _bg_public_search(fs: "Feishu", chat_id: str, sender: str, keyword: str,
                      only_type: str | None = None) -> None:
    try:
        _send_public(fs, chat_id, sender, keyword, only_type)
    except Exception as e:  # noqa: BLE001
        log.exception("public search failed")
        fs.send(chat_id, f"❌ 搜索失败：{e}")


def _bg_clean_generic(fs: Feishu, chat_id: str, method: str) -> None:
    try:
        out = getattr(Pipeline(progress=lambda m: fs.send(chat_id, m)), method)()
        text = f"✅ {out.message}" if out.ok else f"❌ {out.message}"
    except Exception as e:  # noqa: BLE001
        log.exception("cleanup failed")
        text = f"❌ 出错：{type(e).__name__}: {e}"
    finally:
        _release(chat_id)
    fs.send(chat_id, text)


def _bg_clean(fs: Feishu, chat_id: str) -> None:
    try:
        out = Pipeline(progress=lambda m: fs.send(chat_id, m)).cleanup_missing()
        text = f"✅ {out.message}" if out.ok else f"❌ {out.message}"
    except Exception as e:  # noqa: BLE001
        log.exception("cleanup failed")
        text = f"❌ 出错：{type(e).__name__}: {e}"
    finally:
        _release(chat_id)
    fs.send(chat_id, text)


def _bg_align(fs: Feishu, chat_id: str, keyword: str) -> None:
    try:
        out = Pipeline(progress=lambda m: fs.send(chat_id, m)).run_align(keyword)
        text = (f"✅ {out.message}" if out.ok else f"❌ {out.message}")
    except Exception as e:  # noqa: BLE001
        log.exception("align failed")
        text = f"❌ 出错：{type(e).__name__}: {e}"
    finally:
        _release(chat_id)
    fs.send(chat_id, text)


def _bg_update(fs: Feishu, chat_id: str, keyword: str) -> None:
    last = 0.0

    def progress(msg: str) -> None:
        nonlocal last
        now = time.time()
        if now - last > 2.5:
            last = now
            fs.send(chat_id, msg)

    try:
        out = Pipeline(progress=progress).run_update(Job(keyword=keyword))
        if not out.ok:
            text = f"❌ {out.message}"
        elif out.files:
            text = f"✅ 《{out.title}》更新了 {out.files} 集\n{out.message}"
        else:
            text = f"✅ 《{out.title}》{out.message}"
    except Exception as e:  # noqa: BLE001
        log.exception("update failed")
        text = f"❌ 出错：{type(e).__name__}: {e}"
    finally:
        _release(chat_id)
    fs.send(chat_id, text)


def _bg_run(fs: Feishu, chat_id: str, job: Job) -> None:
    # 进度消息做节流，避免刷屏
    last = 0.0
    pending: queue.Queue[str] = queue.Queue()

    def progress(msg: str) -> None:
        nonlocal last
        now = time.time()
        if now - last > 2.5:
            last = now
            fs.send(chat_id, msg)
        else:
            pending.put(msg)

    try:
        out = Pipeline(progress=progress).run(job)
        if out.ok:
            text = (f"✅ {out.kind} · {out.title}\n"
                    f"路径：{out.target}\n"
                    f"文件数：{out.files}\n"
                    f"同步：{out.message}")
        else:
            text = f"❌ 失败：{out.message}"
        alert = out.alert
    except QuarkError as e:
        log.warning("quark failed: %s", e)
        text, alert = f"❌ {e}", ""
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline failed")
        text, alert = f"❌ 出错：{type(e).__name__}: {e}", ""
    finally:
        _release(chat_id)
    fs.send(chat_id, text)
    if alert:
        fs.send(chat_id, alert)


def on_message(data: P2ImMessageReceiveV1) -> None:
    try:
        msg = data.event.message
        log.info("收到消息 id=%s type=%s chat_type=%s chat=%s", msg.message_id, msg.message_type,
                 getattr(msg, "chat_type", "?"), msg.chat_id)
        if msg.message_type != "text":
            return
        if (msg.chat_type == "p2p") is False and not msg.mentions:
            return
        with _lock:
            if msg.message_id in _handled:
                return
            _handled.add(msg.message_id)
            if len(_handled) > 5000:
                _handled.clear()

        _remember_chat(msg.chat_id)
        sender = data.event.sender.sender_id.open_id if data.event.sender else ""
        if config.FEISHU_ALLOW_FROM and sender not in config.FEISHU_ALLOW_FROM:
            return

        text = json.loads(msg.content or "{}").get("text", "")

        if config.BOT_MODE == "search":
            q = re.sub(r"@_user_\d+", "", text).strip()
            if not q:
                return
            if q in {"帮助", "help", "/help", "?", "？"}:
                fs0 = Feishu()
                fs0.send(msg.chat_id, public_mode.HELP)
                return
            now = time.time()
            last = _last_search.get(sender, 0)
            if now - last < config.PUBLIC_COOLDOWN:
                Feishu().send(msg.chat_id, f"慢一点，{int(config.PUBLIC_COOLDOWN - (now - last)) + 1} 秒后再试")
                return
            _last_search[sender] = now

            m_more = MORE_RE.match(q)
            if m_more:
                state = _last_query.get(sender)
                if not state:
                    Feishu().send(msg.chat_id, "先发个片名搜一次，再说「更多」。")
                    return
                alias = (m_more.group("type") or "").strip()
                only = TYPE_ALIAS.get(alias) if alias else None
                Feishu().send(msg.chat_id, f"🔍 继续看「{state['kw']}」…")
                threading.Thread(target=_bg_public_search,
                                 args=(Feishu(), msg.chat_id, sender, state["kw"], only),
                                 daemon=True).start()
                return

            Feishu().send(msg.chat_id, f"🔍 正在搜「{q}」…")
            threading.Thread(target=_bg_public_search,
                             args=(Feishu(), msg.chat_id, sender, q), daemon=True).start()
            return

        kind, keyword = _parse(text)
        fs = Feishu()

        if kind == "help":
            fs.send(msg.chat_id, HELP)
            return
        if kind == "status":
            fs.send(msg.chat_id, _status_text())
            return
        if BACKDROP_RE.match(re.sub(r"@_user_\d+", "", text).strip()):
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "开始检查缺背景图的剧集…")
            threading.Thread(target=lambda: (_bg_clean_generic(fs, msg.chat_id, "fix_backdrops")),
                             daemon=True).start()
            return

        if POSTER_RE.match(re.sub(r"@_user_\d+", "", text).strip()):
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "开始把封面和艺术字换成大陆版…")
            threading.Thread(target=lambda: (_bg_clean_generic(fs, msg.chat_id, "fix_posters")),
                             daemon=True).start()
            return

        if FIX_UNMATCHED_RE.match(re.sub(r"@_user_\d+", "", text).strip()):
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "开始修复识别不出的条目…")
            threading.Thread(target=lambda: (_bg_clean_generic(fs, msg.chat_id, "fix_unmatched")),
                             daemon=True).start()
            return

        if TITLES_RE.match(re.sub(r"@_user_\d+", "", text).strip()):
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "开始同步剧集标题…")
            threading.Thread(target=lambda: (_bg_clean_generic(fs, msg.chat_id, "sync_episode_titles")),
                             daemon=True).start()
            return

        if CLEAN_RE.match(re.sub(r"@_user_\d+", "", text).strip()):
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "开始检查网盘里已删除的条目…")
            threading.Thread(target=_bg_clean, args=(fs, msg.chat_id), daemon=True).start()
            return

        m_align = ALIGN_RE.match(re.sub(r"@_user_\d+", "", text).strip())
        if m_align:
            kw = m_align.group("name").strip(" ：:，,")
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, f"收到，按 TMDb 校正《{kw}》的集号…")
            threading.Thread(target=_bg_align, args=(fs, msg.chat_id, kw), daemon=True).start()
            return

        upd_kw = detect_update(re.sub(r"@_user_\d+", "", text).strip())
        if upd_kw:
            kw = upd_kw
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, f"收到，去查《{kw}》有没有更新…")
            threading.Thread(target=_bg_update, args=(fs, msg.chat_id, kw), daemon=True).start()
            return

        m_share = SHARE_RE.search(text)
        if m_share:
            if not _claim(msg.chat_id):
                fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                return
            fs.send(msg.chat_id, "收到分享链接，开始转存…（通常 1–2 分钟）")
            threading.Thread(target=_bg_run_share,
                             args=(fs, msg.chat_id, m_share.group(0), kind), daemon=True).start()
            return
        if not keyword:
            action, kw, llm_kind = (None, None, None)
            if llm.enabled():
                intent = llm.route(re.sub(r"@_user_\d+", "", text).strip()) or {}
                action, kw = str(intent.get("action") or ""), (intent.get("keyword") or "").strip()
                llm_kind = {"movie": "movie", "tv": "tv"}.get(str(intent.get("type") or "").lower())
                log.info("llm 路由: %s -> %s/%s", text[:30], action, kw)
            if action in {"cleanup", "fix_unmatched", "backdrop", "poster"}:
                if not _claim(msg.chat_id):
                    fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                    return
                method = {"cleanup": "cleanup_missing", "fix_unmatched": "fix_unmatched",
                          "backdrop": "fix_backdrops", "poster": "fix_posters"}[action]
                label = {"cleanup": "检查网盘里已删除的条目", "fix_unmatched": "修复识别不出的条目",
                         "backdrop": "检查缺背景图的剧集", "poster": "把封面换成大陆版海报"}[action]
                fs.send(msg.chat_id, f"收到，开始{label}…")
                threading.Thread(target=_bg_clean_generic, args=(fs, msg.chat_id, method), daemon=True).start()
                return
            if action == "align" and kw:
                if not _claim(msg.chat_id):
                    fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                    return
                fs.send(msg.chat_id, f"收到，按 TMDb 校正《{kw}》的集号…")
                threading.Thread(target=_bg_align, args=(fs, msg.chat_id, kw), daemon=True).start()
                return
            if action == "update" and kw:
                if not _claim(msg.chat_id):
                    fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
                    return
                fs.send(msg.chat_id, f"收到，去查《{kw}》有没有更新…")
                threading.Thread(target=_bg_update, args=(fs, msg.chat_id, kw), daemon=True).start()
                return
            if action == "download" and kw:
                keyword = kw
                kind = kind or llm_kind
            elif action == "status":
                fs.send(msg.chat_id, _status_text())
                return
            elif action == "help":
                fs.send(msg.chat_id, HELP)
                return
            elif action == "chat" or not kw:
                reply = (intent.get("reply") or "").strip() if llm.enabled() else ""
                fs.send(msg.chat_id, (reply + "\n\n" if reply else "") + CAPS)
                return

        if not _claim(msg.chat_id):
            fs.send(msg.chat_id, "上一个任务还在跑，稍等一下再来。")
            return
        fs.send(msg.chat_id, f"收到：{keyword}，开始找资源…（通常 1–3 分钟）")
        Job_ = Job(keyword=keyword, force_type=kind)
        threading.Thread(target=_bg_run, args=(fs, msg.chat_id, Job_), daemon=True).start()
    except Exception:  # noqa: BLE001
        log.exception("on_message failed")


def _claim(chat_id: str) -> bool:
    with _lock:
        if chat_id in _busy:
            return False
        _busy.add(chat_id)
        return True


def _release(chat_id: str) -> None:
    with _lock:
        _busy.discard(chat_id)


def _status_text() -> str:
    def ok(v):
        return "✅" if v else "❌"
    return "\n".join([
        f"{ok(config.FEISHU_APP_ID)} 飞书应用",
        f"{ok(config.TMDB_API_KEY)} TMDb API key",
        f"{ok(config.QUARK_COOKIE)} 夸克 Cookie",
        f"{ok(config.QUARK_ROOT_FID)} 夸克根目录 fid",
        f"{ok(config.PANSOU_ADDR)} 搜索服务",
        f"OpenList：{config.OPENLIST_ADDR}",
        f"strm-hook：{config.STRM_HOOK_ADDR}",
        f"DRY_RUN：{config.DRY_RUN}",
    ])


LAST_CHAT_FILE = os.path.join(config.DATA_DIR, "last_chat.txt")


def _remember_chat(chat_id: str) -> None:
    try:
        with open(LAST_CHAT_FILE, "w", encoding="utf-8") as f:
            f.write(chat_id)
    except Exception:
        pass


def _last_chat() -> str:
    try:
        with open(LAST_CHAT_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _self_check() -> str | None:
    """例行检查：没匹配到元数据的条目。"""
    missing = jellyfin.items_without_tmdb("Movie") + jellyfin.items_without_tmdb("Series")
    if not missing:
        return None
    names = "、".join(i["name"][:20] for i in missing[:6])
    more = f" 等 {len(missing)} 个" if len(missing) > 6 else ""
    return (f"📋 例行检查：{len(missing)} 个条目还没有 TMDb 元数据（{names}{more}）\n"
            f"发「修复未匹配」可以自动尝试修复")


def _title_sync_loop() -> None:
    """每天定时把剧集标题对齐到 TMDb（播出后 TMDb 才补副标题）。"""
    from datetime import datetime, timedelta

    while True:
        try:
            h, m = (int(x) for x in config.TITLE_SYNC_AT.split(":"))
        except Exception:
            log.warning("TITLE_SYNC_AT 配置有误，关闭定时同步")
            return
        now = datetime.now()
        nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        log.info("下次剧集标题同步：%s", nxt.strftime("%Y-%m-%d %H:%M"))
        while datetime.now() < nxt:
            time.sleep(60)
        try:
            out = Pipeline(progress=lambda m: None).sync_episode_titles()
            log.info("定时同步标题完成：%s", out.message)
        except Exception:  # noqa: BLE001
            log.exception("定时同步标题失败")
        try:
            # 每周一顺带把全库的海报/艺术字按大陆版重设一次
            if datetime.now().weekday() == 0:
                out = Pipeline(progress=lambda m: None).fix_posters()
                log.info("每周图片检查：%s", out.message)
        except Exception:  # noqa: BLE001
            log.exception("每周图片检查失败")
        try:
            alert = _self_check()
            chat = _last_chat()
            if alert and chat:
                Feishu().send(chat, alert)
        except Exception:  # noqa: BLE001
            log.exception("例行检查失败")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    import os
    from logging.handlers import RotatingFileHandler

    os.makedirs(config.DATA_DIR, exist_ok=True)
    fh = RotatingFileHandler(os.path.join(config.DATA_DIR, "bot.log"),
                             maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(fh)
    if not config.FEISHU_APP_ID or not config.FEISHU_APP_SECRET:
        raise SystemExit("缺 FEISHU_APP_ID / FEISHU_APP_SECRET")
    if config.TITLE_SYNC_AT:
        threading.Thread(target=_title_sync_loop, daemon=True).start()
    log.info("启动飞书长连接…")
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws = lark.ws.Client(
        config.FEISHU_APP_ID, config.FEISHU_APP_SECRET,
        event_handler=handler, log_level=lark.LogLevel.INFO,
    )
    ws.start()


if __name__ == "__main__":
    main()
