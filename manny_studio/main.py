from contextlib import asynccontextmanager
from asyncio import to_thread
from html import escape
from pathlib import Path
from sqlite3 import IntegrityError
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .engine import Engine
from .monitor import INTEGRATIONS, exception_reason
from .media import UPLOAD_LIMIT
from .post_render import VARIANTS

engine = Engine()


@asynccontextmanager
async def lifespan(app: FastAPI):
    engine.initialize()
    engine.monitor.start()
    stop = Event()
    def run_worker():
        try:
            engine.run(stop)
        except BaseException as error:
            engine.monitor.event("queue.worker", "error", exception_reason(error))
            raise
        if not stop.is_set():
            engine.monitor.event("queue.worker", "error", "Queue worker stopped unexpectedly.")

    worker = Thread(target=run_worker, daemon=True)
    engine.monitor.worker = worker
    worker.start()
    try:
        yield
    finally:
        stop.set()
        engine.wake.set()
        await to_thread(worker.join)
        engine.monitor.stop()


app = FastAPI(title="Manny Studio", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


Routing = Literal["local_only", "local_first", "cloud_first"]


class TextJob(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)
    routing: Routing | None = None


class SystemSettings(BaseModel):
    default_routing: Routing
    ollama_context: int = Field(ge=512, le=4096)
    ollama_output: int = Field(ge=32, le=1024)
    gemini_output: int = Field(ge=32, le=4096)
    production_visuals: Literal["prefer_ai", "illustration", "manual"] = "prefer_ai"
    speech_engine: Literal["prefer_piper", "espeak"] = "prefer_piper"
    min_free_ram_mb: int | None = Field(default=None, ge=128, le=16384)
    max_gpu_temp_c: int | None = Field(default=None, ge=50, le=90)
    resource_cooldown_seconds: int | None = Field(default=None, ge=10, le=600)
    unload_idle_ollama: int | None = Field(default=None, ge=0, le=1)
    idle_poll_seconds: int | None = Field(default=None, ge=2, le=30)


class GeminiSettings(BaseModel):
    key: SecretStr = Field(default=SecretStr(""), max_length=512)
    enabled: bool = False
    clear: bool = False
    free_project_confirmed: bool = False


class IntegrationPlan(BaseModel):
    planned_model: str = Field(default="", max_length=200)
    daily_plan: int | None = Field(default=None, ge=1, le=10_000_000)
    notes: str = Field(default="", max_length=1000)
    setup_target: str = Field(default="", max_length=300)


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=4000)


class WorkflowInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    steps: list[str] = Field(min_length=1, max_length=30)
    routing: Routing | None = None


class ProductionInput(BaseModel):
    final_size: Literal[720, 1080] = 720
    name: str = Field(default="", max_length=120)
    topic: str = Field(min_length=1, max_length=400)
    mode: Literal["short", "series", "movie"]
    routing: Literal["local_only", "local_first", "cloud_first", "manual_chatgpt", "manual_claude"] | None = None
    web_research: bool = False
    project_id: int | None = None
    auto_assets: bool = False
    duration: int | None = Field(default=None, ge=15, le=10800)
    language: Literal["en", "hi"] = "en"
    layout: Literal["horizontal", "vertical", "square"] = "horizontal"
    visual_style: str = Field(default="Cinematic", min_length=1, max_length=80)
    visual_mode: Literal["cinematic", "ai_stills", "story_cards"] = "cinematic"
    chapter_length: int = Field(default=180, ge=60, le=300)
    reuse_references: bool = False
    request_key: str | None = Field(default=None, min_length=8, max_length=80)


