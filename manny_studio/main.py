from contextlib import asynccontextmanager
from pathlib import Path
from sqlite3 import IntegrityError
from threading import Event, Thread
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .engine import Engine
from .monitor import INTEGRATIONS, exception_reason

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
    name: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=400)
    mode: Literal["short", "series", "movie"]
    routing: Literal["local_only", "local_first", "cloud_first", "manual_chatgpt", "manual_claude"] = "local_only"
    web_research: bool = False
    project_id: int | None = None


class ManualOutput(BaseModel):
    output: str = Field(min_length=1, max_length=16000)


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


@app.put("/api/admin/settings")
def update_settings(settings: SystemSettings):
    if settings.ollama_output >= settings.ollama_context:
        raise HTTPException(422, "Ollama output must be smaller than its context.")
    engine.save_settings(settings.model_dump())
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
    if not name or not topic:
        raise HTTPException(422, "Enter a project name and topic.")
    try:
        return engine.productions.create(name, topic, production.mode, production.routing,
                                         production.web_research, production.project_id)
    except IntegrityError:
        raise HTTPException(404, "Project not found.") from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None


@app.post("/api/agent-jobs/{job_id}/handoff")
def complete_handoff(job_id: int, handoff: ManualOutput):
    try:
        engine.manual_result(job_id, handoff.output)
    except LookupError as error:
        raise HTTPException(409, str(error)) from None
    except ValueError:
        raise HTTPException(422, "The response must match the JSON schema in the agent prompt.") from None
    return {"completed": True}


@app.get("/api/settings")
def public_settings():
    return {"default_routing": engine.settings()["default_routing"]}


@app.post("/api/jobs", status_code=202)
def submit(job: TextJob):
    prompt = job.prompt.strip()
    if not prompt:
        raise HTTPException(422, "Enter a prompt.")
    return {"id": engine.submit(prompt, job.routing or engine.settings()["default_routing"])}
