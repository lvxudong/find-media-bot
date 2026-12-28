"""可选的 DeepSeek 兜底：自然语言口令解析 + 搜索结果消歧。

不配 LLM_API_KEY 时完全不启用，所有逻辑走原来的规则匹配。
"""
from __future__ import annotations

import json
import logging
import urllib.request

from . import config

log = logging.getLogger("llm")


def enabled() -> bool:
    return bool(config.LLM_API_KEY)


def _chat(messages: list[dict], max_tokens: int = 300) -> dict | None:
    body = {
        "model": config.LLM_MODEL,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        f"{config.LLM_BASE_URL.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {config.LLM_API_KEY}"},
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=config.LLM_TIMEOUT) as r:
                d = json.load(r)
            usage = d.get("usage") or {}
            log.info("llm ok tokens=%s+%s", usage.get("prompt_tokens"), usage.get("completion_tokens"))
            return json.loads(d["choices"][0]["message"]["content"])
        except Exception as e:  # noqa: PERF203
            last = e
            log.warning("llm 调用失败(%s/2): %s", attempt + 1, e)
    log.error("llm 放弃：%s", last)
    return None


def parse_command(text: str) -> dict | None:
    """把一句话解析成 {search_keyword, type}；不是点播请求则 search_keyword 为 null。"""
    if not enabled():
        return None
    return _chat([
        {"role": "system", "content":
            "你是影视点播机器人的指令解析器。判断用户这句话是不是「想看某部影视作品」。\n"
            "是的话，从话里抽出去掉修饰后的片名 search_keyword（不要带“我要看/帮我找/下载/资源”这类词）；"
            "类型 type 取 movie（电影）、tv（剧集/综艺/动漫）或 unknown。\n"
            "action 取 update（问“更新了吗/有没有新集”，想检查并补新集）、download（想下载）、"
            "chat（打招呼/问功能/闲聊）。\n"
            "不是点播请求时 search_keyword 返回 null。\n"
            '只输出 JSON：{"search_keyword": "片名或null", "type": "movie|tv|unknown", "action": "download|update|chat"}'},
        {"role": "user", "content": text[:500]},
    ], max_tokens=120)


def route(text: str) -> dict | None:
    """把一句话路由到具体动作：download/update/align/fix_unmatched/backdrop/cleanup/status/help/chat。"""
    if not enabled():
        return None
    return _chat([
        {"role": "system", "content":
            "你是影视媒体机器人的指令路由器。把用户的话归到下面一个动作：\n"
            "download=想下载/观看某部影视；update=问某部剧更新了吗/更新到哪；"
            "align=要求校正、整理、对齐某部剧的集号；"
            "fix_unmatched=要求修复识别不出、匹配不到元数据的条目（例如“修复数据”“修复未匹配”“有的没识别出来”）；"
            "backdrop=要求补背景图；poster=要求修封面/海报（换成大陆版）；"
            "cleanup=要求清理网盘里已删除的条目（例如“清理失效”“我删了但还显示”）；"
            "status=查看运行状态/配置；help=问怎么用；chat=闲聊或其他。\n"
            "keyword 填动作针对的片名，没有就填空字符串；type 填 movie/tv/unknown（仅 download 有意义）；"
            "reply 只有 action=chat 时填一句自然、简短的中文回应（别超过 30 字，别用敬语套话），其它情况留空。\n"
            '只输出 JSON：{"action": "上述之一", "keyword": "片名或空", "type": "movie|tv|unknown", "reply": "一句话"}',
         },
        {"role": "user", "content": text[:500]},
    ], max_tokens=80)


def label_versions(title: str, infos: list[dict]) -> list[str] | None:
    """给同一部电影的多个版本起名（4K / 4K 高码 / 1080P）。"""
    if not enabled() or not infos:
        return None
    lines = []
    for i, m in enumerate(infos):
        gb = (m.get("size") or 0) / 1024 ** 3
        mbps = (m.get("bitrate") or 0) / 1_000_000
        lines.append(f"{i}. {m.get('width')}x{m.get('height')} {mbps:.1f}Mbps {gb:.1f}GB "
                     f"{m.get('duration', 0) // 60}分钟 {m.get('codec', '')}")
    d = _chat([
        {"role": "system", "content":
            "给同一部电影的不同清晰度版本起简短的版本名，用于播放器的多版本切换。\n"
            "按真实分辨率和码率区分：4K、4K 高码、1080P、1080P 高码 这样的格式；\n"
            "同分辨率里码率最高的一份可以标「高码」；不要超过 8 个字，不要带文件大小。\n"
            '只输出 JSON：{"labels": ["版本名", ...]}，顺序和输入一致'},
        {"role": "user", "content": f"电影：{title}\n" + "\n".join(lines)},
    ], max_tokens=200)
    if not isinstance(d, dict):
        return None
    labels = d.get("labels")
    if isinstance(labels, list) and len(labels) == len(infos) and all(isinstance(x, str) for x in labels):
        return [x.strip()[:12] for x in labels]
    return None