class ProductionRename(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class ProductionControl(BaseModel):
    action: Literal["pause", "resume", "cancel", "retry", "approve"]


class ManualOutput(BaseModel):
    output: str = Field(min_length=1, max_length=16000)


ImageRoute = Literal["auto", "cloudflare", "sd_cli", "manual_flow"]


class MediaSettings(BaseModel):
    cloud_account: str = Field(default="", pattern=r"^(?:[0-9a-fA-F]{32})?$")
    token: SecretStr = Field(default=SecretStr(""), max_length=400)
    free_confirmed: bool = False
    clear_token: bool = False
    sd_binary: str = Field(default="", max_length=300)
    sd_model: str = Field(default="", max_length=300)
    local_fallback: bool = False


class VideoSettings(BaseModel):
    key: SecretStr = Field(default=SecretStr(""), max_length=500)
    free_confirmed: bool = False
    clear: bool = False


class ImageBatch(BaseModel):
    route: ImageRoute = "auto"
    references: list[int] = Field(default_factory=list, max_length=4)


class AssetInput(BaseModel):
    shot: int = Field(default=0, ge=0)
    kind: Literal["image", "video", "reference"]
    route: Literal["auto", "cloudflare", "sd_cli", "manual_flow", "ffmpeg", "cogvideo"] = "manual_flow"
    references: list[int] = Field(default_factory=list, max_length=4)
    source_id: int | None = None
    label: str = Field(default="", max_length=120)
    regenerate: bool = False


class SpeechLine(BaseModel):
    speaker: str = Field(default="Narrator", min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=500)


class PostInput(BaseModel):
    action: Literal["speech", "segment", "export"]
    shot: int | None = Field(default=None, ge=1, le=5)
    language: Literal["en", "hi"] = "en"
    layout: Literal["horizontal", "vertical", "square"] = "horizontal"
    size: Literal[540, 720, 1080] = 720
    transition: Literal["fade", "cut"] = "fade"
    visuals: dict[int, int] = Field(default_factory=dict, max_length=5)
    lines: list[SpeechLine] | None = Field(default=None, min_length=1, max_length=8)
    music: Literal["builtin"] | int | None = "builtin"
    effect: Literal["builtin"] | int | None = None


class VoiceInput(BaseModel):
    speaker: str = Field(min_length=1, max_length=80)
    language: Literal["en", "hi"]
    variant: str
    rate: int = Field(default=155, ge=100, le=220)
    pitch: int = Field(default=50, ge=0, le=99)


class SoundInput(BaseModel):
    kind: Literal["music", "effect"]
    name: str = Field(min_length=1, max_length=120)
    license: Literal["CC0", "Public domain", "CC BY 4.0", "CC BY-SA 4.0"]
    source: str = Field(min_length=1, max_length=500)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError):
    # Validation errors can contain raw request input, including credentials.
    return JSONResponse({"detail": "One or more fields are invalid."}, status_code=422)


@app.exception_handler(Exception)
def unexpected_error(request: Request, error: Exception):
    route = request.scope.get("route")
    area = f"api {request.method} {route.path}" if route else "api"
    engine.monitor.event(area, "error", exception_reason(error))
    return JSONResponse({"detail": "Internal error. See Admin system events."}, status_code=500)


@app.get("/")
def dashboard():
    return FileResponse(Path(__file__).with_name("dashboard.html"))


@app.get("/media.js")
def media_script():
    return FileResponse(Path(__file__).with_name("media.js"), media_type="text/javascript")


@app.get("/post.js")
def post_script():
    return FileResponse(Path(__file__).with_name("post.js"), media_type="text/javascript")


@app.get("/studio/{filename}")
def studio_static(filename: Literal["studio.css", "studio.js"]):
    return FileResponse(Path(__file__).with_name(filename))


@app.get("/admin")
def admin():
    return FileResponse(Path(__file__).with_name("admin.html"))


@app.get("/api/admin/settings")
def admin_settings():
    return {"settings": engine.settings(), "gemini": engine.credential_status(),
            "providers": engine.status()}


@app.get("/api/admin/integrations")
def integration_status():
    return engine.integrations()


@app.put("/api/admin/integrations/{name}")
def update_integration(name: str, plan: IntegrationPlan):
    if name not in INTEGRATIONS:
        raise HTTPException(404, "Integration not found.")
    engine.save_integration_plan(name, plan.model_dump())
    return {"saved": True}


@app.get("/api/admin/health")
def system_health():
    return engine.monitor.snapshot()


@app.get("/api/admin/resources")
def resource_status():
    settings = engine.settings()
    return {
        "resources": engine.resources.snapshot(fresh=True),
        "limits": {
            "min_free_ram_mb": settings["min_free_ram_mb"],
            "max_gpu_temp_c": settings["max_gpu_temp_c"],
            "resource_cooldown_seconds": settings["resource_cooldown_seconds"],
            "unload_idle_ollama": settings["unload_idle_ollama"],
            "idle_poll_seconds": settings["idle_poll_seconds"],
        },
    }


@app.post("/api/admin/resources/acknowledge")
def acknowledge_thermal():
    try:
        snapshot = engine.resources.acknowledge_thermal(engine.settings()["max_gpu_temp_c"])
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    with engine.db() as db:
        db.execute("UPDATE jobs SET ready_at=0 WHERE state='paused' AND message LIKE 'GPU temperature%'")
    engine.wake.set()
    return {"acknowledged": True, "resources": snapshot}


