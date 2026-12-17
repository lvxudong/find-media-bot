"""命令行入口，方便不开飞书也能测：
  python -m bot.cli status                # 检查配置
  python -m bot.cli "我要看 某剧"          # 完整流程
  python -m bot.cli ls                    # 看夸克根目录
  python -m bot.cli share <url> --title 某剧 --type tv   # 跳过搜索直接转存
"""
from __future__ import annotations

import argparse
import sys

from . import config


def _status() -> None:
    def mark(v):
        return "OK " if v else "-- "
    print(f"{mark(config.FEISHU_APP_ID)} FEISHU_APP_ID")
    print(f"{mark(config.TMDB_API_KEY)} TMDB_API_KEY")
    print(f"{mark(config.QUARK_COOKIE)} QUARK_COOKIE")
    print(f"{mark(config.QUARK_ROOT_FID)} QUARK_ROOT_FID")
    print(f"PanSou: {config.PANSOU_ADDR}")
    print(f"OpenList: {config.OPENLIST_ADDR}  挂载点: {config.OPENLIST_MOUNT}")
    print(f"strm-hook: {config.STRM_HOOK_ADDR}")
    print(f"DRY_RUN: {config.DRY_RUN}")


def _onboard() -> None:
    """扫码一键创建飞书应用（OAuth Device Flow），成功后自动写回 .env。"""
    import os
    import re as _re
    from pathlib import Path

    import lark_oapi as lark

    from . import config as cfg

    env_path = (Path(config.ENV_FILE) if config.ENV_FILE
                else (Path("/app/.env") if Path("/app/.env").exists() else Path(".env")))
    qr_png = Path(config.DATA_DIR) / "feishu_qr.png"

    def on_qr(info: dict) -> None:
        url = info["url"]
        print(f"\n请用飞书扫码（{info['expire_in']} 秒内有效）：\n")
        try:
            import segno
            qr = segno.make(url, error="m")
            qr.terminal(compact=True)
            qr_png.parent.mkdir(parents=True, exist_ok=True)
            qr.save(str(qr_png), scale=8, border=2)
            print(f"二维码图片已保存：{qr_png}")
        except Exception as e:  # noqa: BLE001
            print(f"(生成二维码失败：{e})")
        print(f"\n或者在飞书里直接打开这个链接：\n{url}\n")

    def on_status(info: dict) -> None:
        print(f"  状态：{info.get('status')}")

    print("正在向飞书申请创建一个机器人应用，请准备手机扫码…")
    res = lark.register_app(
        on_qr_code=on_qr,
        on_status_change=on_status,
        create_only=True,
        source="media-bot",
        app_preset={"name": os.environ.get("ONBOARD_APP_NAME", "媒体助手"),
                    "desc": os.environ.get("ONBOARD_APP_DESC", "发片名搜资源链接")},
        addons={
            "scopes": {"tenant": ["im:message", "im:message:send_as_bot"]},
            "events": {"items": {"tenant": ["im.message.receive_v1"]}},
        },
    )
    app_id, secret = res["client_id"], res["client_secret"]
    print(f"\n拿到凭证：app_id={app_id}")

    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    for key, val in (("FEISHU_APP_ID", app_id), ("FEISHU_APP_SECRET", secret)):
        if _re.search(rf"^{key}=.*$", text, _re.M):
            text = _re.sub(rf"^{key}=.*$", f"{key}={val}", text, flags=_re.M)
        else:
            text += f"\n{key}={val}\n"
    env_path.write_text(text, encoding="utf-8")
    print(f"已写入 {env_path}")
    print("\n下一步：")
    print("  1) 去 open.feishu.cn 打开这个应用 → 事件与回调 → 订阅方式改成「长连接」")
    print("  2) 发布版本（企业内应用需要管理员审核）")
    print("  3) docker compose up -d media-bot")


