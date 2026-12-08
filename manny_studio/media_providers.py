import base64
import hashlib
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .providers import ProviderError, request_json

WORKSPACE = Path(__file__).resolve().parent.parent
CLOUD_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"


@dataclass(frozen=True)
class MediaInput:
    path: Path
    mime: str
    label: str


class CloudflareImage:
    name = "cloudflare"
    model = CLOUD_MODEL

    def __init__(self, settings, token):
        self.settings = settings
        self.token = token
        self._verified_sig = ""
        self._verified_at = 0.0

    @property
    def configured(self):
        return bool(self.settings()["cloud_account"] and self.token())

    def session(self, *, force: bool = False):
        account = self.settings()["cloud_account"]
        token = self.token()
        if not re.fullmatch(r"[a-fA-F0-9]{32}", account) or not token:
            raise ProviderError("unconfigured", "Configure a Workers Free account in Admin.")
        url = f"https://api.cloudflare.com/client/v4/accounts/{account}"
        headers = {"Authorization": f"Bearer {token}"}
        sig = hashlib.sha256(f"{account}:{token}".encode()).hexdigest()
        now = time.time()
        if not force and sig == self._verified_sig and (now - self._verified_at) < 300:
            return url, headers
        try:
            subscriptions = request_json(f"{url}/subscriptions", headers=headers, timeout=12)
        except ProviderError as error:
            self._verified_at = 0.0
            raise ProviderError(error.state, "Could not verify Cloudflare billing. Check Billing Read access.",
                                error.retry_after) from None
        rows = subscriptions.get("result")
        if subscriptions.get("success") is not True or not isinstance(rows, list):
            self._verified_at = 0.0
            raise ProviderError("unavailable", "Cloudflare billing verification returned no usable subscription list.", 300)
        for row in rows:
            plan = row.get("rate_plan") or {}
            key = str(plan.get("id", "")).upper()
            price = row.get("price")
            if not key or price != 0 or any(word in key for word in ("PAID", "ENTERPRISE", "_ENT", "PREPAID")):
                self._verified_at = 0.0
                raise ProviderError("access", "Cloudflare account is not verified as free-only.", 300)
        self._verified_sig = sig
        self._verified_at = now
        return url, headers

    def check(self):
        self.session(force=True)

    def render(self, prompt, output, references, source, *, layout="horizontal"):
        url, headers = self.session()
        boundary = uuid4().hex
        parts = []
        width, height = {"horizontal": (1024, 576), "vertical": (576, 1024), "square": (768, 768)}[layout]
        for name, value in {"prompt": prompt, "width": width, "height": height}.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
        for index, reference in enumerate(references):
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="input_image_{index}"; filename="reference{reference.path.suffix}"\r\n'
                f"Content-Type: {reference.mime}\r\n\r\n".encode() + reference.path.read_bytes() + b"\r\n"
            )
        parts.append(f"--{boundary}--\r\n".encode())
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        result = request_json(f"{url}/ai/run/{self.model}", headers=headers, body=b"".join(parts),
                              timeout=150, max_bytes=16 * 1024 * 1024)
        encoded = (result.get("result") or {}).get("image")
        if result.get("success") is not True or not encoded:
            raise ProviderError("unavailable", "Cloudflare returned no image.", 120)
        try:
            output.write_bytes(base64.b64decode(encoded, validate=True))
        except ValueError:
            raise ProviderError("rejected", "Cloudflare returned malformed image data.") from None


def workspace_file(value: str) -> Path | None:
    if not value:
        return None
    path = (WORKSPACE / value).resolve()
    return path if path.is_relative_to(WORKSPACE) and path.is_file() else None


_ACTIVE_GUARD = None


def set_resource_guard(fn):
    global _ACTIVE_GUARD
    _ACTIVE_GUARD = fn


def command(args, cwd=None, timeout=300, *, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            gpu_required=False):
    try:
        proc = subprocess.Popen(
            args,
            stdin=stdin,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
        )
    except OSError:
        raise ProviderError("rejected", "The local media tool could not render this asset.") from None
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                proc.kill()
                proc.wait()
                raise ProviderError("unavailable", "The local media tool timed out.", 120)
            try:
                rc = proc.wait(timeout=min(3.0, remaining))
                if rc != 0:
                    raise ProviderError("rejected", "The local media tool could not render this asset.")
                return
            except subprocess.TimeoutExpired:
                if _ACTIVE_GUARD is not None:
                    error = _ACTIVE_GUARD(gpu_required)
                    if error:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        raise error
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise


class LocalImage:
    name = "sd_cli"
    model = "Stable Diffusion 1.5 via sd-cli"

    def __init__(self, settings):
        self.settings = settings

    def paths(self):
        settings = self.settings()
        binary, model = workspace_file(settings["sd_binary"]), workspace_file(settings["sd_model"])
        if binary and binary.name.lower() in {"sd-cli", "sd-cli.exe"} and model:
            return binary, model
        return None

    @property
    def configured(self):
        return bool(self.paths())

    def check(self):
        if not self.configured:
            raise ProviderError("unconfigured", "Set a workspace sd-cli executable and SD 1.5 checkpoint.")

    def render(self, prompt, output, references, source):
        if references:
            raise ProviderError("rejected", "The local image route does not support character references.")
        paths = self.paths()
        if not paths:
            raise ProviderError("unconfigured", "Set a workspace sd-cli executable and SD 1.5 checkpoint.")
        binary, model = paths
        command([str(binary), "-m", str(model), "-p", prompt, "-W", "512", "-H", "320",
                 "--steps", "16", "-o", str(output)], gpu_required=True)


class MotionPreview:
    name = "ffmpeg"
    model = "FFmpeg motion preview"

    def binary(self):
        for name in ("ffmpeg.exe", "ffmpeg"):
            bundled = WORKSPACE / ".manny" / "tools" / "ffmpeg" / name
            if bundled.is_file():
                return str(bundled)
        return shutil.which("ffmpeg")

    @property
    def configured(self):
        return bool(self.binary())

    def check(self):
        if not self.configured:
            raise ProviderError("unconfigured", "FFmpeg is required for local motion previews.")

    def render(self, prompt, output, references, source):
        self.check()
        command([self.binary(), "-nostdin", "-y", "-protocol_whitelist", "file", "-i", str(source.path),
                 "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
                        "zoompan=z='1+0.002*on':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=96:s=960x540:fps=24",
                 "-frames:v", "96", "-an", "-threads", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-movflags", "+faststart", str(output)])
