# 架构设计

## 一句话定位

跑在局域网里的**网盘找片 + 自动入库**机器人：
飞书对话触发，PanSou 找夸克分享，机器人转存到自己的夸克网盘并整理成 Jellyfin 能识别的结构，最后由 OpenList + strm 交给 Jellyfin，MediaWarp 负责 302 播放。

## 组件边界

| 本项目 | 外部依赖（不打包，compose 提供示例） |
|---|---|
| `bot/`：飞书机器人（Python） | Feishu 开放平台（应用、长连接） |
| `strm-sync/`：strm 生成、定时同步、按钮回调 | OpenList（挂载夸克网盘、提供 `/d/` 直链） |
| `openlist-button.html`：注入 OpenList 的按钮脚本 | PanSou（网盘搜索 API） |
| `mediawarp/config/`：播放代理配置模板 | 夸克网盘（逆向 API，需 Cookie） |
| `docker-compose.yml`、`.env.example` | Jellyfin、MediaWarp、TMDb、LLM（可选） |

## 总体数据流

```
飞书消息
  │  feishu_app：去重 → 规则匹配 → LLM 路由（可选）→ 分发
  ▼
pipeline.run()
  ├─ PanSou 搜索 → 过滤夸克链接 → 探测可用性 → 打分（多候选可选 LLM 挑选）
  ├─ 转存到「待整理」
  ├─ 识别类型（电影/剧集）
  ├─ 重命名：
  │    剧集 → SxxEyy + 集名（对齐 TMDb 集表）
  │    电影 → 片名 (年份).ext；多版本按 ffprobe 真实分辨率/码率 + LLM 命名并合并
  ├─ 移动到 电影/电视剧
  ├─ 刷新 OpenList 目录
  ├─ 调 strm-hook：生成 .strm → Jellyfin 扫描媒体库
  └─ 校验：TMDb 匹配、背景图、海报/艺术字、剧集标题
  ▼
飞书回复结果（没匹配到元数据时额外告警）
```

## 更新检查

```
run_update(title)
  ├─ 读 Jellyfin 里已有条目
  ├─ PanSou 搜索结果按「标题里的期数/日期」优先探测（最多 10 条）
  ├─ 对每个分享逐文件判断是否已有：
  │    变体词 + 期号 + 上/下 精确匹配 → 有明确集号时比集号 → 日期兜底（至少一边无期号时）
  ├─ 只转存缺的集
  └─ 入库（同上）
```

## 维护任务与定时任务

| 入口 | 动作 |
|---|---|
| `修复未匹配` | 扫 Jellyfin 中无 TMDb 匹配的条目，重新识别 |
| `补海报` / `修复海报` | 按 TMDb 选大陆版海报和艺术字；没有简体就用原版，绝不使用繁体 |
| `清理失效` | 对比网盘与本地 strm，清理网盘已删除的条目 |
| `对齐 剧名` | 按 TMDb 最新集表重排 SxxEyy |
| `刷新剧集标题` | 全库对齐 TMDb 剧集标题 |
| `去重 剧名` | 同一集多份文件保留最大 |
| 每日 05:00 | 剧集标题同步 + 自检未匹配条目并推送飞书 |
| 每周一 05:00 | 全库海报/艺术字按规则重设 |

## 模块清单（`bot/`）

| 模块 | 职责 |
|---|---|
| `feishu_app.py` | 飞书长连接、消息去重、规则匹配、LLM 路由、后台任务与回复 |
| `pipeline.py` | 核心编排：搜索、选源、转存、命名、入库、更新、校验、维护任务 |
| `quark.py` | 夸克网盘 API：分享 token/详情/转存、移动/改名/删除、任务轮询 |
| `pansou.py` | PanSou 搜索接口封装（合并提取码到 URL） |
| `models.py` | `SearchHit` / `SearchResult` 数据结构 |
| `providers.py` | 存储后端与搜索源的接口定义和工厂（扩展其他网盘的入口） |
| `naming.py` | 文件名清洗、集号/期号/变体词解析、剧集与电影命名 |
| `align.py` | 本地文件与 TMDb 集表对齐（变体词+期号+上/下 精确匹配优先） |
| `tmdb.py` | TMDb 搜索/剧集表/海报/艺术字选取（大陆版优先，排除港台；例外清单可覆盖） |
| `jellyfin.py` | Jellyfin API：条目查找、扫描、图片设置、多版本合并、改标题 |
| `probe.py` | ffprobe 探测分辨率/码率/时长（电影多版本命名依据） |
| `llm.py` | 可选 LLM：指令路由、选源、判类型、补集号、版本命名 |
| `openlist.py` | OpenList 登录、列目录、刷新目录 |
| `config.py` | 环境变量集中读取（无任何默认密钥/IP） |
| `cli.py` | 本地 CLI：onboard/check/维护命令 |
| `selftest.py` / `mocktest.py` | 单元与场景测试（假实现，不碰真实服务） |

