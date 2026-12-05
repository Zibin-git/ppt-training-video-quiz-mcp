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

## 隔离模型（scope + tier）

MCP stdio 协议本身不带用户身份，所以**调用方必须显式传 `scope`**（用户 ID 或会话 ID）。同一个任务链路上所有工具传同一个 scope；不传时用 `PPTVS_DEFAULT_SCOPE`（默认 `default`），和历史任务完全兼容。

- 每个 scope 有独立的 `tasks/`、`storage/`、`uploads/` 子目录（default scope 仍用根目录，历史产物无需迁移）。
- `list_tasks`、`list_artifacts` 只返回当前 scope；`get_task_status`、`get_quiz`、`get_artifact` 跨 scope 一律返回 `TASK_NOT_FOUND`，不泄露任务是否存在。
- `upload_id` 也带 scope，A 用户的上传记录不能被 B 用户拿去分析。
- `idempotency_key` 只在同 scope 内去重，不同用户用相同 key 不会互相命中。
- 文件读取白名单可按 scope 收窄：`PPTVS_SCOPE_PATHS=alice=D:/ppt/alice;bob=D:/ppt/bob`。

时间隔离由档位控制（环境变量，进程启动时生效）：

| 配置 | 免费档 `free`（默认） | 付费档 `paid` |
|---|---|---|
| 全局并发任务 | 1 | `PPTVS_MAX_PARALLEL`，默认 4 |
| 单次 scope 并发 | 1 | `PPTVS_TENANT_MAX_PARALLEL`，默认 2 |
| LLM 调用最小间隔 | `PPTVS_MIN_CALL_INTERVAL`，默认 1.5 秒 | 0 |
| 跨进程互斥 | 任务级文件锁 | 无（允许并行） |
| 429 退避 | 保留（2/5/8 秒） | 保留 |

免费档用全局单 worker + 文件锁保证即使启动了多个 server 进程也不会重叠调用；付费档取消强制间隔并开多 worker，但单个 scope 仍有配额，避免一个用户占满所有槽位。`health` 会返回 `tier`、`global_parallel`、`tenant_parallel`、`min_call_interval` 和 `scheduler.active_by_scope`，可用来核对当前策略。

如果多个进程共用同一组宿主挂载目录，重启恢复默认会扫描全部 scope；可设 `PPTVS_RECOVER_SCOPE=alice` 让每个进程只恢复自己负责的 scope。此外只有 `updated_at` 超过 `PPTVS_STALE_TASK_SECONDS`（默认 900 秒）的 queued/running 任务才会被标为中断，刚启动的另一个进程不会把正在跑的任务误杀。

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

## Docker 方式（推荐，WorkBuddy 当前使用）

镜像已按 stdio 模式构建，MCP 协议走 stdin/stdout，不监听端口：

```powershell
docker build -t pptquiz-mcp:latest .
```

`C:\Users\hezb\.workbuddy\mcp.json` 的配置：

```json
"pptquiz": {
  "type": "stdio",
  "command": "docker",
  "args": [
    "run", "-i", "--rm",
    "--env-file", "C:/Users/hezb/.workbuddy/secrets/pptvs.env",
    "-v", "D:/Users/Hezb/WorkBuddy/ppt-mcp-share:/ppt:ro",
    "-v", "D:/Users/Hezb/WorkBuddy/ppt-mcp-share/storage:/app/storage",
    "pptquiz-mcp:latest"
  ]
}
```

要点：
- **必须 `-i`**，否则 stdio 会话会立刻断开。
- **密钥用 `--env-file`**，文件在仓库外（含 `ZHIPU_API_KEY=...`），不进镜像、不进 Git。`-e ZHIPU_API_KEY` 在 MCP 客户端拉起子进程时不会继承宿主环境变量，因此不可用。
- **路径映射**：宿主 `D:\Users\Hezb\WorkBuddy\ppt-mcp-share` 挂到容器 `/ppt`（只读）。调用 `parse_ppt_from_path` 既可传容器路径 `/ppt/xxx.pptx`，也可直接传**宿主绝对路径**（如 `D:/Users/Hezb/WorkBuddy/ppt-mcp-share/xxx.pptx`），服务端通过 `PPTVS_HOST_SHARE` 自动映射。容器的 `/app/storage` 挂到宿主 `ppt-mcp-share/storage`，任务与产物落在宿主目录，容器 `--rm` 后不丢失。
- **产物演示/下载**：`get_artifact` 返回里同时给出 `path`（容器路径）和 `host_path`（Windows 可打开路径）。用 `host_path` 在 WorkBuddy 中预览或下载 HTML / zip / mp4。
- **历史产物持久化与检索**：容器 `--rm` 不丢数据，靠三个宿主挂载卷——`ppt-mcp-share`（输入 PPT，挂 `/ppt`）、`ppt-mcp-share/storage`（产物，挂 `/app/storage`）、`ppt-mcp-share/tasks`（任务元数据与日志，挂 `/app/tasks`）。三者缺一都会导致"文件存了但找不到"。`list_artifacts` 扫描真实文件并返回每个产物的 `host_path`，可在会话任意时刻按 state 过滤找回历史生成物；已验证新容器启动后仍可检索。`get_artifact` 的 meta/log 走 `/app/tasks` 映射，产物走 `/app/storage` 映射。
- 先调用 `describe_paths` 可让 agent 自己拿到当前是 docker 还是 native 模式、三个共享目录和映射规则。
- 修改 `mcp.json` 后需要在 WorkBuddy 连接器界面重新 Trust，或重启 WorkBuddy 才会加载新配置。注意：不重启时当前会话仍是旧进程。