@app.post("/api/admin/resources/unload-ollama")
def unload_ollama_model():
    engine.providers["ollama"].unload()
    return {"unloaded": True, "resources": engine.resources.snapshot(fresh=True)}


@app.get("/api/pending-actions")
def pending_actions():
    with engine.db() as db:
        rows = db.execute("""
            SELECT j.id,j.workflow_id,j.prompt,j.agent,j.routing,j.message,w.name,
                   m.shot,m.kind,m.source_id,m.reference_ids,
                   (j.routing IN ('cinematic','cogvideo','manual_flow') AND m.kind='video') AS flow
            FROM jobs j JOIN workflows w ON w.id=j.workflow_id
            LEFT JOIN media_tasks m ON m.job_id=j.id
            LEFT JOIN autonomous_runs a ON a.workflow_id=j.workflow_id
            WHERE j.state='awaiting_input' AND COALESCE(a.control,'active')!='cancelled'
            ORDER BY w.id,j.id
        """).fetchall()
        reviews = db.execute("""
            SELECT p.workflow_id,w.name,a.problem FROM productions p
            JOIN workflows w ON w.id=p.workflow_id
            LEFT JOIN autonomous_runs a ON a.workflow_id=w.id
            WHERE (p.outcome='needs_review' OR COALESCE(a.problem,'')!='')
                AND COALESCE(a.control,'active')!='cancelled'
        """).fetchall()
    return {"jobs": [dict(row) for row in rows], "reviews": [dict(row) for row in reviews]}


@app.put("/api/admin/settings")
def update_settings(settings: SystemSettings):
    if settings.ollama_output >= settings.ollama_context:
        raise HTTPException(422, "Ollama output must be smaller than its context.")
    engine.save_settings(settings.model_dump(exclude_unset=True))
    return admin_settings()


@app.put("/api/admin/gemini")
def update_gemini(settings: GeminiSettings):
    if settings.enabled and not settings.free_project_confirmed:
        raise HTTPException(422, "Confirm that the Gemini project has billing disabled.")
    key = settings.key.get_secret_value().strip()
    if settings.clear and (key or settings.enabled):
        raise HTTPException(422, "Disable Gemini when removing its key.")
    try:
        engine.save_gemini(key, settings.enabled, settings.clear)
    except ValueError:
        raise HTTPException(422, "Check the Gemini key and credential storage.") from None
    return engine.credential_status()


@app.get("/api/admin/media")
def media_settings():
    return {**engine.media.settings(), "has_cloud_token": bool(engine.provider_key("cloudflare")),
            "has_video_key": bool(engine.provider_key("cogvideo"))}


@app.put("/api/admin/video")
def update_video_settings(settings: VideoSettings):
    key = settings.key.get_secret_value().strip()
    if (not settings.clear and (not key or not settings.free_confirmed or any(c.isspace() for c in key))) or (settings.clear and key):
        raise HTTPException(422, "Confirm a dedicated BigModel account for the free model.")
    with engine.db() as db:
        db.execute("BEGIN IMMEDIATE")
        encrypted = engine.vault.encrypt(key) if key else None
        db.execute("""
            INSERT INTO provider_credentials VALUES ('cogvideo',?,?)
            ON CONFLICT(provider) DO UPDATE SET encrypted_key=excluded.encrypted_key,enabled=excluded.enabled
        """, (encrypted, bool(encrypted)))
        db.execute("""
            UPDATE providers SET state='unchecked',message='',checked_at=NULL,retry_at=0
            WHERE name='cogvideo' AND state!='quota'
        """)
        if key:
            db.execute("""
                UPDATE jobs SET state='queued',ready_at=0
                WHERE routing IN ('cinematic','cogvideo') AND state='awaiting_input'
                AND NOT EXISTS (SELECT 1 FROM remote_media WHERE job_id=jobs.id)
            """)
    return {"has_video_key": bool(key)}


@app.post("/api/admin/providers/{name}/check")
def check_configured_provider(name: Literal["gemini", "cloudflare", "cogvideo"]):
    if name == "cogvideo":
        return next(row for row in engine.status() if row["name"] == "cogvideo")
    # Gemini model metadata or Cloudflare subscription lookup.
    return next(row for row in engine.probe(only=name) if row["name"] == name)


