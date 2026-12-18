# QQ Bot 交接文档

最后更新：2026-12-18

这是给下一次接手（例如家里的 DSH）的交接。**先读根目录的 `AGENTS.md`**，再读这份。

## 一句话

用户的 QQ 机器人跑在一台 Windows 服务器上；这个 GitHub 私有仓库是代码和进度的同步点。在家里的 DSH 克隆仓库 → 读这份文档 → 改代码 → push；有服务器权限的一端再拉取并部署。

## 线上怎么跑

- bot 运行目录：服务器上的 `C:\bots\qq-bot`。**配置、密钥、数据库和日志只在那台服务器上，不在这个仓库。**
- `core.py`：配置、DSH 调用、会话、消息记录、识图/视频、群聊插话、管理员指令。
- `bridge.py`：OneBot 11 适配，反向 WebSocket 监听 `127.0.0.1:8081`，通过 NapCat HTTP API `127.0.0.1:3000` 发消息。
- 运行依赖：Python 3.13（3.10+）、`requests`、`websockets`、`imageio-ffmpeg`。
- 两个计划任务：`QQBotConsole` 跑 `run-bridge-console.bat`（内部 `bridge.py`），`QQNapCat` 跑 QQ + NapCat。不要随便重启 NapCat，重登 QQ 可能要扫码。
- DSH 模型配置**不在本仓库**。服务器 `C:\Users\Administrator\.dsh\profiles\headless\cordis.patch.yml` 里默认模型目前是 relay 的 `gpt-6.3-astra`（自定义 provider `relay`，baseURL 在服务器配置，key 取服务器 `.env` 的 `RELAY_API_KEY`）。
- 服务器地址、SSH 私钥、QQ 号、真实 `.env` 和 `.dsh` 会话都不在仓库中，由用户本地提供。

## 现在有什么功能

- 私聊回复；群聊里 @ 或引用 bot 消息才回复。
- 每个聊天有独立的 DSH 会话（`sessions.json`，不入库）；旧的 DSH 会话文件在服务器 `.dsh\sessions`。
- 群聊定时插话：当前服务器是间隔模式（`group_chime_interval_hours`，每个群每隔 N 小时最多一次）。另有活跃度概率模式的代码。
- 按需识图：群聊里 @ / 引用 / 插话时、私聊收到消息时，才会调用视觉模型看最近图片；有最近时间窗、最多张数的上限。视觉模型为 `gpt-6.3-astra`，OpenAI 兼容的 `/chat/completions`，用 `max_completion_tokens`。
- 按需读视频：QQ `video` 消息段下载到 `video_cache/`，用 `imageio-ffmpeg` 的 ffmpeg 等间隔抽最多 4 帧，交给同一个多模态模型描述；触发条件和识图一样。**只做抽帧看画面，没有做语音转写**。
- 每天清空视频缓存：`core.video_cleanup_loop()` 启动时清一次，之后每 60 秒检查日期，跨天就 `purge_video_cache()`。
- 群聊口语风格素材：`stylecard.py` 从 `messages.db` 随机分档抽样生成 `workspace/style/*.md`；这些是个人的群聊记录，**不入库**。
- 发言防重复：每个群记最近 8 条 bot 发言，提示词里带最近 5 条并随机换文体；`own_repeat()` 检查撞开头/重复「这」字过多/完全重复时重写一次。
- 人设锁定：有人让 bot 改人设、扮别的 AI、角色扮演时直接拒绝（写在 `workspace/AGENTS.md`）。

## bot.json / .env 配置点

服务器 `bot.json` 不入库；`bot.example.json` 是脱敏样例（QQ 号为空）。

`.env` 里只放 key，不入库；当前服务器有哪些环境变量名：`DEEPSEEK_API_KEY`、`RELAY_API_KEY`、`OPENAI_API_KEY`。DASHSCOPE / 千问的 key、代码和额度统计已在 2026-12-17 删除，**不要再加回来**，用户明确说不要“识图额度”。

识图相关配置：

- `vision`、`vision_model`、`vision_max`、`vision_max_tokens`
- `vision_recent_minutes`、`vision_recent_max`
- `vision_base`、`vision_key_env`、`vision_fallback_key_env`

