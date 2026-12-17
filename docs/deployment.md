# 完整部署指南

目标：在同一台局域网机器上完整复刻 **飞书 → PanSou → 夸克 → OpenList → Jellyfin/MediaWarp** 的流程。
下面所有命令在仓库根目录执行（已安装 Docker 与 Docker Compose v2）。

---

## 0. 前置准备

| 项目 | 说明 |
|---|---|
| 局域网机器 | 固定 IP（下文 `HOST_IP`），装好 Docker + Compose v2 |
| 飞书自建应用 | 企业自建应用；需要权限接收单聊/群聊消息（可用 `onboard` 扫码创建） |
| 夸克网盘账号 | 需要登录 Cookie（机器人转存/改名 + OpenList 挂载都用到） |
| TMDb API Key | <https://www.themoviedb.org/settings/api> 注册后获取 |
| LLM（可选） | DeepSeek 兼容接口 Key，不填则全部走规则 |
| 播放器 | Infuse 或其他支持 Jellyfin + strm 的播放器 |

```bash
git clone <repo-url> find-media-bot
cd find-media-bot
cp .env.example .env
```

先把 `.env` 里的 `HOST_IP` 改成机器局域网 IP，端口按需改（默认 5244/8096/8097/8098）。
**注意：`.env` 包含密钥，已加入 `.gitignore`，不要提交。**

---

## 1. 启动 OpenList（夸克挂载 + /d/ 直链）

```bash
docker compose up -d openlist
docker logs openlist
```

- 日志里会打印初始管理员账号/密码（或按官方文档重置：`docker compose exec openlist ./openlist admin set <新密码>`）。
- 浏览器打开 `http://<HOST_IP>:5244`，登录管理员。
- **存储 → 添加**：类型选 **夸克网盘**，挂载路径填 **`/夸克网盘`**（必须和 `.env` 的 `OPENLIST_MOUNT` 一致），填入夸克 Cookie，保存。
- 打开 `/夸克网盘` 确认能看到你的网盘目录。建议在根目录下建立 `电影`、`电视剧`、`待整理` 三个目录（也可以让机器人自己建，取决于你的网盘根目录）。
- 在 `.env` 填：
  - `OPENLIST_ADMIN_USER` / `OPENLIST_ADMIN_PASS`（管理员，机器人强制刷新目录要用）
  - `OPENLIST_USER` / `OPENLIST_PASS`（只读账号，可和管理员相同；strm-sync/hook 用）
  - `OPENLIST_MOUNT=/夸克网盘`（若你换了挂载路径，这里一起改）
- 关于 `/d/` 签名：strm 里会写入 OpenList 返回的 `?sign=`（如果有）。如果 OpenList 开启了签名且会过期，建议在 OpenList 设置中关闭 `sign_all`（仅局域网使用），或定时重跑 `strm-sync`。本项目实测的是关闭签名的配置。

> OpenList 还提供「刷新到 Jellyfin」按钮脚本（见第 6 步），它依赖 `strm-hook`。

---

## 2. 启动 PanSou（网盘搜索 API）

```bash
docker compose up -d pansou
```