@app.put("/api/admin/media")
def update_media_settings(settings: MediaSettings):
    token = settings.token.get_secret_value().strip()
    if token and (not settings.cloud_account or not settings.free_confirmed or settings.clear_token or any(char.isspace() for char in token)):
        raise HTTPException(422, "Provide a scoped token and confirm a dedicated Workers Free account.")
    if settings.cloud_account and not settings.free_confirmed:
        raise HTTPException(422, "Confirm that the Cloudflare account uses Workers Free.")
    engine.media.configure(settings.model_dump(include={
        "cloud_account", "sd_binary", "sd_model", "local_fallback",
    }), token, settings.clear_token)
    return media_settings()


@app.get("/api/admin/projects")
def projects():
    return engine.projects()


@app.post("/api/admin/projects", status_code=201)
def add_project(project: ProjectInput):
    name = project.name.strip()
    if not name:
        raise HTTPException(422, "Enter a project name.")
    return {"id": engine.create_project(name, project.description.strip())}


@app.post("/api/admin/projects/{project_id}/workflows", status_code=201)
def add_workflow(project_id: int, workflow: WorkflowInput):
    name = workflow.name.strip()
    steps = [step.strip() for step in workflow.steps]
    if not name or any(not step or len(step) > 6000 for step in steps):
        raise HTTPException(422, "Enter a name and a prompt of up to 6,000 characters for each step.")
    try:
        return {"id": engine.create_workflow(
            project_id, name, steps, workflow.routing or engine.settings()["default_routing"],
        )}
    except IntegrityError:
        raise HTTPException(404, "Project not found.") from None


@app.get("/api/providers")
def providers():
    return engine.status()


@app.post("/api/providers/check")
def check_providers():
    return engine.probe()


@app.get("/api/jobs")
def jobs():
    return engine.jobs()


@app.get("/api/productions")
def productions():
    return engine.productions.list()


@app.get("/api/production-projects")
def production_projects():
    with engine.db() as db:
        return [dict(row) for row in db.execute("SELECT id,name FROM projects ORDER BY id DESC")]


@app.post("/api/productions", status_code=201)
def create_production(production: ProductionInput):
    name, topic = production.name.strip(), production.topic.strip()
    if not topic:
        raise HTTPException(422, "Enter a production topic.")
    spec = None
    if production.duration:
        spec = {"duration": production.duration, "language": production.language,
                "layout": production.layout, "style": production.visual_style.strip() or "Cinematic",
                "visual_mode": production.visual_mode, "chapter_length": production.chapter_length,
                "reuse_references": production.reuse_references, "final_size": production.final_size}
    try:
        created = engine.productions.create(name or topic[:120], topic, production.mode,
                                           production.routing or engine.settings()["default_routing"],
                                           production.web_research, production.project_id,
                                           production.auto_assets and spec is None,
                                           autonomous=spec, request_key=production.request_key if spec else None)
        engine.wake.set()
        return created
    except IntegrityError:
        raise HTTPException(404, "Project not found.") from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None


@app.patch("/api/productions/{workflow_id}")
def rename_production(workflow_id: int, body: ProductionRename):
    try:
        engine.productions.rename(workflow_id, body.name)
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return {"renamed": True}


@app.delete("/api/productions/{workflow_id}")
def delete_production(workflow_id: int):
    try:
        engine.productions.delete(workflow_id)
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    return {"deleted": True}


@app.post("/api/productions/{workflow_id}/control")
def control_production(workflow_id: int, control: ProductionControl):
    try:
        engine.autonomy.control(workflow_id, control.action)
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    engine.wake.set()
    return {"applied": True}


@app.post("/api/agent-jobs/{job_id}/handoff")
def complete_handoff(job_id: int, handoff: ManualOutput):
    try:
        engine.manual_result(job_id, handoff.output)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    except ValueError:
        raise HTTPException(422, "The response must match the JSON schema in the agent prompt.") from None
    return {"completed": True}


@app.post("/api/productions/{workflow_id}/version/{asset_id}")
def select_production_version(workflow_id: int, asset_id: int):
    try:
        engine.autonomy.use_asset(workflow_id, asset_id)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    return {"applied": True}