容器化自检（真实 MCP stdio 客户端经 `docker run -i`）：

```powershell
.\.venv\Scripts\python.exe tests\mcp_client_docker.py
```

## 原生 Python 方式（备用）

编辑 `C:\Users\hezb\.workbuddy\mcp.json`：

```json
"pptquiz": {
  "type": "stdio",
  "command": "D:/Users/Hezb/WorkBuddy/ppt-training-video-quiz-mcp/.venv/Scripts/python.exe",
  "args": ["-m", "pptquiz.mcp_server"]
}
```

保存后需要在 WorkBuddy 的连接器管理界面点一次 **Trust / 信任**，新 MCP 才会加载。密钥用 `setx` 设到 Windows 用户环境变量即可，不要写进 `mcp.json`。

## MCP 工具

| 工具 | 作用 |
|---|---|
| `usage_guide` | **第一步调用**：返回可调要求与 MCP 固定能力的勾选表、默认值和推荐流程 |
| `progress_html` | 生成/刷新实时进度页，返回宿主路径供结果区预览 |
| `health` | 检查 provider、密钥、FFmpeg 状态 |
| `describe_paths` | 返回宿主/容器路径映射规则，agent 据此决定怎么传文件、去哪打开产物 |
| `parse_ppt_from_path` | 解析本地 `.pptx`（stdio 模式推荐），可传容器路径或宿主绝对路径 |
| `parse_ppt_base64` | 解析 base64 上传的 `.pptx` |
| `analyze_slides` | 用默认 LLM 生成 key_points 和故事链（旧路径） |
| `validate_analysis` | 提交前自检 agent 产出的 analysis/stories/quiz，返回 valid/errors/fingerprint |
| `start_generation` | 提交异步生成任务，返回 `task_id`；`analysis_source="agent"` 走严格契约 |
| `get_task_status` | 查询进度、日志、视频列表、考核题 |
| `list_tasks` | 列出任务（仅元数据） |
| `list_artifacts` | 列出所有任务实际存在的生成物及宿主路径，可按 state 过滤 |
| `wait_for_task` | 等待任务进入终态 |
| `get_quiz` | 返回考核题 |
| `get_artifact` | 定位 zip / html / quiz / mp4 等产物 |

**所有 14 个工具都接受可选参数 `scope`**，同一个会话内保持一致即可跨工具看到自己的任务与产物。

### 默认 Prompt 与勾选表（第一步读这里）

不用每次手写长 prompt。先调用 `usage_guide(scope)`，它会返回两张勾选表；agent 直接渲染给用户勾选，未勾选项用默认值：

```text
可调要求（可勾选）
- [x] 会话隔离 ID（必填）        scope
- [ ] 演讲标题                  start_generation.title
- [ ] 分析重点                  focus
- [ ] 故事数量                  stories 长度（建议 4-6，上限 12）
- [x] 生成考核题                quiz_enabled
- [x] 题目数量（默认 6）         quiz_count
- [x] 题型 mixed                quiz_type
- [ ] 画面比例 16:9             aspect（9:16 / 1:1）
- [ ] 校验失败自动回退默认 LLM   on_invalid=fallback（会产生费用，默认 reject）
- [x] 重试幂等键                idempotency_key
- [ ] 记录本次分析模型名         analysis_model

MCP 固定提供（已勾选，不可改）
- [x] PPT 逐页文本解析
- [x] 结构化契约校验（v1）
- [x] 出图、TTS 与视频合成
- [x] HTML 与 zip 打包
- [x] 任务状态机与日志
- [x] scope 隔离与路径白名单
- [x] 幂等与内容指纹
- [x] 免费串行 / 付费并行调度
- [x] 产物持久化与历史找回
```

同一份清单通过三种方式暴露，宿主支持哪种就用哪种：

