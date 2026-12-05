# -*- coding: utf-8 -*-
"""Core service layer for the MCP edition.

Everything here is importable and callable directly. There is no HTTP server,
no web UI and no dependency on the original ppt-training-video-quiz folder.
"""
import base64
import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional

from . import config, llm, ppt_parser, presentation, quiz_engine, story_engine

TASK_QUEUE: "queue.Queue[str]" = queue.Queue()
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False
_IDEMPOTENCY_LOCK = threading.Lock()
_MAX_UPLOAD_BYTES = 40 * 1024 * 1024
_MAX_BASE64_BYTES = 20 * 1024 * 1024
_MAX_IDEMPOTENCY_KEY = 128


class ToolError(ValueError):
    """Structured, caller-correctable error raised by the service layer.

    ``code`` is a stable machine identifier, ``retryable`` tells the agent
    whether repeating the exact same call can ever succeed.
    """

    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = bool(retryable)


# ------------------------------------------------------------------ helpers

def ensure_worker():
    """Recover stale tasks and start the single background worker exactly once."""
    global _WORKER_STARTED
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return
        for path in config.TASKS_DIR.glob("*.json"):
            try:
                meta = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if meta.get("state") in ("queued", "running"):
                meta["state"] = "interrupted"
                meta["stage"] = "已中断（服务重启）"
                save_meta(meta)
                write_log(meta.get("id", path.stem), "任务因服务重启被标记为中断")
        threading.Thread(target=_worker_loop, name="pptquiz-worker", daemon=True).start()
        _WORKER_STARTED = True


def meta_path(task_id: str) -> Path:
    return config.TASKS_DIR / (task_id + ".json")


def log_path(task_id: str) -> Path:
    return config.TASKS_DIR / (task_id + ".log")


def load_meta(task_id: str) -> Optional[dict]:
    if not UUID_RE.match(task_id or ""):
        return None
    path = meta_path(task_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def save_meta(meta: dict):
    meta["updated_at"] = time.time()
    meta_path(meta["id"]).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def write_log(task_id: str, text: str):
    with log_path(task_id).open("a", encoding="utf-8") as handle:
        handle.write(time.strftime("[%H:%M:%S] ") + str(text) + "\n")


def tail_log(task_id: str, lines: int = 30) -> str:
    path = log_path(task_id)
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])
    except Exception:
        return ""


def point_text_for(analysis: dict, ids) -> str:
    points = (analysis or {}).get("key_points") or []
    lookup = {int(p.get("id", 0)): p.get("text", "") for p in points if isinstance(p, dict)}
    return "\n".join(
        "- %s" % lookup.get(int(i), "")
        for i in (ids or [])
        if str(i).isdigit() and int(i) in lookup
    )


def bundle_zip(task_dir: Path, stories, title: str) -> Path:
    zpath = task_dir / "presentation_bundle.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        html_file = task_dir / "presentation.html"
        if html_file.exists():
            zf.write(html_file, "presentation.html")
        for story in stories:
            name = story.get("video_file", "")
            target = task_dir / name
            if name and target.exists():
                zf.write(target, name)
        zf.writestr(
            "使用说明.txt",
            "解压后双击 presentation.html 即可翻页演讲并答题。\n"
            "请保持所有 mp4 与 html 在同一目录。\n标题：%s\n" % title,
        )
    return zpath


# ------------------------------------------------------------------- health

def health() -> dict:
    return {
        "ok": True,
        "edition": config.EDITION,
        "key_present": llm.credentials_ready(),
        "provider": llm.get_llm_provider().name,
        "image_provider": llm.get_image_provider().name,
        "python": config.PYTHON.exists(),
        "ffmpeg": config.ffmpeg_available(),
        "voice": config.VOICE,
        "quiz_defaults": {
            "enabled": config.QUIZ_ENABLED,
            "count": config.QUIZ_COUNT,
            "type": config.QUIZ_TYPE,
        },
        "queued": TASK_QUEUE.qsize(),
        "sequential": True,
    }


# -------------------------------------------------------------- PPT parsing

def _slides_from_upload(upload_id: str):
    if not UUID_RE.match(upload_id or ""):
        raise ToolError("INVALID_ARGUMENT", "upload_id 格式无效：%s" % upload_id, False)
    path = config.UPLOADS / (upload_id + ".json")
    if not path.exists():
        raise ToolError("UPLOAD_NOT_FOUND", "上传记录不存在：%s" % upload_id, False)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ToolError("UPLOAD_UNREADABLE", "上传记录无法读取：%s" % exc, True) from exc
    slides = payload.get("slides")
    if not isinstance(slides, list) or not slides:
        raise ToolError("INVALID_FILE_FORMAT", "上传记录中没有幻灯片", False)
    return slides


