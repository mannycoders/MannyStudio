import base64
import json
import sys
from tempfile import TemporaryFile
import math
import os
import re
import time
from abc import ABC, abstractmethod
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ProviderError(Exception):
    def __init__(self, state: str, message: str, retry_after: float = 60):
        super().__init__(message)
        self.state = state
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Keep local requests off proxies and never forward a Gemini key on redirects.
HTTP = build_opener(ProxyHandler({}), NoRedirect())


def quota_delay(error: HTTPError, details: dict) -> float:
    header = error.headers.get("Retry-After")
    delays = []
    if header:
        try:
            delays.append(float(header))
        except ValueError:
            try:
                delays.append(parsedate_to_datetime(header).timestamp() - time.time())
            except (ValueError, OverflowError):
                pass
    for item in details.get("error", {}).get("details", []):
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", item.get("retryDelay", ""))
        if match:
            delays.append(float(match[1]))
    valid = [delay for delay in delays if math.isfinite(delay)]
    return max(1, *valid) if valid else 300


def request_json(url: str, payload=None, headers=None, timeout=5, *, body=None, max_bytes=None) -> dict:
    request = Request(url, data=body, headers=headers or {})
    if payload is not None:
        request.data = json.dumps(payload).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with HTTP.open(request, timeout=timeout) as response:
            if max_bytes is None:
                data = json.load(response)
            else:
                raw = response.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise ValueError("Provider response too large")
                data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            return data
    except HTTPError as error:
        with error:
            if error.code in (400, 403, 429):
                try:
                    details = json.load(error)
                except (ValueError, OSError):
                    details = {}
                if not isinstance(details, dict):
                    details = {}
            if error.code in (400, 403, 429) and any(
                isinstance(item, dict) and str(item.get("code")) == "3036"
                for item in details.get("errors") or []
            ):
                now = time.time()
                raise ProviderError("quota", "Workers AI daily allocation reached.",
                                    86400 - now % 86400 + 2) from None
            if error.code == 429:
                raise ProviderError("quota", "Provider rate limit reached.", quota_delay(error, details)) from None
            if error.code == 400 and any(
                item.get("reason", "").startswith("API_KEY_")
                for item in details.get("error", {}).get("details", [])
            ):
                raise ProviderError("access", "Gemini rejected the API key. Check project access.", 300) from None
        if error.code in (401, 402, 403):
            raise ProviderError("access", "Provider denied free access. Check credentials and project eligibility.", 300) from None
        if error.code == 404:
            raise ProviderError("unavailable", "Provider model or free project is unavailable.", 300) from None
        if error.code in (400, 422):
            raise ProviderError("rejected", "Provider rejected the generation request.") from None
        raise ProviderError("unavailable", f"Provider returned HTTP {error.code}.") from None
    except (URLError, OSError, ValueError):
        raise ProviderError("unavailable", "Provider did not return a usable response.") from None


class Provider(ABC):
    name: str
    model: str
    configured = True

    @abstractmethod
    def check(self) -> None: ...

    @abstractmethod
    def generate(self, prompt: str) -> str: ...