| 入口 | 形态 | 适用 |
|---|---|---|
| `usage_guide(scope)` 工具 | 结构化 JSON | 所有宿主，包括 WorkBuddy |
| `ppt_quiz_workflow` prompt | 标准 MCP prompt | 宿主支持 prompts 时可直接取用 |
| `pptquiz://usage` resource | 机器可读 JSON | 宿主支持 resources 时按需读取 |

清单由 `pptquiz/usage.py` 单一维护，默认值和数量上限直接读 `config` / `contract`，不会与真实工具签名脱节。agent 把用户勾选的 id 按表中 `param` 字段映射到工具参数即可。

### 实时进度页与结果区预览

MCP 是 stdio 子进程，协议里没有"命令宿主打开边栏"的原语，所以自动打开拆成两步：

1. **MCP 侧**：`start_generation` 返回 `data.progress_html_path`；worker 在每次状态或日志变化时重写这个 HTML。页面每 3 秒自动刷新，显示 11 步时间线、当前阶段、故事进度和日志尾部。
2. **Agent 侧**：拿到 `task_id` 和路径后立刻用宿主的产物预览能力打开该 HTML——在 WorkBuddy 中会出现在右侧结果区的「网页」页签。server 的 `instructions` 已写明这一步，agent 会自动执行；任务结束后再展示 `get_artifact` 的最终产物。

运行中也可随时调用 `progress_html(task_id, scope)` 刷新并重新拿到路径。进度页写在 `storage/<scope>/<task_id>/progress.html`，随任务一起持久化。

典型调用顺序（旧路径，MCP 自己做分析）：

```text
parse_ppt_from_path(scope="user-A") → analyze_slides(scope="user-A")
→ start_generation(scope="user-A", idempotency_key="ppt-v1")
→ get_task_status / wait_for_task(scope="user-A") → get_artifact(scope="user-A")
```

### Agent 主模型做结构化分析（推荐）

LLM 推理交给 agent 自己的主模型，MCP 只保留确定性工作：严格校验、出图、TTS、视频合成、HTML/zip、任务状态与产物找回。这样要点/故事链/题目由更强的模型产出，同时不丢幂等、隔离和历史产物能力。

```text
parse_ppt_from_path(scope="user-A")
→ agent 自己读逐页文本，产出 analysis / stories / quiz
→ validate_analysis(..., scope="user-A")             # 先看 valid / errors
→ start_generation(..., analysis_source="agent",
                   analysis_model="当前主模型",
                   quiz=quiz, scope="user-A")         # 校验通过后入队
→ get_task_status / wait_for_task → get_artifact
```

契约要点（`pptquiz/contract.py`，版本 1）：

- `analysis.key_points` 非空，每项 `id` 正整数且唯一、`text` 非空、`slides` 可选。
- 每个 `stories[].point_ids` 必须引用已存在的要点 id；**悬空 id 直接报错，不再静默丢弃**。
- `quiz.questions` 每题至少 2 个选项，`answer` 必须落在选项 key 内，单选 1 个、多选 ≥2 个；`point_id` 若非 0 必须存在。
- 校验失败默认返回 `INVALID_ARGUMENT` 且**不入队**；传 `on_invalid="fallback"` 时，用默认 LLM 在入队前重做分析与出题（需同时传 `slides` 或 `upload_id`），不会留下半成品视频。
- agent 提供的 quiz 在入队前已校验，worker 跳过 LLM 出题，任务 meta 里 `quiz_source="agent"`。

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

旧路径（legacy）的键派生规则保持不变。agent 路径会把 `scope + key + 内容指纹` 一起 hash：**同一个 key 但 analysis/stories/quiz 内容不同，会得到不同 task_id**，不会误命中旧任务。返回值新增 `analysis_source` 与 `input_fingerprint`，任务 meta 新增 `analysis_model`、`input_fingerprint`、`quiz_source`。

## 任务与产物目录

- 任务元数据：`tasks/<task_id>.json`（非 default scope 为 `tasks/s-<scope哈希>/<task_id>.json`）
- 任务日志：`tasks/<task_id>.log`
- 产物：`storage/<task_id>/`（视频、`presentation.html`、`presentation_bundle.zip`）
- 上传解析结果：`uploads/<upload_id>.json`（同样按 scope 分目录）

这些目录都已在 `.gitignore` 中。Docker 模式下它们分别位于宿主 `ppt-mcp-share/tasks` 和 `ppt-mcp-share/storage`，跨容器重启保留；在 chat 中用 `list_artifacts(scope=...)` 即可找回当前 scope 的历史产物。

## 状态

已推送到 `https://github.com/Zibin-git/ppt-training-video-quiz-mcp`。本轮隔离改造完成后需再提交推送。