- 默认通过 compose 内网 `http://pansou:8888` 访问，不暴露到宿主机。
- `.env` 的 `PANSOU_CHANNELS` 是 PanSou 聚合的 Telegram 频道列表（逗号分隔），可自行增删；详见 [PanSou](https://github.com/fish2018/pansou) 文档。
- 想用公共实例，把 `PANSOU_ADDR` 改成公共地址即可（不推荐长期依赖）。

---

## 3. 启动并配置 Jellyfin

```bash
docker compose up -d jellyfin
```

1. 浏览器打开 `http://<HOST_IP>:8096`，完成管理员初始化。
2. **媒体库**：添加两个库
   - 电影：目录 `/media/strm/电影`，内容类型「电影」
   - 节目：目录 `/media/strm/电视剧`，内容类型「节目」
   - 初始目录可能为空，等 strm 生成后再扫描（第 7 步会做）。可先创建空目录：
     ```bash
     mkdir -p strm/电影 strm/电视剧
     ```
   - 元数据语言建议 `zh`，国家 `CN`。
3. **API Key**：控制台 → 高级 → API 密钥 → 新建，把值填入 `.env` 的 `JELLYFIN_API_KEY`。
4. **Jellyfin 12+ 需要开启 legacy 认证**（MediaWarp 用 `?api_key=` 调用）：
   编辑 `jellyfin/config/config/system.xml`，确认：
   ```xml
   <EnableLegacyAuthorization>true</EnableLegacyAuthorization>
   ```
   然后 `docker compose restart jellyfin`。
5. Jellyfin 的元数据目录会在 `jellyfin/config/metadata` 下，机器人容器挂载它来补背景图（compose 已配好）。

---

## 4. 配置 MediaWarp（播放代理）

MediaWarp 把 Jellyfin 发出的播放请求 302 到 OpenList `/d/`，让播放器直接拉夸克。
用模板渲染配置文件（把 API key 替换进去）：

```bash
# 先确保 .env 中的 JELLYFIN_API_KEY 已填写
set -a; . ./.env; set +a
sed "s|\${JELLYFIN_API_KEY}|${JELLYFIN_API_KEY}|" mediawarp/config/config.yaml.tmpl > mediawarp/config/config.yaml
```

检查 `mediawarp/config/config.yaml` 中 `server.addr: http://jellyfin:8096` 和 `auth` 已替换为真实值。
然后启动/重启：

```bash
docker compose up -d mediawarp
curl -s http://<HOST_IP>:8097/health
```

播放器（Infuse）里添加服务器时填 **`http://<HOST_IP>:8097`**（MediaWarp），不要直连 Jellyfin 8096。

---

## 5. 配置夸克 Cookie 和根目录 fid

机器人需要自己的夸克 Cookie 来调用转存/移动/改名接口：

1. 浏览器登录 <https://pan.quark.cn>，打开桌面版页面；
2. 开发者工具 → Network → 刷新页面 → 找到发往 `drive-pc.quark.cn` 的请求 → 复制请求头里完整的 `Cookie` 字符串；
3. 填到 `.env` 的 `QUARK_COOKIE`。

根目录 fid（`.env` 的 `QUARK_ROOT_FID`）：这是「存放 `电影` / `电视剧` 的那个目录」的 fid。
可以先把 `QUARK_ROOT_FID` 设为 `0`（网盘根），构建镜像后查看根目录：

```bash
docker compose build media-bot
docker compose run --rm media-bot python -m bot.cli ls --fid 0
```

输出每一项都有 `fid=...`，找到你打算作为媒体库根的那个文件夹（或直接用根目录 `0`），把它的 fid 填进 `QUARK_ROOT_FID`。
如果根目录下还没有 `电影`、`电视剧`，机器人第一次入库会自动创建（也可手动建）。

---

## 6. 创建飞书应用并启动机器人

两种方式任选：

### 方式 A：扫码自动创建（推荐）

```bash
docker compose build media-bot
docker compose run --rm -it media-bot python -m bot.cli onboard
```

终端会显示二维码/链接，用飞书扫码授权；成功后会自动把 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`
写回 `.env`（容器内挂载 `/app/.env` 就是宿主机的 `./.env`）。

然后到 <https://open.feishu.cn/app>：
1. 打开刚创建的应用 → **事件与回调 → 订阅方式** 改为 **使用长连接接收事件**；
2. 添加事件 `im.message.receive_v1`；
3. 确认已开通机器人能力（`onboard` 会自动申请所需的 scope）；
4. **发布版本**（企业内应用通常需要管理员审核）。

### 方式 B：手动创建

1. <https://open.feishu.cn/app> → 创建企业自建应用；
2. 添加机器人能力；
3. 复制 `App ID`、`App Secret` 填入 `.env`；
4. 事件订阅选择长连接，订阅 `im.message.receive_v1`；
5. 权限至少包含 `im:message`、`im:message:send_as_bot`；
6. 发布版本。

### 启动机器人

```bash
docker compose up -d media-bot strm-hook
docker compose run --rm media-bot python -m bot.cli check
```

`check` 会逐项测试：飞书凭证、夸克 Cookie、OpenList 刷新、strm-hook 连接。
若只想允许部分人使用，把他们的 `open_id` 填到 `FEISHU_ALLOW_FROM`（逗号分隔）。

---

## 7. 首次生成 strm 并扫描 Jellyfin

```bash
# 确认 .env 的 SYNC_PAIRS 与你的目录一致（默认 /夸克网盘/电影=/strm/电影;...）
docker compose run --rm strm-sync     # 首次全量生成 strm；PRUNE=1 会清理已不存在的条目
```

然后触发 Jellyfin 扫描（strm-hook 会调用；也可以手动在 Jellyfin 控制台点「扫描媒体库」，或）：

```bash
# 验证：直接向 strm-hook 发一个同步请求
curl -s -X POST http://<HOST_IP>:8098/sync -H 'Content-Type: application/json' -d '{"path":"/夸克网盘/电影"}'
```

每晚 `SYNC_AT`（默认 04:00）会自动全量同步。

在飞书机器人里发送 `我要看 沙丘`，观察：
1. 机器人回复搜索/转存/入库进度；
2. 夸克网盘 `电影`/`电视剧` 出现规范命名的文件；
3. `strm/` 目录生成 `.strm`；
4. Jellyfin 出现条目并刮削元数据；
5. Infuse 通过 MediaWarp 播放。

---

## 8. OpenList 页面按钮（可选但推荐）

把 `openlist-button.html` 的内容注入 OpenList：
**OpenList 设置 → 全局 → 自定义内容**（不同版本菜单名称可能略有差异）→ 保存。

按钮会自动请求 `http://<当前页面主机名>:8098/config` 获取同步范围；默认认为 strm-hook 与 OpenList 同机。
如果 strm-hook 不在同机/端口不同，在注入内容里把 `window.STRM_HOOK = "http://你的地址:8098"` 加到 `<script>` 最前面。

---

## 9. 可选：启用 LLM 兜底

在 `.env` 填 `LLM_API_KEY`（DeepSeek 或兼容 OpenAI 格式的接口；`LLM_BASE_URL`、`LLM_MODEL` 可改）。
LLM 只在规则判断不了时使用：自然语言口令路由、多个候选选源、类型判断、补集号、电影多版本命名（实际分辨率由 ffprobe 探测，LLM 只负责起版本标签）。
不填则完全不调用 LLM。

## 10. 可选：接入其他网盘 / 搜索源

当前实现完整支持 **夸克网盘 + PanSou**；接口已经抽好（`bot/providers.py`）：

- `StorageProvider`：需要实现与 `bot/quark.py` 相同的方法（列目录、找文件、建目录、移动、改名、删除、
  等待任务、分享 token/详情/转存），然后在 `providers.get_storage()` 中注册，并在 `.env` 设置
  `STORAGE_PROVIDER=<你的后端>`。
- `SearchProvider`：实现 `search(keyword) -> SearchResult`，在 `providers.get_search()` 注册，
  设置 `SEARCH_PROVIDER=<你的搜索源>`。

这样主流程 `pipeline.py` 不需要改动即可切换到其他网盘/搜索源。当前仓库只自带夸克与 PanSou 实现。

## 11. 日常运维

```bash
docker compose ps
docker compose logs -f media-bot
docker compose logs -f strm-hook
curl -s http://<HOST_IP>:8098/status     # 最近一次 strm 同步状态
```

升级：

```bash
git pull
docker compose build media-bot
docker compose up -d
```

数据/备份：
- `./openlist`、`./jellyfin`、`./mediawarp`、`./strm`、`./data`、`./.env` 都是持久化数据，备份这些即可；
- `data/bot.log` 是机器人日志；`data/image_exceptions.json` 是图片人工例外（见下）。

### 图片例外清单（可选）

极个别影片 TMDb 的 `zh/CN` 标签实际是港台译名，程序无法自动判断。可创建
`data/image_exceptions.json`（格式见 `data/image_exceptions.example.json`），
按 TMDb id 指定 poster / logo 的 `file_path`：

```json
{
  "278": {
    "poster": "/u5hLebzUOBGbnPikIyxI1159lhc.jpg",
    "reason": "TMDb 上 zh/CN 那张实际是台湾译名"
  }
}
```

程序每次设置海报/艺术字都会先查这个清单。

---

## 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| Jellyfin 里点播放无反应、PlaybackInfo 超时 | 检查容器到 OpenList 的网络；重启 `jellyfin` 清连接池；确认 `OPENLIST_ADDR` 在容器内可访问 |
| MediaWarp 返回 502/401 | 确认 `JELLYFIN_API_KEY` 已填入 `mediawarp/config/config.yaml`，且 Jellyfin 已开启 `EnableLegacyAuthorization` |
| 刮削不到元数据 / 没有海报 | 检查 `TMDB_API_KEY` 是否有效；Jellyfin 元数据语言建议 `zh`/`CN` |
| 机器人说搜索失败 | 检查 PanSou 容器日志 / `PANSOU_CHANNELS` 配置 |
| strm 里地址是 `http://openlist:5244` | strm-hook 的 `OPENLIST_PUBLIC_ADDR` 没设成局域网地址；确认 `.env` 的 `HOST_IP` 正确 |
| 机器人提示夸克登录失效 | 重新复制 Cookie 更新 `QUARK_COOKIE` |
| 没有「刷新到 Jellyfin」按钮 | 把 `openlist-button.html` 注入 OpenList 自定义内容；确认 8098 端口可达 |
| 更新检查说没更新但网盘有 | 确认资源标题含「更 xx 期 / 日期」或文件名含集号；也可用 `修复未匹配` / `对齐` |

更多开发注意事项见 [architecture.md](architecture.md)。