`strm-sync/`：

| 文件 | 职责 |
|---|---|
| `sync.py` | 从 OpenList 列目录生成 `.strm`、下载外挂字幕、清理过期文件 |
| `hook.py` | HTTP 服务：按钮回调（`POST /sync`）、状态（`GET /status`）、前缀配置（`GET /config`）、每晚全量同步、通知 Jellyfin 扫描 |

## 配置与密钥

所有密钥、地址、端口、路径均从环境变量读取（`bot/config.py`、`strm-sync/*.py`、compose 统一读取 `.env`）：

- 飞书：`FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_ALLOW_FROM`
- 夸克：`QUARK_COOKIE` / `QUARK_ROOT_FID` / `QUARK_*_DIR`
- 搜索：`PANSOU_ADDR`
- OpenList：`OPENLIST_ADDR` / `OPENLIST_USER` / `OPENLIST_PASS` / `OPENLIST_ADMIN_*` / `OPENLIST_MOUNT`
- strm：`OPENLIST_PUBLIC_ADDR` / `SYNC_PAIRS` / `LOCAL_STRM_ROOT` / `JELLYFIN_STRM_ROOT` / `STRM_HOOK_ADDR` / `HOOK_PORT`
- Jellyfin：`JELLYFIN_ADDR` / `JELLYFIN_API_KEY` / `JELLYFIN_METADATA` / `STRM_ROOT`
- TMDb：`TMDB_API_KEY`
- LLM（可选）：`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`
- 行为：`DATA_DIR` / `DRY_RUN` / `TITLE_SYNC_AT`
- 后端选择：`STORAGE_PROVIDER`（默认 `quark`）/ `SEARCH_PROVIDER`（默认 `pansou`）

代码中不包含真实的 key、Cookie、内网 IP 或个人路径；`.env` 已加入 `.gitignore`。

## 播放链路

```
Infuse → MediaWarp :8097 → 302 → OpenList :5244 /d/… → 夸克网盘
Jellyfin：只提供元数据/进度，视频流不经过它
```

`strm-sync` 把 OpenList 列目录结果写成 `.strm`，内容是 `OPENLIST_PUBLIC_ADDR` 的 `/d/` 链接（客户端可访问），Jellyfin 只读本地 strm。

## 已知问题与设计取舍

- **TMDb 的 `zh/CN` 标签不可靠**：可能实际是台湾译名。项目按 `iso_3166_1` 规则筛选，个别无法自动判断的条目通过 `data/image_exceptions.json` 人工指定。
- **Jellyfin 按投票选图**，不看地区；入库/定时任务里主动设置大陆版海报与艺术字。
- **Jellyfin 多版本合并**要按 TMDb ID 找全部条目后调用 `Videos/MergeVersions`；改文件名后需刷新/触发扫描。
- **夸克重命名/移动异步**：必须轮询到文件出现在目标目录再改名。
- **同名冲突**（`file is doloading[存在同名文件]`）按大小取舍，不能中断整个任务。
- **中转目录必须 try/finally 清理**，失败也不能留垃圾。
- **Jellyfin 图片上传接口需要 base64 请求体**（Content-Type 仍为 `image/*`）。
- **TMDb 占位标题**（「第 8 集」）后期才有正式名；每日同步标题，且只锁 `Name` 字段，不要 `LockData`。
- **夸克 API 限频**：批量清理/探测控制请求数，目录遍历加间隔（`LIST_INTERVAL`）。
- 不要直接用 `sqlite3` 打开 OpenList 的 `data.db`（共享目录下可能损坏 WAL）。

## 扩展点

`bot/providers.py` 定义了统一接口和工厂：

- **搜索源**（`SearchProvider`）：实现 `search(keyword) -> SearchResult` 即可，复用现有 `SearchHit` 结构；通过 `SEARCH_PROVIDER` 选择。
- **存储后端**（`StorageProvider`）：需要实现 `list_dir / find_child / ensure_dir / move / rename /
  delete / wait_task / share_token / share_detail / share_save`，通过 `STORAGE_PROVIDER` 选择。
  当前内置实现是 `quark.py`（夸克网盘）；其他网盘（阿里云盘、115 等）可以按同一套方法接入。
- **通知渠道**：`feishu_app` 是唯一消息入口，可抽象通知接口以接入其他 IM。
