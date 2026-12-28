"""不依赖任何外部凭证的自检：python -m bot.selftest"""
from __future__ import annotations

import sys
from dataclasses import dataclass

from . import naming
from .feishu_app import _parse
from .quark import parse_share_link

FAILED = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n  got={got!r}\n want={want!r}"))
    if not ok:
        FAILED.append(name)


def test_share_link() -> None:
    check("带密码", parse_share_link("https://pan.quark.cn/s/abc123?pwd=xy9z"), ("abc123", "xy9z"))
    check("无密码", parse_share_link("https://pan.quark.cn/s/abc123"), ("abc123", ""))
    check("提取码", parse_share_link("https://pan.quark.cn/s/abc123 提取码：q1w2"), ("abc123", "q1w2"))


def test_naming() -> None:
    names = ["2026.10.22-第1期.mp4", "2026.10.29-第3期上.mp4", "2026.10.29-第3期下.mp4"]
    plan = naming.plan_tv(names, "后会友期")
    check("第1期->E1", plan[0]["new"], "后会友期 - S01E01 - 第1期.mp4")
    check("第3期上->E3", plan[1]["new"], "后会友期 - S01E03 - 第3期上.mp4")
    check("第3期下撞号顺延->E4", plan[2]["new"], "后会友期 - S01E04 - 第3期下.mp4")

    specials = naming.plan_tv(["2026.10.23-加更版第1期.mp4"], "后会友期")[0]["new"]
    check("花絮进特别篇", specials, "后会友期 - S00E01 - 加更版第1期.mp4")
    guess = naming.plan_tv(["神秘文件.mp4", "2026.10.22 正片.mp4", "20261106 正片.mp4"], "某剧")
    check("认不出集号-标记", [g["guessed"] for g in guess], [True, True, True])
    check("认不出集号-按日期排", [g["orig"] for g in guess][:2],
          ["2026.10.22 正片.mp4", "20261106 正片.mp4"])
    check("纯数字文件名", [naming.parse_episode("01"), naming.parse_episode("23")], [(1, 1), (1, 23)])
    check("中文数字期号", naming.episode_of("沉浸版第二期-4K"), (0, 2))
    check("花絮无集号进S00", naming.plan_tv(["预告.mp4"], "某剧")[0]["new"], "某剧 - S00E01 - 预告.mp4")
    check("SxxExx直出", naming.plan_tv(["Show.S02E07.2160p.mkv"], "Show")[0]["new"],
          "Show - S02E07.mkv")
    check("年份", naming.clean_title("[电影]可能的爱 (2026) 4K HDR.mkv"), ("可能的爱", 2026))
    check("片名", naming.clean_title("后会友期.2026.S01E05.1080p.WEB-DL.mkv"), ("后会友期", 2026))
    check("电影名", naming.movie_name("可能的爱", 2026, ".mkv"), "可能的爱 (2026)/可能的爱.2026.mkv")
    check("搜索关键词清洗", "哈利波特" in naming.search_keyword_candidates("最新出的 哈利波特 剧场版"), True)
    from .pipeline import Pipeline
    check("剧集资源识别-多集", Pipeline._looks_episodic({"names": ["Show.S01E01.mkv", "Show.S01E02.mkv"]}), True)
    check("剧集资源识别-电影", Pipeline._looks_episodic({"names": ["Harry.Potter.2001.mkv"]}), False)


def test_recency() -> None:
    from .pipeline import Pipeline
    from .models import SearchHit
    old = SearchHit(text="", url="https://pan.quark.cn/s/a", raw="【后会友期】更11.06期")
    new = SearchHit(text="", url="https://pan.quark.cn/s/b", raw="【后会友期】更11.13期")
    other = SearchHit(text="", url="https://pan.quark.cn/s/c", raw="后会友期 20261113 抢鲜版")
    check("更新期数排序", Pipeline._recency(new) > Pipeline._recency(old), True)
    check("无日期不误判", Pipeline._recency(SearchHit(text="", url="", raw="后会友期")), (0, 0))
    check("紧凑日期", Pipeline._recency(other)[1] >= 1113, True)


def test_feishu_parse() -> None:
    check("电影指令", _parse("我要看电影 流浪地球"), ("movie", "流浪地球"))
    check("剧指令", _parse("我要看剧 漫长的季节"), ("tv", "漫长的季节"))
    check("自动", _parse("我要看 后会友期"), (None, "后会友期"))
    check("帮助", _parse("帮助"), ("help", None))
    check("@机器人", _parse("@_user_1 我要看 沙丘"), (None, "沙丘"))


def main() -> None:
    for fn in (test_share_link, test_naming, test_feishu_parse, test_recency):
        fn()
    print(f"\n{'全部通过' if not FAILED else '失败 %d 项: %s' % (len(FAILED), FAILED)}")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