def _check() -> None:
    """逐项体检：飞书 / TG / 夸克 / OpenList / strm-hook。"""
    import json
    import urllib.request

    def line(name, ok, detail=""):
        print(f"{'✅' if ok else '❌'} {name:10s} {detail}")

    # 飞书
    if config.FEISHU_APP_ID and config.FEISHU_APP_SECRET:
        body = json.dumps({"app_id": config.FEISHU_APP_ID,
                           "app_secret": config.FEISHU_APP_SECRET}).encode()
        req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                d = json.load(r)
            line("飞书", d.get("code") == 0, d.get("msg", ""))
        except Exception as e:
            line("飞书", False, str(e))
    else:
        line("飞书", False, "没填 app_id/app_secret")

    # 夸克
    try:
        from .quark import Quark
        q = Quark(config.QUARK_COOKIE)
        items = q.list_dir(config.QUARK_ROOT_FID)
        line("夸克", True, f"根目录 {len(items)} 项：{', '.join(i['file_name'] for i in items[:5])}")
    except Exception as e:
        line("夸克", False, str(e))

    # OpenList
    try:
        from .openlist import OpenList
        ol = OpenList()
        ol.login()
        n = ol.refresh_dir(config.OPENLIST_MOUNT)
        line("OpenList", True, f"{config.OPENLIST_MOUNT} {n} 项（可强制刷新）")
    except Exception as e:
        line("OpenList", False, str(e))

    # strm-hook
    try:
        with urllib.request.urlopen(f"{config.STRM_HOOK_ADDR}/status", timeout=10) as r:
            st = json.load(r)
        line("strm-hook", True, f"running={st.get('running')}")
    except Exception as e:
        line("strm-hook", False, str(e))


def _ls(fid: str | None) -> None:
    from .quark import Quark
    q = Quark(config.QUARK_COOKIE)
    for it in q.list_dir(fid or config.QUARK_ROOT_FID):
        print(f"{'DIR ' if it.get('dir') else 'FILE'} {it['file_name']}  fid={it['fid']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="*", help="login | status | ls | 或「我要看 XXX」")
    parser.add_argument("--share", help="直接指定夸克分享链接")
    parser.add_argument("--title")
    parser.add_argument("--year", type=int)
    parser.add_argument("--type", choices=["movie", "tv"])
    parser.add_argument("--fid", help="ls 用")
    args = parser.parse_args()

    cmd = " ".join(args.command).strip()

    if cmd == "status":
        _status()
        return
    if cmd.startswith("llm"):
        from . import llm
        if not llm.enabled():
            sys.exit("LLM_API_KEY 没配")
        text = cmd[3:].strip()
        if not text:
            sys.exit("用法：python -m bot.cli llm 我想看那部讲时间旅行的老片")
        print("口令解析：", llm.parse_command(text))
        return
    if cmd in {"onboard", "register"}:
        _onboard()
        return
    if cmd in {"check", "doctor"}:
        _check()
        return
    if cmd.startswith("ls"):
        _ls(args.fid)
        return

    if not config.QUARK_COOKIE:
        sys.exit("缺 QUARK_COOKIE")

    from .pipeline import Job, Pipeline

    def progress(msg: str) -> None:
        print(msg, flush=True)

    pipe = Pipeline(progress=progress)
    if args.share:
        out = pipe.run_share(args.share, args.title, args.year, args.type)
    elif cmd in {"dedupe", "去重"}:
        from bot.pipeline import Pipeline as _P
        parts = cmd.split(maxsplit=1)
        if len(parts) < 2:
            sys.exit("用法：python -m bot.cli 去重 剧名")
        pp = _P(progress=lambda m: print(" ·", m))
        print("删除了", pp._dedupe_series(parts[1]), "个重复文件")
    elif cmd in {"posters", "海报", "修复海报"}:
        out = pipe.fix_posters()
    elif cmd in {"titles", "刷新剧集标题"}:
        out = pipe.sync_episode_titles()
    elif cmd in {"unmatched", "修复未匹配"}:
        out = pipe.fix_unmatched()
    elif cmd in {"backdrops", "补背景图"}:
        out = pipe.fix_backdrops()
    elif cmd in {"reconcile", "cleanup", "清理失效"}:
        out = pipe.cleanup_missing()
    elif cmd.startswith("align "):
        out = pipe.run_align(cmd[6:].strip())
    elif (upd := __import__("bot.feishu_app", fromlist=["detect_update"]).detect_update(cmd)):
        out = pipe.run_update(Job(keyword=upd))
    else:
        keyword = cmd
        force = None
        for prefix, kind in (("我要看电影", "movie"), ("我要看剧", "tv"), ("我要看", None)):
            if keyword.startswith(prefix):
                force = kind
                keyword = keyword[len(prefix):].strip(" ：:，,")
                break
        if not keyword:
            sys.exit("用法：python -m bot.cli \"我要看 片名\"")
        out = pipe.run(Job(keyword=keyword, force_type=force))

    print(("✅ " if out.ok else "❌ ") + (out.message or ""))
    if out.ok:
        print(f"{out.kind} · {out.title} → {out.target}（{out.files} 个文件）")
    sys.exit(0 if out.ok else 1)


if __name__ == "__main__":
    main()
