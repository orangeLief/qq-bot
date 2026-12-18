# 开发说明（给接手这个仓库的 DSH）

这是用户的 QQ 机器人源码仓库。开始改之前先读 `HANDOFF.md`；改完记得把交接更新回去。

## 先分清两个 AGENTS.md

- **本文件**：给开发和维护仓库的 DSH / 代码代理看的说明。
- **`workspace/AGENTS.md`**：QQ bot 运行时的人设和说话风格，bot 调用 DSH 时把它当系统提示。不要把它当成开发指令，也不要在用户没要求时随便改。

## 仓库边界

只提交源码、README、脱敏示例和交接文档。

**不要提交**：`.env`、真实的 `bot.json`、`*.log`、`*.db` / `*.db-*`、`sessions.json`、`usage.json`、`backup/`、`video_cache/`、`workspace/style/`、`workspace/*.svg`，以及本机 DSH 会话、SSH 私钥、API key、真实 QQ 号和聊天记录。`.gitignore` 已默认排除它们。

不要把整个 `C:\AreaNo.1\DSH` 或 `_tmp` 目录加进 git——里面有密钥、服务器信息和测试脚本。

## 工作流程

1. 先 `git pull`，读 `HANDOFF.md` 和要改的代码。
2. 小步修改，别改无关文件。机器人人设只有用户明确要求时才改。
3. 验证：
   - `python -m py_compile core.py bridge.py stylecard.py`
   - 有 DSH 环境时可以跑 `python selftest.py`（不经过 QQ，直接调用一次 DSH）
4. 把本次改动、验证结果和下一步写进 `HANDOFF.md`。
5. `git status` 确认没有敏感文件，commit 并 push 到 `main`。
6. **部署需要服务器的 SSH 权限**。家里没有权限就只 push，告诉用户哪台有权限的机器需要拉取并部署。部署后确认 `QQBotConsole` 是 Running，日志里有 `桥接启动` 和 `NapCat 已连接`。

## 运行注意

- `core.py` / `bridge.py` 改动后需要重启桥接任务；只改 `workspace/AGENTS.md` 不需要重启（每次调用 DSH 都会重新读）。
- 服务器上的 `bot.json` 可能有与仓库默认值不同的本机设置（例如识图的中转地址和 key 环境变量），**以服务器上的 `bot.json` 为准**，别用仓库里的 `bot.example.json` 覆盖它。
- 不要打印或提交任何 key。服务器地址、SSH key、QQ 号由用户在本地提供。
