# -*- coding: utf-8 -*-
"""Runtime configuration for the MCP edition.

All paths are resolved relative to this new repository. No dependency on the
original ppt-training-video-quiz web application folder.
"""
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "pptquiz"
TASKS_DIR = ROOT / "tasks"
STORAGE = ROOT / "storage"
UPLOADS = STORAGE / "uploads"
SCENE_ENGINE = PKG_DIR / "scene_engine.py"
PYTHON = Path(sys.executable)

for _directory in (TASKS_DIR, STORAGE, UPLOADS):
    _directory.mkdir(parents=True, exist_ok=True)


def load_dotenv(path=None):
    """Load KEY=VALUE lines from .env without overriding real env vars."""
    path = Path(path) if path else ROOT / ".env"
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


load_dotenv()


def env_int(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


EDITION = "mcp-training-quiz"
VOICE = os.environ.get("PPTVS_VOICE", "zh-CN-XiaoxiaoNeural")


def _default_subtitle_font():
    if sys.platform == "win32":
        return "Microsoft YaHei"
    if sys.platform == "darwin":
        return "PingFang SC"
    return "Noto Sans CJK SC"


SUBTITLE_FONT = os.environ.get("PPTVS_SUBTITLE_FONT", "").strip() or _default_subtitle_font()

QUIZ_ENABLED = os.environ.get("PPTVS_QUIZ_ENABLED", "1") != "0"
QUIZ_COUNT = max(1, min(30, env_int("PPTVS_QUIZ_COUNT", 6)))
QUIZ_TYPE = os.environ.get("PPTVS_QUIZ_TYPE", "mixed").strip().lower()
if QUIZ_TYPE not in ("single", "multiple", "mixed"):
    QUIZ_TYPE = "mixed"


def get_key():
    """Return the Zhipu API key from env/.env, with a Windows registry fallback."""
    key = os.environ.get("ZHIPU_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
                return winreg.QueryValueEx(handle, "ZHIPU_API_KEY")[0].strip()
        except Exception:
            pass
    return ""


def ffmpeg_path():
    """Resolve an ffmpeg executable from explicit config, repo tools, or PATH."""
    explicit = (os.environ.get("PPTVS_FFMPEG") or os.environ.get("FFMPEG_BIN") or "").strip()
    names = ("ffmpeg.exe", "ffmpeg") if sys.platform == "win32" else ("ffmpeg", "ffmpeg.exe")
    candidates = []
    if explicit:
        p = Path(explicit).expanduser()
        candidates.append(p / names[0] if p.is_dir() else p)
    for name in names:
        candidates.append(ROOT / ".local-tools" / "ffmpeg" / "bin" / name)
        candidates.append(ROOT / "tools" / "ffmpeg" / "bin" / name)
        candidates.append(ROOT / name)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = shutil.which("ffmpeg")
    if found:
        return Path(found)
    return ROOT / ".local-tools" / "ffmpeg" / "bin" / names[0]


def ffmpeg_available():
    path = ffmpeg_path()
    return path.is_file() or bool(shutil.which("ffmpeg"))


def allowed_path_roots():
    """Directories that parse_ppt_from_path may read from.

    Default is the repo root and the user's home. Override with a semicolon
    separated list in PPTVS_ALLOWED_PATHS so deployments can narrow or widen it.
    """
    raw = os.environ.get("PPTVS_ALLOWED_PATHS", "").strip()
    roots = [ROOT, Path.home()]
    if raw:
        for part in re.split(r"[;,]", raw):
            part = part.strip()
            if part:
                roots.append(Path(part).expanduser())
    result = []
    for root in roots:
        try:
            result.append(root.resolve())
        except OSError:
            continue
    return result


def path_is_allowed(path) -> bool:
    """True when *path* resolves to a file inside one of the allowed roots."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        return False
    for root in allowed_path_roots():
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------------------
# Host <-> container path mapping
# ---------------------------------------------------------------------------
# In Docker stdio mode the service sees /ppt and /app/storage, while the
# WorkBuddy agent lives on the host and needs real Windows paths to open or
# download an artifact. These env vars describe the mount, set in mcp.json.
# They are empty for native-Python mode, where paths are already host paths.
HOST_SHARE = os.environ.get("PPTVS_HOST_SHARE", "").strip().rstrip("/\\")
HOST_STORAGE = os.environ.get("PPTVS_HOST_STORAGE", "").strip().rstrip("/\\")
HOST_TASKS = os.environ.get("PPTVS_HOST_TASKS", "").strip().rstrip("/\\")
CONTAINER_PPT = "/ppt"
# Fixed mount points inside the image. Do not derive from STORAGE / TASKS_DIR:
# in native Windows mode those are Windows paths, not container mount points.
CONTAINER_STORAGE = "/app/storage"
CONTAINER_TASKS = "/app/tasks"


def container_to_host(path) -> str:
    """Map a container path to the host path the agent can open/download."""
    raw = str(path or "").replace("\\", "/")
    if HOST_STORAGE and raw.startswith(CONTAINER_STORAGE):
        return HOST_STORAGE + raw[len(CONTAINER_STORAGE):]
    if HOST_TASKS and raw.startswith(CONTAINER_TASKS):
        return HOST_TASKS + raw[len(CONTAINER_TASKS):]
    if HOST_SHARE and raw.startswith(CONTAINER_PPT + "/"):
        return HOST_SHARE + raw[len(CONTAINER_PPT):]
    return str(path)


def host_to_container(path) -> str:
    """Map a host path under the shared dir back to its container path.

    HOST_STORAGE is nested inside HOST_SHARE, so it must be checked first;
    otherwise a storage path is wrongly mapped to /ppt/storage/... .
    """
    raw = str(path or "").replace("\\", "/")
    if HOST_STORAGE:
        base = HOST_STORAGE.replace("\\", "/").rstrip("/")
        if raw.lower().startswith(base.lower() + "/"):
            return CONTAINER_STORAGE + raw[len(base):]
    if HOST_TASKS:
        base = HOST_TASKS.replace("\\", "/").rstrip("/")
        if raw.lower().startswith(base.lower() + "/"):
            return CONTAINER_TASKS + raw[len(base):]
    if HOST_SHARE:
        base = HOST_SHARE.replace("\\", "/").rstrip("/")
        if raw.lower().startswith(base.lower() + "/"):
            return CONTAINER_PPT + raw[len(base):]
    return str(path)


def describe_paths() -> dict:
    """Return the path mapping so an agent can decide how to pass files."""
    return {
        "mode": "docker" if HOST_SHARE or HOST_STORAGE else "native",
        "host_share": HOST_SHARE,
        "host_storage": HOST_STORAGE,
        "host_tasks": HOST_TASKS,
        "container_ppt": CONTAINER_PPT,
        "container_storage": CONTAINER_STORAGE,
        "container_tasks": CONTAINER_TASKS,
        "allowed_roots": [str(r) for r in allowed_path_roots()],
        "hint": (
            "Docker 模式：先把宿主 PPT 放到 host_share 目录，再传 "
            "container_ppt/文件名；产物用 get_artifact 的 host_path 在宿主打开。"
            if HOST_SHARE or HOST_STORAGE else
            "原生模式：直接传宿主绝对路径；产物路径已在宿主，可直接打开。"
        ),
    }
