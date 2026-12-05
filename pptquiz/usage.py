# -*- coding: utf-8 -*-
"""Single source of truth for the agent-facing usage checklist.

The MCP exposes this in three places so every host can reach it:
  * ``usage_guide`` tool   - always callable, even on hosts without prompt/resource support
  * ``ppt_quiz_workflow`` prompt - standard MCP prompt for capable hosts
  * ``pptquiz://usage`` resource  - machine-readable JSON capability manifest

Nothing here performs IO or LLM work; values are derived from config/contract
so the checklist cannot drift away from the real tool signature.
"""
import json

from . import config, contract

# ---------------------------------------------------------------- adjustable
# ``checked`` is the pre-ticked default. Users tick/untick, the agent maps each
# selected id to ``param`` when calling start_generation / validate_analysis.
ADJUSTABLE = [
    {
        "id": "scope",
        "label": "会话隔离 ID（必填）",
        "checked": True,
        "default": config.DEFAULT_SCOPE,
        "allowed": "字母/数字/._@:-，1-128 字符",
        "param": "所有工具的 scope",
        "effect": "同一会话所有工具传同一个值；不同 scope 的任务、上传、产物互不可见",
    },
    {
        "id": "title",
        "label": "演讲标题",
        "checked": False,
        "default": "PPT 视频演讲",
        "allowed": "不超过 80 字符",
        "param": "start_generation.title",
        "effect": "封面和 HTML 标题；不勾则用默认值",
    },
    {
        "id": "focus",
        "label": "分析重点",
        "checked": False,
        "default": "（空，由主模型按 PPT 自行判断）",
        "allowed": "自由文本",
        "param": "validate/fallback 的 focus",
        "effect": "引导你的主模型围绕指定重点组织要点；回退时也会传给默认 LLM",
    },
    {
        "id": "story_count",
        "label": "故事数量",
        "checked": False,
        "default": "由你的主模型决定（建议 4-6）",
        "allowed": "1-%d" % contract.MAX_STORIES,
        "param": "stories 数组长度",
        "effect": "视频切分粒度；不勾则按内容自然分段",
    },
    {
        "id": "quiz_enabled",
        "label": "生成考核题",
        "checked": True,
        "default": config.QUIZ_ENABLED,
        "allowed": "true / false",
        "param": "start_generation.quiz_enabled",
        "effect": "关闭后不生成 quiz 页与题目",
    },
    {
        "id": "quiz_count",
        "label": "题目数量",
        "checked": True,
        "default": config.QUIZ_COUNT,
        "allowed": "1-%d（建议 3-10）" % contract.MAX_QUESTIONS,
        "param": "start_generation.quiz_count",
        "effect": "quiz 页数；agent 自带 quiz 时以实际题目数为准",
    },
    {
        "id": "quiz_type",
        "label": "题型",
        "checked": True,
        "default": config.QUIZ_TYPE,
        "allowed": "mixed / single / multiple",
        "param": "start_generation.quiz_type",
        "effect": "单选、多选或混合；agent 自带 quiz 时由题目自身决定",
    },
    {
        "id": "aspect",
        "label": "画面比例",
        "checked": False,
        "default": "16:9",
        "allowed": "16:9 / 9:16 / 1:1",
        "param": "start_generation.aspect",
        "effect": "出图尺寸和视频比例；不勾用 16:9",
    },
    {
        "id": "on_invalid",
        "label": "校验失败自动回退默认 LLM",
        "checked": False,
        "default": "reject",
        "allowed": "reject / fallback",
        "param": "start_generation.on_invalid",
        "effect": "勾选 fallback 会在入队前调用智谱重做分析和出题（产生费用）；默认 reject 直接拒绝且不入队",
    },
    {
        "id": "idempotency_key",
        "label": "重试幂等键",
        "checked": True,
        "default": "（留空则每次都是新任务）",
        "allowed": "不超过 128 字符",
        "param": "start_generation.idempotency_key",
        "effect": "同一内容重试务必复用同一个键，避免重复计费；agent 路径会再叠加内容指纹",
    },
    {
        "id": "analysis_model",
        "label": "记录本次分析模型名",
        "checked": False,
        "default": "（空）",
        "allowed": "自由文本",
        "param": "start_generation.analysis_model",
        "effect": "写入任务 meta，便于追溯这次分析用的是哪个主模型",
    },
]

