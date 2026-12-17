"""公开机器人模式：只搜资源、回链接，不碰任何人的网盘。"""
from __future__ import annotations

import re

from . import config, pansou

TYPE_ORDER = ["quark", "baidu", "aliyun", "uc", "xunlei", "115", "pikpak", "tianyi",
              "mobile", "123", "guangya", "others"]

# 不展示的类型：磁力/电驴这类 P2P 链接，公开版只回网盘链接
HIDDEN_TYPES = {"magnet", "ed2k"}

HELP = """直接发片名，我给你搜资源链接（夸克/百度/阿里/迅雷/UC/115…都支持）。

- 发「片名」搜资源
- 发「更多」看同一批的下一段
- 发「更多 夸克」只看夸克的下一段

只返回链接，不替你转存。"""


def _md_safe(text: str) -> str:
    return (text or "").replace("[", "（").replace("]", "）")


def _short(text: str, n: int = 42) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text if len(text) <= n else text[: n - 1] + "…"


def _norm_title(text: str) -> str:
    """去重用的归一化：去掉表情、标点、空格。"""
    return re.sub(r"[\W_]+", "", (text or "")).lower()


def _link(item: dict) -> str:
    url = item["url"]
    pwd = item.get("password") or ""
    if pwd and "pwd=" not in url and "password" not in url:
        url = f"{url}?pwd={pwd}" if "?" not in url else f"{url}&pwd={pwd}"
    return url


def _visible(grouped: dict[str, list[dict]]) -> dict[str, list[dict]]:
    return {k: v for k, v in grouped.items() if k not in HIDDEN_TYPES and v}


def _dedupe(items: list[dict]) -> list[dict]:
    """同一个资源常被多个频道转发，按标题（前 20 字）去重，保留最先出现的。"""
    seen: set[str] = set()
    out = []
    for it in items:
        key = _norm_title(it.get("title"))[:20]
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        out.append(it)
    return out


def _order(grouped: dict[str, list[dict]]) -> list[str]:
    return sorted(grouped, key=lambda t: (-len(grouped[t]),
                                          TYPE_ORDER.index(t) if t in TYPE_ORDER else 99))


def build_batch(keyword: str, grouped: dict[str, list[dict]],
                skip: set[str] | None = None, only_type: str | None = None
                ) -> tuple[list[str], list[str]]:
    """生成一批消息，返回 (消息列表, 本批发出的链接列表)。"""
    skip = skip or set()
    grouped = _visible(grouped)
    if only_type:
        grouped = {k: v for k, v in grouped.items() if k == only_type}

    pools: dict[str, list[dict]] = {}
    stats: dict[str, tuple[int, int]] = {}
    for t, items in grouped.items():
        items = [it for it in items if _link(it) not in skip]
        uniq = _dedupe(items)
        pools[t] = uniq
        stats[t] = (len(items), len(uniq))

    if not any(pools.values()):
        return ([f"「{keyword}」没有更多了。" if skip else
                 f"「{keyword}」没搜到资源，换个片名或稍后再试。"], [])

    order = [t for t in _order(pools) if pools[t]]
    if config.PUBLIC_MAX_TYPES > 0:
        order = order[: config.PUBLIC_MAX_TYPES]
    total = sum(stats[t][0] for t in order)
    head = "、".join(f"{pansou.TYPE_LABEL.get(t, t)} {stats[t][0]}" for t in order)

    sent_urls: list[str] = []
    blocks: list[str] = []
    shown = 0
    for t in order:
        raw_n, uniq_n = stats[t]
        items = pools[t] if config.PUBLIC_MAX_PER_TYPE <= 0 else pools[t][: config.PUBLIC_MAX_PER_TYPE]
        if not items:
            continue
        if not items:
            continue
        lines = [f"【{pansou.TYPE_LABEL.get(t, t)}】共 {raw_n} 条"
                 + (f"，去重后 {uniq_n} 条" if uniq_n != raw_n else "")
                 + f"，这里显示 {len(items)} 条"]
        for it in items:
            lines.append(f"· {_short(it['title'], 36) or '(无标题)'}")
            lines.append(f"  {_link(it)}")
            sent_urls.append(_link(it))
            shown += 1
        blocks.append("\n".join(lines))
        if config.PUBLIC_MAX_TOTAL > 0 and shown >= config.PUBLIC_MAX_TOTAL:
            break

    msgs = [f"「{keyword}」找到 {total} 条：{head}"]
    limit = config.PUBLIC_CHUNK_CHARS
    cur = ""
    for b in blocks:
        if cur and len(cur) + len(b) + 2 > limit:
            msgs.append(cur)
            cur = b
        else:
            cur = f"{cur}\n\n{b}" if cur else b
    if cur:
        msgs.append(cur)
    if skip:
        msgs[0] = msgs[0].replace("找到", "还有")
    else:
        msgs[0] += "\n回复「更多」看下一段，" + "「更多 夸克」只看某个网盘"
    return msgs, sent_urls


def format_results(keyword: str, grouped: dict[str, list[dict]]) -> str:
    msgs, _ = build_batch(keyword, grouped)
    return "\n\n".join(msgs)


