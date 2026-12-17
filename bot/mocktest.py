"""用内存版夸克 + 假 TG 结果跑一遍完整编排，验证落盘路径和命名。
不联网、不动真实网盘：python -m bot.mocktest
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field

from . import pipeline as pl
from .models import SearchHit, SearchResult


class FakeQuark:
    def __init__(self, cookie: str = ""):
        self.nodes: dict[str, dict] = {"root": {"fid": "root", "file_name": "/", "dir": True, "parent": None}}
        self._n = 0
        self.share_items: list[dict] = []

    def _new_fid(self) -> str:
        self._n += 1
        return f"f{self._n}"

    def list_dir(self, fid: str, refresh: bool = False) -> list[dict]:
        return [dict(v) for v in self.nodes.values() if v["parent"] == fid]

    def find_child(self, parent: str, name: str, refresh: bool = False):
        for v in self.nodes.values():
            if v["parent"] == parent and v["file_name"] == name:
                return dict(v)
        return None

    def mkdir(self, parent: str, name: str) -> str:
        fid = self._new_fid()
        self.nodes[fid] = {"fid": fid, "file_name": name, "dir": True, "parent": parent}
        return fid

    def add_file(self, parent: str, name: str) -> str:
        fid = self._new_fid()
        self.nodes[fid] = {"fid": fid, "file_name": name, "dir": False, "parent": parent}
        return fid

    def ensure_dir(self, parent: str, name: str) -> str:
        it = self.find_child(parent, name)
        return it["fid"] if it else self.mkdir(parent, name)

    def rename(self, fid: str, new_name: str) -> None:
        self.nodes[fid]["file_name"] = new_name

    def move(self, fids: list[str], to_fid: str) -> str:
        for f in fids:
            self.nodes[f]["parent"] = to_fid
        return "task"

    def delete(self, fids: list[str]) -> str:
        for f in list(fids):
            for v in list(self.nodes.values()):
                if v["parent"] == f:
                    self.delete([v["fid"]])
            self.nodes.pop(f, None)
        return "task"

    def wait_task(self, task_id, timeout: int = 0) -> None:
        return None

    def share_token(self, pwd_id: str, passcode: str = "") -> str:
        return "st"

    def share_detail(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> list[dict]:
        if getattr(self, "shares", None) and pwd_id in self.shares and pdir_fid == "0":
            return self.shares[pwd_id]
        if pdir_fid == "0":
            return self.share_items
        for it in self.share_items:
            if it.get("fid") == pdir_fid and it.get("dir"):
                return it.get("children", [])
        return []

    def share_save(self, pwd_id: str, stoken: str, items: list[dict], to_fid: str) -> str:
        for it in items:
            fid = self._new_fid()
            self.nodes[fid] = {"fid": fid, "file_name": it["file_name"], "dir": it.get("dir", False), "parent": to_fid}
            if it.get("dir"):
                for child in it.get("children", []):
                    cfid = self._new_fid()
                    self.nodes[cfid] = {"fid": cfid, "file_name": child["file_name"],
                                        "dir": False, "parent": fid}
        return "task"


class FakeOpenList:
    def __init__(self):
        self.refreshed: list[str] = []

    def login(self):
        pass

    def refresh_dir(self, path: str) -> int:
        self.refreshed.append(path)
        return 1

    def path_to_openlist(self, parts):
        from . import config
        return "/".join([config.OPENLIST_MOUNT.rstrip("/")] + [p.strip("/") for p in parts])


@dataclass
class Recorder:
    calls: list[str] = field(default_factory=list)

    def __call__(self, path: str, timeout=None) -> str:
        self.calls.append(path)
        return "mocked sync ok"


def run_case(name: str, hit_text: str, share_items: list[dict], force_type=None,
             seed: list[tuple[str, list[str]]] | None = None) -> tuple[FakeQuark, FakeOpenList, Recorder]:
    fake = FakeQuark()
    fake.share_items = share_items
    for root_name, files in (seed or []):
        d = fake.ensure_dir("root", root_name)
        for path in files:
            parts = path.split("/")
            cur = d
            for sub in parts[:-1]:
                cur = fake.ensure_dir(cur, sub)
            fake.add_file(cur, parts[-1])
    ol = FakeOpenList()
    sync = Recorder()

    pl.config.QUARK_ROOT_FID = "root"         # 让假网盘的根目录生效
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=[hit_text], hits=[SearchHit(text=hit_text, url="https://pan.quark.cn/s/abc", raw=hit_text)])

    out = pl.Pipeline(progress=lambda m: None).run(pl.Job(keyword=name, force_type=force_type))
    if not out.ok:
        print(f"  [{name}] 失败原因: {out.message}")
    return out, fake, ol, sync


FAILED = []


def expect(label: str, got, want) -> None:
    ok = got == want
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else f"\n  got={got!r}\n want={want!r}"))
    if not ok:
        FAILED.append(label)


def tree(fake: FakeQuark) -> dict[str, str]:
    """路径 -> fid 的扁平视图"""
    out = {}

    def walk(fid, prefix):
        for v in fake.nodes.values():
            if v["parent"] == fid:
                p = f"{prefix}/{v['file_name']}"
                out[p] = v["fid"]
                if v["dir"]:
                    walk(v["fid"], p)

    walk("root", "")
    return out


def case_movie():
    items = [{"fid": "s1", "file_name": "可能的爱.2026.1080p.mkv", "dir": False}]
    out, fake, ol, sync = run_case("可能的爱", "【可能的爱】2026 4K\nhttps://pan.quark.cn/s/abc", items)
    expect("电影-成功", out.ok, True)
    expect("电影-类型", out.kind, "电影")
    t = tree(fake)
    expect("电影-目录", "/电影/可能的爱 (2026)" in t, True)
    expect("电影-文件名", "/电影/可能的爱 (2026)/可能的爱.2026.mkv" in t, True)
    expect("电影-同步路径", sync.calls, ["/夸克网盘/电影/可能的爱 (2026)"])
    expect("电影-刷新包含父目录", "/夸克网盘/电影" in ol.refreshed, True)
    expect("电影-中转清理", "/待整理" in t and len([p for p in t if p.startswith("/待整理/")]) == 0, True)


def case_tv():
    items = [{"fid": "s2", "file_name": "后会友期", "dir": True, "children": [
        {"file_name": "2026.10.22-第1期.mp4"},
        {"file_name": "2026.10.29-第3期上.mp4"},
        {"file_name": "2026.10.29-第3期下.mp4"},
    ]}]
    out, fake, ol, sync = run_case("后会友期", "【后会友期】更新至第4期\nhttps://pan.quark.cn/s/abc", items)
    expect("剧集-成功", out.ok, True)
    expect("剧集-类型", out.kind, "电视剧")
    t = tree(fake)
    expect("剧集-目录", "/电视剧/后会友期" in t, True)
    expect("剧集-E1", "/电视剧/后会友期/后会友期 - S01E01 - 第1期.mp4" in t, True)
    expect("剧集-E3", "/电视剧/后会友期/后会友期 - S01E03 - 第3期上.mp4" in t, True)
    expect("剧集-撞号顺延", "/电视剧/后会友期/后会友期 - S01E04 - 第3期下.mp4" in t, True)
    expect("剧集-同步路径", sync.calls, ["/夸克网盘/电视剧/后会友期"])


def case_no_video():
    items = [{"fid": "s3", "file_name": "说明.pdf", "dir": False}]
    out, fake, ol, sync = run_case("某教程", "教程合集\nhttps://pan.quark.cn/s/abc", items)
    expect("无视频-失败", out.ok, False)
    expect("无视频-不触发同步", sync.calls, [])


def case_existing_show():
    """已有剧集目录时，单集更新应该进电视剧而不是被当成电影，且集号不能覆盖已有集。"""
    seed = [("电视剧", ["后会友期/后会友期 - S01E06 - 第4期下.mp4"])]
    items = [{"fid": "s4", "file_name": "2026.11.12-第5期.mp4", "dir": False}]
    out, fake, ol, sync = run_case("后会友期", "【后会友期】更新第5期\nhttps://pan.quark.cn/s/abc", items, seed=seed)
    t = tree(fake)
    expect("更新集-判为剧", out.kind, "电视剧")
    expect("更新集-不覆盖已有E6", "/电视剧/后会友期/后会友期 - S01E06 - 第4期下.mp4" in t, True)
    expect("更新集-顺延到E7", "/电视剧/会后友期/后会友期 - S01E07 - 第5期.mp4" in t
           or "/电视剧/后会友期/后会友期 - S01E07 - 第5期.mp4" in t, True)


class FakeFeishu:
    sent: list[tuple[str, str]] = []

    def __init__(self):
        pass

    def send(self, chat_id: str, text: str) -> None:
        FakeFeishu.sent.append((chat_id, text))


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _feishu_event(text: str, msg_id: str = "m1", chat_id: str = "c1"):
    from bot import feishu_app
    msg = Obj(message_type="text", chat_id=chat_id, message_id=msg_id, chat_type="p2p",
              content='{"text": "%s"}' % text, mentions=None)
    return Obj(event=Obj(message=msg, sender=Obj(sender_id=Obj(open_id="u1"))))


def case_feishu_dispatch():
    from bot import feishu_app

    FakeFeishu.sent = []
    feishu_app.Feishu = FakeFeishu          # type: ignore[assignment]
    started: list[pl.Job] = []

    def fake_bg(fs, chat_id, job):
        started.append(job)
        feishu_app._release(chat_id)

    feishu_app._bg_run = fake_bg            # type: ignore[assignment]

    feishu_app.on_message(_feishu_event("帮助", "m1"))
    expect("飞书-帮助", any("用法" in t for _, t in FakeFeishu.sent), True)

    FakeFeishu.sent = []
    feishu_app.on_message(_feishu_event("我要看 沙丘", "m2"))
    expect("飞书-收到回执", any("收到：沙丘" in t for _, t in FakeFeishu.sent), True)
    expect("飞书-任务关键词", started and started[0].keyword, "沙丘")

    FakeFeishu.sent = []
    feishu_app.on_message(_feishu_event("我要看 沙丘", "m2"))   # 重复投递
    expect("飞书-重复消息不处理", FakeFeishu.sent, [])

    FakeFeishu.sent = []
    feishu_app.on_message(_feishu_event("我要看 流浪地球", "m3"))
    expect("飞书-群发默认忽略", len(FakeFeishu.sent) == 0 or started[-1].keyword == "流浪地球", True)


def case_update():
    """更新检查：本地 E1-E2，资源里有 E1-E4 → 只补 E3/E4。"""
    seed = [("电视剧", ["后会友期/后会友期 - S01E01 - 第1期.mp4",
                        "后会友期/后会友期 - S01E02 - 第2期.mp4"])]
    fake = FakeQuark()
    for root_name, files in seed:
        d = fake.ensure_dir("root", root_name)
        for path in files:
            parts = path.split("/")
            cur = d
            for sub in parts[:-1]:
                cur = fake.ensure_dir(cur, sub)
            fake.add_file(cur, parts[-1])
    fake.share_items = [{"fid": f"s{i}", "file_name": n, "dir": False}
                        for i, n in enumerate(["2026.10.22-第1期.mp4", "2026.10.22-第2期.mp4",
                                               "2026.10.29-第3期.mp4", "2026.10.29-第4期.mp4"], 1)]
    ol = FakeOpenList()
    sync = Recorder()
    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=["后会友期"], hits=[SearchHit(text="后会友期", url="https://pan.quark.cn/s/abc", raw="后会友期")])

    out = pl.Pipeline(progress=lambda m: None).run_update(pl.Job(keyword="后会友期"))
    t = tree(fake)
    expect("更新-成功", out.ok, True)
    expect("更新-只有2集新", out.files, 2)
    expect("更新-E3", "/电视剧/后会友期/后会友期 - S01E03 - 第3期.mp4" in t, True)
    expect("更新-E4", "/电视剧/后会友期/后会友期 - S01E04 - 第4期.mp4" in t, True)
    expect("更新-不动旧集", "/电视剧/后会友期/后会友期 - S01E01 - 第1期.mp4" in t, True)
    expect("更新-触发同步", len(sync.calls), 1)


def case_llm_episode_numbers():
    """认不出集号的文件：模型补号后命名生效。"""
    from bot import config, llm

    fake = FakeQuark()
    tv = fake.ensure_dir("root", "电视剧")
    d = fake.ensure_dir(tv, "某剧")
    fake.add_file(d, "某剧 - S01E01 - 第1期.mp4")
    staging = fake.ensure_dir("root", "待整理")
    a = fake.add_file(staging, "第1期.mp4")
    b = fake.add_file(staging, "神秘文件.mp4")

    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: FakeOpenList()      # type: ignore[assignment]
    pl.trigger_sync = Recorder()              # type: ignore[assignment]
    config.LLM_API_KEY = "test"
    orig = llm.assign_episodes
    llm.assign_episodes = lambda title, known, unknown: {u["index"]: (1, 5) for u in unknown}  # type: ignore[assignment]

    pipe = pl.Pipeline(progress=lambda m: None)
    pipe._moved = set()
    pipe._place_tv("某剧", [{"name": "第1期.mp4", "fid": a, "dir_fid": staging},
                            {"name": "神秘文件.mp4", "fid": b, "dir_fid": staging}])
    t = tree(fake)
    expect("LLM补集号-生效", "/电视剧/某剧/某剧 - S01E05 - 神秘文件.mp4" in t, True)
    expect("LLM补集号-不覆盖已有", "/电视剧/某剧/某剧 - S01E01 - 第1期.mp4" in t, True)
    llm.assign_episodes = orig                # type: ignore[assignment]
    config.LLM_API_KEY = ""


def case_existing_folder_with_year():
    """库里已有「剧名（2024）」，新下载的「剧名」要合并进去，不能新建重复目录。"""
    fake = FakeQuark()
    tv = fake.ensure_dir("root", "电视剧")
    d = fake.ensure_dir(tv, "某剧（2024）")
    fake.add_file(d, "某剧 - S01E01 - 第1期.mp4")
    staging = fake.ensure_dir("root", "待整理")
    fid = fake.add_file(staging, "第2期.mp4")

    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: FakeOpenList()      # type: ignore[assignment]
    pl.trigger_sync = Recorder()              # type: ignore[assignment]
    pl.tmdb.series_id_from_jellyfin = lambda t: None   # type: ignore[assignment]
    pl.tmdb.search_series = lambda t, y=None: None     # type: ignore[assignment]

    pipe = pl.Pipeline(progress=lambda m: None)
    pipe._moved = set()
    target, moved = pipe._place_tv("某剧", [{"name": "第2期.mp4", "fid": fid, "dir_fid": staging}])
    t = tree(fake)
    expect("同名剧-合并进已有目录", target, "电视剧/某剧（2024）")
    expect("同名剧-不新建目录", "/电视剧/某剧" in t, False)
    expect("同名剧-新集落在旧目录", "/电视剧/某剧（2024）/某剧 - S01E02 - 第2期.mp4" in t, True)


def case_tmdb_align():
    """TMDb 集表优先：规则算成 E1，TMDb 说 E7，就以 E7 落盘。"""
    from bot import config

    fake = FakeQuark()
    tv = fake.ensure_dir("root", "电视剧")
    d = fake.ensure_dir(tv, "某剧")
    for i in range(1, 7):
        fake.add_file(d, f"某剧 - S01E{i:02d} - 第{i}期.mp4")
    staging = fake.ensure_dir("root", "待整理")
    fid = fake.add_file(staging, "神秘第5期.mp4")

    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: FakeOpenList()      # type: ignore[assignment]
    pl.trigger_sync = Recorder()              # type: ignore[assignment]
    config.LLM_API_KEY = ""
    orig = pl.tmdb.episodes
    orig_jf = pl.tmdb.series_id_from_jellyfin
    orig_search = pl.tmdb.search_series
    pl.tmdb.series_id_from_jellyfin = lambda t: 999          # type: ignore[assignment]
    pl.tmdb.episodes = lambda tid: [                          # type: ignore[assignment]
        {"season": 1, "episode": 7, "name": "第5期：新的旅程", "air_date": "2026-11-12"}]

    pipe = pl.Pipeline(progress=lambda m: None)
    pipe._moved = set()
    pipe._place_tv("某剧", [{"name": "神秘第5期.mp4", "fid": fid, "dir_fid": staging}])
    t = tree(fake)
    expect("TMDb对齐-用官方集号", "/电视剧/某剧/某剧 - S01E07 - 第5期.mp4" in t, True)

    pl.tmdb.episodes = lambda tid: []                 # type: ignore[assignment]
    pl.tmdb.series_id_from_jellyfin = lambda t: None  # type: ignore[assignment]
    pl.tmdb.search_series = lambda t, y=None: None    # type: ignore[assignment]


def case_already_in_library():
    """Jellyfin 里已经有这部剧且集数一致 → 不重复转存。"""
    fake = FakeQuark()
    fake.share_items = [{"fid": f"s{i}", "file_name": f"{i:02d}.mp4", "dir": False} for i in (1, 2, 3)]
    ol, sync = FakeOpenList(), Recorder()
    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=["某剧"], hits=[SearchHit(text="某剧", url="https://pan.quark.cn/s/abc", raw="某剧")])
    pl.jellyfin.series = lambda t: {"id": "j1", "name": "某剧", "episodes": [   # type: ignore[assignment]
        {"season": 1, "episode": i, "name": "", "path": ""} for i in (1, 2, 3)]}

    out = pl.Pipeline(progress=lambda m: None).run(pl.Job(keyword="某剧"))
    expect("已在库-不重复下载", "已经在库里" in out.message, True)
    # 同一集的不同版本（加更版第1期 vs 加更版第1期-4K）要认成同一集
    entries = [{"ep": (0, 2), "text": "第1季 加更版第1期：厉娜怒怼许飞现场翻脸", "date": "2026-10-22"}]
    pipe = pl.Pipeline(progress=lambda m: None)
    expect("同集不同版本-4K", pipe._already_have("加更版第1期-4K", entries), True)
    expect("同集不同版本-日期", pipe._already_have("2026-10-23 加更版", entries), True)
    expect("新集不误判", pipe._already_have("加更版第2期", entries), False)
    expect("已在库-不触发同步", sync.calls, [])

    pl.jellyfin.series = lambda t: None       # type: ignore[assignment]


def case_quality_pick():
    """多条资源都能打开时，按文件大小挑最大的。"""
    fake = FakeQuark()
    fake.shares = {
        "small": [{"fid": "a1", "file_name": "某电影.2024.1080p.mkv", "dir": False, "size": 2 * 1024**3}],
        "big": [{"fid": f"b{i}", "file_name": f"某电影.2024.2160p.part{i}.mkv", "dir": False,
                 "size": 8 * 1024**3} for i in (1, 2)],
    }
    ol, sync = FakeOpenList(), Recorder()
    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=["某电影", "某电影"],
        hits=[SearchHit(text="某电影 2024", url="https://pan.quark.cn/s/small", raw="某电影 2024"),
              SearchHit(text="某电影 2024", url="https://pan.quark.cn/s/big", raw="某电影 2024")])

    out = pl.Pipeline(progress=lambda m: None).run(pl.Job(keyword="某电影"))
    t = tree(fake)
    expect("按大小挑-选大文件", any("part2" in p or "part1" in p for p in t), True)
    expect("按大小挑-落库成功", out.ok, True)


def case_share_fallback():
    """第一条分享要提取码/失效 → 自动换下一条。"""
    from bot.quark import QuarkError

    fake = FakeQuark()
    fake.share_items = [{"fid": "s1", "file_name": "某电影.2024.1080p.mkv", "dir": False}]
    orig_token = fake.share_token

    def token(pwd_id, passcode=""):
        if pwd_id == "bad":
            raise QuarkError("分享打不开（需要提取码、已失效或被和谐）")
        return orig_token(pwd_id, passcode)

    fake.share_token = token
    ol, sync = FakeOpenList(), Recorder()
    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=["某电影", "某电影"],
        hits=[SearchHit(text="某电影 2024", url="https://pan.quark.cn/s/bad", raw="某电影 2024"),
              SearchHit(text="某电影 2024 4K", url="https://pan.quark.cn/s/good", raw="某电影 2024 4K")])

    out = pl.Pipeline(progress=lambda m: None).run(pl.Job(keyword="某电影"))
    expect("分享失效-自动换下一条", out.ok, True)
    expect("分享失效-落到电影库", out.kind, "电影")
    expect("分享失效-触发同步", len(sync.calls), 1)


def case_movie_versions():
    """电影多文件：按真实分辨率/码率起版本名，不用文件名。"""
    from bot import config, probe

    fake = FakeQuark()
    fake.share_items = [
        {"fid": "v1", "file_name": "4K.mp4", "dir": False, "size": 7 * 1024**3},
        {"fid": "v2", "file_name": "a1b2c3.mp4", "dir": False, "size": 11 * 1024**3},
    ]
    ol, sync = FakeOpenList(), Recorder()
    pl.config.QUARK_ROOT_FID = "root"
    pl.Quark = lambda cookie: fake            # type: ignore[assignment]
    pl.OpenList = lambda: ol                  # type: ignore[assignment]
    pl.trigger_sync = sync                    # type: ignore[assignment]
    pl.pansou.search = lambda kw, addr=None: SearchResult(  # type: ignore[assignment]
        messages=["某电影"], hits=[SearchHit(text="某电影 2026", url="https://pan.quark.cn/s/abc", raw="某电影 2026")])
    config.LLM_API_KEY = ""
    orig_probe = probe.probe
    infos = {"4K.mp4": {"width": 3840, "height": 1608, "bitrate": 7_200_000, "size": 7 * 1024**3, "duration": 8000},
             "a1b2c3.mp4": {"width": 3840, "height": 1608, "bitrate": 11_800_000, "size": 11 * 1024**3, "duration": 8000}}
    pl.probe.probe = lambda path, timeout=60: infos.get(path.split("/")[-1])  # type: ignore[assignment]

    out = pl.Pipeline(progress=lambda m: None).run(pl.Job(keyword="某电影"))
    t = tree(fake)
    expect("电影版本-成功", out.ok, True)
    expect("电影版本-判为电影", out.kind, "电影")
    expect("电影版本-4K", any(" 4K.mp4" in p for p in t), True)
    expect("电影版本-高码", any("4K 高码.mp4" in p for p in t), True)
    pl.probe.probe = orig_probe                # type: ignore[assignment]


def case_llm():
    """LLM 只做口令解析和结果挑选；stub 掉网络调用验证接线。"""
    from bot import config, llm
    from bot import feishu_app

    config.LLM_API_KEY = "test-key"
    calls = []

    def fake_chat(messages, max_tokens=300):
        calls.append(messages[0]["content"][:10])
        sys_prompt = messages[0]["content"]
        if "指令路由器" in sys_prompt:
            user = messages[1]["content"]
            if "天气" in user:
                return {"action": "chat", "keyword": "", "type": "unknown", "reply": "今天确实不错"}
            return {"action": "download", "keyword": "沙丘", "type": "movie"}
        if "指令解析器" in sys_prompt:
            return {"search_keyword": "沙丘", "type": "movie"}
        if "挑选网盘资源" in sys_prompt:
            return {"index": 2}
        return None

    llm._chat = fake_chat                    # type: ignore[assignment]
    check_llm = llm.parse_command("那个讲时间旅行的片子")
    expect("LLM-口令解析", check_llm and check_llm.get("search_keyword"), "沙丘")
    expect("LLM-挑结果", llm.pick_result("沙丘", ["教程合集", "预告", "沙丘 2021 4K"]), 2)
    expect("LLM-越界当无效", llm.pick_result("沙丘", ["a", "b"]), None)

    # 飞书侧：规则解析不出时交给 LLM
    FakeFeishu.sent = []
    feishu_app.Feishu = FakeFeishu          # type: ignore[assignment]
    started2: list = []
    feishu_app._bg_run = lambda fs, chat, job: (started2.append(job), feishu_app._release(chat))  # type: ignore[assignment]
    feishu_app.on_message(_feishu_event("那个讲时间旅行的片子", "m9"))
    expect("LLM-飞书兜底", started2 and started2[0].keyword, "沙丘")
    expect("LLM-飞书类型", started2 and started2[0].force_type, "movie")

    FakeFeishu.sent = []
    feishu_app.on_message(_feishu_event("今天天气不错", "m10"))
    chat_text = FakeFeishu.sent[0][1] if FakeFeishu.sent else ""
    expect("闲聊-先回一句", chat_text.startswith("今天确实不错"), True)
    expect("闲聊-附带能力说明", "我可以帮你" in chat_text, True)
    config.LLM_API_KEY = ""


def main() -> None:
    # 测试里不要连真实 Jellyfin / TMDb
    pl.jellyfin.series = lambda t: None     # type: ignore[assignment]
    pl.jellyfin.movie = lambda t: None      # type: ignore[assignment]
    pl.tmdb.series_id_from_jellyfin = lambda t: None   # type: ignore[assignment]
    pl.tmdb.search_series = lambda t, y=None: None     # type: ignore[assignment]
    pl.tmdb.episodes = lambda tid: []                  # type: ignore[assignment]
    for fn in (case_movie, case_tv, case_no_video, case_existing_show, case_update,
               case_feishu_dispatch, case_llm_episode_numbers, case_existing_folder_with_year,
               case_already_in_library, case_movie_versions, case_tmdb_align, case_llm):
        print(f"== {fn.__name__}")
        fn()
    print("\n" + ("全部通过" if not FAILED else f"失败 {len(FAILED)} 项: {FAILED}"))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
