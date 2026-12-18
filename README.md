# QQ Bot (OneBot 11 + DeepSeek Harness)

一个通过 NapCat / OneBot 11 接入 QQ 的个人机器人。业务层用 Python 写成，调用本机的 DeepSeek Harness（headless profile）生成回复，支持按需识图、读视频和群聊插话。

## 功能

- 私聊回复、群聊 @ 或引用 bot 消息回复
- 每个聊天独立保存 DSH 会话
- 群聊定时插话，带最近发言去重
- 按需识图：支持图片消息、引用图片和合并转发里的图片
- 按需读视频：用 ffmpeg 等间隔抽帧，再交给多模态模型描述；每天自动清空视频缓存
- 从聊天记录统计每个人的说话风格（`stylecard.py`）

## 文件

- `core.py`：配置、DSH 调用、会话、消息记录、识图/视频、群聊插话、管理员指令
- `bridge.py`：OneBot 11 适配（反向 WebSocket 收事件，HTTP API 发消息）
- `stylecard.py`：从 `messages.db` 生成群友说话风格素材
- `selftest.py`：不经过 QQ，直接跑一次 DSH
- `bot.example.json`：脱敏后的配置样例
- `workspace/AGENTS.md`：bot 的人设和说话风格
- `run-bridge-console.bat` / `run-bridge.bat`：Windows 启动脚本

## 环境

- Windows（已在 Windows 上使用）
- Python 3.10+：`pip install -r requirements.txt`
- NapCat / QQ，开启：
  - HTTP Server：`127.0.0.1:3000`
  - 反向 WebSocket：`ws://127.0.0.1:8081`
- DeepSeek Harness 已安装，并有一个名为 `headless` 的 profile
  - `core.py` 里的 `dsh_exe`、`dsh_bin` 默认写死为 `C:\Users\Administrator\AppData\Local\Programs\DeepSeek Harness\...`，路径不同请在 `bot.json` 中覆盖

## 开始使用

```powershell
pip install -r requirements.txt
copy bot.example.json bot.json
```

编辑 `bot.json`：

- `self_id`：机器人 QQ 号
- `admins`：可以私聊发管理指令的 QQ 号
- `allowed_private`：允许私聊的 QQ 号
- `group_deny`：不回复、不插话的群号
- `at_names`：群里被 @ 时识别的名字
- `group_chime_interval_hours`：每隔几小时插一次话

在项目根目录创建 `.env`（**不要提交到仓库**）：

```dotenv
DEEPSEEK_API_KEY=你的 DeepSeek key
OPENAI_API_KEY=你的 OpenAI key
```

如果识图走中转站，把 `bot.json` 的 `vision_base` 改成中转的 base URL，`vision_key_env` 改成对应的环境变量名；需要备用 key 时可设置 `vision_fallback_key_env`。

模型本身由 DSH 的 `headless` profile 配置（`%USERPROFILE%\.dsh\profiles\headless\cordis.patch.yml`），不在此仓库内。

## 启动

```powershell
python -u bridge.py
```

或双击 `run-bridge-console.bat`。启动后 bot 通过反向 WebSocket 连上 NapCat，NapCat 通过 `http://127.0.0.1:3000` 调用发送接口。

## 识图 / 视频

- 识图、读视频都是**按需**触发：群聊里被 @、被引用、或轮到插话时才看；私聊收到就直接看
- 打开图片时，最近图片的条数、时间窗口、每次最多看几张，都由 `bot.json` 的 `vision_*` 控制
- 视频相关开关和数量在 `video_*`，视频缓存目录是 `video_cache/`
- 每跨过一天会清空一次 `video_cache/`（需要 `imageio-ffmpeg`）

## 管理员指令

私聊 bot 发送 `/admin help`。常用：

- `/clear` / `/clear all`
- `/chime on|off` / `/chime N`
- `/allow QQ号` / `/deny 群号`
- `/status`
- `/restart`

## 安全

`bot.json`、`.env`、`messages.db`、`*.log`、`sessions.json`、`usage.json`、`backup/`、`video_cache/`、`workspace/style/` 都不要提交。仓库里的 `.gitignore` 已默认排除它们；`bot.example.json` 里也没有真实的 QQ 号和密钥。

## 在其他电脑上用 DSH 继续维护

这个仓库同时充当开发交接记录：

- `AGENTS.md`：给接手的 DSH 看的开发说明
- `HANDOFF.md`：当前运行状态、最近改动、已知问题和部署检查清单

在家里克隆仓库后，让 DSH 先读这两个文件即可接手；改完 push 回 `main`。原始 DSH 聊天记录和服务器密钥不在仓库里。