def build_card(keyword: str, grouped: dict[str, list[dict]], skip: set[str] | None = None) -> dict:
    """完整结果渲染成一张卡片（不限制每类条数时用）。"""
    skip = skip or set()
    grouped = _visible(grouped)
    if skip:
        grouped = {k: [it for it in v if _link(it) not in skip] for k, v in grouped.items()}
        grouped = {k: v for k, v in grouped.items() if v}
    if not grouped:
        return {
            "config": {"wide_screen_mode": True},
            "header": {"template": "grey",
                       "title": {"tag": "plain_text", "content": f"「{keyword}」没有更多了"}},
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": "换个片名再搜搜。"}}],
        }

    order = _order(grouped)
    elements = []
    total_raw = sum(len(v) for v in grouped.values())
    total_uniq = 0
    shown = 0
    used_types = 0
    for t in order:
        if config.PUBLIC_MAX_TYPES > 0 and used_types >= config.PUBLIC_MAX_TYPES:
            break
        if config.PUBLIC_MAX_TOTAL > 0 and shown >= config.PUBLIC_MAX_TOTAL:
            break
        uniq = _dedupe(grouped[t])
        cap = len(uniq) if config.PUBLIC_MAX_PER_TYPE <= 0 else config.PUBLIC_MAX_PER_TYPE
        items = uniq[:cap]
        if not items:
            continue
        lines = []
        for it in items:
            title = _md_safe(_short(it["title"], 40)) or "(无标题)"
            lines.append(f"· [{title}]({_link(it)})")
            shown += 1
        total_uniq += len(uniq)
        head = (f"**{pansou.TYPE_LABEL.get(t, t)}**（共 {len(grouped[t])} 条"
                + (f"，去重后 {len(uniq)} 条" if len(uniq) != len(grouped[t]) else "") + "）")
        elements.append({"tag": "div", "text": {"tag": "lark_md",
                                                "content": head + "\n" + "\n".join(lines)}})
        elements.append({"tag": "hr"})
        used_types += 1

    head = "、".join(f"{pansou.TYPE_LABEL.get(t, t)} {len(grouped[t])}" for t in order[:used_types])
    elements.append({"tag": "note", "elements": [
        {"tag": "plain_text", "content": f"共 {total_raw} 条（去重后 {total_uniq} 条），显示 {shown} 条 · {head}"}]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue",
                   "title": {"tag": "plain_text", "content": f"「{keyword}」找到 {total_raw} 条资源"}},
        "elements": elements,
    }


def build_card_v2(keyword: str, grouped: dict[str, list[dict]], skip: set[str] | None = None) -> dict:
    """卡片 2.0：每个网盘一个「折叠面板」，默认收起，点开看完整列表。"""
    skip = skip or set()
    grouped = _visible(grouped)
    if skip:
        grouped = {k: [it for it in v if _link(it) not in skip] for k, v in grouped.items()}
        grouped = {k: v for k, v in grouped.items() if v}
    if not grouped:
        return {
            "schema": "2.0",
            "header": {"template": "grey", "title": {"tag": "plain_text",
                                                     "content": f"「{keyword}」没有更多了"}},
            "body": {"elements": [{"tag": "markdown", "content": "换个片名再搜搜。"}]},
        }

    order = _order(grouped)
    if config.PUBLIC_MAX_TYPES > 0:
        order = order[: config.PUBLIC_MAX_TYPES]

    panels = []
    total_raw = 0
    total_uniq = 0
    shown = 0
    for t in order:
        if config.PUBLIC_MAX_TOTAL > 0 and shown >= config.PUBLIC_MAX_TOTAL:
            break
        uniq = _dedupe(grouped[t])
        cap = len(uniq) if config.PUBLIC_MAX_PER_TYPE <= 0 else config.PUBLIC_MAX_PER_TYPE
        items = uniq[:cap]
        if not items:
            continue
        total_raw += len(grouped[t])
        total_uniq += len(uniq)
        body = "\n".join(f"· [{_md_safe(_short(it['title'], 40)) or '(无标题)'}]({_link(it)})"
                         for it in items)
        shown += len(items)
        label = pansou.TYPE_LABEL.get(t, t)
        head = f"**{label}** {len(items)} 条"
        if len(uniq) != len(grouped[t]):
            head += f"（共 {len(grouped[t])} 条，去重后 {len(uniq)} 条）"
        panels.append({
            "tag": "collapsible_panel",
            "expanded": False,
            "header": {"title": {"tag": "markdown", "content": head},
                       "vertical_align": "center"},
            "border": {"color": "grey", "corner_radius": "5px"},
            "elements": [{"tag": "markdown", "content": body}],
        })

    if config.PUBLIC_MAX_TOTAL > 0 and total_raw > shown:
        panels.append({"tag": "markdown",
                       "content": f"<font color='grey'>只显示前 {shown} 条，回复「更多」继续</font>"})

    return {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {"template": "blue",
                   "title": {"tag": "plain_text", "content": f"「{keyword}」找到 {total_raw} 条资源"}},
        "body": {"elements": panels},
    }