@app.post("/api/productions/{workflow_id}/images", status_code=202)
def batch_images(workflow_id: int, batch: ImageBatch):
    try:
        with engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = engine.media.queue_all(db, workflow_id, batch.route, tuple(dict.fromkeys(batch.references)))
        engine.wake.set()
        return {"ids": ids}
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@app.post("/api/productions/{workflow_id}/assets", status_code=202)
def create_asset(workflow_id: int, asset: AssetInput):
    routes = {
        "image": {"auto", "cloudflare", "sd_cli", "manual_flow"},
        "video": {"ffmpeg", "manual_flow", "cogvideo"},
        "reference": {"manual_flow"},
    }
    label = asset.label.strip()
    if asset.route not in routes[asset.kind] or (asset.kind == "reference" and not label):
        raise HTTPException(422, "Choose a valid route and give character references a name.")
    try:
        asset_id = engine.media.create(
            workflow_id, asset.shot, asset.kind, asset.route, tuple(dict.fromkeys(asset.references)),
            asset.source_id, label, asset.regenerate,
        )
        engine.wake.set()
        return {"id": asset_id}
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@app.put("/api/assets/{job_id}/file")
async def import_asset(job_id: int, request: Request):
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "Upload the media file as application/octet-stream.")
    engine.media.root.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with NamedTemporaryFile(dir=engine.media.root, delete=False) as upload:
            path = Path(upload.name)
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > UPLOAD_LIMIT:
                    raise HTTPException(413, "The media file exceeds 64 MB.")
                upload.write(chunk)
        engine.media.save(job_id, path)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
    return {"saved": True}


@app.get("/api/assets/{job_id}/file")
def asset_file(job_id: int):
    try:
        asset = engine.media.asset(job_id)
    except (LookupError, ValueError):
        raise HTTPException(404, "Asset file not found.") from None
    return FileResponse(asset.path, media_type=asset.mime, headers={"X-Content-Type-Options": "nosniff"})


@app.post("/api/productions/{workflow_id}/post", status_code=202)
def queue_post(workflow_id: int, options: PostInput):
    if (options.action == "export") != (options.shot is None):
        raise HTTPException(422, "Specify a shot for speech or segment rendering, and omit it for a full export.")
    if options.action != "speech" and options.lines is not None:
        raise HTTPException(422, "Queue custom speech separately before rendering.")
    try:
        post_id = engine.media.post.create(workflow_id, options.model_dump())
        engine.wake.set()
        return {"id": post_id}
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@app.put("/api/productions/{workflow_id}/voice")
def save_voice(workflow_id: int, voice: VoiceInput):
    if voice.variant not in VARIANTS:
        raise HTTPException(422, "Choose a supported eSpeak variant.")
    try:
        engine.media.post.save_voice(workflow_id, voice.speaker, voice.language, voice.variant, voice.rate, voice.pitch)
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return {"saved": True}


@app.get("/api/productions/{workflow_id}/voices")
def voices(workflow_id: int):
    with engine.db() as db:
        return [dict(row) for row in db.execute("""
            SELECT v.speaker,v.language,v.variant,v.rate,v.pitch FROM project_voices v
            JOIN workflows w ON w.project_id=v.project_id WHERE w.id=? ORDER BY v.speaker,v.language
        """, (workflow_id,))]


@app.post("/api/productions/{workflow_id}/sound", status_code=202)
def add_sound(workflow_id: int, sound: SoundInput):
    try:
        return {"id": engine.media.post.add_sound(workflow_id, sound.kind, sound.name, sound.license, sound.source)}
    except LookupError as error:
        raise HTTPException(404, str(error)) from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


@app.get("/api/assets/{job_id}/subtitles")
def subtitles(job_id: int, format: Literal["srt", "vtt"] = "srt"):
    with engine.db() as db:
        row = db.execute("SELECT subtitle FROM post_tasks WHERE job_id=?", (job_id,)).fetchone()
    if row is None or not row["subtitle"]:
        raise HTTPException(404, "Subtitles are unavailable.")
    if format == "vtt":
        cues = []
        for block in row["subtitle"].strip().split("\n\n"):
            number, timestamp, text = block.split("\n", 2)
            cues.append(f"{number}\n{timestamp.replace(',', '.')}\n{escape(text, quote=False)}")
        return PlainTextResponse("WEBVTT\n\n" + "\n\n".join(cues) + "\n", media_type="text/vtt")
    return PlainTextResponse(row["subtitle"], headers={
        "Content-Disposition": f'attachment; filename="subtitles-{job_id}.srt"',
    })


@app.get("/api/settings")
def public_settings():
    return {"default_routing": engine.settings()["default_routing"]}


@app.post("/api/jobs", status_code=202)
def submit(job: TextJob):
    prompt = job.prompt.strip()
    if not prompt:
        raise HTTPException(422, "Enter a prompt.")
    return {"id": engine.submit(prompt, job.routing or engine.settings()["default_routing"])}