# -------------------------------------------------------------------- fixed
# These are deliberately NOT parameters. Presented pre-ticked and locked so
# users know what the MCP guarantees regardless of their choices.
FIXED = [
    {
        "id": "parse",
        "label": "PPT 逐页文本解析",
        "detail": "标准库 OOXML 解析，按页返回文本；不可替换为 agent 摘要",
    },
    {
        "id": "contract",
        "label": "结构化契约校验",
        "detail": "v%d：必填字段、id 唯一、point_ids 可引用、答案合法；入队前拦截"
                  % contract.VERSION,
    },
    {
        "id": "media",
        "label": "出图、TTS 与视频合成",
        "detail": "逐故事配图、字幕语音、ffmpeg 合成；需要字节流落盘和密钥，留在 server",
    },
    {
        "id": "html",
        "label": "HTML 与 zip 打包",
        "detail": "统一模板，自包含离线可演示，内置翻页与判分",
    },
    {
        "id": "state",
        "label": "任务状态机与日志",
        "detail": "queued/running/done/failed/interrupted，含阶段进度与日志尾部",
    },
    {
        "id": "isolation",
        "label": "scope 隔离与路径白名单",
        "detail": "任务/上传/产物按 scope 分目录；宿主与容器路径映射",
    },
    {
        "id": "idempotency",
        "label": "幂等与内容指纹",
        "detail": "uuid5 任务 ID + SHA-256 内容指纹，同 key 不同内容不再误命中",
    },
    {
        "id": "scheduling",
        "label": "免费串行 / 付费并行调度",
        "detail": "免费档全局单 worker + 最小间隔 + 跨进程文件锁；付费档多 worker + 每 scope 配额",
    },
    {
        "id": "persistence",
        "label": "产物持久化与历史找回",
        "detail": "list_artifacts 跨会话列出历史产物及宿主路径",
    },
]

FLOW = [
    "usage_guide → 把勾选表给用户确认，未勾选项用默认值",
    "health → 确认密钥、provider、ffmpeg 和当前档位",
    "parse_ppt_from_path（或 parse_ppt_base64）→ 拿到逐页文本",
    "【你的主模型】按勾选要求产出 analysis / stories / quiz；公式在文本层丢失时用文字描述，不猜测",
    "validate_analysis → valid=false 就按 errors 修正；只有勾选 fallback 才走默认 LLM",
    "start_generation(analysis_source='agent', quiz=..., scope=..., idempotency_key=...) → task_id",
    "wait_for_task → get_artifact(kind='html'/'zip'/'mp4:1') → 给出可演示与可下载链接",
]


def defaults() -> dict:
    """Current deployment defaults, read from the live config/contract."""
    return {
        "scope": config.DEFAULT_SCOPE,
        "tier": config.llm_tier(),
        "global_parallel": config.global_parallel(),
        "tenant_parallel": config.tenant_parallel(),
        "min_call_interval": config.min_call_interval(),
        "quiz_enabled": config.QUIZ_ENABLED,
        "quiz_count": config.QUIZ_COUNT,
        "quiz_type": config.QUIZ_TYPE,
        "contract_version": contract.VERSION,
        "limits": {
            "key_points": contract.MAX_POINTS,
            "stories": contract.MAX_STORIES,
            "questions": contract.MAX_QUESTIONS,
            "options": contract.MAX_OPTIONS,
        },
    }


def guide(scope=None) -> dict:
    """Full capability manifest with checkbox lists, ready for an agent to render."""
    return {
        "ok": True,
        "scope": scope or config.DEFAULT_SCOPE,
        "version": contract.VERSION,
        "how_to_use": (
            "把 adjustable 渲染成勾选表给用户：checked=true 是默认勾选，用户可改；"
            "未勾选项使用 default。把用户勾选的 id 按 param 映射到工具参数。"
            "fixed 全部预勾选且不可改，只用于告知用户 MCP 固定提供什么。"
        ),
        "checklist": {
            "adjustable": ADJUSTABLE,
            "fixed": [dict(item, checked=True, locked=True) for item in FIXED],
        },
        "defaults": defaults(),
        "recommended_flow": FLOW,
        "agent_responsibility": (
            "读逐页文本后产出 analysis/stories/quiz，用 validate_analysis 自检，"
            "再用 analysis_source='agent' 提交。"
        ),
        "mcp_responsibility": (
            "校验、出图、TTS、视频合成、HTML/zip、任务状态、scope 隔离、幂等、调度与产物找回。"
        ),
    }


def _checkbox_rows(items) -> list:
    rows = []
    for item in items:
        mark = "x" if item.get("checked") else " "
        suffix = "（不可改）" if item.get("locked") else ""
        rows.append("- [%s] **%s**%s：%s" % (
            mark, item["label"], suffix, item.get("effect") or item.get("detail", "")
        ))
    return rows


def prompt_text(data=None) -> str:
    """Render the checklist as a ready-to-use prompt for an agent."""
    d = data or guide()
    lines = [
        "你是 WorkBuddy agent，请用 ppt-training-video-quiz-mcp 把我的 PPT 做成带考核题的演讲页面。",
        "",
        "## 你负责（主模型）",
        d["agent_responsibility"],
        "",
        "## MCP 固定提供，不需要你实现，也不需要我选择",
    ]
    lines += _checkbox_rows(d["checklist"]["fixed"])
    lines += ["", "## 可调要求（请让我勾选，未勾选的用默认值）"]
    lines += _checkbox_rows(d["checklist"]["adjustable"])
    lines += ["", "## 执行顺序"]
    lines += ["%d. %s" % (i, step) for i, step in enumerate(d["recommended_flow"], 1)]
    lines += [
        "",
        "注意：公式在 PPT 文本层大量丢失时用文字描述并标注，不要猜测；"
        "同一会话所有工具必须传同一个 scope；重试同一内容必须复用同一个 idempotency_key。",
    ]
    return "\n".join(lines)


def resource_json(data=None) -> str:
    """Machine-readable manifest for the pptquiz://usage resource."""
    return json.dumps(data or guide(), ensure_ascii=False, indent=2)
