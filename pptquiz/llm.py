# -*- coding: utf-8 -*-
"""Pluggable LLM / image providers.

Default provider is Zhipu (智谱) and supports any of its models via
PPTVS_LLM_MODELS. Other OpenAI-compatible services can be selected with
PPTVS_LLM_PROVIDER=openai-compatible. A placeholder provider is included as
a clear stand-in for custom APIs that are not implemented yet.
"""
import base64
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.request

try:
    from . import config
except ImportError:  # executed as a standalone script
    import config

CALL_LOCK = threading.Lock()  # kept for compatibility; use _call_slot()
_GATES_LOCK = threading.Lock()
_GATES = {}
_MIN_GATE = threading.Lock()
_LAST_CALL = 0.0
DEFAULT_MODELS = "glm-4.7-flash,glm-4.5-flash,glm-4-flash-250414"


def _call_slot():
    """Free tier: one call at a time. Paid tier: up to global_parallel()."""
    limit = 1 if config.llm_tier() == "free" else config.global_parallel()
    key = (config.llm_tier(), limit)
    with _GATES_LOCK:
        gate = _GATES.get(key)
        if gate is None:
            gate = threading.BoundedSemaphore(limit)
            _GATES[key] = gate
        return gate


def _wait_turn():
    """Enforce the minimum gap between provider calls in the free tier."""
    global _LAST_CALL
    interval = config.min_call_interval()
    if interval <= 0:
        return
    with _MIN_GATE:
        wait = _LAST_CALL + interval - time.time()
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL = time.time()


class LLMError(RuntimeError):
    pass


class LLMHTTPError(LLMError):
    def __init__(self, code, body=""):
        self.code = code
        self.body = body[:300]
        super().__init__("HTTP %d: %s" % (code, self.body))


def _models():
    raw = os.environ.get("PPTVS_LLM_MODELS") or os.environ.get("PPTVS_LLM_MODEL") or DEFAULT_MODELS
    return [m.strip() for m in raw.split(",") if m.strip()]


def _opener():
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except ImportError:
        pass
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx)
    )


