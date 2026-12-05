# -*- coding: utf-8 -*-
"""MCP server for PPT Training Video + Assessment (service-layer edition).

Every tool returns a uniform envelope:
    {"ok": true,  "data": <payload>, "error": null}
    {"ok": false, "data": null, "error": {"code", "message", "retryable"}}

``retryable=false`` means the agent must change arguments (or configure a key)
before calling again; ``true`` means an identical call may succeed later.
"""
import functools
from typing import Any, Callable, Optional

from mcp.server.fastmcp import FastMCP

from . import service, usage

mcp = FastMCP(
    "ppt-training-video-quiz-mcp",
    instructions=(
        "第一步先调用 usage_guide(scope) 拿到可调/固定能力勾选表，展示给用户勾选；"
        "未勾选项用默认值。宿主支持时也可读取 ppt_quiz_workflow prompt 或 pptquiz://usage resource。"
        "把 PPT 转成带考核题的演讲视频。工具直接调用本地服务层，不依赖 HTTP 服务。"
        "每个工具统一返回 {ok, data, error}；error 含 code/message/retryable。"
        "生成是异步任务：先 start_generation 拿到 task_id，再用 get_task_status 或 "
        "wait_for_task 查看进度；最终产物用 get_artifact 获取。"
        "提交后立刻调用 progress_html(task_id) 拿到 host_path，并用宿主的产物预览能力"
        "（结果区 / 预览面板）打开这个 HTML，让用户实时看到步骤和进度；"
        "该页每 3 秒自动刷新，任务结束后再展示最终产物。"
        "对同一批内容重试用相同 idempotency_key，避免重复计费。"
        "每个工具都要传同一个 scope（用户/会话标识）：不同 scope 的任务、上传和产物互相不可见。"
        "免费档全局串行并强制调用间隔；付费档按配置并行，但每个 scope 有并发配额。"
        "结构化分析可交给 agent 主模型：parse_ppt_* 拿到逐页文本后自行产出 "
        "analysis/stories/quiz，用 validate_analysis 自检，再用 "
        "start_generation(analysis_source='agent') 提交。MCP 只保留确定性工作："
        "校验、出图、TTS、视频合成、HTML/zip、任务状态与产物找回。"
        "校验失败默认拒绝；on_invalid='fallback' 则在入队前用默认 LLM 重做。"
    ),
)


