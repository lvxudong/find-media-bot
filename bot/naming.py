"""Jellyfin 命名规则：片名 (年份)/片名.年份.ext、剧名/剧名 - S01E01 - 第1期.ext"""
from __future__ import annotations

import os
import re

QUALITY_RE = re.compile(
    r"(?ix)(?:"
    r"(?<![a-z0-9])(?:2160p|1080p|1080i|720p|576p|480p|4k|8k|uhd)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:hdr10\+?|hdr|dolby\s*vision|dv|sdr)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:remux|bluray|blu-ray|web-?dl|webrip|hdtv|dvdrip|bdrip)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:x264|x265|h\.?264|h\.?265|hevc|avc|10bit|8bit)(?![a-z0-9])|"
    r"(?<![a-z0-9])(?:aac|ac3|eac3|ddp?5\.1|ddp?2\.0|dts|truehd|flac|atmos)(?![a-z0-9])|"
    r"(?:国语|粤语|英语|中字|中英|简中|繁中|简繁|双语|双字|简英|简日|字幕|内封|内嵌|外挂|特效|原盘|蓝光|高码|收藏版)|"
    r"豆瓣\s*\d+(?:[\s.]\d+)?|IMDb\s*\d+(?:\.\d+)?|TMDB\s*\d+(?:\.\d+)?"
    r")"
)

BRACKET_RE = re.compile(r"[【\[（(][^】\]）)]{0,40}[】\]）)]")
EP_PATTERNS = [
    re.compile(r"(?i)\bS(\d{1,2})\s*E(\d{1,4})\b"),
    re.compile(r"第\s*(\d{1,2})\s*季.*?第\s*(\d{1,4})\s*[集话話期]"),
    re.compile(r"第\s*(\d{1,4})\s*[集话話期]"),
    re.compile(r"(?i)\bEP?\s*(\d{1,4})\b"),
    re.compile(r"^(\d{1,3})[\s._\-]+"),
    re.compile(r"[\s._\-](\d{2,3})$"),
]
SEASON_RE = re.compile(r"第\s*(\d{1,2})\s*季")
# 综艺的花絮类内容归到「特别篇」（S00），跟 TMDb 的 Specials 对得上
SPECIAL_RE = re.compile(r"加更|抢鲜|沉浸|花絮|彩蛋|特辑|预告|先导|番外")


def split_ext(name: str) -> tuple[str, str]:
    stem, ext = os.path.splitext(name)
    return stem, ext.lower()


def strip_quality(s: str) -> str:
    s = BRACKET_RE.sub(" ", s)
    s = QUALITY_RE.sub(" ", s)
    s = re.sub(r"(?i)\bS\d{1,2}\s*E\d{1,4}\b", " ", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" -_·|")


DATE_RE = re.compile(r"^\s*(?:19|20)\d{2}[.\-年]?\d{1,2}[.\-月]?\d{1,2}\s*日?[\s._\-]*")


NON_TITLE_TAGS = {"夸克", "夸克网盘", "百度", "百度网盘", "阿里", "阿里云盘", "迅雷", "115",
                  "电影", "电视剧", "剧集", "综艺", "动漫", "更新", "合集", "完结", "4k", "1080p", "2160p"}