def classify_kind(title: str, filenames: list[str]) -> str | None:
    """判断这批文件是一部电影、多集剧集，还是一个「多部电影打包」的合集。"""
    if not enabled() or not filenames:
        return None
    listing = "\n".join(f"- {n[:100]}" for n in filenames[:20])
    d = _chat([
        {"role": "system", "content":
            "你要判断一批网盘文件属于哪种：\n"
            "movie=单部电影；tv=同一部剧/综艺的多集；collection=多部不同电影打包。\n"
            "看文件名里的片名、年份、集数（第N集/期、S01E01、EP03）来判断。\n"
            '只输出 JSON：{"kind": "movie|tv|collection"}'},
        {"role": "user", "content": f"资源标题：{title}\n文件：\n{listing}"},
    ], max_tokens=40)
    if isinstance(d, dict) and d.get("kind") in ("movie", "tv", "collection"):
        return d["kind"]
    return None


def assign_episodes(title: str, known: list[dict], unknown: list[dict]) -> dict[int, tuple[int, int]] | None:
    """文件名里认不出集号时，让模型结合已知集推断。unknown 里带 index。"""
    if not enabled() or not unknown:
        return None
    known_txt = "\n".join(f"- {k['name'][:90]} → S{k['season']:02d}E{k['episode']:02d}" for k in known[:40]) or "（无）"
    unknown_txt = "\n".join(f"{u['index']}. {u['name'][:110]}" for u in unknown[:30])
    d = _chat([
        {"role": "system", "content":
            "你在给一部剧/综艺的文件补集号。已知一批文件的集号，请据此推断其余文件。\n"
            "规律参考：日期顺序、第N期/集、上/下、加更/抢鲜/沉浸等花絮（花絮用 season 0）。\n"
            "集号必须和已知的不重复；实在判断不了就跳过它。\n"
            '只输出 JSON：{"assignments": [{"index": 数字, "season": 0或1, "episode": 数字}]}'},
        {"role": "user", "content": f"剧名：{title}\n已知：\n{known_txt}\n待推断（编号. 文件名）：\n{unknown_txt}"},
    ], max_tokens=400)
    if not isinstance(d, dict):
        return None
    out: dict[int, tuple[int, int]] = {}
    for a in (d.get("assignments") or []):
        try:
            i = int(a["index"]); s_ = int(a["season"]); e = int(a["episode"])
        except (KeyError, TypeError, ValueError):
            continue
        if i in {u["index"] for u in unknown} and 0 <= s_ <= 20 and 0 <= e <= 999:
            out[i] = (s_, e)
    return out or None


def pick_result(keyword: str, titles: list[str]) -> int | None:
    """从搜索结果的标题里挑最合适的一条，返回下标；都不合适返回 -1；失败返回 None。"""
    if not enabled() or not titles:
        return None
    listing = "\n".join(f"{i}. {t[:120]}" for i, t in enumerate(titles))
    d = _chat([
        {"role": "system", "content":
            "你在帮用户挑选网盘资源。用户想要某部影视的「正片/完整季」。\n"
            "规则：优先选标题和片名一致、含清晰度（4K/1080P）的正片；"
            "如果用户明确要「剧场版/系列/合集」，多个影片打包的合集可以选；"
            "排除教程、只有预告/抢先版、明显无关的条目；"
            "实在都不合适返回 -1；分不出时选最靠前的。\n"
            '只输出 JSON：{"index": 数字}，都不合适则 {"index": -1}'},
        {"role": "user", "content": f"用户想要：{keyword}\n候选（编号. 标题）：\n{listing}"},
    ], max_tokens=60)

    if not isinstance(d, dict) or "index" not in d:
        return None
    try:
        idx = int(d["index"])
    except (TypeError, ValueError):
        return None
    if idx < 0 or idx >= len(titles):
        return idx if idx == -1 else None
    return idx
