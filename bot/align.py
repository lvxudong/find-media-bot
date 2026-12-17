"""把本地文件名对齐到 TMDb 的官方集号。

思路：按「第N期/集」「加更/抢鲜/沉浸」等变体词、播出日期、名称相似度打分，
贪心一对一匹配，得到 文件名 -> (season, episode)。
"""
from __future__ import annotations

import difflib
import re

from . import naming

PERIOD_RE = re.compile(r"第\s*(\d{1,4})\s*[期集话話]")
VARIANT_WORDS = ["加更", "抢鲜", "沉浸", "花絮", "彩蛋", "特辑", "预告", "先导", "番外", "会员版", "加长版"]


def _period(stem: str) -> int | None:
    m = PERIOD_RE.search(stem)
    if m:
        return int(m.group(1))
    m = re.search(r"第\s*([一二三四五六七八九十]+)\s*[期集话話]", stem)
    if m:
        return naming.CN_NUM.get(m.group(1))
    return None


def _variants(text: str) -> set[str]:
    return {w for w in VARIANT_WORDS if w in text}


def _date(text: str) -> str:
    m = naming.DATE_KEY_RE.search(text)
    if not m:
        return ""
    y, mo, d = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}" if 1 <= mo <= 12 and 1 <= d <= 31 else ""


def _half(text: str) -> str:
    if "上" in text or "（上" in text:
        return "上"
    if "下" in text or "（下" in text:
        return "下"
    return ""


def _key(text: str):
    """(变体词, 第N期, 上/下) —— 用来做高置信度的精确匹配。"""
    period = _period(text)
    variants = frozenset(_variants(text))
    half = _half(text)
    if period is None and not variants and not half:
        return None
    return variants, period, half


def _norm(text: str) -> str:
    return re.sub(r"[\s._\-·|:：（）()【】\[\]，,。]", "", text).lower()


def score(stem: str, ep: dict) -> float:
    s = 0.0
    p, name = _period(stem), ep.get("name") or ""
    if p is not None:
        tp = _period(name)
        if tp == p:
            s += 6
        elif tp is not None:
            s -= 2
    v1, v2 = _variants(stem), _variants(name)
    if v1 & v2:
        s += 4
    elif v1 and v2:
        s -= 3
    elif v2 and not v1:
        s -= 4          # TMDb 这条是「沉浸版/加更版」，本地不是 → 多半不是同一集
    elif v1 and not v2:
        s -= 2
    d1, d2 = _date(stem), ep.get("air_date") or ""
    if d1 and d2:
        s += 5 if d1 == d2 else -1
    s += difflib.SequenceMatcher(None, _norm(stem), _norm(name)).ratio() * 3
    if ep.get("season") == 0 and v1:
        s += 2
    return s


def match(local_names: list[str], eps: list[dict], min_score: float = 6.0) -> dict[str, dict]:
    """返回 {原文件名: {season, episode, score, name}}，一对一贪心。"""
    # 第一轮：变体词 + 期号 + 上/下 完全一致的，直接认
    used_names, used_eps, out = set(), set(), {}
    by_key: dict = {}
    for i, ep in enumerate(eps):
        k = _key(ep.get("name") or "")
        if k:
            by_key.setdefault(k, []).append(i)
    for ln in local_names:
        k = _key(naming.split_ext(ln)[0])
        if not k or k not in by_key:
            continue
        cand = [i for i in by_key[k] if i not in used_eps]
        if len(cand) == 1:
            i = cand[0]
            used_names.add(ln)
            used_eps.add(i)
            out[ln] = {"season": eps[i]["season"], "episode": eps[i]["episode"],
                       "score": 99.0, "name": eps[i].get("name", "")}

    pairs = []
    for ln in local_names:
        if ln in used_names:
            continue
        stem = naming.split_ext(ln)[0]
        for i, ep in enumerate(eps):
            if i in used_eps:
                continue
            pairs.append((score(stem, ep), ln, i))
    pairs.sort(key=lambda x: x[0], reverse=True)

    for sc, ln, i in pairs:
        if sc < min_score or ln in used_names or i in used_eps:
            continue
        used_names.add(ln)
        used_eps.add(i)
        out[ln] = {"season": eps[i]["season"], "episode": eps[i]["episode"],
                   "score": round(sc, 1), "name": eps[i].get("name", "")}
    return out


def rename_plan(local_names: list[str], mapping: dict[str, dict], title: str) -> list[dict]:
    """生成改名计划（只返回名字会变的）。"""
    out = []
    for name in local_names:
        m = mapping.get(name)
        if not m:
            continue
        stem, ext = naming.split_ext(name)
        label = naming.episode_label(stem, title)
        tail = f" - {label}" if label else ""
        new = f"{title} - S{m['season']:02d}E{m['episode']:02d}{tail}{ext}"
        if new != name:
            out.append({"orig": name, "new": new, "season": m["season"], "episode": m["episode"],
                        "score": m["score"], "tmdb": m["name"]})
    return out