class Ollama(Provider):
    name = "ollama"
    model = "qwen2.5:1.5b"
    base = "http://127.0.0.1:11434/api"

    def __init__(self, settings=None, *, workdir=None):
        self.settings = settings or (lambda: {"ollama_context": 2048, "ollama_output": 512, "unload_idle_ollama": 1})
        self._checked_at = 0.0
        self.workdir = workdir

    def check(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._checked_at) < 60:
            return
        models = request_json(f"{self.base}/tags").get("models", [])
        if not any(model.get("name") == self.model for model in models):
            self._checked_at = 0.0
            raise ProviderError("unavailable", f"Pull {self.model} into Ollama first.")
        self._checked_at = now

    def unload(self) -> bool:
        try:
            request_json(f"{self.base}/generate", {"model": self.model, "keep_alive": 0, "stream": False}, timeout=2)
            return True
        except ProviderError:
            return False

    def generate(self, prompt: str, *, schema=None) -> str:
        settings = self.settings()
        keep_alive = "30s" if settings.get("unload_idle_ollama", 1) else "5m"
        payload = {
            "model": self.model, "prompt": prompt, "stream": False, "keep_alive": keep_alive,
            "options": {"num_ctx": settings["ollama_context"], "num_predict": settings["ollama_output"]},
        }
        if schema:
            payload["format"] = schema
            payload["options"]["temperature"] = 0.25
        try:
            timeout = 240 if schema else 120
            if self.workdir is None:
                response = request_json(f"{self.base}/generate", payload, timeout=timeout)
            else:
                from .media_providers import command

                worker = """
import json, sys
from manny_studio.providers import Ollama, ProviderError, request_json
try:
    result = {"data": request_json(Ollama.base + "/generate", json.load(sys.stdin), timeout=240)}
except ProviderError as error:
    result = {"error": [error.state, str(error), error.retry_after]}
json.dump(result, sys.stdout)
"""
                with TemporaryFile(dir=self.workdir) as inp, TemporaryFile(dir=self.workdir) as out:
                    inp.write(json.dumps(payload).encode())
                    inp.seek(0)
                    try:
                        command([sys.executable, "-c", worker], stdin=inp, stdout=out,
                                timeout=timeout, gpu_required=True)
                        out.seek(0)
                        reply = json.load(out)
                    except (ValueError, OSError):
                        raise ProviderError("unavailable", "Ollama returned no usable response.") from None
                    if "error" in reply:
                        raise ProviderError(*reply["error"])
                    response = reply["data"]
            result = response.get("response", "")
        except ProviderError:
            self._checked_at = 0.0
            raise
        if not result.strip():
            raise ProviderError("rejected", "Ollama returned no text.")
        return result


class Gemini(Provider):
    name = "gemini"
    model = "gemini-3.5-flash-lite"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}"

    def __init__(self, credential=None, settings=None):
        self.credential = credential or (lambda: os.environ.get("MANNY_GEMINI_FREE_API_KEY", "").strip())
        self.settings = settings or (lambda: {"gemini_output": 1024})
        self._checked_at = 0.0
        self._checked_key = ""

    @property
    def configured(self):
        return bool(self.credential())

    def _headers(self) -> dict:
        key = self.credential()
        if not key:
            raise ProviderError("unconfigured", "Configure an unbilled AI Studio project in Admin.")
        return {"x-goog-api-key": key}

    def check(self, *, force: bool = False) -> None:
        headers = self._headers()
        key = headers["x-goog-api-key"]
        now = time.time()
        if not force and key == self._checked_key and (now - self._checked_at) < 120:
            return
        result = request_json(self.url, headers=headers)
        if "generateContent" not in result.get("supportedGenerationMethods", []):
            self._checked_at = 0.0
            raise ProviderError("unavailable", "Gemini model does not advertise text generation.", 300)
        self._checked_key = key
        self._checked_at = now

    def generate(self, prompt: str, *, schema=None, document=None, output_tokens=None) -> str:
        config = {"maxOutputTokens": self.settings()["gemini_output"]}
        if schema and schema.get("title") in {"CinematicStoryboard", "CinematicPrompts"}:
            config["maxOutputTokens"] = 8192
        if output_tokens is not None:
            config["maxOutputTokens"] = output_tokens
        if schema:
            config.update(responseMimeType="application/json", temperature=0.3)
        parts = [{"text": prompt}]
        if document:
            parts.append({"inline_data": {"mime_type": "application/pdf",
                                         "data": base64.b64encode(document).decode("ascii")}})
        try:
            result = request_json(f"{self.url}:generateContent", {
                "contents": [{"parts": parts}],
                "generationConfig": config,
            }, headers=self._headers(), timeout=60)
        except ProviderError:
            self._checked_at = 0.0
            raise
        candidates = result.get("candidates", [])
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        output = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        if not output.strip():
            raise ProviderError("rejected", "Gemini returned no text.")
        return output
