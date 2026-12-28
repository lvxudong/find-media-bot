"""主流程：搜索资源 → 取第一个夸克链接 → 转存 → 判断电影/剧 → 改名归档 → 刷新 → 同步。"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Callable

import json
import urllib.request

from . import align, config, jellyfin, llm, naming, pansou, probe, providers, tmdb
from .openlist import OpenList, trigger_sync
from .quark import Quark, QuarkError, is_sub, is_video, parse_share_link
from .models import SearchHit, SearchResult

log = logging.getLogger("pipeline")


@dataclass
class Job:
    keyword: str
    force_type: str | None = None   # "movie" / "tv"


@dataclass
class Outcome:
    ok: bool
    title: str = ""
    kind: str = ""                  # 电影 / 电视剧
    target: str = ""                # 夸克里的最终路径
    files: int = 0
    message: str = ""
    alert: str = ""


class ShareUnavailable(RuntimeError):
    """这条分享打不开，换下一条试试。"""


Progress = Callable[[str], None]


def _noop(_: str) -> None:
    pass


def _pick_title(hit: SearchHit, keyword: str) -> tuple[str, int | None]:
    raw = hit.raw or ""
    candidates = []
    for ln in raw.splitlines():
        if hit.url in ln:
            candidates.append(ln)
    candidates.extend(ln for ln in raw.splitlines() if ln.strip())
    for cand in candidates:
        line = re.sub(r"https?://\S+", "", cand).strip()
        if len(line) < 2:
            continue
        title, year = naming.clean_title(line)
        if title and len(title) >= 2:
            return title.strip(), year
    title, year = naming.clean_title(keyword)
    return title.strip(), year


def _days_between(d1: str, d2: str) -> int:
    from datetime import date
    try:
        a = date.fromisoformat(d1)
        b = date.fromisoformat(d2)
        return (a - b).days
    except Exception:
        return 999


def _similar(a: str, b: str) -> bool:
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


def _char_overlap(a: str, b: str) -> float:
    """文件名里有多少字出现在片名里（用于识别防和谐改造过的名字）。"""
    sa = {c for c in a if not c.isspace()}
    if not sa:
        return 0.0
    return len(sa & set(b)) / len(sa)


def _quality_tag(name: str) -> str:
    for tag in ("4K", "2160P", "1080P", "720P", "REMUX", "HDR"):
        if tag.lower() in name.lower():
            return tag
    return ""


JUNK_RE = re.compile(r"临时|tmp|试看|预告片|\(1\)$")


class Pipeline:
    def __init__(self, progress: Progress = _noop):
        self.p = progress
        self.q = providers.get_storage(quark_cls=Quark)
        self.search = providers.get_search()
        self.ol = OpenList()
        self._moved: set[str] = set()
        self._warnings: list[str] = []
        self._is_collection = False
        self._tmdb_alert = ""
        self._moved: set[str] = set()

    # ---------- 夸克辅助 ----------
    def _root_fid(self) -> str:
        if not config.QUARK_ROOT_FID:
            raise RuntimeError("缺少 QUARK_ROOT_FID（夸克挂载根目录的 fid）")
        return config.QUARK_ROOT_FID

    def _collect_media(self, fid: str, prefix: str = "") -> list[dict]:
        out = []
        for it in self.q.list_dir(fid, refresh=True):
            name = it["file_name"]
            rel = f"{prefix}/{name}" if prefix else name
            if it.get("dir"):
                out.extend(self._collect_media(it["fid"], rel))
            elif is_video(name) or is_sub(name):
                out.append({"name": name, "fid": it["fid"], "path": rel, "dir_fid": fid})
        return out

    # ---------- 主流程 ----------
    @staticmethod
    def _recency(hit) -> tuple[int, int]:
        """从标题里猜「更到第几期/几号」，用来优先挑最新的资源。"""
        note = hit.raw or ""
        period = 0
        m = re.search(r"第\s*(\d{1,3})\s*[期集话話]", note)
        if m:
            period = int(m.group(1))
        day = 0
        m = re.search(r"(\d{1,2})\s*[.月\-/]\s*(\d{1,2})", note)
        if m:
            mo, dd = int(m.group(1)), int(m.group(2))
            if 1 <= mo <= 12 and 1 <= dd <= 31:
                day = mo * 100 + dd
        m = re.search(r"(20\d{2})(\d{2})(\d{2})", note)
        if m:
            day = max(day, int(m.group(2)) * 100 + int(m.group(3)))
        return period, day

    @staticmethod
    def _relevant(hit, kw: str) -> bool:
        """关键词要独立出现：「女主角」不算命中「主角」。"""
        note = (hit.raw or "").replace("女主角", "女·").replace("男主角", "男·")
        return bool(kw) and kw in note

    @staticmethod
    def _score(hit, kw: str) -> int:
        note = hit.raw or ""
        s = 0
        if kw and kw in note.lower():
            s += 5
        if re.search(r"(?i)4k|1080|蓝光|高码|原盘", note):
            s += 1
        s -= len(re.findall(r"[!@#$%^&*_=+~|]", note))  # 「后!@会!#友」这类防和谐写法
        return s

    def _search_with_fallback(self, keyword: str):
        """先按原词搜；搜不到再去掉口语修饰词 / 用 LLM 抽出的片名重试。"""
        tried: list[str] = []
        for kw in naming.search_keyword_candidates(keyword):
            if kw in tried:
                continue
            tried.append(kw)
            try:
                r = self.search.search(kw)
            except Exception as e:  # noqa: BLE001
                log.warning("搜索失败 %s: %s", kw, e)
                continue
            if r.hits:
                if kw != keyword:
                    log.info("搜索关键词回落: %r -> %r", keyword, kw)
                return kw, r
        if llm.enabled():
            try:
                parsed = llm.parse_command(keyword) or {}
                lk = str(parsed.get("search_keyword") or "").strip()
            except Exception:  # noqa: BLE001
                lk = ""
            if lk and lk.lower() not in ("null", "none"):
                for kw in [lk] + naming.search_keyword_candidates(lk):
                    if kw in tried:
                        continue
                    tried.append(kw)
                    try:
                        r = self.search.search(kw)
                    except Exception:  # noqa: BLE001
                        continue
                    if r.hits:
                        log.info("LLM 关键词回落: %r -> %r", keyword, kw)
                        return kw, r
        return keyword, SearchResult()

    def run(self, job: Job) -> Outcome:
        request_text = job.keyword
        if job.force_type is None:
            # 口语里的类型提示：「剧场版/电影版」→ 电影，「电视剧/剧集/美剧…」→ 剧集
            if re.search(r"电视剧|剧集|美剧|英剧|日剧|韩剧|港剧|台剧|国产剧|连续剧", job.keyword):
                job.force_type = "tv"
            elif re.search(r"剧场版|电影版|电影", job.keyword):
                job.force_type = "movie"
        self.p(f"🔍 正在搜索「{job.keyword}」…")
        search_kw, result = self._search_with_fallback(job.keyword)
        if search_kw != job.keyword:
            self.p(f"🔍 按「{search_kw}」重新搜索…")
            job.keyword = search_kw
        if not result.hits:
            try:
                import os
                os.makedirs(config.DATA_DIR, exist_ok=True)
                with open(os.path.join(config.DATA_DIR, "last_search_reply.txt"), "w", encoding="utf-8") as f:
                    f.write("\n\n".join(result.details or result.messages)[:20000])
            except Exception:
                pass
            return Outcome(False, message="没搜到可用的资源，换个片名或稍后再试")

        quark_hits = [h for h in result.hits if "pan.quark.cn" in h.url]
        if not quark_hits:
            return Outcome(False, message="没搜到可用的资源，换个片名试试")
        # 先按规则打分，再让 LLM 在候选里挑一次（配置了 LLM 才启用）
        kw = job.keyword.strip().lower()
        relevant = [h for h in quark_hits if self._relevant(h, kw)]
        pool = relevant or quark_hits
        ranked = sorted(pool, key=lambda h: self._score(h, kw), reverse=True)
        hit = ranked[0]
        if llm.enabled() and len(quark_hits) > 1:
            top = ranked[:12]
            idx = llm.pick_result(request_text, [h.raw[:120] for h in top])
            if idx is not None:
                if idx == -1:
                    return Outcome(False, message="搜到的都是合集或无关资源，换个片名试试")
                hit = top[idx]
                ranked = [hit] + [h for h in ranked if h is not hit]

        title, year = _pick_title(hit, job.keyword)
        if job.keyword:
            # PanSou 的 note 是宣传语（“系列/电影＋衍生剧/更至xx期”），用户输入的关键词更干净
            kw_title, kw_year = naming.clean_title(job.keyword)
            if kw_title:
                title, year = kw_title, (year or kw_year)
        self.p(f"✅ 找到资源：{title}（{year or '年份未知'}）")

        # 库里已经有这部剧、而且集数够全 → 不用再去探测资源，省得白跑
        if job.force_type != "movie":
            fin = jellyfin.series(title)
            if fin and fin["episodes"] and fin.get("tmdb"):
                try:
                    from datetime import date
                    aired = [e for e in tmdb.episodes(int(fin["tmdb"]))
                             if not e["air_date"] or e["air_date"] <= date.today().isoformat()]
                    if aired and len(fin["episodes"]) >= len(aired):
                        return Outcome(True, title=fin["name"], kind="电视剧", files=0,
                                       message=f"《{fin['name']}》已经在库里了（{len(fin['episodes'])} 集，最新都已收录）")
                except Exception:
                    pass

        # 先探测前几条，跳过打不开的，再按文件大小挑最清晰的
        probes = []
        dead = 0
        for i, h in enumerate(ranked[:6], 1):
            pr = self._probe(h.url)
            if not pr:
                dead += 1
                log.info("第 %d 条跳过（打不开或没视频）: %s", i, h.url.split("?")[0])
                continue
            log.info("第 %d 条可用: %.1f GB / %d 个文件", i, pr["total"] / 1024 / 1024 / 1024, pr["count"])
            probes.append((h, pr))
        if not probes:
            fin = jellyfin.series(title) if job.force_type != "movie" else None
            if fin and fin["episodes"]:
                return Outcome(True, title=fin["name"], kind="电视剧", files=0,
                               message=f"《{fin['name']}》已经在库里（{len(fin['episodes'])} 集）"
                                       f"；搜到的 {dead} 条资源都已失效，暂时没有可补的新集")
            if dead:
                return Outcome(False, message=f"找到 {dead} 条相关资源，但分享都已被取消或过期了，过一会儿再试")
            return Outcome(False, message="没搜到可用的资源，换个片名或稍后再试")

        if job.force_type == "tv":
            # 找电视剧时优先选有集号/多集的资源，别被同名电影的单个大文件骗走
            probes.sort(key=lambda x: (self._looks_episodic(x[1], x[0].raw), x[1]["count"],
                                       x[1]["avg"], x[1]["total"]), reverse=True)
        else:
            probes.sort(key=lambda x: (x[1]["avg"], x[1]["total"]), reverse=True)
        best_hit, best = probes[0]
        self.p(f"🎯 可用的 {len(probes)} 条资源里，最大的是 "
               f"{best['total'] / 1024 / 1024 / 1024:.1f} GB / {best['count']} 个文件")

        for h, pr in probes:
            try:
                return self._execute(h.url, title, year, job.force_type, probe=pr)
            except ShareUnavailable as e:
                log.warning("用第 %d 条入库失败: %s", probes.index((h, pr)) + 1, e)
                continue
        return Outcome(False, message="资源都能打开但转存失败，稍后再试")

    def run_share(self, url: str, title: str | None = None,
                  year: int | None = None, kind: str | None = None) -> Outcome:
        """跳过 TG，直接用一条夸克分享链接跑后面的流程（调试 / 飞书里直接粘链接）。"""
        return self._execute(url, title or "", year, kind)

    def _execute(self, url: str, title: str, year: int | None, force_type: str | None,
                 probe: dict | None = None) -> Outcome:
        if probe:
            pwd_id, stoken, share_items = probe["pwd_id"], probe["stoken"], probe["items"]
        else:
            pwd_id, passcode = parse_share_link(url)
            try:
                stoken = self.q.share_token(pwd_id, passcode)
                share_items = self.q.share_detail(pwd_id, stoken)
            except QuarkError as e:
                raise ShareUnavailable(str(e)) from e
        if not share_items:
            return Outcome(False, message="分享链接里没有内容（可能已失效）")
        if not title:
            title, guessed = naming.clean_title(share_items[0]["file_name"])
            year = year or guessed
            self.p(f"📄 从分享内容推断片名：{title}")

        # 先看 Jellyfin 库里有没有：有就只补缺的集，避免重复转存
        filtered, early = self._filter_existing(title, pwd_id, stoken, force_type)
        if early:
            return early
        if filtered is not None:
            share_items = filtered

        staging_fid = self.q.ensure_dir(self._root_fid(), config.QUARK_STAGING_DIR)
        before = {it["file_name"] for it in self.q.list_dir(staging_fid, refresh=True)}

        self.p(f"📥 转存 {len(share_items)} 个条目到「{config.QUARK_STAGING_DIR}」…")
        if config.DRY_RUN:
            names = ", ".join(it["file_name"] for it in share_items[:5])
            return Outcome(True, title=title, kind="(dry-run)", target="",
                           message=f"DRY_RUN：将要转存 {names}")
        self.q.wait_task(self.q.share_save(pwd_id, stoken, share_items, staging_fid), timeout=300)

        saved = [it for it in self.q.list_dir(staging_fid, refresh=True) if it["file_name"] not in before]
        if not saved:
            self._clean_staging()
            return Outcome(False, message="转存后在中转目录里没看到新文件")

        media: list[dict] = []
        for it in saved:
            if it.get("dir"):
                media.extend(self._collect_media(it["fid"], it["file_name"]))
            else:
                media.append({"name": it["file_name"], "fid": it["fid"],
                              "path": it["file_name"], "dir_fid": staging_fid})
        videos = [m for m in media if is_video(m["name"])]
        if not videos:
            return Outcome(False, message="转存进来的文件里没有视频")

        self._moved = set()
        kind = self._guess_kind(title, year, videos, force_type)
        self.p(f"🎬 识别为{'电影' if kind == 'movie' else '电视剧'}（{len(videos)} 个视频）")
        before_eps = self._jf_episode_keys(title) if kind == "tv" else set()

        if kind == "movie":
            target_path, moved = self._place_movie(title, year, media)
        else:
            target_path, moved = self._place_tv(title, media)

        # 中转目录里只清残留：已经搬走的文件不能再删（夸克移动后 fid 不变）
        for it in saved:
            if it["fid"] in self._moved:
                continue
            try:
                self.q.delete([it["fid"]])
            except Exception:
                pass

        summary = self._publish(target_path)
        if kind == "tv":
            self._verify_tmdb_match(title)
            report = self._episode_report(title, before_eps)
        else:
            merged = jellyfin.merge_movie_versions(target_path.split("/")[-1])
            if merged:
                self.p(f"🎞️ 合并了 {merged} 个清晰度版本")
            self._fix_movie_meta(title, year)
            report = ""
        message = summary + ("\n" + report if report else "")
        return Outcome(True, title=title, kind="电影" if kind == "movie" else "电视剧",
                       target=target_path, files=moved, message=message,
                       alert=self._tmdb_alert)

    def _warn(self, msg: str) -> None:
        self._warnings.append(msg)
        self.p(msg)

    def _verify_tmdb_match(self, title: str, year: int | None = None) -> None:
        """入库后校验：Jellyfin 里匹配到的 TMDb 条目对不对，不对就纠正。"""
        if not config.JELLYFIN_API_KEY:
            return
        alert = ""
        fin = jellyfin.series(title)
        if not fin:
            self._tmdb_alert = f"⚠️ 《{title}》入库后媒体库里找不到这部剧，可能没扫到"
            return
        try:
            want = (tmdb.series_id_from_jellyfin(title)
                    or (tmdb.search_series(title, year) or {}).get("id"))
        except Exception:
            want = None
        if not want:
            self._tmdb_alert = (f"⚠️ 《{title}》在 TMDb 上搜不到，元数据可能刮不到，"
                                f"建议手动确认片名")
            return
        if str(fin.get("tmdb") or "") == str(want):
            return
        if jellyfin.apply_series_match(fin["id"], title, want, year):
            self.p("🩺 媒体库里这部剧原先匹配错了，已按 TMDb 纠正")
            fin = jellyfin.series(title) or fin
        if not fin.get("tmdb"):
            alert = (f"⚠️ 《{title}》入库了但没匹配到 TMDb 元数据，"
                     f"可能是片名不对，试试「修复未匹配」或在媒体库里手动识别")

        # TMDb 上带 zh 标记的背景图会被 Jellyfin 过滤掉，缺了就手动补一张
        if not fin.get("backdrops") and fin.get("tmdb"):
            self._ensure_backdrop(str(fin["id"]), int(fin["tmdb"]))
        if fin.get("tmdb"):
            self._ensure_poster(str(fin["id"]), int(fin["tmdb"]), "tv")
        self._fix_placeholder_titles(title)
        self._auto_align_if_drifted(title)
        self._tmdb_alert = alert if not fin.get("tmdb") else ""

    def _auto_align_if_drifted(self, title: str) -> None:
        """TMDb 改了集号顺序时（比如特别篇被删），自动重排一次。"""
        fin = jellyfin.series(title)
        if not fin or not fin.get("tmdb") or not fin["episodes"]:
            return
        try:
            eps = tmdb.episodes(int(fin["tmdb"]))
        except Exception:
            return
        by_num = {(e["season"], e["episode"]): e["name"] for e in eps}
        total = mismatched = 0
        for e in fin["episodes"]:
            key = (e["season"], e["episode"])
            if key not in by_num:
                continue
            total += 1
            a = align._key(e["name"] or "")          # noqa: SLF001
            b = align._key(by_num[key])              # noqa: SLF001
            if a and b and a != b:
                mismatched += 1
        if total and mismatched / total > 0.3:
            self.p(f"🧩 发现 {mismatched}/{total} 集和 TMDb 编号对不上，自动重排…")
            self.run_align(title)

    def _clean_staging(self) -> None:
        """中转目录里的残留一律清掉（不论成败），已搬走的不动。"""
        try:
            st = self.q.find_child(self._root_fid(), config.QUARK_STAGING_DIR, refresh=True)
            if not st:
                return
            items = [i for i in self.q.list_dir(st["fid"], refresh=True)
                     if i["fid"] not in self._moved]
            if items:
                self.q.wait_task(self.q.delete([i["fid"] for i in items]), 180)
        except Exception:
            pass

    def _dedupe_series(self, title: str) -> int:
        """同一个季集号有多个文件时，只留最大的那个。"""
        tv_root = self.q.find_child(self._root_fid(), config.QUARK_TV_DIR)
        found = self._find_show_dir(tv_root["fid"], title) if tv_root else None
        if not found:
            return 0
        files = [i for i in self.q.list_dir(found[0], refresh=True) if is_video(i["file_name"])]
        groups: dict[tuple[int, int], list[dict]] = {}
        for f in files:
            m = re.search(r"(?i)\bS(\d{1,2})\s*E(\d{1,4})\b", f["file_name"])
            if m:
                groups.setdefault((int(m.group(1)), int(m.group(2))), []).append(f)
        removed = 0
        for key, items in groups.items():
            if len(items) < 2:
                continue
            items.sort(key=lambda x: x.get("size") or 0, reverse=True)
            for extra in items[1:]:
                try:
                    self.q.wait_task(self.q.delete([extra["fid"]]), 120)
                    removed += 1
                except Exception:
                    pass
        return removed

    def sync_episode_titles(self, days: int = 30) -> Outcome:
        """把库里剧集标题对齐到 TMDb 的最新命名（TMDb 常在播出后才补标题）。"""
        updated = checked = 0
        for item in jellyfin.all_series():
            title = item.get("name") or ""
            try:
                fin = jellyfin.series(title)
                if not fin or not fin.get("tmdb"):
                    continue
                names = {(e["season"], e["episode"]): e["name"]
                         for e in tmdb.episodes(int(fin["tmdb"]))}
            except Exception:
                continue
            checked += 1
            for e in fin["episodes"]:
                key = (e["season"], e["episode"])
                want = (names.get(key) or "").strip()
                have = (e.get("name") or "").strip()
                if not want or want == have or re.fullmatch(r"第\s*\d+\s*集", want):
                    continue
                if jellyfin.set_episode_name(e["id"], want):
                    updated += 1
        return Outcome(True, files=updated,
                       message=f"检查了 {checked} 部剧，更新了 {updated} 个剧集标题")

    def _fix_placeholder_titles(self, title: str) -> None:
        """TMDb 起名了就跟着更新；TMDb 还是「第 N 集」占位时才用文件名兜底。"""
        fin = jellyfin.series(title)
        if not fin:
            return
        try:
            tmdb_names = {(e["season"], e["episode"]): e["name"]
                          for e in tmdb.episodes(int(fin["tmdb"]))} if fin.get("tmdb") else {}
        except Exception:
            tmdb_names = {}
        fixed = 0
        for e in fin["episodes"]:
            name = (e["name"] or "").strip()
            key = (e["season"], e["episode"])
            better = (tmdb_names.get(key) or "").strip()
            if better and not re.fullmatch(r"第\s*\d+\s*集", better) and better != name:
                if jellyfin.set_episode_name(e["id"], better):
                    fixed += 1
                continue
            if not re.fullmatch(r"第\s*\d+\s*集", name):
                continue
            stem = naming.split_ext((e.get("path") or "").split("/")[-1])[0]
            label = naming.episode_label(stem, title)
            if label and jellyfin.set_episode_name(e["id"], label):
                fixed += 1
        if fixed:
            self.p(f"🏷️ 更新了 {fixed} 个剧集标题")

    def fix_posters(self, limit: int | None = None) -> Outcome:
        """把封面换成 TMDb 上大陆版（zh/CN）的海报。"""
        items = jellyfin.all_items("Movie") + jellyfin.all_items("Series")
        if limit:
            items = items[:limit]
        changed = 0
        skipped = 0
        for it in items:
            if not it.get("tmdb"):
                continue
            kind = "movie" if it["id"] in {m["id"] for m in jellyfin.all_items("Movie")} else "tv"
            path = self._poster_override(it["tmdb"])
            if not path:
                p = tmdb.pick_poster(it["tmdb"], kind)
                path = (p or {}).get("file_path") or ""
            if not path:
                skipped += 1
                continue
            try:
                data = urllib.request.urlopen(tmdb.images_url("original", path), timeout=30).read()
            except Exception:
                continue
            if jellyfin.set_primary_image(it["id"], data, "image/png" if path.endswith(".png") else "image/jpeg"):
                changed += 1
            logo_path = self._logo_override(it["tmdb"])
            logo = None
            if not logo_path:
                logo = tmdb.pick_logo(it["tmdb"], kind)
                logo_path = (logo or {}).get("file_path") or ""
            if logo_path:
                try:
                    ldata = urllib.request.urlopen(tmdb.images_url("w500", logo_path), timeout=30).read()
                    jellyfin.set_logo(it["id"], ldata)
                except Exception:
                    pass
            else:
                jellyfin.delete_image(it["id"], "Logo")
        return Outcome(True, files=changed,
                       message=f"检查 {len(items)} 个条目，{changed} 个换成大陆版海报"
                               + (f"，{skipped} 个没有大陆版海报" if skipped else ""))

    @staticmethod
    def _exc(tmdb_id: int, field: str) -> str:
        """TMDb 标签和实际内容不符时的例外（见 data/image_exceptions.json）。"""
        try:
            with open(config.IMAGE_EXCEPTIONS_FILE, encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:
            return ""
        entry = data.get(str(tmdb_id)) or {}
        return entry.get(field) or ""

    @staticmethod
    def _logo_override(tmdb_id: int) -> str:
        return Pipeline._exc(tmdb_id, "logo")

    @staticmethod
    def _poster_override(tmdb_id: int) -> str:
        return Pipeline._exc(tmdb_id, "poster")

    def _ensure_poster(self, item_id: str, tmdb_id: int, kind: str) -> None:
        """大陆版海报：TMDb 上 zh/CN 的那张。"""
        try:
            path = self._poster_override(tmdb_id)
            if not path:
                p = tmdb.pick_poster(tmdb_id, kind)
                path = (p or {}).get("file_path") or ""
            if not path:
                return
            data = urllib.request.urlopen(tmdb.images_url("original", path), timeout=30).read()
            jellyfin.set_primary_image(item_id, data, "image/png" if path.endswith(".png") else "image/jpeg")
            logo_path = self._logo_override(tmdb_id)
            logo = tmdb.pick_logo(tmdb_id, kind) if not logo_path else None
            logo_path = logo_path or (logo or {}).get("file_path") or ""
            if logo_path:
                ldata = urllib.request.urlopen(tmdb.images_url("w500", logo_path), timeout=30).read()
                jellyfin.set_logo(item_id, ldata)
            else:
                # 没有简体/原版艺术字就不显示，绝不保留繁体版
                jellyfin.delete_image(item_id, "Logo")
        except Exception:
            pass

    def _fix_movie_meta(self, title: str, year: int | None = None) -> None:
        """电影入库后：确认 TMDb 匹配 + 换大陆版海报。"""
        if not config.JELLYFIN_API_KEY:
            return
        try:
            folder = f"{title} ({year})" if year else title
        except Exception:
            folder = title
        try:
            mov = jellyfin.item_in_folder(folder) or jellyfin.movie(title)
        except Exception:
            mov = None
        tid = ((mov or {}).get("ProviderIds") or {}).get("Tmdb")
        if not mov or not str(tid or "").isdigit():
            self._tmdb_alert = (f"⚠️ 《{title}》入库了但没匹配到 TMDb 元数据，"
                                f"可能片名不对，建议在媒体库里手动识别")
            return
        self._ensure_poster(str(mov["Id"]), int(tid), "movie")
        if jellyfin.merge_movie_versions(str(tid)):
            self.p("🎞️ 合并了同一部片的多个版本")

    def _ensure_backdrop(self, series_id: str, tmdb_id: int) -> None:
        import urllib.request

        try:
            imgs = tmdb.backdrops(tmdb_id)
            if not imgs:
                return
            with urllib.request.urlopen(config.TMDB_IMAGE_BASE + imgs[0]["file_path"], timeout=30) as r:
                data = r.read()
            if jellyfin.write_backdrop(series_id, data):
                self.p("🖼️ 补了一张背景图")
        except Exception:
            pass

    def _publish(self, target_path: str) -> str:
        self.ol.login()
        parts = target_path.split("/")
        self.p("♻️ 刷新媒体库目录…")
        for i in range(1, len(parts) + 1):
            try:
                self.ol.refresh_dir(self.ol.path_to_openlist(parts[:i]))
            except Exception:
                pass
        ol_path = self.ol.path_to_openlist(parts)
        self.p(f"🔄 同步媒体库：{ol_path}")
        return trigger_sync(ol_path).replace("Jellyfin", "媒体库")

    def _filter_existing(self, title: str, pwd_id: str, stoken: str,
                         force_type: str | None) -> tuple[list[dict] | None, Outcome | None]:
        """对比 Jellyfin 库（优先）或夸克目录，返回需要转存的条目。
        返回 (None, None) 表示「判断不了，按原样全转」。"""
        if force_type == "movie":
            if jellyfin.movie(title):
                return [], Outcome(True, title=title, kind="电影", target="", files=0,
                                   message="已经在库里了，没有重复下载")
            return None, None

        remote = [f for f in self._share_videos(pwd_id, stoken)
                  if is_video(f["file_name"]) and not JUNK_RE.search(f["file_name"])]
        if not remote:
            return None, None

        entries = self._local_entries(title)
        if not entries:
            return None, None
        fin = jellyfin.series(title)
        if fin:
            self.p(f"📚 媒体库里已有《{fin['name']}》{len(entries)} 集")

        fresh = [f for f in remote if not self._already_have(naming.split_ext(f["file_name"])[0], entries)]

        if not fresh:
            return [], Outcome(True, title=title, kind="电视剧", target="", files=0,
                               message=f"已经在库里了（{len(entries)} 集），没有重复下载")
        if len(fresh) < len(remote):
            self.p(f"🔎 库里已有 {len(remote) - len(fresh)} 集，只补 {len(fresh)} 集")
        return fresh, None

    @staticmethod
    def _jf_episode_keys(title: str) -> set[tuple[int, int]]:
        fin = jellyfin.series(title)
        return {(e["season"], e["episode"]) for e in (fin or {}).get("episodes", [])}

    @staticmethod
    def _format_episode(e: dict) -> str:
        season = int(e.get("season") or 0)
        ep = int(e.get("episode") or 0)
        name = re.sub(r"^第\s*\d+\s*季\s*", "", (e.get("name") or "").strip())
        return f"S{season:02d}E{ep:02d} {name}".strip()

    def _episode_report(self, title: str, before: set[tuple[int, int]], limit: int = 15) -> str:
        """媒体库刷新后列出本次新增的剧集（SxxEyy + 集名）。"""
        fin = jellyfin.series(title)
        if not fin:
            return ""
        eps = sorted(fin.get("episodes") or [], key=lambda e: (e["season"], e["episode"]))
        new = [e for e in eps if (e["season"], e["episode"]) not in before]
        if not new:
            return ""
        lines = [f"📺 入库剧集（本次新增 {len(new)} 集，共 {len(eps)} 集）："]
        for e in new[:limit]:
            lines.append("  " + self._format_episode(e))
        if len(new) > limit:
            lines.append(f"  … 其余 {len(new) - limit} 集")
        return "\n".join(lines)

    def _local_entries(self, title: str) -> list[dict]:
        """库里已有的集：优先 Jellyfin（带播出日期），退回夸克目录。"""
        fin = jellyfin.series(title)
        if fin and fin["episodes"]:
            return [{"ep": (e["season"], e["episode"]), "text": e["name"], "date": e.get("date") or ""}
                    for e in fin["episodes"]]
        tv_root = self.q.find_child(self._root_fid(), config.QUARK_TV_DIR)
        local = self._find_show_dir(tv_root["fid"], title) if tv_root else None
        if not local:
            return []
        out = []
        for it in self.q.list_dir(local[0], refresh=True):
            if it.get("dir"):
                for x in self.q.list_dir(it["fid"], refresh=True):
                    out.extend(self._entry_from_name(x["file_name"]))
        for it in self.q.list_dir(local[0], refresh=True):
            if not it.get("dir"):
                out.extend(self._entry_from_name(it["file_name"]))
        return out

    @staticmethod
    def _entry_from_name(name: str) -> list[dict]:
        stem = naming.split_ext(name)[0]
        ep = naming.episode_of(stem)
        d = ""
        m = naming.DATE_KEY_RE.search(stem)
        if m:
            y, mo, dd = (int(x) for x in m.groups())
            if 1 <= mo <= 12 and 1 <= dd <= 31:
                d = f"{y:04d}-{mo:02d}-{dd:02d}"
        return [{"ep": ep, "text": stem, "date": d}] if (ep or d) else []

    @staticmethod
    def _ep_key(text: str) -> tuple[frozenset, int] | None:
        """「加更版第1期」「加更版第1期-4K」都归成 (加更, 1)，用于识别同集的不同版本。"""
        period = None
        m = re.search(r"第\s*(\d{1,4})\s*[期集话話]", text)
        if m:
            period = int(m.group(1))
        variants = frozenset(align._variants(text))  # noqa: SLF001
        if period is None and not variants:
            return None
        return variants, period

    def _already_have(self, stem: str, entries: list[dict]) -> bool:
        """判断某个分享文件是不是库里已有：集号 / 集名 / 日期(±1天)+变体词 任一命中。"""
        ep = naming.episode_of(stem)
        label = self._norm_label(naming.episode_label(stem, ""))
        d = ""
        m = naming.DATE_KEY_RE.search(stem)
        if m:
            y, mo, dd = (int(x) for x in m.groups())
            if 1 <= mo <= 12 and 1 <= dd <= 31:
                d = f"{y:04d}-{mo:02d}-{dd:02d}"
        v = set(align._variants(stem))          # noqa: SLF001
        key = self._ep_key(stem)
        explicit = re.search(r"(?i)\bS(\d{1,2})\s*E(\d{1,4})\b", stem)
        leading = re.match(r"^\s*\d{1,3}[\s._\-]", stem)
        numbered = bool(explicit) or stem.strip().isdigit() or bool(leading)  # 01.mp4 / 01 第1集 这种也算明确集号
        for e in entries:
            # 「第N期」按 变体词+期号 比，不能拿解析出来的集号和 TMDb 集号硬碰
            if key and key == self._ep_key(e.get("text") or ""):
                return True
            if numbered and ep and e.get("ep") and tuple(ep) == tuple(e["ep"]):
                return True
            text = e.get("text") or ""
            if label and label == self._norm_label(naming.episode_label(text, "")):
                return True
            # 日期只在「有一边认不出期号」时才用；两边都有期号就按期号比，
            # 否则同一天播出的加更/抢鲜会被误判成同一集
            other = self._ep_key(text)
            if (d and e.get("date")
                    and (key is None or key[1] is None or other is None or other[1] is None)):
                if abs(_days_between(d, e["date"])) <= 1:
                    v2 = set(align._variants(text))
                    if not v or not v2 or (v & v2):
                        return True
        return False

    def _tmdb_episodes(self, title: str) -> list[dict]:
        try:
            tid = tmdb.series_id_from_jellyfin(title) or (tmdb.search_series(title) or {}).get("id")
            return tmdb.episodes(tid) if tid else []
        except Exception:
            return []

    def run_align(self, title: str) -> Outcome:
        """把已有剧集目录的文件名对齐到 TMDb 官方集号。"""
        root = self._root_fid()
        tv_root = self.q.find_child(root, config.QUARK_TV_DIR)
        d = self.q.find_child(tv_root["fid"], title, refresh=True) if tv_root else None
        if not d:
            return Outcome(False, message=f"库里没有《{title}》")

        files = [i for i in self.q.list_dir(d["fid"], refresh=True) if is_video(i["file_name"])]
        if not files:
            return Outcome(False, message=f"《{title}》目录里没有视频文件")

        eps = self._tmdb_episodes(title)
        if not eps:
            return Outcome(False, message="没查到 TMDb 剧集表，检查 TMDb 网络或剧名")
        mapping = align.match([f["file_name"] for f in files], eps)
        plan = align.rename_plan([f["file_name"] for f in files], mapping, title)
        missed = [f["file_name"] for f in files if f["file_name"] not in mapping]
        if not plan:
            msg = f"《{title}》已经和 TMDb 一致（{len(mapping)}/{len(files)} 集对上）"
            if missed:
                msg += f"；{len(missed)} 个没对上：{', '.join(missed[:3])}"
            return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                           files=0, message=msg)

        self.p(f"🧩 有 {len(plan)} 个文件集号和 TMDb 不一致，开始改名…")
        if config.DRY_RUN:
            for p in plan[:10]:
                self.p(f"  {p['orig'][:40]} → S{p['season']:02d}E{p['episode']:02d}")
            return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                           files=0, message=f"DRY_RUN：将改 {len(plan)} 个文件")

        by_name = {f["file_name"]: f for f in files}
        for p in plan:
            it = by_name.get(p["orig"])
            if it:
                self.q.rename(it["fid"], p["new"])
        summary = self._publish(f"{config.QUARK_TV_DIR}/{title}")
        return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                       files=len(plan), message=f"已按 TMDb 修正 {len(plan)} 个文件\n{summary}")

    def _probe(self, url: str) -> dict | None:
        """打开分享并统计视频文件大小，用来在可用资源里挑最清晰的。"""
        try:
            pwd_id, passcode = parse_share_link(url)
            stoken = self.q.share_token(pwd_id, passcode)
            items = self.q.share_detail(pwd_id, stoken)
            videos = [f for f in self._share_videos(pwd_id, stoken) if is_video(f["file_name"])]
        except Exception as e:  # noqa: BLE001
            log.warning("探测失败 %s: %s", url.split("?")[0], e)
            return None
        if not videos:
            return None
        total = sum((v.get("size") or 0) for v in videos)
        count = max(len(videos), 1)
        return {"pwd_id": pwd_id, "stoken": stoken, "items": items, "total": total,
                "count": len(videos), "avg": total / count,
                "names": [v["file_name"] for v in videos]}

    @staticmethod
    def _looks_episodic(pr: dict, note: str = "") -> bool:
        """判断资源是否像剧集（多集）。不能只靠 naming.episode_of——它会把
        「1.Harry.Potter...mkv」这种合集里带序号的电影文件当成 S01E01。"""
        names = pr.get("names") or []
        joined = " ".join(names)
        if re.search(r"(?i)\bS\d{1,2}\s*E\d{1,4}\b", joined):
            return True
        if re.search(r"第\s*\d{1,4}\s*[集期话話]", joined):
            return True
        if re.search(r"(?i)\bEP?\s*\d{1,3}\b", joined):
            return True
        stems = [naming.split_ext(n)[0].strip() for n in names]
        if names and all(re.fullmatch(r"\d{1,3}", x) for x in stems):
            return True
        if re.search(r"更\s*\d+\s*集|更新\s*第?\s*\d*\s*集?|更新至|美剧|剧版|连续剧|电视剧",
                     note or ""):
            return True
        return False

    # ---------- 修复未匹配 ----------
    def fix_unmatched(self, limit: int = 8) -> Outcome:
        """把库里没有 TMDb 匹配的条目，用清洗后的片名重新搜一次并应用。"""
        fixed, failed = [], []
        for api_kind in ("Movie", "Series"):
            for it in jellyfin.items_without_tmdb(api_kind)[:limit]:
                title, year = naming.clean_title(it["name"])
                year = year or it.get("year")
                cands = jellyfin.remote_search(api_kind, title, year)
                if not cands:
                    # 「披荆斩棘的哥哥6」这类带季数的名字，去掉尾巴再搜一次
                    alt = re.sub(r"[\s第季0-9]+$", "", title).strip()
                    if alt and alt != title:
                        cands = jellyfin.remote_search(api_kind, alt, year)
                want = self._norm_show_name(title)
                pick = next((c for c in cands if self._norm_show_name(c.get("Name") or "") == want
                             and (not year or abs(int(c.get("ProductionYear") or 0) - year) <= 1)), None)
                if not pick and year:
                    pick = next((c for c in cands
                                 if abs(int(c.get("ProductionYear") or 0) - year) <= 1), None)
                if not pick and len(cands) == 1:
                    pick = cands[0]
                if pick and jellyfin.apply_search_result(it["id"], pick):
                    fixed.append(f"{it['name']} → {pick.get('Name')}")
                else:
                    failed.append(it["name"])
        if fixed:
            jellyfin.scan_library()
        msg = f"重新识别了 {len(fixed)} 个：{'；'.join(fixed)}" if fixed else "没有需要修复的条目"
        if failed:
            msg += f"\n仍未识别：{'、'.join(failed[:5])}"
        return Outcome(True, files=len(fixed), message=msg)

    # ---------- 补背景图 ----------
    def fix_backdrops(self, limit: int = 10) -> Outcome:
        """Jellyfin 常把 TMDb 上带 zh 语言标记的背景图过滤掉，这里手动补。"""
        import urllib.request

        missing = jellyfin.items_missing_backdrop("Series")[:limit]
        if not missing:
            return Outcome(True, message="所有剧集都有背景图")
        fixed, failed = [], []
        for it in missing:
            tid = it.get("tmdb")
            if not tid:
                failed.append(f"{it['name']}（无 TMDb 匹配）")
                continue
            try:
                imgs = tmdb.backdrops(int(tid))
                if not imgs:
                    failed.append(f"{it['name']}（TMDb 无背景图）")
                    continue
                url = f"{config.TMDB_IMAGE_BASE}{imgs[0]['file_path']}"
                with urllib.request.urlopen(url, timeout=30) as r:
                    data = r.read()
                if jellyfin.write_backdrop(it["id"], data):
                    fixed.append(it["name"])
                else:
                    failed.append(f"{it['name']}（写入失败）")
            except Exception as e:  # noqa: BLE001
                failed.append(f"{it['name']}（{e}）")
        if fixed:
            jellyfin.scan_library()
        msg = f"补了 {len(fixed)} 部剧的背景图：{'、'.join(fixed)}" if fixed else "没有补到"
        if failed:
            msg += f"\n没补上：{'、'.join(failed)}"
        return Outcome(True, files=len(fixed), message=msg)

    # ---------- 清理失效 ----------
    def cleanup_missing(self, limit_per_run: int = 30) -> Outcome:
        """对比 OpenList 里的实际目录和本地 strm，删掉网盘上已经不存在的条目。

        只刷新「电影/电视剧」这一层（2 次请求），不下钻，避免触发夸克限频。
        """
        import os
        import shutil

        self.ol.login()
        removed: list[str] = []
        for lib in (config.QUARK_MOVIE_DIR, config.QUARK_TV_DIR):
            local_root = os.path.join(config.STRM_ROOT, lib)
            if not os.path.isdir(local_root):
                continue
            try:
                remote = {c["name"] for c in self._openlist_children(lib)}
            except Exception as e:  # noqa: BLE001
                self.p(f"⚠️ 读取 {lib} 列表失败：{e}")
                continue
            for name in sorted(os.listdir(local_root)):
                path = os.path.join(local_root, name)
                if not os.path.isdir(path) or name in remote:
                    continue
                removed.append(f"{lib}/{name}")
                if len(removed) <= limit_per_run:
                    shutil.rmtree(path, ignore_errors=True)

        if not removed:
            return Outcome(True, message="没有失效条目，网盘和媒体库一致")
        jellyfin.scan_library()
        head = "、".join(removed[:5]) + ("…" if len(removed) > 5 else "")
        return Outcome(True, files=len(removed),
                       message=f"清理了 {len(removed)} 个网盘上已删除的条目：{head}\n已触发媒体库扫描")

    def _openlist_children(self, lib: str) -> list[dict]:
        import json
        import urllib.request

        path = self.ol.path_to_openlist([lib])
        body = json.dumps({"path": path, "per_page": 0, "refresh": True}).encode()
        req = urllib.request.Request(f"{self.ol.addr}/api/fs/list", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": self.ol.token})
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        if d.get("code") != 200:
            raise RuntimeError(f"OpenList 返回 {d.get('code')}: {d.get('message')}")
        return (d.get("data") or {}).get("content") or []

    # ---------- 更新检查 ----------
    def _share_videos(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> list[dict]:
        out = []
        for it in self.q.share_detail(pwd_id, stoken, pdir_fid):
            if it.get("dir"):
                out.extend(self._share_videos(pwd_id, stoken, it["fid"]))
            elif is_video(it["file_name"]):
                out.append(it)
        return out

    @staticmethod
    def _norm_label(s: str) -> str:
        return re.sub(r"[\s._\-·|]", "", s or "").lower()

    def _local_index(self, dir_fid: str, title: str) -> tuple[set, set]:
        """本地已有：集号集合 + 集标题集合（防止「加更版第1期」因编号基准不同被当成新集）。"""
        eps, labels = set(), set()
        for it in self.q.list_dir(dir_fid, refresh=True):
            stem, _ = naming.split_ext(it["file_name"])
            m = re.search(r"(?i)\bS(\d{1,2})\s*E(\d{1,4})\b", stem)
            if m:
                eps.add((int(m.group(1)), int(m.group(2))))
            tail = stem.split(" - ", 1)[1] if " - " in stem else stem
            labels.add(self._norm_label(tail))
            if title:
                labels.add(self._norm_label(tail.replace(title, "")))
        return eps, labels

    def run_update(self, job: Job) -> Outcome:
        """「X 更新了吗」：对比本地集号和资源里的集号，把缺的补进去。"""
        title = job.keyword.strip()
        root = self._root_fid()
        tv_root = self.q.find_child(root, config.QUARK_TV_DIR)
        local_dir = self.q.find_child(tv_root["fid"], title, refresh=True) if tv_root else None
        if not local_dir:
            return Outcome(False, message=f"库里还没有《{title}》，说「我要看 {title}」就会下载")

        entries = self._local_entries(title)
        if not entries:
            return Outcome(False, message=f"《{title}》本地文件没解析出集号，没法比对")

        self.p(f"🔍 正在检查《{title}》…")

        # 多看几个资源，取集数最全的那个（不同分享更新速度不一样）
        _, result = self._search_with_fallback(title)
        hits = sorted([h for h in result.hits if "pan.quark.cn" in h.url],
                      key=lambda h: (self._recency(h), self._score(h, title.lower())),
                      reverse=True)[:10]
        if not hits:
            return Outcome(False, message="没搜到可用的资源，换个片名或稍后再试")

        # 按「标题里的更新期数/日期」优先探测最新的几条，找到有新集的就停
        best = None
        dead = 0
        for h in hits:
            try:
                pr = self._probe(h.url)
            except Exception:
                pr = None
            if not pr:
                dead += 1
                continue
            files = [f for f in self._share_videos(pr["pwd_id"], pr["stoken"])
                     if is_video(f["file_name"])]
            if not files:
                continue
            # 查剧集更新时，跳过电影合集等不是剧集的资源（否则会把电影当成新集）
            if not self._looks_episodic({"names": [f["file_name"] for f in files]}, h.raw):
                continue
            fresh_here = [f for f in files
                          if not self._already_have(naming.split_ext(f["file_name"])[0], entries)]
            if not fresh_here:
                continue
            # 有更新的资源里，优先集数更多（更全）的
            if best is None or len(files) > len(best[1]):
                best = (pr["pwd_id"], files, pr)
        if not best:
            extra = f"；另有 {dead} 条资源已失效" if dead else ""
            return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                           files=0, message=f"已经是最新（{len(entries)} 集，搜到的可用资源里没有更多集{extra}）")
        pwd_id, remote, probe = best

        # 用和入库时同一套「集名 + 日期 + 变体词」判断，避免解析集号和 TMDb 编号对不上
        fresh = [f for f in remote
                 if not self._already_have(naming.split_ext(f["file_name"])[0], entries)]
        have = f"{len(entries)} 集"
        if not fresh:
            return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                           files=0, message=f"已经是最新（{have}，这个资源里没有更多集）")

        want = fresh[:200]
        self.p(f"📥 发现 {len(want)} 集更新，正在转存…")
        if config.DRY_RUN:
            return Outcome(True, title=title, kind="电视剧", target=f"{config.QUARK_TV_DIR}/{title}",
                           files=0, message=f"DRY_RUN：将补 {len(want)} 集")

        staging_fid = self.q.ensure_dir(root, config.QUARK_STAGING_DIR)
        before = {it["file_name"] for it in self.q.list_dir(staging_fid, refresh=True)}
        self.q.wait_task(self.q.share_save(pwd_id, probe["stoken"], want, staging_fid), timeout=600)
        saved = [it for it in self.q.list_dir(staging_fid, refresh=True) if it["file_name"] not in before]
        media = [{"name": it["file_name"], "fid": it["fid"], "dir_fid": staging_fid} for it in saved]
        before_keys = {tuple(e["ep"]) for e in entries if e.get("ep")}
        self._moved = set()
        try:
            target_path, moved = self._place_tv(title, media)
        finally:
            self._clean_staging()
        summary = self._publish(target_path)
        report = self._episode_report(title, before_keys)
        msg = f"补了 {moved} 集（原有 {have}）\n{summary}" + (f"\n{report}" if report else "")
        return Outcome(True, title=title, kind="电视剧", target=target_path, files=moved,
                       message=msg)

    def _guess_kind(self, title: str, year: int | None, videos: list[dict], force_type: str | None) -> str:
        """先看库里有没有同名剧/电影，再按视频数量猜。"""
        if force_type:
            # 强制电影时也要识别「多部电影打包」，否则会被当成同一部片的多个版本
            if force_type == "movie" and len(videos) > 1 and llm.enabled():
                guess = llm.classify_kind(title, [v["name"] for v in videos])
                if guess == "collection":
                    self._is_collection = True
            return force_type
        root = self._root_fid()
        tv_root = self.q.find_child(root, config.QUARK_TV_DIR)
        if tv_root and self.q.find_child(tv_root["fid"], title):
            return "tv"
        movie_root = self.q.find_child(root, config.QUARK_MOVIE_DIR)
        if movie_root:
            for cand in (f"{title} ({year})" if year else title, title):
                if self.q.find_child(movie_root["fid"], cand):
                    return "movie"
        # 多文件但一个集号都解析不出来 → 更像电影的多版本/合集，别当剧集
        if len(videos) > 1 and not any(naming.episode_of(naming.split_ext(v["name"])[0]) for v in videos):
            return "movie"
        # 库里没有同名条目时，多文件的情况交给 LLM 判断是剧集还是多部电影打包
        if llm.enabled() and len(videos) > 1:
            guess = llm.classify_kind(title, [v["name"] for v in videos])
            if guess == "tv":
                return "tv"
            if guess in ("movie", "collection"):
                self._is_collection = guess == "collection"
                return "movie"
        return "movie" if len(videos) == 1 else "tv"

    # ---------- 归档 ----------
    def _place_movie(self, title: str, year: int | None, media: list[dict]) -> tuple[str, int]:
        movie_root = self.q.ensure_dir(self._root_fid(), config.QUARK_MOVIE_DIR)
        folder = f"{title} ({year})" if year else title
        dir_fid = self.q.ensure_dir(movie_root, folder)
        videos = [m for m in media if is_video(m["name"]) and not JUNK_RE.search(m["name"])]
        subs = [m for m in media if is_sub(m["name"])]
        video_name = f"{title}.{year}" if year else title
        if len(videos) == 1:
            v = videos[0]
            self._move_and_rename(v, dir_fid, f"{video_name}{naming.split_ext(v['name'])[1]}")
            for s in subs:
                self._move_and_rename(s, dir_fid, f"{video_name}{naming.split_ext(s['name'])[1]}")
            return f"{config.QUARK_MOVIE_DIR}/{folder}", 1

        # 多个文件：先搬进来（等移动完成），再按**真实探测结果**判断版本
        for v in videos:
            self._move_only(v, dir_fid)
        if self._is_collection:
            for i, v in enumerate(videos):
                own, own_year = naming.clean_title(v["name"])
                base = f"{own} ({own_year})" if own_year else (own or f"{video_name} - 版本{i + 1}")
                self._rename_in(dir_fid, v["name"], f"{base}{naming.split_ext(v['name'])[1]}")
        else:
            infos = []
            for v in videos:
                info = probe.probe(f"{config.QUARK_MOVIE_DIR}/{folder}/{v['name']}")
                infos.append(info or {})
            labels = llm.label_versions(title, [i for i in infos if i]) if llm.enabled() else None
            if not labels or len(labels) != len(videos):
                labels = self._fallback_labels(infos)
            for i, v in enumerate(videos):
                label = labels[i] if i < len(labels) else f"版本{i + 1}"
                self._rename_in(dir_fid, v["name"],
                                f"{video_name} - {label}{naming.split_ext(v['name'])[1]}")
        for s in subs:
            self._move_and_rename(s, dir_fid, f"{video_name}{naming.split_ext(s['name'])[1]}")
        return f"{config.QUARK_MOVIE_DIR}/{folder}", len(videos)

    @staticmethod
    def _fallback_labels(infos: list[dict]) -> list[str]:
        labels = []
        for m in infos:
            if not m:
                labels.append("")
                continue
            labels.append(probe.resolution_label(int(m.get("width") or 0), int(m.get("height") or 0)))
        counts: dict[str, int] = {}
        for lab in labels:
            counts[lab] = counts.get(lab, 0) + 1
        out = []
        for i, m in enumerate(infos):
            lab = labels[i]
            if counts.get(lab, 0) > 1 and m:
                rates = sorted((x.get("bitrate") or 0) for x, l in zip(infos, labels) if l == lab)
                if rates and (m.get("bitrate") or 0) == rates[-1]:
                    lab = f"{lab} 高码"
            out.append(lab or f"版本{i + 1}")
        return out

    def _move_only(self, item: dict, dir_fid: str) -> bool:
        """搬过去并等到位（夸克移动是异步的，立刻改名会找不到）。"""
        self.q.move([item["fid"]], dir_fid)
        self._moved.add(item["fid"])
        for _ in range(15):
            found = self.q.find_child(dir_fid, item["name"], refresh=True)
            if found:
                return True
            time.sleep(1)
        self.p(f"⚠️ {item['name'][:24]} 移动后没找到")
        return False

    def _rename_in(self, dir_fid: str, old_name: str, new_name: str) -> None:
        if old_name == new_name:
            return
        target = None
        for _ in range(10):
            target = self.q.find_child(dir_fid, old_name, refresh=True)
            if target:
                break
            time.sleep(1)
        if target:
            try:
                self.q.rename(target["fid"], new_name)
            except QuarkError as e:
                self.p(f"⚠️ 改名失败（{e}）")
        else:
            self.p(f"⚠️ 没找到 {old_name}，跳过改名")

    @staticmethod
    def _norm_show_name(name: str) -> str:
        s = re.sub(r"[（(]\s*(?:19|20)\d{2}\s*[）)]", "", name)
        return re.sub(r"[\s._\-（）()]", "", s).lower()

    def _find_show_dir(self, parent_fid: str, title: str) -> tuple[str, str] | None:
        """先精确匹配，再忽略年份括号匹配（「山花烂漫时」能对上「山花烂漫时（2024）」）。"""
        it = self.q.find_child(parent_fid, title, refresh=True)
        if it and it.get("dir"):
            return it["fid"], it["file_name"]
        want = self._norm_show_name(title)
        for it in self.q.list_dir(parent_fid, refresh=True):
            if it.get("dir") and self._norm_show_name(it["file_name"]) == want:
                return it["fid"], it["file_name"]
        return None

    def _place_tv(self, title: str, media: list[dict]) -> tuple[str, int]:
        tv_root = self.q.ensure_dir(self._root_fid(), config.QUARK_TV_DIR)
        found = self._find_show_dir(tv_root, title)
        if found:
            dir_fid, folder = found
            self.p(f"📂 归入已有剧集目录：{folder}")
        else:
            dir_fid, folder = self.q.ensure_dir(tv_root, title), title
        videos = [m for m in media if is_video(m["name"]) and not JUNK_RE.search(m["name"])]
        skipped = len(media) - len(videos)
        if skipped:
            self.p(f"🧹 跳过 {skipped} 个临时/重复文件")
        plan = {p["orig"]: p for p in naming.plan_tv([v["name"] for v in videos], title)}
        # 有 TMDb 集表时，先按官方集号纠正（TMDb 是准的，规则解析只是兜底）
        tmdb_eps = self._tmdb_episodes(title)
        if tmdb_eps:
            tm = align.match([v["name"] for v in videos], tmdb_eps)
            fixed = 0
            for p in plan.values():
                hit = tm.get(p["orig"])
                if not hit:
                    continue
                p["season"], p["episode"] = hit["season"], hit["episode"]
                p["new"] = re.sub(r"(?i)\bS\d{1,2}E\d{1,4}\b",
                                  f"S{hit['season']:02d}E{hit['episode']:02d}", p["new"])
                p["guessed"] = False
                fixed += 1
            if fixed:
                self.p(f"🧩 按 TMDb 集表校正了 {fixed} 个文件的集号")

        # 认不出集号的文件：先用模型结合已知集推断一次
        if llm.enabled() and any(p.get("guessed") for p in plan.values()):
            known = [{"name": p["new"], "season": p["season"], "episode": p["episode"]}
                     for p in plan.values() if not p.get("guessed")]
            unknown = [{"index": i, "name": p["orig"]}
                       for i, p in enumerate(plan.values()) if p.get("guessed")]
            fixed = llm.assign_episodes(title, known, unknown) or {}
            taken = {(p["season"], p["episode"]) for p in plan.values() if not p.get("guessed")}
            for i, (s_, e_) in fixed.items():
                if (s_, e_) in taken:
                    continue
                p = list(plan.values())[i]
                taken.add((s_, e_))
                p["season"], p["episode"] = s_, e_
                p["new"] = re.sub(r"(?i)\bS\d{1,2}E\d{1,4}\b", f"S{s_:02d}E{e_:02d}", p["new"])
                p["guessed"] = False
            if fixed:
                self.p(f"🤖 用模型补了 {len([1 for p in plan.values() if not p.get('guessed')]) - len(known)} 个集号")

        # 目标目录里已存在的集号不能被覆盖：撞号就往最大集号后面排
        existing = [it["file_name"] for it in self.q.list_dir(dir_fid, refresh=True)]
        # 老库里可能是「剧名/Season 1/…」结构，集号也要算进去
        for sub in list(existing):
            sub_it = self.q.find_child(dir_fid, sub, refresh=True)
            if sub_it and sub_it.get("dir"):
                existing += [x["file_name"] for x in self.q.list_dir(sub_it["fid"], refresh=True)]
        used = {(int(m.group(1)), int(m.group(2))) for n in existing
                for m in [re.search(r"(?i)\bS(\d{1,2})\s*E(\d{1,4})\b", n)] if m}
        top: dict[int, int] = {}
        for s_, e_ in used:
            top[s_] = max(top.get(s_, 0), e_)
        nxt = {s_: v + 1 for s_, v in top.items()}
        for p in plan.values():
            season = p["season"]
            explicit = bool(re.search(r"(?i)\bS\d{1,2}\s*E\d{1,4}\b", p["orig"]))
            # 每个季单独排：第 1 季的新集不会被特别篇的集号顶走
            if (not explicit and p["episode"] <= top.get(season, 0)) or (season, p["episode"]) in used:
                p["episode"] = nxt.get(season, 1)
                nxt[season] = p["episode"] + 1
                p["new"] = re.sub(r"(?i)\bS(\d{1,2})E\d{1,4}\b",
                                  f"S{season:02d}E{p['episode']:02d}", p["new"])
        moved = 0
        renamed_videos: list[tuple[str, str]] = []
        guessed = 0
        for v in videos:
            p = plan.get(v["name"])
            new_name = p["new"] if p else None
            if p and p.get("guessed"):
                guessed += 1
            if new_name:
                renamed_videos.append((v["name"], naming.split_ext(new_name)[0]))
            self._move_and_rename(v, dir_fid, new_name)
            moved += 1
        if guessed:
            self._warn(f"⚠️ {guessed} 个文件没认出集号，已按日期/文件名顺序编号，建议核对一下")
        # 字幕跟着同名视频走
        for s in [m for m in media if is_sub(m["name"])]:
            stem = naming.split_ext(s["name"])[0]
            ext = naming.split_ext(s["name"])[1]
            match = next((new_stem for orig, new_stem in renamed_videos
                          if stem.startswith(naming.split_ext(orig)[0])), None)
            self._move_and_rename(s, dir_fid, f"{match}{ext}" if match else None)
        return f"{config.QUARK_TV_DIR}/{folder}", moved

    def _move_and_rename(self, item: dict, dest_fid: str, new_name: str | None) -> None:
        self._moved.add(item["fid"])
        task = self.q.move([item["fid"]], dest_fid)
        try:
            self.q.wait_task(task, timeout=120)
        except Exception:
            pass
        if not new_name or new_name == item["name"]:
            return
        # 移动是异步任务，目录里出现文件可能滞后，轮询几次再改名
        target = None
        for _ in range(10):
            target = self.q.find_child(dest_fid, item["name"], refresh=True)
            if target:
                break
            time.sleep(1)
        if not target:
            self.p(f"⚠️ 没在目标目录里找到 {item['name']}，跳过了改名")
            return
        try:
            self.q.rename(target["fid"], new_name)
        except QuarkError as e:
            if "同名" not in str(e):
                raise
            # 目标里已经有同名文件：按大小留一个，别整个任务失败
            existing = self.q.find_child(dest_fid, new_name, refresh=True)
            if not existing:
                self.p(f"⚠️ {new_name[:24]} 改名失败（同名冲突）")
                return
            new_size = target.get("size") or 0
            old_size = existing.get("size") or 0
            if old_size >= new_size:
                self.q.wait_task(self.q.delete([target["fid"]], ), 120)
                self.p(f"⚠️ 同名文件已存在，保留原有的（{old_size/1024/1024:.0f}MB）")
            else:
                self.q.wait_task(self.q.delete([existing["fid"]]), 120)
                for _ in range(5):
                    try:
                        self.q.rename(target["fid"], new_name)
                        break
                    except QuarkError:
                        time.sleep(2)
                self.p(f"⚠️ 同名文件已存在，换成更大的（{new_size/1024/1024:.0f}MB）")
