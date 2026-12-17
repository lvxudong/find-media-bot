# find-media-bot · 飞书找片助手

在飞书里说一句「我要看 沙丘」，机器人自动完成：

**PanSou 搜索 → 选源 → 夸克转存 → 按 Jellyfin 规则重命名 → 刷新 OpenList → 生成 strm → Jellyfin 扫描入库 → 可选发飞书通知**

配套 **OpenList**（网盘挂载/直链）和 **MediaWarp**（播放 302 代理），Infuse 等播放器直接播放。
Jellyfin 只负责元数据、刮削和观看进度，视频流量不经过它。

> 所有密钥、IP、端口、路径都通过 `.env` 环境变量传入，代码里没有任何个人环境配置。
> 原理、模块划分详见 [docs/architecture.md](docs/architecture.md)，完整部署步骤见 [docs/deployment.md](docs/deployment.md)。

## 功能

- **一句话入库**：`我要看 片名` / `我要看电影 片名` / `我要看剧 片名`，自动判断电影或剧集
- **直接转存**：粘贴 `https://pan.quark.cn/s/xxx`（带提取码也行）直接入库
- **更新检查**：`片名 更新了吗`，按「变体词 + 期号 + 上/下 + 日期」判断缺集，只补缺的
- **搜索选源**：PanSou 聚合搜索；按标题、更新日期、大小打分；多候选可用 LLM 二次挑选（可选）
- **自动命名**：剧集 `SxxEyy` + 集名并对齐 TMDb 集表；电影多版本用 ffprobe 探测分辨率/码率命名并合并
- **元数据**：TMDb 匹配校验；海报、片名艺术字优先大陆版（`zh/CN`），没有大陆版就用原版，**绝不用繁体版**；缺背景图自动补
- **自然语言指令**：`修复数据` / `补个海报` / `清理失效` / `把某某的集号整理一下`（规则优先，LLM 兜底）
- **维护任务**：修复未匹配、清理失效、对齐集号、刷新剧集标题、去重
- **定时任务**：每天 05:00 同步剧集标题 + 自检未匹配条目；每周一重设海报/艺术字
- **LLM 可选**：不配 `LLM_API_KEY` 时全部走规则，程序行为不变
- **可扩展**：存储/搜索后端通过 `bot/providers.py` 注册，当前内置夸克 + PanSou，其他网盘可按接口接入

## 架构

```
                飞书用户
                   │
       Feishu 开放平台（长连接）
                   │ 消息事件
                   ▼
┌─────────────────────────────────────────────┐
│ media-bot (Python)                          │
│  feishu_app  接入 / 去重 / 规则匹配 / 路由    │
│  pipeline    搜索→选源→转存→改名→入库→校验    │
│  quark / pansou / tmdb / jellyfin / probe   │
└───────┬──────────┬───────────┬─────────────┘
        ▼          ▼           ▼
     PanSou     OpenList    Jellyfin
    （搜索）    （挂载/直链）（媒体库/刮削）
                   │
                   ▼
               夸克网盘 ◀──── strm-sync / strm-hook（生成 .strm、定时同步）
                                │
                   ┌────────────┴────────────┐
                   ▼                         ▼
                MediaWarp ──302──▶ 播放器（Infuse 等）
```

- `bot/` — 飞书机器人（约 4800 行 Python，依赖 `lark-oapi`、`segno`，镜像内含 ffmpeg）
- `strm-sync/` — `sync.py` 从 OpenList 列目录生成 `.strm`/下载字幕；`hook.py` 提供按钮回调 + 每晚全量同步 + 调 Jellyfin 扫描
- `openlist-button.html` — 注入 OpenList 自定义内容的「刷新到 Jellyfin」按钮
- `mediawarp/config/config.yaml.tmpl` — MediaWarp 配置模板
- `docker-compose.yml` — OpenList、PanSou、Jellyfin、MediaWarp、media-bot、strm-hook、strm-sync 一套示例

## 快速开始

> 详细步骤（每一项怎么填、在哪获取）见 **[docs/deployment.md](docs/deployment.md)**。

```bash
git clone https://github.com/lvxudong/find-media-bot.git
cd find-media-bot
cp .env.example .env
# 编辑 .env：填 HOST_IP、飞书、夸克、Jellyfin、TMDb 等（见文档）

docker compose up -d openlist pansou jellyfin     # 先起基础设施
# 按 docs/deployment.md 完成 OpenList 夸克挂载、Jellyfin API Key 等

docker compose build && docker compose up -d      # 启动 media-bot、strm-hook、MediaWarp
docker compose run --rm media-bot python -m bot.cli check   # 逐项体检
```

首次使用：

1. 在飞书机器人里发 `我要看 沙丘`（或直接粘贴夸克分享链接）
2. 想播放时：Infuse 连接 MediaWarp 端口（`.env` 里 `MEDIAWARP_PORT`，默认 8097）
3. OpenList 页面左下角会多出「刷新到 Jellyfin」按钮（把 `openlist-button.html` 内容注入 OpenList 设置）

## 目录结构