def _store_upload(name: str, raw: bytes):
    if not raw:
        raise ToolError("INVALID_FILE_FORMAT", "文件为空，不是有效的 .pptx", False)
    if len(raw) > _MAX_UPLOAD_BYTES:
        raise ToolError("FILE_TOO_LARGE", "文件超过 40MB 上限", False)
    upload_id = str(uuid.uuid4())
    path = config.UPLOADS / (upload_id + ".pptx")
    path.write_bytes(raw)
    try:
        slides = ppt_parser.parse_pptx(path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        path.unlink(missing_ok=True)
        raise ToolError(
            "INVALID_FILE_FORMAT",
            "文件不是有效的 .pptx（zip 容器无法解析）：%s" % exc,
            False,
        ) from exc
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise ToolError(
            "PARSE_FAILED",
            "解析 PPT 失败：%s: %s" % (type(exc).__name__, str(exc)[:200]),
            False,
        ) from exc
    if not isinstance(slides, list) or not slides:
        path.unlink(missing_ok=True)
        raise ToolError("INVALID_FILE_FORMAT", "PPT 中没有可解析的幻灯片", False)
    (config.UPLOADS / (upload_id + ".json")).write_text(
        json.dumps({"id": upload_id, "name": name, "slides": slides},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"upload_id": upload_id, "name": name, "slides": slides}


def parse_ppt_base64(name: str, data: str) -> dict:
    """Decode a base64 .pptx upload, parse it, and return an upload_id."""
    name = str(name or "")
    data = str(data or "")
    if not name.lower().endswith(".pptx") or not data:
        raise ToolError(
            "INVALID_ARGUMENT", "需要 .pptx 文件名和非空的 base64 内容", False
        )
    payload = data.split(",", 1)[-1]
    try:
        raw = base64.b64decode(payload, validate=True)
    except Exception as exc:
        raise ToolError(
            "INVALID_FILE_FORMAT",
            "base64 数据无法解码：%s" % exc,
            False,
        ) from exc
    return _store_upload(name, raw)


def parse_ppt_path(path: str) -> dict:
    """Parse a local .pptx path into an upload record (stdio/local use).

    Reads are confined to the directories returned by config.allowed_path_roots().
    """
    source = Path(config.host_to_container(path)).expanduser()
    if not source.is_file():
        raise ToolError("FILE_NOT_FOUND", "文件不存在或不是文件：%s" % path, False)
    if not config.path_is_allowed(source):
        raise ToolError(
            "PATH_NOT_ALLOWED",
            "路径不在允许读取的目录内；可用 PPTVS_ALLOWED_PATHS 配置白名单：%s" % path,
            False,
        )
    if not source.name.lower().endswith(".pptx"):
        raise ToolError(
            "INVALID_ARGUMENT", "仅支持 .pptx 文件：%s" % source.name, False
        )
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise ToolError(
            "IO_ERROR", "读取文件失败：%s" % exc, True
        ) from exc
    return _store_upload(source.name, raw)


# ------------------------------------------------------------------ analysis

def analyze(upload_id: Optional[str] = None, slides: Optional[list] = None, focus: str = "") -> dict:
    """Analyze slides into key points and a self-consistent story chain."""
    if not slides and upload_id:
        slides = _slides_from_upload(upload_id)
    if not isinstance(slides, list) or not slides:
        raise ToolError("INVALID_ARGUMENT", "没有可分析的幻灯片，请先解析 PPT", False)
    return story_engine.analyze_slides(slides, str(focus or ""))


# --------------------------------------------------------------- generation

def _clean_stories(stories) -> list:
    if not isinstance(stories, list) or not stories:
        raise ToolError("INVALID_ARGUMENT", "没有可生成的故事", False)
    clean = []
    for item in stories:
        if not isinstance(item, dict) or not str(item.get("synopsis", "")).strip():
            continue
        clean.append({
            "title": str(item.get("title", "故事"))[:80],
            "synopsis": str(item.get("synopsis", ""))[:1000],
            "keywords": [
                str(k).strip() for k in (item.get("keywords") or [])
                if str(k).strip()
            ][:8],
            "point_ids": [
                int(i) for i in (item.get("point_ids") or [])
                if str(i).isdigit()
            ],
        })
    if not clean:
        raise ToolError("INVALID_ARGUMENT", "故事梗概为空", False)
    return clean


def _normalize_quiz_cfg(enabled, count, qtype) -> dict:
    qtype = str(qtype or config.QUIZ_TYPE).strip().lower()
    if qtype not in ("single", "multiple", "mixed"):
        qtype = config.QUIZ_TYPE
    try:
        count = int(count or config.QUIZ_COUNT)
    except (TypeError, ValueError):
        count = config.QUIZ_COUNT
    return {
        "enabled": bool(enabled),
        "count": max(1, min(30, count)),
        "type": qtype,
    }


def _task_id_for_key(key: str) -> str:
    """Derive a stable UUID from an idempotency key (no key material persisted)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "pptquiz-generation:" + key))


def start_generation(
    stories: list,
    analysis: Optional[dict] = None,
    title: str = "PPT 视频演讲",
    aspect: str = "16:9",
    slide_count: int = 0,
    quiz_enabled: bool = True,
    quiz_count: int = 6,
    quiz_type: str = "mixed",
    idempotency_key: Optional[str] = None,
) -> dict:
    """Queue a generation task and return {"task_id": id, "idempotent": bool}.

    When *idempotency_key* is supplied, the same key always maps to the same
    task_id and an existing task is returned without queueing new work. This
    prevents duplicate LLM/image/TTS charges on agent retries.
    """
    clean = _clean_stories(stories)
    if aspect not in ("16:9", "9:16", "1:1"):
        aspect = "16:9"
    with _IDEMPOTENCY_LOCK:
        if idempotency_key is not None:
            key = str(idempotency_key).strip()
            if not key:
                raise ToolError("INVALID_ARGUMENT", "idempotency_key 不能为空字符串", False)
            if len(key) > _MAX_IDEMPOTENCY_KEY:
                raise ToolError(
                    "INVALID_ARGUMENT",
                    "idempotency_key 超过 %d 字符" % _MAX_IDEMPOTENCY_KEY,
                    False,
                )
            task_id = _task_id_for_key(key)
            if load_meta(task_id) is not None:
                return {"task_id": task_id, "idempotent": True}
        else:
            task_id = str(uuid.uuid4())
        meta = {
            "id": task_id,
            "title": str(title or "PPT 视频演讲").strip()[:80] or "PPT 视频演讲",
            "aspect": aspect,
            "slide_count": max(0, int(slide_count or 0)),
            "analysis": analysis if isinstance(analysis, dict) else {},
            "stories": clean,
            "quiz": _normalize_quiz_cfg(quiz_enabled, quiz_count, quiz_type),
            "state": "queued",
            "stage": "排队中",
            "story_index": 0,
            "created_at": time.time(),
        }
        save_meta(meta)
        ensure_worker()
        TASK_QUEUE.put(task_id)
        return {"task_id": task_id, "idempotent": False}


def _worker_loop():
    while True:
        task_id = TASK_QUEUE.get()
        try:
            _run_task(task_id)
        except Exception as exc:
            meta = load_meta(task_id)
            if meta:
                meta["state"] = "failed"
                meta["error"] = "worker: %s" % str(exc)[:300]
                save_meta(meta)
        finally:
            TASK_QUEUE.task_done()


def _run_task(task_id: str):
    meta = load_meta(task_id)
    if not meta:
        return
    meta["state"] = "running"
    meta["stage"] = "准备中"
    save_meta(meta)
    write_log(task_id, "任务开始，故事数 %d（脚本与视频严格逐个串行）" % len(meta.get("stories") or []))

    task_dir = config.STORAGE / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    stories = meta.get("stories") or []
    analysis = meta.get("analysis") or {}
    aspect = meta.get("aspect", "16:9")
    size = {"16:9": "1440x720", "9:16": "720x1280", "1:1": "1024x1024"}.get(aspect, "1440x720")
    key = config.get_key()
    env = os.environ.copy()
    if key:
        env["ZHIPU_API_KEY"] = key

    try:
        for index, story in enumerate(stories, 1):
            meta["story_index"] = index
            meta["stage"] = "故事 %d/%d：生成口播脚本" % (index, len(stories))
            save_meta(meta)
            write_log(task_id, "故事 %d/%d [%s] 生成脚本" % (
                index, len(stories), story.get("title", "")))
            script_data = story_engine.write_story_script(
                story, analysis, point_text_for(analysis, story.get("point_ids"))
            )
            story.update(script_data)
            save_meta(meta)

            meta["stage"] = "故事 %d/%d：生成视频" % (index, len(stories))
            save_meta(meta)
            out = task_dir / ("story_%02d.mp4" % index)
            cmd = [
                str(config.PYTHON), str(config.SCENE_ENGINE),
                "--task-id", task_id,
                "--story-index", str(index),
                "--script", story["script"],
                "--terms", story.get("terms", ""),
                "--aspect", aspect,
                "--size", size,
                "--out", str(out),
                "--ffmpeg", str(config.ffmpeg_path()),
            ]
            with log_path(task_id).open("a", encoding="utf-8") as handle:
                handle.write("----- scene engine story %d -----\n" % index)
                handle.flush()
                proc = subprocess.Popen(
                    cmd, stdout=handle, stderr=subprocess.STDOUT,
                    env=env, cwd=str(config.ROOT)
                )
                rc = proc.wait()
            if rc != 0 or not out.exists():
                raise RuntimeError("故事 %d 视频生成失败，退出码 %d" % (index, rc))
            story["video_file"] = out.name
            save_meta(meta)
            write_log(task_id, "故事 %d/%d 视频完成：%s" % (index, len(stories), out.name))

        quiz_cfg = meta.get("quiz") or {}
        if quiz_cfg.get("enabled", config.QUIZ_ENABLED):
            meta["stage"] = "生成考核题目（串行 LLM）"
            save_meta(meta)
            quiz = quiz_engine.generate_quiz(
                analysis,
                quiz_cfg.get("count", config.QUIZ_COUNT),
                quiz_cfg.get("type", config.QUIZ_TYPE),
                meta.get("slide_count", 0),
            )
            meta["quiz_result"] = quiz
            save_meta(meta)
            write_log(task_id, "考核题生成完成：%d 题（%s）" % (
                quiz.get("count", 0), quiz.get("source", "")))
        else:
            meta["quiz_result"] = {"questions": [], "source": "disabled", "count": 0}
            save_meta(meta)
            write_log(task_id, "考核评价已关闭，跳过出题")

        meta["stage"] = "合成演讲 HTML"
        save_meta(meta)
        html_file = presentation.build_presentation(meta, stories, task_dir)
        bundle_zip(task_dir, stories, meta.get("title", "PPT 视频演讲"))
        meta["presentation"] = html_file.name
        meta["state"] = "done"
        meta["stage"] = "已完成：%d 个故事视频" % len(stories)
        meta["story_index"] = len(stories)
        save_meta(meta)
        write_log(task_id, "任务完成：presentation.html + %d 个 mp4" % len(stories))
    except Exception as exc:
        meta["state"] = "failed"
        meta["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
        meta["stage"] = "失败：" + meta["error"][:90]
        save_meta(meta)
        write_log(task_id, "任务失败：" + meta["error"])


# ------------------------------------------------------------ status / files

def get_status(task_id: str) -> dict:
    """Return task state, stage, progress, quiz result, videos and log tail."""
    meta = load_meta(task_id)
    if not meta:
        raise ToolError("TASK_NOT_FOUND", "任务不存在：%s" % task_id, False)
    task_dir = config.STORAGE / task_id
    videos = []
    for story in meta.get("stories") or []:
        name = story.get("video_file", "")
        path = task_dir / name if name else None
        if path and path.exists():
            videos.append({
                "name": name,
                "title": story.get("title", ""),
                "size": path.stat().st_size,
            })
    return {
        "id": meta["id"],
        "state": meta.get("state"),
        "stage": meta.get("stage", ""),
        "error": meta.get("error", ""),
        "story_index": meta.get("story_index", 0),
        "story_total": len(meta.get("stories") or []),
        "slide_count": meta.get("slide_count", 0),
        "presentation": meta.get("presentation", ""),
        "quiz": meta.get("quiz_result") or {},
        "videos": videos,
        "queued": TASK_QUEUE.qsize(),
        "created_at": meta.get("created_at", 0),
        "updated_at": meta.get("updated_at", 0),
        "log": tail_log(task_id),
    }


def list_tasks() -> dict:
    """List known tasks, newest first."""
    items = []
    for path in sorted(config.TASKS_DIR.glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            meta = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        items.append({
            "id": meta.get("id", path.stem),
            "title": meta.get("title", ""),
            "state": meta.get("state", ""),
            "stage": meta.get("stage", ""),
            "story_count": len(meta.get("stories") or []),
            "created_at": meta.get("created_at", 0),
        })
    return {"tasks": items, "queued": TASK_QUEUE.qsize()}


def list_artifacts(state: Optional[str] = None) -> dict:
    """List artifacts of all known tasks with host paths for preview/download.

    Unlike list_tasks (metadata only), this scans the actual storage directory,
    so it answers "which generated files exist and where do I open them".
    Optional state filter: done | failed | interrupted | queued | running.
    """
    wanted = (state or "").strip().lower() or None
    tasks = []
    for path in sorted(config.TASKS_DIR.glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            meta = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        task_state = meta.get("state", "")
        if wanted and task_state != wanted:
            continue
        task_id = meta.get("id", path.stem)
        task_dir = config.STORAGE / task_id
        artifacts = []
        if task_dir.is_dir():
            for f in sorted(task_dir.rglob("*")):
                if not f.is_file():
                    continue
                artifacts.append({
                    "name": f.name,
                    "size": f.stat().st_size,
                    "path": str(f),
                    "host_path": config.container_to_host(f),
                })
        log_file = log_path(task_id)
        if log_file.exists():
            artifacts.append({
                "name": log_file.name,
                "size": log_file.stat().st_size,
                "path": str(log_file),
                "host_path": config.container_to_host(log_file),
            })
        tasks.append({
            "id": task_id,
            "title": meta.get("title", ""),
            "state": task_state,
            "created_at": meta.get("created_at", 0),
            "artifact_count": len(artifacts),
            "artifacts": artifacts,
        })
    return {
        "tasks": tasks,
        "total_artifacts": sum(t["artifact_count"] for t in tasks),
        "host_storage": config.HOST_STORAGE,
    }


def get_artifact(task_id: str, kind: str = "zip", as_base64: bool = False) -> dict:
    """Locate a generated artifact. kind: zip|html|quiz|meta|log|mp4|mp4:1."""
    meta = load_meta(task_id)
    if not meta:
        raise ToolError("TASK_NOT_FOUND", "任务不存在：%s" % task_id, False)
    task_dir = config.STORAGE / task_id
    kind = (kind or "zip").lower()
    mime = "application/octet-stream"

    if kind == "zip":
        path = task_dir / "presentation_bundle.zip"
        mime = "application/zip"
    elif kind == "html":
        name = meta.get("presentation") or "presentation.html"
        path = task_dir / name
        mime = "text/html; charset=utf-8"
    elif kind == "quiz":
        path = meta_path(task_id)
        mime = "application/json"
    elif kind == "meta":
        path = meta_path(task_id)
        mime = "application/json"
    elif kind == "log":
        path = log_path(task_id)
        mime = "text/plain; charset=utf-8"
    elif kind.startswith("mp4"):
        index = 1
        if ":" in kind:
            try:
                index = int(kind.split(":", 1)[1])
            except ValueError as exc:
                raise ToolError("INVALID_ARGUMENT", "mp4 索引无效", False) from exc
        name = "story_%02d.mp4" % index
        path = task_dir / name
        mime = "video/mp4"
    else:
        raise ToolError("INVALID_ARGUMENT", "未知产物类型：%s" % kind, False)

    if not path.exists():
        raise ToolError("ARTIFACT_NOT_FOUND", "产物不存在：%s" % path.name, False)

    result = {
        "task_id": task_id,
        "kind": kind,
        "path": str(path),
        "host_path": config.container_to_host(path),
        "size": path.stat().st_size,
        "mime": mime,
    }
    if as_base64:
        if path.stat().st_size > _MAX_BASE64_BYTES:
            raise ToolError(
                "ARTIFACT_TOO_LARGE",
                "文件超过 20MB，未转成 base64；请使用 path 读取",
                False,
            )
        result["content_base64"] = base64.b64encode(path.read_bytes()).decode("ascii")
    return result


def get_quiz(task_id: str) -> dict:
    """Return the generated quiz (questions, answers, explanations)."""
    meta = load_meta(task_id)
    if not meta:
        raise ToolError("TASK_NOT_FOUND", "任务不存在：%s" % task_id, False)
    return meta.get("quiz_result") or {}


def wait_for_task(task_id: str, timeout: float = 120.0, interval: float = 2.0) -> dict:
    """Poll until the task reaches a terminal state or timeout (max 120s)."""
    timeout = max(0.0, min(300.0, float(timeout)))
    interval = max(0.5, min(10.0, float(interval)))
    deadline = time.time() + timeout
    while True:
        status = get_status(task_id)
        if status.get("state") in ("done", "failed", "interrupted"):
            return status
        if time.time() >= deadline:
            status["timed_out"] = True
            return status
        time.sleep(interval)
