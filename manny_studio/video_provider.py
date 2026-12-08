import base64
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

from .providers import HTTP, ProviderError, request_json

BASE = "https://open.bigmodel.cn/api/paas/v4"
PRICING = "https://docs.bigmodel.cn/cn/guide/start/pricing"
MODEL = "cogvideox-flash"


def video_prompt(prompt, has_frame=False):
    clean = " ".join(prompt.split())
    if has_frame:
        clean += " Identity: Preserve the start frame subject, clothing, colors and environment."
    if len(clean) <= 512:
        return clean
    sections = re.split(r"(?i)\b(Style:|Framing:|Setting:|Action:|Visual direction:|Keep character design:|Sound:|Identity:)\s*", clean)
    fields = {key.lower(): value.strip() for key, value in zip(sections[1::2], sections[2::2])}
    budgets = {"action:": 112, "keep character design:": 100, "identity:": 77, "framing:": 64, "setting:": 65,
               "visual direction:": 80, "style:": 54}
    output = []
    remaining = 512
    prioritized = [(key, fields.get(key)) for key in budgets]
    if not fields:
        prioritized = [("shot:", clean), *prioritized]
    for key, value in prioritized:
        if not value:
            continue
        limit = min(budgets.get(key, 512), remaining) - len(key) - 2
        if limit < 12:
            break
        if len(value) > limit:
            value = (value[:limit + 1].rsplit(" ", 1)[0]
                     if " " in value[:limit + 1] else value[:limit]).rstrip(" ,.;")
        clause = f"{key.capitalize()} {value}"
        output.append(clause)
        remaining -= len(clause) + 1
    return " ".join(output)


class PricingRows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.row = None
        self.cell = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def confirms_free(pricing):
    parser = PricingRows()
    parser.feed(pricing)
    rows = [row for row in parser.rows if row and row[0].lower() == MODEL]
    if rows:
        return all(len(row) >= 4 and row[3] == "免费" for row in rows)
    # Mintlify can return the same official table in Markdown.
    pricing = unescape(pricing)
    rows = [line.strip().strip("|").split("|") for line in pricing.splitlines()
            if re.match(r"^\s*\|\s*CogVideoX-Flash\s*\|", line, re.I)]
    return bool(rows) and all(len(row) >= 4 and row[3].strip() == "免费" for row in rows)


class FreeVideo:
    name = "cogvideo"
    model = MODEL

    def __init__(self, token):
        self.token = token

    @property
    def configured(self):
        return bool(self.token())

    def headers(self):
        key = self.token()
        if not key:
            raise ProviderError("unconfigured", "Configure a dedicated BigModel Free API key in Admin.")
        return {"Authorization": f"Bearer {key}"}

    def check(self):
        self.headers()
        try:
            with HTTP.open(PRICING, timeout=10) as response:
                free = confirms_free(response.read(3_000_000).decode("utf-8"))
        except (OSError, UnicodeError):
            free = False
        if not free:
            raise ProviderError("unavailable", "Could not verify that CogVideoX-Flash is currently free.", 600)

    def submit(self, prompt, request_id, source=None):
        payload = {"model": MODEL, "prompt": video_prompt(prompt, source is not None), "request_id": request_id}
        if source:
            if source.mime not in {"image/png", "image/jpeg"} or source.path.stat().st_size > 5_000_000:
                raise ProviderError("rejected", "Start frames must be PNG or JPEG under 5 MB.")
            payload["image_url"] = base64.b64encode(source.path.read_bytes()).decode()
        result = request_json(BASE + "/videos/generations", payload, self.headers(), timeout=20)
        task = result.get("id")
        if (result.get("model", "").lower() != MODEL or
                not isinstance(task, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", task)):
            raise ProviderError("rejected", "The video response did not confirm the free model and a task ID.")
        return task

    def poll(self, task, output):
        result = request_json(BASE + "/async-result/" + task, headers=self.headers(), timeout=20)
        if result.get("model", "").lower() != MODEL:
            raise ProviderError("rejected", "The video status did not confirm the free model.")
        state = result.get("task_status")
        if state == "PROCESSING":
            return False
        if state != "SUCCESS":
            raise ProviderError("rejected", "The free video provider did not finish this clip.")
        items = result.get("video_result") or []
        url = items[0].get("url", "") if items else ""
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "sfile.chatglm.cn", "aigc-files.bigmodel.cn", "cdn.bigmodel.cn",
        } or parsed.username or parsed.password or parsed.port not in {None, 443}:
            raise ProviderError("rejected", "The video download host was not in the provider allowlist.")
        # The file GET carries no API key and the shared transport refuses redirects.
        try:
            with HTTP.open(url, timeout=20) as response, output.open("wb") as file:
                size = 0
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > 64 * 1024 * 1024:
                        raise ProviderError("rejected", "The generated clip exceeds Manny Studio's import limit.")
                    file.write(chunk)
        except OSError:
            raise ProviderError("unavailable", "The provider's video file could not be downloaded.", 45) from None
        return True