```
.
├── bot/                     飞书机器人核心代码
├── strm-sync/               strm 生成与同步服务
├── mediawarp/config/        MediaWarp 配置模板
├── openlist-button.html     注入 OpenList 的同步按钮
├── data/                    运行数据（.gitignore；可放 image_exceptions.json）
├── docs/
│   ├── architecture.md      架构与模块说明
│   ├── deployment.md        完整部署步骤
│   └── commands.md          飞书命令与 CLI 用法
├── docker-compose.yml       全套服务示例
├── .env.example             所有配置项样例
├── Dockerfile
└── requirements.txt
```

## 配置

所有配置都在 `.env`，见 [.env.example](.env.example) 中逐项注释。几个关键项：

| 变量 | 说明 |
|---|---|
| `HOST_IP` | 你服务器的局域网 IP（客户端访问 OpenList/MediaWarp 用） |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书自建应用凭证（可扫码创建） |
| `QUARK_COOKIE` | 夸克网盘 Cookie（机器人用它调夸克接口转存/改名） |
| `QUARK_ROOT_FID` | 存放 `电影/电视剧` 的夸克目录 fid |
| `JELLYFIN_ADDR` / `JELLYFIN_API_KEY` | Jellyfin 地址和 API Key |
| `OPENLIST_*` / `OPENLIST_MOUNT` | OpenList 地址、账号、挂载路径 |
| `PANSOU_ADDR` | PanSou 搜索 API 地址（自带 compose 服务默认 `http://pansou:8888`） |
| `TMDB_API_KEY` | TMDb API Key（必需，才能刮削/对齐/换图） |
| `LLM_API_KEY` | 可选，DeepSeek 兼容接口 Key；不填就纯规则 |
| `STRM_*` / `SYNC_PAIRS` | strm 同步范围和地址 |

## 常用命令

飞书里直接发：

| 消息 | 动作 |
|---|---|
| `我要看 片名` / `我要看电影 片名` / `我要看剧 片名` | 搜索并入库 |
| `片名 更新了吗` | 检查并补齐新集 |
| `修复数据` / `修复未匹配` | 修复识别不出的条目 |
| `修复海报` / `补个海报` | 按规则重设海报和艺术字 |
| `清理失效` | 清理网盘已删除的 strm |
| `对齐 片名` | 按 TMDb 重排集号 |
| `刷新剧集标题` | 全库同步剧集标题 |

（去重只提供 CLI：`python -m bot.cli 去重 片名`）
| `状态` / `帮助` | 查看配置状态 / 用法 |
| `https://pan.quark.cn/s/xxx` | 直接转存并入库 |

CLI（在容器里）：

```bash
docker compose run --rm media-bot python -m bot.cli status
docker compose run --rm media-bot python -m bot.cli check
docker compose run --rm media-bot python -m bot.cli "我要看 沙丘"
docker compose run --rm media-bot python -m bot.cli share "https://pan.quark.cn/s/xxxx" --title 片名 --type movie
docker compose run --rm media-bot python -m bot.cli 修复海报
```


完整命令见 [docs/commands.md](docs/commands.md)。

## 测试

```bash
# 本地（Python 3.12）
pip install -r requirements.txt
python -m bot.selftest
python -m bot.mocktest

# 或 Docker
docker compose run --rm media-bot python -m bot.selftest
docker compose run --rm media-bot python -m bot.mocktest
```

测试全部用假实现（FakeQuark / FakeOpenList），不需要任何真实账号，也不访问网络。

## 已知注意事项

- **夸克接口非官方**：`quark.py` 使用逆向的夸克网页 API，Cookie 可能过期、接口可能变化；仅在合法合规范围内使用自己账号。
- **PanSou 聚合第三方 Telegram 频道**：搜索到的资源版权与内容由分享者负责，本项目不存储、不提供任何资源链接。
- **Jellyfin 12 默认拒绝 `?api_key=`**：MediaWarp 依赖该方式时，需在 `jellyfin/config/config/system.xml` 开启 `EnableLegacyAuthorization`（见 docs/deployment.md）。
- **Jellyfin 按投票选图、TMDb 的 `zh/CN` 标签不保证内容**：项目自动选大陆版；无法自动判断的个别条目可写入 `data/image_exceptions.json` 人工指定。
- **夸克移动/改名是异步的**：程序会轮询等待目标出现后再改名，请勿手动并发修改。
- **API 限频**：批量操作（清理失效、全量同步）会控制节奏，`LIST_INTERVAL` 控制列目录间隔。
- 不要直接用 `sqlite3` 打开 OpenList 的 `data.db`（尤其在 Docker Desktop/OrbStack 共享目录下），可能损坏 WAL。

## 免责声明

本项目仅用于个人学习、家庭自用和技术交流；使用即表示你已了解并同意：

- 夸克、OpenList、PanSou、Jellyfin、MediaWarp、TMDb、Feishu 均与本项目无关联；
- 你应遵守所在地区法律法规及各服务条款，仅用于合法内容；
- 机器人完成的操作作用于**你自己的网盘和媒体库**，你自行承担账号与数据风险。

## License

MIT