def clean_title(raw: str) -> tuple[str, int | None]:
    """从搜索结果标题/文件名里抠出片名和年份。"""
    if re.search(r"\.(mkv|mp4|avi|ts|m2ts|mov|rmvb|flv|webm|iso)$", raw, re.I):
        raw = os.path.splitext(raw)[0]
    year = None
    m = re.search(r"(19\d{2}|20\d{2})", raw)
    if m:
        year = int(m.group(1))

    # 《片名》优先
    m = re.search(r"《([^》]{1,60})》", raw)
    if m:
        return m.group(1).strip(), year
    # 开头的【片名】
    m = re.match(r"^\s*【([^】]{1,60})】", raw)
    if m and m.group(1).strip().lower() not in NON_TITLE_TAGS:
        return m.group(1).strip(), year

    s = BRACKET_RE.sub(" ", raw)
    s = QUALITY_RE.sub(" ", s)
    s = re.sub(r"(?i)\bS\d{1,2}\s*E\d{1,4}\b", " ", s)
    if year:
        s = re.sub(rf"\b{year}\b", " ", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -_·|[]【】()")
    return s.strip() or raw.strip(), year


def parse_episode(stem: str) -> tuple[int, int] | None:
    """返回 (season, episode)；解析不出返回 None。"""
    ordered = [EP_PATTERNS[0], EP_PATTERNS[1], EP_PATTERNS[2], EP_PATTERNS[3],
               EP_PATTERNS[4], EP_PATTERNS[5]]
    season = 1
    m_season = SEASON_RE.search(stem)
    if m_season:
        season = int(m_season.group(1))
    # 纯数字文件名（01.mp4 / 23.mp4）直接当集号
    if re.fullmatch(r"\d{1,3}", stem.strip()):
        return season, int(stem.strip())
    for pat in ordered:
        m = pat.search(stem)
        if not m:
            continue
        if pat is EP_PATTERNS[0]:
            return int(m.group(1)), int(m.group(2))
        if pat is EP_PATTERNS[1]:
            return int(m.group(1)), int(m.group(2))
        return season, int(m.group(1))
    return None


CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_period(text: str) -> int | None:
    m = re.search(r"第\s*([一二三四五六七八九十]+)\s*[期集话話]", text)
    if not m:
        return None
    return CN_NUM.get(m.group(1))


def episode_of(stem: str) -> tuple[int, int] | None:
    """解析出 (季, 集)，花絮类归到第 0 季。"""
    ep = parse_episode(stem)
    if ep is None:
        cn = _cn_period(stem)
        if cn:
            return (0, cn) if SPECIAL_RE.search(stem) else (1, cn)
    if ep and SPECIAL_RE.search(stem):
        return (0, ep[1])
    return ep


def episode_label(stem: str, title: str) -> str:
    """给集留一个可读后缀，比如「第1期」「第3期上」；没有可读信息就返回空。"""
    s = stem
    s = re.sub(r"(?i)\.?S\d{1,2}\s*E\d{1,4}", " ", s)
    s = re.sub(r"第\s*\d{1,2}\s*季", " ", s)
    if title:
        s = s.replace(title, " ")
    m = re.search(r"(?:加更|抢鲜|沉浸|花絮|彩蛋|特辑|预告|先导|番外)[^.\s]*.*$", s)
    if m:
        return m.group(0).strip(" -_.·|")
    m = re.search(r"第\s*\d{1,4}\s*[集话話期].*$", s)
    if m:
        return m.group(0).strip(" -_.·|")
    s = DATE_RE.sub("", s)
    s = strip_quality(s)
    s = re.sub(r"^[\s._\-]+|[\s._\-]+$", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    if len(re.sub(r"[\W_]", "", s)) < 1:
        return ""
    return s


DATE_KEY_RE = re.compile(r"((?:19|20)\d{2})[.\-_年]?(\d{1,2})[.\-_月]?(\d{1,2})")


def _sort_key(name: str):
    """有日期的按日期排（2026.10.22 / 20261105 都能认），没日期的排后面按名字。"""
    m = DATE_KEY_RE.search(name)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return (0, y, mo, d, name)
    return (1, 0, 0, 0, name)


def plan_tv(names: list[str], title: str) -> list[dict]:
    """把一组剧集文件名排成 SxxExx，处理「第3期上/下」这种同号撞车。"""
    items = []
    for n in names:
        stem, ext = split_ext(n)
        ep = episode_of(stem)
        items.append({"name": n, "stem": stem, "ext": ext, "ep": ep})

    # 没解析出集号的：先按日期/文件名排序，再顺次编号（标记 guessed 便于事后提醒用户核对）
    unknown = sorted([it for it in items if not it["ep"]], key=lambda it: _sort_key(it["name"]))
    known = [it for it in items if it["ep"]]
    next_s1 = max((e for se, e in (it["ep"] for it in known) if se == 1), default=0) + 1
    next_s0 = max((e for se, e in (it["ep"] for it in known) if se == 0), default=0) + 1
    for it in unknown:
        if SPECIAL_RE.search(it["stem"]):
            it["ep"] = (0, next_s0)
            next_s0 += 1
        else:
            it["ep"] = (1, next_s1)
            next_s1 += 1
        it["guessed"] = True
    # 同季同集撞车：按文件名顺序把重复的往后顺延
    items.sort(key=lambda x: x["name"])
    used: dict[tuple[int, int], int] = {}
    for it in items:
        s, e = it["ep"]
        while (s, e) in used:
            e += 1
        used[(s, e)] = 1
        it["ep"] = (s, e)
    out = []
    for it in items:
        s, e = it["ep"]
        label = episode_label(it["stem"], title)
        tail = f" - {label}" if label else ""
        new_name = f"{title} - S{s:02d}E{e:02d}{tail}{it['ext']}"
        out.append({"orig": it["name"], "new": new_name, "season": s, "episode": e,
                    "guessed": it.get("guessed", False)})
    return out


def movie_name(title: str, year: int | None, ext: str) -> str:
    if year:
        return f"{title} ({year})/{title}.{year}{ext}"
    return f"{title}/{title}{ext}"


# ---------- 搜索关键词清洗（原关键词搜不到时的兜底） ----------

_SEARCH_LEAD = ("最新上映的", "最新出的", "今年刚出的", "今年出的", "刚上映的", "刚出的",
                "新上映的", "新出的", "最新的", "请问", "帮我找一下", "帮我找", "找一下")
_SEARCH_TAIL = ("有资源吗", "有资源没", "有没有资源", "有资源", "有吗", "有没有",
                "能看吗", "在哪看", "哪里看", "求资源", "资源", "更新了吗", "更新了没",
                "吗", "呢", "啊", "吧")
_SEARCH_NOISE_RE = re.compile(
    r"(?:最新上映的|最新出的|今年刚出的|刚上映的|刚出的|新出的|最新的|"
    r"剧场版|电影版|电视剧版|电视剧|剧集|美剧|英剧|日剧|韩剧|港剧|台剧|国产剧|连续剧|"
    r"Netflix|HBO|Disney\+?|迪士尼|腾讯视频|爱奇艺|优酷|芒果TV|哔哩哔哩|"
    r"2160p|1080p|720p|4K|高清|蓝光|HDR|杜比视界|杜比|中字|双语|国语|粤语|"
    r"最新|今年|刚出|新出)", re.I)


def _trim_punct(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip(" ：:，,。.！!？?、;；")


def search_keyword_candidates(keyword: str) -> list[str]:
    """把「最新出的 哈利波特 剧场版」这类口语关键词，生成从原样到清洗后的候选列表。"""
    out: list[str] = []

    def add(x: str) -> None:
        x = _trim_punct(x)
        if x and x not in out:
            out.append(x)

    add(keyword)
    s = re.sub(r"@_user_\d+", "", keyword or "").strip()
    # 去头
    changed = True
    while changed:
        changed = False
        for w in _SEARCH_LEAD:
            if s.startswith(w):
                s = _trim_punct(s[len(w):])
                changed = True
    # 去尾
    changed = True
    while changed:
        changed = False
        for w in _SEARCH_TAIL:
            if s.endswith(w):
                s = _trim_punct(s[:-len(w)])
                changed = True
    add(s)
    # 去掉任意位置的修饰词（剧场版/平台/清晰度等）
    add(_SEARCH_NOISE_RE.sub(" ", s))
    add(_SEARCH_NOISE_RE.sub(" ", keyword or ""))
    return out
