"""环境变量配置。所有密钥、地址都从环境变量读取，不要写进代码。"""
import os


def _get(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


# ---- 飞书 ----
FEISHU_APP_ID = _get("FEISHU_APP_ID")
FEISHU_APP_SECRET = _get("FEISHU_APP_SECRET")
# 允许使用机器人的飞书用户 open_id（逗号分隔，留空=不限制）
FEISHU_ALLOW_FROM = [x.strip() for x in _get("FEISHU_ALLOW_FROM").split(",") if x.strip()]

# ---- 运行模式 ----
# private = 私人库机器人（转存 + 入库）；search = 公开机器人（只回链接）
BOT_MODE = _get("BOT_MODE", "private").lower()
PUBLIC_MAX_PER_TYPE = int(_get("PUBLIC_MAX_PER_TYPE", "6") or 6)
PUBLIC_MAX_TYPES = int(_get("PUBLIC_MAX_TYPES", "5") or 5)
PUBLIC_MAX_TOTAL = int(_get("PUBLIC_MAX_TOTAL", "30") or 30)
PUBLIC_COOLDOWN = int(_get("PUBLIC_COOLDOWN", "5") or 5)
# text = 分段纯文本（每条消息短，绝不会被截断）；card = 飞书消息卡片
PUBLIC_RENDER = _get("PUBLIC_RENDER", "text").lower()
PUBLIC_CHUNK_CHARS = int(_get("PUBLIC_CHUNK_CHARS", "900") or 900)
# true = 用卡片 2.0（每个网盘一个折叠面板）；false = 卡片 1.0 平铺
PUBLIC_CARD_V2 = _get("PUBLIC_CARD_V2", "true").lower() in {"1", "true", "yes"}

# ---- TMDb（对齐官方集号）----
TMDB_API_KEY = _get("TMDB_API_KEY")
TMDB_BASE_URL = _get("TMDB_BASE_URL", "https://api.themoviedb.org/3")
JELLYFIN_ADDR = _get("JELLYFIN_ADDR", "http://jellyfin:8096")
JELLYFIN_API_KEY = _get("JELLYFIN_API_KEY")

# ---- LLM 兜底（可选，留空则完全走规则）----
LLM_API_KEY = _get("LLM_API_KEY")
LLM_BASE_URL = _get("LLM_BASE_URL", "https://api.deepseek.com")
LLM_MODEL = _get("LLM_MODEL", "deepseek-chat")
LLM_TIMEOUT = int(_get("LLM_TIMEOUT", "20") or 20)

# ---- 搜索源（PanSou）----
PANSOU_ADDR = _get("PANSOU_ADDR", "http://pansou:8888")
PANSOU_TIMEOUT = int(_get("PANSOU_TIMEOUT", "45") or 45)

# ---- 夸克 ----
QUARK_COOKIE = _get("QUARK_COOKIE")
QUARK_ROOT_FID = _get("QUARK_ROOT_FID")      # 挂载根目录（下面有 电影/电视剧）
QUARK_MOVIE_DIR = _get("QUARK_MOVIE_DIR", "电影")
QUARK_TV_DIR = _get("QUARK_TV_DIR", "电视剧")
QUARK_STAGING_DIR = _get("QUARK_STAGING_DIR", "待整理")  # 转存的中转目录

# ---- OpenList ----
OPENLIST_ADDR = _get("OPENLIST_ADDR", "http://openlist:5244")
OPENLIST_USER = _get("OPENLIST_USER")
OPENLIST_PASS = _get("OPENLIST_PASS")
# 强制刷新目录需要写权限，用管理员账号（不填则退回只读账号，会报 Refresh without permission）
OPENLIST_ADMIN_USER = _get("OPENLIST_ADMIN_USER")
OPENLIST_ADMIN_PASS = _get("OPENLIST_ADMIN_PASS")
OPENLIST_MOUNT = _get("OPENLIST_MOUNT", "/夸克网盘")   # OpenList 里挂载夸克的路径
STRM_ROOT = _get("STRM_ROOT", "/media/strm")
JELLYFIN_METADATA = _get("JELLYFIN_METADATA", "/jellyfin-metadata")
TMDB_IMAGE_BASE = _get("TMDB_IMAGE_BASE", "https://image.tmdb.org/t/p/original")

# ---- strm-hook / Jellyfin ----
STRM_HOOK_ADDR = _get("STRM_HOOK_ADDR", "http://strm-hook:8098")
SYNC_TIMEOUT = int(_get("SYNC_TIMEOUT", "900") or 900)

# ---- 本地数据目录 ----
DATA_DIR = _get("DATA_DIR", "/app/data")
# onboard 扫码建应用后把 app_id/secret 写回的文件（默认 /app/.env 或当前目录 .env）
ENV_FILE = _get("ENV_FILE")
# TMDb 标签与实际内容不符时的例外清单（可选，不存在就忽略）
IMAGE_EXCEPTIONS_FILE = _get("IMAGE_EXCEPTIONS_FILE", os.path.join(DATA_DIR, "image_exceptions.json"))

# ---- 定时任务 ----
TITLE_SYNC_AT = _get("TITLE_SYNC_AT", "05:00")   # 每天几点同步剧集标题，留空关闭

# ---- 行为 ----
# true 时只打印计划、不真的转存/改名/删除
DRY_RUN = _get("DRY_RUN", "false").lower() in {"1", "true", "yes"}
# 转存后是否删除中转目录里残留的空目录
CLEAN_STAGING = _get("CLEAN_STAGING", "true").lower() in {"1", "true", "yes"}