def _post_json(url, payload, key, timeout):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    with _opener().open(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class BaseLLMProvider:
    name = "base"

    def __init__(self):
        self.models = _models()

    def available(self):
        return False

    def chat(self, system, user, temperature=0.4, timeout=90, model=None):
        """Return (content, model_name). Implemented by subclasses."""
        raise NotImplementedError


class ZhipuLLMProvider(BaseLLMProvider):
    """智谱 OpenAI-compatible chat API, with multiple-model fallback."""

    name = "zhipu"
    endpoint = "https://open.bigmodel.cn/api/paas/v4/chat/completions"

    def __init__(self):
        super().__init__()
        self.key = config.get_key() or os.environ.get("PPTVS_LLM_API_KEY", "").strip()
        self.endpoint = os.environ.get("PPTVS_LLM_ENDPOINT", self.endpoint)

    def available(self):
        return bool(self.key)

    def chat(self, system, user, temperature=0.4, timeout=90, model=None):
        model = model or self.models[0]
        data = _post_json(self.endpoint, {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
        }, self.key, timeout)
        content = data["choices"][0]["message"]["content"].strip()
        if not content:
            raise LLMError("模型返回空内容")
        return content, model


class OpenAICompatibleProvider(BaseLLMProvider):
    """Any service exposing an OpenAI-style /chat/completions endpoint.

    Examples: DeepSeek, Moonshot, Qwen, together.ai, a local Ollama server.
    Configuration is entirely via environment variables / .env — no code edit.
    """

    name = "openai-compatible"

    def __init__(self):
        super().__init__()
        base = os.environ.get("PPTVS_LLM_BASE_URL", "").strip().rstrip("/")
        path = os.environ.get("PPTVS_LLM_CHAT_PATH", "/chat/completions").strip()
        self.endpoint = base + path if base else ""
        self.key = os.environ.get("PPTVS_LLM_API_KEY", "").strip()
        self.send_key = os.environ.get("PPTVS_LLM_SEND_KEY", "1") != "0"

    def available(self):
        return bool(self.endpoint)

    def chat(self, system, user, temperature=0.4, timeout=90, model=None):
        if not self.available():
            raise LLMError("未配置 PPTVS_LLM_BASE_URL")
        model = model or self.models[0]
        data = _post_json(self.endpoint, {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
        }, self.key if self.send_key else "", timeout)
        content = data["choices"][0]["message"]["content"].strip()
        if not content:
            raise LLMError("模型返回空内容")
        return content, model


class PlaceholderLLMProvider(BaseLLMProvider):
    """Stand-in for a custom provider.

    Replace chat() with your own API call, or select a real provider with
    PPTVS_LLM_PROVIDER=zhipu / openai-compatible. It never calls the network.
    """

    name = "placeholder"

    def available(self):
        return False

    def chat(self, system, user, temperature=0.4, timeout=90, model=None):
        raise LLMError(
            "Placeholder LLM provider is not configured. "
            "Set PPTVS_LLM_PROVIDER=zhipu or openai-compatible, "
            "or implement PlaceholderLLMProvider.chat()."
        )


def get_llm_provider():
    kind = os.environ.get("PPTVS_LLM_PROVIDER", "zhipu").strip().lower()
    if kind in ("zhipu", "glm", "bigmodel"):
        return ZhipuLLMProvider()
    if kind in ("openai", "openai-compatible", "custom", "other"):
        return OpenAICompatibleProvider()
    return PlaceholderLLMProvider()


def llm_chat(system, user, temperature=0.4, timeout=90):
    """Serial chat call with model fallback and 429 backoff. Returns (text, model)."""
    provider = get_llm_provider()
    if not provider.available():
        raise LLMError(
            "LLM provider '%s' 未配置或缺少密钥（检查 .env / 环境变量）" % provider.name
        )
    last = "unknown error"
    with _call_slot():
        _wait_turn()
        for round_no in range(4):
            for model in provider.models:
                try:
                    return provider.chat(system, user, temperature, timeout, model)
                except urllib.error.HTTPError as e:
                    body = ""
                    try:
                        body = e.read().decode("utf-8", "replace")[:180]
                    except Exception:
                        pass
                    last = "HTTP %d: %s" % (e.code, body)
                    if e.code == 429:
                        time.sleep(2 + round_no * 3)
                        continue
                    raise LLMError("%s 调用失败：%s" % (provider.name, last))
                except LLMError as e:
                    last = str(e)
                    if "HTTP 429" in last:
                        time.sleep(2 + round_no * 3)
                        continue
                    raise
                except Exception as e:
                    last = "%s: %s" % (type(e).__name__, str(e)[:180])
                    time.sleep(1)
        raise LLMError("%s 调用失败：%s" % (provider.name, last))


class BaseImageProvider:
    name = "base"

    def available(self):
        return False

    def generate(self, prompt, size, timeout=120):
        raise NotImplementedError


class ZhipuImageProvider(BaseImageProvider):
    name = "zhipu"

    def __init__(self):
        self.key = config.get_key() or os.environ.get("PPTVS_IMAGE_API_KEY", "").strip()
        self.endpoint = os.environ.get(
            "PPTVS_IMAGE_ENDPOINT", "https://open.bigmodel.cn/api/paas/v4/images/generations"
        )
        self.model = os.environ.get("PPTVS_IMAGE_MODEL", "cogview-3-flash")

    def available(self):
        return bool(self.key)

    def generate(self, prompt, size, timeout=120):
        data = _post_json(self.endpoint, {
            "model": self.model,
            "prompt": prompt,
            "n": 1,
            "size": size,
        }, self.key, timeout)
        item = data["data"][0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            with _opener().open(item["url"], timeout=timeout) as response:
                return response.read()
        return None


class OpenAICompatibleImageProvider(BaseImageProvider):
    """OpenAI-style images/generations endpoint (or a local stand-in)."""

    name = "openai-compatible"

    def __init__(self):
        base = os.environ.get("PPTVS_IMAGE_BASE_URL", "").strip().rstrip("/")
        path = os.environ.get("PPTVS_IMAGE_PATH", "/images/generations").strip()
        self.endpoint = base + path if base else ""
        self.key = os.environ.get("PPTVS_IMAGE_API_KEY", "").strip()
        self.model = os.environ.get("PPTVS_IMAGE_MODEL", "gpt-image-1")
        self.send_key = os.environ.get("PPTVS_IMAGE_SEND_KEY", "1") != "0"

    def available(self):
        return bool(self.endpoint)

    def generate(self, prompt, size, timeout=120):
        if not self.available():
            raise LLMError("未配置 PPTVS_IMAGE_BASE_URL")
        data = _post_json(self.endpoint, {
            "model": self.model, "prompt": prompt, "n": 1, "size": size,
        }, self.key if self.send_key else "", timeout)
        item = data["data"][0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            with _opener().open(item["url"], timeout=timeout) as response:
                return response.read()
        return None


class PlaceholderImageProvider(BaseImageProvider):
    """Stand-in for a custom image API; never calls the network."""

    name = "placeholder"

    def available(self):
        return False

    def generate(self, prompt, size, timeout=120):
        raise LLMError(
            "Placeholder image provider is not configured. "
            "Set PPTVS_IMAGE_PROVIDER=zhipu or openai-compatible, "
            "or implement PlaceholderImageProvider.generate()."
        )


def get_image_provider():
    kind = os.environ.get(
        "PPTVS_IMAGE_PROVIDER", os.environ.get("PPTVS_LLM_PROVIDER", "zhipu")
    ).strip().lower()
    if kind in ("zhipu", "glm", "bigmodel"):
        return ZhipuImageProvider()
    if kind in ("openai", "openai-compatible", "custom", "other"):
        return OpenAICompatibleImageProvider()
    return PlaceholderImageProvider()


def credentials_ready():
    """True when the selected chat and image providers are usable."""
    return get_llm_provider().available() and get_image_provider().available()


def generate_image_bytes(prompt, size, timeout=120):
    provider = get_image_provider()
    if not provider.available():
        raise LLMError(
            "出图 provider '%s' 未配置或缺少密钥（检查 .env / 环境变量）" % provider.name
        )
    with _call_slot():
        _wait_turn()
        return provider.generate(prompt, size, timeout)