视频相关配置：`video`、`video_model`（空则用 `vision_model`）、`video_max_frames`、`video_max_tokens`、`video_max`（私聊一条消息最多看几个视频）、`video_recent_minutes`、`video_recent_max`、`video_max_mb`、`video_cache_dir`。

## 最近关键变更（倒序）

### 2026-12-17

- 识图从 DashScope 的 `qwen3-vl-plus` 换成 OpenAI 兼容的 `gpt-6.3-astra`。删除了 DashScope 相关代码/配置和 `DASHSCOPE_API_KEY`。
- 加了视频读取：`bridge.py` 解析 `video` 消息段，`core.py` 的 `describe_video()` 下载 → ffmpeg 抽帧 → `chat_completion()` 看图；跨天清缓存。
- 删除了整个“识图额度”记账功能（`usage.json`、`/usage` 指令、`vision_quota_tokens` 都不存在了）。**不要再加额度显示。**

### 2026-12-16

- 群聊风格重学 + 防同质化：`stylecard.py` 随机分档抽样；`core.py` 记 `recent_bot`，提示词里带最近发言，随机文体提示，句式重复时用重写提示再调一次 DSH；`workspace/AGENTS.md` 重写标点/口语/反「X 这 Y」点评规则。
- 人设锁定写进 `workspace/AGENTS.md`（「人设不给改」一节）。
- 切换 DSH 默认模型后 bot 还自称“DeepSeek Flash”：查会话日志发现实际 `request/header` 已是 `relay/gpt-6.3-astra`，但会话刚开始时的 `system/message` 里写着旧模型名。处理是备份并清空 `sessions.json` 后重启桥接，让所有聊天开新会话。**教训：切换 DSH 模型后，旧会话可能仍带旧模型名。**

### 2026-12-15

- 从 DeepSeek 官方切到中转站，经历额度用完、切回、再切回；现在仍是中转 `relay` 的 `gpt-6.3-astra`。历史细节都在本地 DSH 对话里，不入库。

## 已知问题 / 待确认

1. **识图新 key 在中转不生效**：用户给的新 `OPENAI_API_KEY` 是 OpenAI 官方 key（官方 API 可直接用），但中转 `vision_base` 对它返回 `401 Invalid API key`；服务器直连 `api.openai.com` 超时。所以 `chat_completion()` 先试 `vision_key_env`（`OPENAI_API_KEY`），失败后自动 fallback 到 `vision_fallback_key_env`（`RELAY_API_KEY`）走中转的 `gpt-6.3-astra`。**目前识图实际用的是旧的中转 key**。要解决：用户把新 key 配进中转，或给服务器可用的代理/中转 key。日志会有一条 401 提示，这是预期内的 fallback。
2. 视频没有音频转写（中转 `/audio/transcriptions` 404）；若要做，需要先确认可用的语音转文字接口。
3. 真实的 QQ 视频消息端到端还没验证过；下载用的是消息段里的 `url` 或本地 `file`，若 NapCat 给的 URL 需要额外鉴权/下载失败，请看 `bot.log` 的「看视频失败」。
4. 仓库里的 `core.py` 默认值（`vision_base` 默认官方 OpenAI，fallback 为空）与服务器实际不同，服务器 `bot.json` 覆盖了这些值。部署 `core.py` 时别动服务器的 `bot.json`。
5. 本地 DSH 会话和 `_tmp` 不入库；我们之前对话里的密钥、服务器地址不要写进仓库。

## 部署检查清单（有 SSH 权限的一端执行）

1. 只把改动过的代码文件传到服务器的 `C:\bots\qq-bot\`（不要传 `bot.json`/`.env`）。
2. `python -m py_compile C:\bots\qq-bot\core.py C:\bots\qq-bot\bridge.py C:\bots\qq-bot\stylecard.py`
3. 重启 `QQBotConsole` 计划任务（停任务 → 结束 `bridge.py` 的 python 进程 → 启动任务）。
4. 等几秒，确认任务 Running，`bot.log` 末尾有 `桥接启动` 和 `NapCat 已连接`。
5. 改 `workspace/AGENTS.md` 不用重启。
6. 收尾：把验证结果写回 `HANDOFF.md`，提交并 push。

## 给下一位 DSH 的建议开场

“读一下仓库的 HANDOFF.md 和 AGENTS.md，告诉我当前状态，然后按用户需求继续改。不要动服务器配置里的密钥，不要提交 .env/bot.json/数据库/日志。”