def envelope(func: Callable) -> Callable:
    """Wrap a tool so all outcomes share one response shape."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return {"ok": True, "data": func(*args, **kwargs), "error": None}
        except service.ToolError as exc:
            return {
                "ok": False,
                "data": None,
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "retryable": exc.retryable,
                },
            }
        except Exception as exc:
            return {
                "ok": False,
                "data": None,
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "%s: %s" % (type(exc).__name__, str(exc)[:300]),
                    "retryable": False,
                },
            }
    return wrapper


def main():
    """Run the MCP server over stdio (for WorkBuddy / Claude Desktop)."""
    service.ensure_worker()
    mcp.run(transport="stdio")


@mcp.tool()
@envelope
def usage_guide(scope: Optional[str] = None) -> dict[str, Any]:
    """第一步调用：返回可调要求与 MCP 固定能力的勾选表、默认值和推荐流程。"""
    return usage.guide(scope=scope)


@mcp.prompt()
def ppt_quiz_workflow() -> str:
    """标准使用 prompt：可调项勾选表、MCP 固定项与执行顺序，供宿主直接取用。"""
    return usage.prompt_text()


@mcp.resource("pptquiz://usage")
def usage_manifest() -> str:
    """机器可读能力清单：可调项、固定项、当前默认值与推荐流程。"""
    return usage.resource_json()


@mcp.tool()
@envelope
def health(scope: Optional[str] = None) -> dict[str, Any]:
    """检查健康状态、密钥、provider、隔离 namespace 与调度档位。"""
    return service.health(scope=scope)


@mcp.tool()
@envelope
def describe_paths(scope: Optional[str] = None) -> dict[str, Any]:
    """返回宿主/容器路径映射规则、scope 与档位配置，agent 据此决定怎么传文件。"""
    return service.config.describe_paths(scope=scope)


@mcp.tool()
@envelope
def parse_ppt_from_path(path: str, scope: Optional[str] = None) -> dict[str, Any]:
    """解析允许目录内的本机 .pptx，返回 upload_id 和逐页文本；上传记录归属于 scope。"""
    return service.parse_ppt_path(path, scope=scope)


@mcp.tool()
@envelope
def parse_ppt_base64(name: str, data: str, scope: Optional[str] = None) -> dict[str, Any]:
    """解析 base64 编码的 .pptx（可带 data URL 前缀），上传记录归属于 scope。"""
    return service.parse_ppt_base64(name, data, scope=scope)


@mcp.tool()
@envelope
def analyze_slides(
    upload_id: Optional[str] = None,
    slides: Optional[list[dict[str, Any]]] = None,
    focus: str = "",
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """把幻灯片分析成 key_points 与故事链；upload_id 必须属于当前 scope。"""
    return service.analyze(upload_id=upload_id, slides=slides, focus=focus, scope=scope)


@mcp.tool()
@envelope
def validate_analysis(
    analysis: dict[str, Any],
    stories: list[dict[str, Any]],
    quiz: Optional[dict[str, Any]] = None,
    slide_count: int = 0,
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """提交前自检 agent 产出的结构化分析：返回 valid/errors/normalized/fingerprint，不排队、不调 LLM。"""
    return service.validate_analysis(
        analysis=analysis, stories=stories, quiz=quiz,
        slide_count=slide_count, scope=scope,
    )


@mcp.tool()
@envelope
def start_generation(
    stories: list[dict[str, Any]],
    analysis: Optional[dict[str, Any]] = None,
    title: str = "PPT 视频演讲",
    aspect: str = "16:9",
    slide_count: int = 0,
    quiz_enabled: bool = True,
    quiz_count: int = 6,
    quiz_type: str = "mixed",
    idempotency_key: Optional[str] = None,
    scope: Optional[str] = None,
    quiz: Optional[dict[str, Any]] = None,
    analysis_source: str = "legacy",
    on_invalid: str = "reject",
    slides: Optional[list[dict[str, Any]]] = None,
    upload_id: Optional[str] = None,
    focus: str = "",
    analysis_model: str = "",
) -> dict[str, Any]:
    """提交生成任务并返回 task_id。analysis_source='agent' 时严格校验 agent 产物；MCP 只做确定性生产。"""
    return service.start_generation(
        stories=stories,
        analysis=analysis,
        title=title,
        aspect=aspect,
        slide_count=slide_count,
        quiz_enabled=quiz_enabled,
        quiz_count=quiz_count,
        quiz_type=quiz_type,
        idempotency_key=idempotency_key,
        scope=scope,
        quiz=quiz,
        analysis_source=analysis_source,
        on_invalid=on_invalid,
        slides=slides,
        upload_id=upload_id,
        focus=focus,
        analysis_model=analysis_model,
    )


@mcp.tool()
@envelope
def progress_html(task_id: str, scope: Optional[str] = None) -> dict[str, Any]:
    """生成并刷新任务实时进度页（每 3 秒自动刷新），返回宿主路径供结果区预览。"""
    return service.progress_html(task_id, scope=scope)


@mcp.tool()
@envelope
def get_task_status(task_id: str, scope: Optional[str] = None) -> dict[str, Any]:
    """查询任务状态、阶段、进度、日志尾部、视频列表和考核题；跨 scope 返回 TASK_NOT_FOUND。"""
    return service.get_status(task_id, scope=scope)


@mcp.tool()
@envelope
def list_tasks(scope: Optional[str] = None) -> dict[str, Any]:
    """只列出当前 scope 的任务，按创建时间倒序。"""
    return service.list_tasks(scope=scope)


@mcp.tool()
@envelope
def list_artifacts(state: Optional[str] = None, scope: Optional[str] = None) -> dict[str, Any]:
    """只列出当前 scope 的生成物及宿主路径，可按 state 过滤；用于找回历史产物。"""
    return service.list_artifacts(state=state, scope=scope)


@mcp.tool()
@envelope
def wait_for_task(
    task_id: str,
    timeout: float = 120.0,
    interval: float = 2.0,
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """等待当前 scope 的任务进入终态或超时；timeout 上限 300 秒。"""
    return service.wait_for_task(task_id, timeout=timeout, interval=interval, scope=scope)


@mcp.tool()
@envelope
def get_quiz(task_id: str, scope: Optional[str] = None) -> dict[str, Any]:
    """返回当前 scope 任务的考核题（题目、选项、答案、解析）。"""
    return service.get_quiz(task_id, scope=scope)


@mcp.tool()
@envelope
def get_artifact(
    task_id: str,
    kind: str = "zip",
    as_base64: bool = False,
    scope: Optional[str] = None,
) -> dict[str, Any]:
    """定位当前 scope 的产物。kind: zip|html|quiz|meta|log|mp4|mp4:1；as_base64 仅适合小文件。"""
    return service.get_artifact(task_id, kind=kind, as_base64=as_base64, scope=scope)


if __name__ == "__main__":
    main()
