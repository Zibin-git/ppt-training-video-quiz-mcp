# ppt-training-video-quiz-mcp

MCP 版 PPT 培训视频 + 考核题生成器。这是**独立新仓库**，不修改原来的 `ppt-training-video-quiz` 仓库。

## 架构（B 方案）

```text
MCP client (WorkBuddy)
        │  stdio
        ▼
pptquiz/mcp_server.py     ← FastMCP 工具层
        │ 直接函数调用
        ▼
pptquiz/service.py        ← 任务队列 / 状态 / 产物
        │
        ├── ppt_parser.py      解析 PPTX
        ├── story_engine.py    要点与故事链、口播脚本
        ├── quiz_engine.py     考核题（含本地兜底）
        ├── scene_engine.py    逐句 TTS + 出图 + FFmpeg 合成
        ├── presentation.py    HTML 翻页与答题页
        └── llm.py             可插拔 LLM/图像 provider
```

没有 HTTP server，也没有 Web UI。所有能力通过 MCP tools 暴露。

## 本地安装（PowerShell）

```powershell
cd D:\Users\Hezb\WorkBuddy\ppt-training-video-quiz-mcp
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e .
```

配置智谱 key（新开终端后生效）：

```powershell
setx ZHIPU_API_KEY "你的智谱key"
```

或复制 `.env.example` 为 `.env` 并填入 key（`.env` 已 gitignore）。不配 key 也能启动和分析/出题（使用本地兜底），但不能真实生成视频和出图。

### 本地文件读取白名单

`parse_ppt_from_path` 只能读取白名单目录，默认是仓库根目录和用户主目录。需要读其它位置时（例如 Docker 挂载卷）：

```powershell
setx PPTVS_ALLOWED_PATHS "D:/ppt;D:/shared"
```

多个目录用分号分隔。越界路径返回 `PATH_NOT_ALLOWED`，不会读取文件。

## 离线自检

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 接入 WorkBuddy

编辑 `C:\Users\hezb\.workbuddy\mcp.json`，在 `mcpServers` 下加入：

```json
"pptquiz": {
  "command": "D:/Users/Hezb/WorkBuddy/ppt-training-video-quiz-mcp/.venv/Scripts/python.exe",
  "args": ["-m", "pptquiz.mcp_server"]
}
```

保存后需要在 WorkBuddy 的连接器管理界面点一次 **Trust / 信任**，新 MCP 才会加载。密钥用 `setx` 设到 Windows 用户环境变量即可，不要写进 `mcp.json`。

## MCP 工具

| 工具 | 作用 |
|---|---|
| `health` | 检查 provider、密钥、FFmpeg 状态 |
| `parse_ppt_from_path` | 解析本地 `.pptx`（stdio 模式推荐） |
| `parse_ppt_base64` | 解析 base64 上传的 `.pptx` |
| `analyze_slides` | 生成 key_points 和故事链 |
| `start_generation` | 提交异步生成任务，返回 `task_id` |
| `get_task_status` | 查询进度、日志、视频列表、考核题 |
| `list_tasks` | 列出任务 |
| `wait_for_task` | 等待任务进入终态 |
| `get_quiz` | 返回考核题 |
| `get_artifact` | 定位 zip / html / quiz / mp4 等产物 |

典型调用顺序：

```text
parse_ppt_from_path → analyze_slides → start_generation → get_task_status / wait_for_task → get_artifact
```

### 统一返回结构

所有工具都返回同一个结构，成功与失败可从 `ok` 判断：

```json
{"ok": true, "data": {"task_id": "..."}, "error": null}
{"ok": false, "data": null, "error": {"code": "PATH_NOT_ALLOWED", "message": "...", "retryable": false}}
```

`error.retryable=false` 表示必须改参数或先配置密钥才能重试；`true` 表示原样重试可能成功。常见 code：`INVALID_ARGUMENT`、`FILE_NOT_FOUND`、`PATH_NOT_ALLOWED`、`INVALID_FILE_FORMAT`、`FILE_TOO_LARGE`、`UPLOAD_NOT_FOUND`、`TASK_NOT_FOUND`、`ARTIFACT_NOT_FOUND`、`ARTIFACT_TOO_LARGE`、`PARSE_FAILED`、`IO_ERROR`、`INTERNAL_ERROR`。

### 幂等重试

`start_generation` 支持 `idempotency_key`：相同 key 始终映射到同一个 task_id，重复提交不会重新排队、不会重复计费。智能体在网络抖动后重试时，应对同一批内容复用同一个 key。返回的 `data.idempotent` 为 `true` 表示命中已有任务。

```text
start_generation(..., idempotency_key="ppt-v1-2026") → {"task_id": "...", "idempotent": false}
再次相同调用                                        → {"task_id": 同上, "idempotent": true}
```

## 任务与产物目录

- 任务元数据：`tasks/<task_id>.json`
- 任务日志：`tasks/<task_id>.log`
- 产物：`storage/<task_id>/`（视频、`presentation.html`、`presentation_bundle.zip`）

这些目录都已在 `.gitignore` 中。

## 状态

目前仅在本地调试，**尚未推送到 GitHub**。调试通过后可以新建独立 public/private 仓库并推送。
