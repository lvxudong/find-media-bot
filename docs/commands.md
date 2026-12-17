# 命令参考

## 飞书机器人（私人模式 `BOT_MODE=private`）

规则匹配不依赖 LLM；规则认不出的自然语言可交给 LLM（配置了 `LLM_API_KEY` 时）。

### 找片 / 入库

| 发送内容 | 动作 |
|---|---|
| `我要看 片名` / `我想看 片名` / `帮我看 片名` | 自动判断电影/剧集并入库 |
| `我要看电影 片名` | 强制按电影处理 |
| `我要看剧 片名` / `我要看电视剧 片名` | 强制按剧集处理 |
| `https://pan.quark.cn/s/xxxx`（可带 `?pwd=`，或文本里带「提取码：xxxx」） | 跳过搜索，直接转存入库 |

### 更新检查

```
后会友期 更新了吗
后会友期 有没有更新
有更新吗 后会友期
帮我看看 后会友期 更新到哪了
```

命中后自动对比库内已有集，只补缺的集。

### 维护命令（规则匹配，不需要 LLM）

| 发送内容 | 动作 |
|---|---|
| `修复未匹配` / `修复数据` / `修复识别` / `重新识别` | 扫描 Jellyfin 中没有 TMDb 匹配的条目并修复 |
| `修复海报` / `修海报` / `换海报` / `补海报` | 按规则重设全库海报与片名艺术字（大陆版优先） |
| `补背景图` / `修复背景图` | 检查缺背景图的剧集并补图 |
| `清理失效` / `清理已删除` / `检查删除` / `同步删除` / `清理无效条目` | 对比网盘与本地 strm，清理网盘已删除的条目 |
| `对齐 片名` / `校对 片名` / `修正集号 片名` / `整理集号 片名` | 按 TMDb 最新集表重排 SxxEyy |
| `刷新剧集标题` / `同步剧集标题` / `更新剧集标题` | 全库剧集标题对齐 TMDb |
| `状态` / `status` | 查看当前配置状态 |
| `帮助` / `help` / `/help` / `?` | 查看用法 |

> 去重（同一集保留最大文件）目前只提供 CLI：`python -m bot.cli 去重 片名`。

### LLM 自然语言（可选）

配置 `LLM_API_KEY` 后，规则认不出的句子会由模型路由到：
`download` / `update` / `align` / `fix_unmatched` / `backdrop` / `poster` / `cleanup` / `status` / `help` / `chat`。
例如「有的剧没识别出来，帮我弄一下」→ 修复未匹配；「今天天气不错」→ 闲聊回应 + 能力说明。

### 自动任务

| 时间 | 动作 |
|---|---|
| 每天 `TITLE_SYNC_AT`（默认 05:00） | 全库剧集标题对齐 TMDb + 检查未匹配条目并推送到最近会话 |
| 每周一同一时间 | 全库海报/艺术字按规则重设 |
| 每天 `SYNC_AT`（strm-hook，默认 04:00） | 全量同步 strm 并触发 Jellyfin 扫描 |

## 公开搜索模式（`BOT_MODE=search`）

- 直接发片名 → 返回各网盘聚合结果
- `更多` / `更多 夸克` / `更多 百度` 等 → 翻页
- `帮助` → 用法
- 会按 `PUBLIC_COOLDOWN` 限频；`PUBLIC_MAX_*` 控制返回条数

## CLI（容器内）

```bash
# 配置自检
docker compose run --rm media-bot python -m bot.cli status
docker compose run --rm media-bot python -m bot.cli check        # doctor

# 找片：完整流程
docker compose run --rm media-bot python -m bot.cli "我要看 沙丘"
docker compose run --rm media-bot python -m bot.cli "我要看电影 沙丘"

# 指定分享链接（--title / --type 可选）
docker compose run --rm media-bot python -m bot.cli share "https://pan.quark.cn/s/xxxx" --title 沙丘 --type movie

# 浏览夸克目录
docker compose run --rm media-bot python -m bot.cli ls --fid 0

# 更新检查
docker compose run --rm media-bot python -m bot.cli "后会友期 更新了吗"

# 维护任务
docker compose run --rm media-bot python -m bot.cli 修复未匹配
docker compose run --rm media-bot python -m bot.cli 修复海报
docker compose run --rm media-bot python -m bot.cli 补背景图
docker compose run --rm media-bot python -m bot.cli 清理失效
docker compose run --rm media-bot python -m bot.cli 刷新剧集标题
docker compose run --rm media-bot python -m bot.cli align 后会友期
docker compose run --rm media-bot python -m bot.cli 去重 后会友期

# 扫码创建飞书应用
docker compose run --rm -it media-bot python -m bot.cli onboard

# LLM 路由调试
docker compose run --rm media-bot python -m bot.cli llm 帮我修复数据
```

## strm-sync / strm-hook

```bash
# 手动全量同步（读取 .env 的 SYNC_PAIRS）
docker compose run --rm strm-sync

# 同步单个目录
docker compose run --rm -e PRUNE=0 \
  -e "SYNC_PAIRS=/夸克网盘/电影/某电影=/strm/电影/某电影" strm-sync

# hook 状态 / 触发单个目录
curl -s http://<HOST_IP>:8098/status
curl -s -X POST http://<HOST_IP>:8098/sync \
  -H 'Content-Type: application/json' -d '{"path":"/夸克网盘/电视剧/后会友期"}'
curl -s http://<HOST_IP>:8098/config    # 同步范围内的前缀（供 OpenList 按钮使用）
```

## 测试

```bash
docker compose run --rm media-bot python -m bot.selftest
docker compose run --rm media-bot python -m bot.mocktest
```
