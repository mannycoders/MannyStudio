import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from uuid import uuid4

from cryptography.fernet import InvalidToken

from .agents import AGENTS, MANUAL_ROUTES, compact, parse_output
from .autonomy import Automation
from .media import Media
from .media_providers import set_resource_guard
from .production import Productions, outputs_before
from .providers import Gemini, Ollama, ProviderError
from .monitor import INTEGRATIONS, Monitor, exception_reason
from .resources import ResourceGuard
from .source_cinema import SourceCinema
from .storage import DEFAULT_SETTINGS, CredentialVault, initialize_storage

DATA_DIR = Path(__file__).resolve().parent.parent / ".manny"
LEASE_SECONDS = 600


class Engine:
    def __init__(self, database: Path = DATA_DIR / "studio.sqlite3"):
        self.database = database
        self.resources = ResourceGuard(on_lock_change=self._save_thermal_lock)
        set_resource_guard(self._subprocess_thermal_check)
        self.wake = Event()
        self.monitor = Monitor(self)
        self.productions = Productions(self)
        self.autonomy = Automation(self)
        self.source_cinema = SourceCinema(self)
        self.vault = CredentialVault(database.parent / "credentials.key")
        self.providers = {provider.name: provider for provider in (
            Ollama(self.settings, workdir=database.parent), Gemini(self.gemini_key, self.settings),
        )}
        self.media = Media(self)
        self.providers.update(self.media.providers)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS providers (
                    name TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'unchecked',
                    message TEXT NOT NULL DEFAULT '', retry_at REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0, quota_hits INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY, prompt TEXT NOT NULL, routing TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued', ready_at REAL NOT NULL DEFAULT 0,
                    lease_id TEXT, lease_until REAL, provider TEXT, result TEXT,
                    message TEXT NOT NULL DEFAULT ''
                );
            """)
            db.executemany("INSERT OR IGNORE INTO providers(name) VALUES (?)",
                           [(name,) for name in self.providers])
            initialize_storage(db)
            db.executemany("INSERT OR IGNORE INTO integration_parameters(name) VALUES (?)",
                           [(name,) for name in INTEGRATIONS])
            legacy_key = os.environ.get("MANNY_GEMINI_FREE_API_KEY", "").strip()
            if legacy_key and not db.execute(
                "SELECT 1 FROM provider_credentials WHERE provider='gemini'"
            ).fetchone():
                db.execute("INSERT INTO provider_credentials VALUES ('gemini', ?, 1)",
                           (self.vault.encrypt(legacy_key),))
            lock_row = db.execute("SELECT value FROM system_parameters WHERE name='thermal_lock'").fetchone()
            reason_row = db.execute("SELECT value FROM system_parameters WHERE name='thermal_reason'").fetchone()
            self.resources.restore_lock(
                bool(lock_row and lock_row["value"] == "1"),
                reason_row["value"] if reason_row else "",
            )

    def _save_thermal_lock(self, locked: bool, reason: str) -> None:
        try:
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO system_parameters(name, value) VALUES ('thermal_lock', ?)",
                           ("1" if locked else "0",))
                db.execute("INSERT OR REPLACE INTO system_parameters(name, value) VALUES ('thermal_reason', ?)",
                           (reason if locked else "",))
        except sqlite3.Error:
            pass

    def _subprocess_thermal_check(self, gpu_required=False):
        settings = self.settings()
        ok, kind, reason, cooldown = self.resources.check_local(settings, gpu_required=gpu_required)
        if not ok:
            self.monitor.event(f"resources.{kind}", "error" if kind == "thermal" else "warning", reason)
            return ProviderError(kind, reason, 3600 if kind == "thermal" else cooldown)

    def settings(self) -> dict:
        with self.db() as db:
            rows = dict(db.execute("SELECT name, value FROM system_parameters").fetchall())
        values = {name: type(default)(rows[name]) for name, default in DEFAULT_SETTINGS.items()}
        values["max_gpu_temp_c"] = min(values["max_gpu_temp_c"], 75)
        return values

    def save_settings(self, values: dict):
        with self.db() as db:
            db.executemany("UPDATE system_parameters SET value=? WHERE name=?",
                           [(str(value), name) for name, value in values.items()])

    def integrations(self) -> list[dict]:
        live = {row["name"]: row for row in self.status()}
        with self.db() as db:
            planned = {row["name"]: dict(row) for row in db.execute("SELECT * FROM integration_parameters")}
            attempts = dict(db.execute(
                "SELECT provider, attempts FROM provider_daily_usage WHERE day=date('now')"
            ).fetchall())
        result = []
        for name, (label, kind) in INTEGRATIONS.items():
            status = live.get(name)
            config = planned[name]
            used = attempts.get(name, 0) if status is not None else None
            limit = config["daily_plan"]
            left = max(0, limit - used) if limit is not None and used is not None else None
            result.append({
                **config, "name": name, "label": label, "kind": kind,
                "state": status["state"] if status else ("manual" if name == "google_flow" else "planned"),
                "model": status["model"] if status else None,
                "generated": status["generated"] if status else 0,
                "message": status["message"] if status else (
                    "Use Flow in your browser and import the downloaded result." if name == "google_flow" else ""
                ),
                "retry_at": status["retry_at"] if status else None,
                "checked_at": status["checked_at"] if status else None,
                "attempts_today": used, "local_remaining": left,
                "attempts_total": status["attempts"] if status else None,
                "quota_hits": status["quota_hits"] if status else None,
                "provider_remaining": "not reported" if name in {"gemini", "cloudflare", "cogvideo"} else (
                    "unmetered locally" if name in {"ollama", "sd_cli", "ffmpeg", "espeak", "story_card", "piper"} else "pending setup"
                ),
            })
        return result

    def save_integration_plan(self, name: str, plan: dict):
        with self.db() as db:
            db.execute("""
                INSERT INTO integration_parameters(name,planned_model,daily_plan,notes,setup_target)
                VALUES (:name,:planned_model,:daily_plan,:notes,:setup_target)
                ON CONFLICT(name) DO UPDATE SET planned_model=excluded.planned_model,
                    daily_plan=excluded.daily_plan, notes=excluded.notes, setup_target=excluded.setup_target
            """, dict(plan, name=name))

    def gemini_key(self) -> str:
        return self.provider_key("gemini")

    def provider_key(self, name: str) -> str:
        with self.db() as db:
            row = db.execute("SELECT encrypted_key FROM provider_credentials "
                             "WHERE provider=? AND enabled=1", (name,)).fetchone()
        if row is not None and row["encrypted_key"]:
            try:
                return self.vault.decrypt(row["encrypted_key"])
            except (OSError, ValueError, InvalidToken):
                return ""
        return ""

    def credential_status(self) -> dict:
        with self.db() as db:
            row = db.execute("SELECT enabled, encrypted_key IS NOT NULL AS has_key "
                             "FROM provider_credentials WHERE provider='gemini'").fetchone()
        enabled, has_key = (bool(row["enabled"]), bool(row["has_key"])) if row else (False, False)
        return {"enabled": enabled, "has_key": has_key, "usable": bool(self.gemini_key())}

    def save_gemini(self, key: str, enabled: bool, clear: bool):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT encrypted_key FROM provider_credentials WHERE provider='gemini'").fetchone()
            encrypted = row["encrypted_key"] if row and not clear else None
            if key:
                encrypted = self.vault.encrypt(key)
            if enabled and not encrypted:
                raise ValueError("Enter a Gemini API key before enabling Gemini.")
            db.execute("""
                INSERT INTO provider_credentials VALUES ('gemini', ?, ?)
                ON CONFLICT(provider) DO UPDATE SET encrypted_key=excluded.encrypted_key,
                    enabled=excluded.enabled
            """, (encrypted, enabled))
            db.execute("UPDATE providers SET state='unchecked', message='', retry_at=0, checked_at=NULL "
                       "WHERE name='gemini' AND state!='quota'")
            db.execute("UPDATE jobs SET ready_at=0 WHERE state='paused' AND routing!='local_only'")
        self.wake.set()

    def create_project(self, name: str, description: str) -> int:
        with self.db() as db:
            return db.execute("INSERT INTO projects(name, description) VALUES (?, ?)",
                              (name, description)).lastrowid

    def create_workflow(self, project_id: int, name: str, steps: list[str], routing: str) -> int:
        with self.db() as db:
            workflow_id = db.execute("INSERT INTO workflows(project_id, name) VALUES (?, ?)",
                                     (project_id, name)).lastrowid
            db.executemany("INSERT INTO jobs(prompt, routing, workflow_id) VALUES (?, ?, ?)",
                           [(prompt, routing, workflow_id) for prompt in steps])
        self.wake.set()
        return workflow_id

    def projects(self) -> list[dict]:
        with self.db() as db:
            db.execute("BEGIN")
            projects = {row["id"]: dict(row, workflows=[]) for row in db.execute("SELECT * FROM projects ORDER BY id DESC")}
            workflows = {row["id"]: dict(row, steps=[]) for row in db.execute("SELECT * FROM workflows ORDER BY id DESC")}
            for row in db.execute("""
                SELECT id, workflow_id, prompt, routing, state, ready_at, provider, result, message
                FROM jobs WHERE workflow_id IS NOT NULL ORDER BY id
            """):
                workflows[row["workflow_id"]]["steps"].append(dict(row))
        for workflow in workflows.values():
            steps = workflow["steps"]
            current = next((step for step in steps if step["state"] != "completed"), None)
            workflow["state"] = current["state"] if current else "completed"
            projects[workflow["project_id"]]["workflows"].append(workflow)
        return list(projects.values())

    def submit(self, prompt: str, routing: str) -> int:
        with self.db() as db:
            job_id = db.execute("INSERT INTO jobs(prompt, routing) VALUES (?, ?)",
                                (prompt, routing)).lastrowid
        self.wake.set()
        return job_id

    def jobs(self) -> list[dict]:
        with self.db() as db:
            return [dict(row) for row in db.execute("""
                SELECT id, prompt, routing, state, ready_at, provider, result, message, workflow_id
                FROM jobs WHERE agent IS NULL AND is_media=0 ORDER BY id DESC LIMIT 20
            """)]

    def status(self) -> list[dict]:
        with self.db() as db:
            rows = [dict(row) for row in db.execute("""
                SELECT p.*,COALESCE(g.completed,0) AS generated FROM providers p
                LEFT JOIN (SELECT provider,COUNT(*) AS completed FROM jobs
                           WHERE state='completed' GROUP BY provider) g ON g.provider=p.name
                ORDER BY p.name DESC
            """)]
        for row in rows:
            provider = self.providers[row["name"]]
            row.update(model=provider.model, configured=provider.configured)
            if row["name"] == "cogvideo":
                row.update(state="access", retry_at=0, message="Disabled. Use Google Flow manual handoff.")
            elif not provider.configured:
                row.update(state="unconfigured", retry_at=0,
                           message="Configure this provider in Admin.")
            elif row["retry_at"] and row["retry_at"] <= time.time():
                row.update(state="retry due")
        return rows

    def record(self, name: str, error: ProviderError | None, job_id=None):
        state = error.state if error and error.state != "rejected" else "available"
        retry_at = time.time() + error.retry_after if state in {"quota", "unavailable", "access"} else 0
        with self.db() as db:
            db.execute("""
                UPDATE providers SET state=?, message=?, checked_at=?,
                    retry_at=CASE WHEN state='quota' AND ?='quota' THEN MAX(retry_at, ?) ELSE ? END,
                    quota_hits=quota_hits+?
                WHERE name=? AND (state!='quota' OR retry_at<=? OR ?='quota')
            """, (state, str(error) if error else "", time.time(), state, retry_at, retry_at,
                  int(state == "quota"), name, time.time(), state))
        if error:
            self.monitor.event(f"provider.{name}", "warning" if state == "quota" else "error",
                               str(error), job_id)

    def probe(self, only=None):
        for row in self.status():
            if only and row["name"] != only:
                continue
            if not row["configured"] or (row["state"] == "quota" and row["retry_at"] > time.time()):
                continue
            try:
                self.providers[row["name"]].check()
            except ProviderError as error:
                self.record(row["name"], error)
            else:
                with self.db() as db:
                    db.execute("""
                        UPDATE providers SET state='available', message='', retry_at=0, checked_at=?
                        WHERE name=? AND (state!='quota' OR retry_at<=?)
                    """, (time.time(), row["name"], time.time()))
                    if not self.resources.thermal_lock:
                        db.execute(
                            "UPDATE jobs SET ready_at=0 WHERE state='paused' "
                            "AND message NOT LIKE 'Available RAM%' AND message NOT LIKE 'GPU temperature%'"
                        )
        self.wake.set()
        return self.status()

    def claim(self):
        now = time.time()
        with self.db() as db:
            self.media.post.block_failed(db)
            self.autonomy.advance(db)
            return db.execute("""
                UPDATE jobs SET state='running', lease_id=?, lease_until=?, message=''
                WHERE id=(
                    SELECT id FROM jobs AS candidate
                    WHERE ((state IN ('queued', 'paused') AND ready_at<=?)
                        OR (state='running' AND lease_until<=?))
                    AND NOT EXISTS (SELECT 1 FROM jobs WHERE state='running' AND lease_until>?)
                    AND NOT EXISTS (SELECT 1 FROM autonomous_runs a
                                    WHERE a.workflow_id=candidate.workflow_id AND a.control!='active')
                    AND NOT (candidate.state='paused' AND candidate.message LIKE 'GPU temperature%'
                             AND EXISTS (SELECT 1 FROM system_parameters WHERE name='thermal_lock' AND value='1'))
                    AND (candidate.is_media=1 OR NOT EXISTS (
                        SELECT 1 FROM jobs AS previous WHERE previous.workflow_id=candidate.workflow_id
                        AND previous.is_media=0 AND previous.id<candidate.id AND previous.state!='completed'
                    ))
                    AND NOT EXISTS (
                        SELECT 1 FROM job_dependencies d JOIN jobs dependency ON dependency.id=d.requires
                        WHERE d.job_id=candidate.id AND dependency.state!='completed'
                    )
                    ORDER BY id LIMIT 1
                )
                RETURNING *
            """, (uuid4().hex, now + LEASE_SECONDS, now, now, now)).fetchone()

    def finish(self, job, state: str, *, ready_at=0, name=None, result=None, message="", format_retry=False):
        with self.db() as db:
            updated = db.execute("""
                UPDATE jobs SET state=?, ready_at=?, provider=?, result=?, message=?,
                    format_attempts=format_attempts+?, lease_id=NULL, lease_until=NULL WHERE id=? AND lease_id=?
            """, (state, ready_at, name, compact(result) if job["agent"] and result else result, message,
                  int(format_retry), job["id"], job["lease_id"]))
            if updated.rowcount and job["agent"] and state == "completed":
                self.productions.completed(db, job, result)
            if updated.rowcount and state == "failed" and job["agent"]:
                db.execute("UPDATE jobs SET state='blocked', message='An earlier agent failed.' "
                           "WHERE workflow_id=? AND id>? AND state='queued' AND agent IS NOT NULL",
                           (job["workflow_id"], job["id"]))
                db.execute("UPDATE productions SET outcome='failed' WHERE workflow_id=?",
                           (job["workflow_id"],))

    def agent_result(self, job, text: str, data: dict) -> dict:
        result = parse_output(job["agent"], text, data.get("cinematic", False))
        if job["agent"] == "storyboard" and data.get("cinematic") and len(result["shots"]) != data["shot_count"]:
            raise ValueError("The storyboard needs the planned number of shots.")
        if job["agent"] == "research":
            result.update(data["research"])
        if job["agent"] == "prompts":
            with self.db() as db:
                shots = outputs_before(db, job)["storyboard"]["shots"]
            if len(result["prompts"]) != len(shots):
                raise ValueError("Provide exactly one prompt per storyboard shot.")
        return result

    def manual_result(self, job_id: int, text: str):
        with self.db() as db:
            job = db.execute("SELECT * FROM jobs WHERE id=? AND state='awaiting_input'", (job_id,)).fetchone()
        if job is None or job["routing"] not in MANUAL_ROUTES:
            raise LookupError("This agent is not awaiting manual input.")
        result = self.agent_result(job, text, json.loads(job["agent_input"]))
        with self.db() as db:
            job = db.execute("""
                UPDATE jobs SET state='running', lease_id=?, lease_until=?
                WHERE id=? AND state='awaiting_input' RETURNING *
            """, (uuid4().hex, time.time() + LEASE_SECONDS, job_id)).fetchone()
        if job is None:
            raise LookupError("The handoff was already submitted.")
        self.finish(job, "completed", name=MANUAL_ROUTES[job["routing"]], result=result)

    def check_local_resources(self, job, name=None) -> tuple[bool, str]:
        settings = self.settings()
        ok, kind, reason, cooldown = self.resources.check_local(settings, gpu_required=name == "sd_cli")
        if ok:
            return True, ""
        if settings.get("unload_idle_ollama", 1):
            self.providers["ollama"].unload()
        self.monitor.event(f"resources.{kind}", "warning" if kind == "ram" else "error", reason, job["id"])
        ready_at = time.time() + (3600 if kind == "thermal" else cooldown)
        self.finish(job, "paused", ready_at=ready_at, name=name, message=reason)
        return False, kind

    @staticmethod
    def _cache_key(provider_name: str, model: str, prompt: str, schema, project_id=None) -> str:
        payload = json.dumps(
            {"provider": provider_name, "model": model, "prompt": prompt, "schema": schema, "project": project_id},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _cached_response(self, key: str) -> str | None:
        with self.db() as db:
            row = db.execute("SELECT response FROM ai_cache WHERE cache_key=?", (key,)).fetchone()
        return row["response"] if row else None

    def _save_cache(self, key: str, provider_name: str, response: str) -> None:
        with self.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO ai_cache(cache_key, provider, response, created_at) VALUES (?,?,?,?)",
                (key, provider_name, response, time.time()),
            )
            db.execute(
                "DELETE FROM ai_cache WHERE rowid IN "
                "(SELECT rowid FROM ai_cache ORDER BY created_at DESC LIMIT -1 OFFSET 500)"
            )

    def execute(self, job):
        if job["routing"] in {"source_pages", "source_treatment"}:
            self.source_cinema.execute(job)
            return
        if job["is_media"]:
            self.media.execute(job)
            return
        data = self.productions.prepare(job) if job["agent"] else None
        if data and job["routing"] in MANUAL_ROUTES:
            self.finish(job, "awaiting_input", message="Copy the prompt to the provider and paste its JSON response.")
            return
        prompt = data["prompt"] if data else job["prompt"]
        if data and job["format_attempts"]:
            prompt += "\nUse very short field values and close the JSON object. Use the exact required keys and counts."
        status = {row["name"]: row for row in self.status()}
        routes = {
            "local_only": ("ollama",),
            "local_first": ("ollama", "gemini"),
            "cloud_first": ("gemini", "ollama"),
            "studio_gemini": ("gemini",),
        }
        if data and data.get("cinematic") and job["agent"] in {"storyboard", "prompts"}:
            routes[job["routing"]] = ("gemini",)
        retry_times = []
        with self.db() as db:
            owner = db.execute("SELECT project_id FROM workflows WHERE id=?", (job["workflow_id"],)).fetchone()
        project_id = owner[0] if owner else None
        for name in routes[job["routing"]]:
            row = status[name]
            if not row["configured"]:
                retry_times.append(time.time() + 300)
                continue
            if row["retry_at"] > time.time():
                retry_times.append(row["retry_at"])
                continue
            provider = self.providers[name]
            schema = (data.get("schema") or AGENTS[job["agent"]].output.model_json_schema()) if data else None
            cache_key = None if (job["format_attempts"] or job["revision"]) else self._cache_key(
                name, provider.model, prompt, schema, project_id
            )
            if cache_key:
                cached = self._cached_response(cache_key)
                if cached is not None:
                    try:
                        result = self.agent_result(job, cached, data) if data else cached
                        self.finish(job, "completed", name=name, result=result)
                        return
                    except ValueError:
                        pass
            if name == "ollama":
                settings = self.settings()
                ok, kind, reason, cooldown = self.resources.check_local(settings, gpu_required=True)
                if not ok:
                    if settings.get("unload_idle_ollama", 1):
                        provider.unload()
                    self.monitor.event(f"resources.{kind}", "warning" if kind == "ram" else "error", reason, job["id"])
                    if job["routing"] == "local_first" and status["gemini"]["configured"]:
                        retry_times.append(time.time() + (3600 if kind == "thermal" else cooldown))
                        continue
                    self.finish(job, "paused", ready_at=time.time() + (3600 if kind == "thermal" else cooldown),
                                name=name, message=reason)
                    return
            try:
                provider.check()
                self.count_attempt(name)
                if data:
                    response = provider.generate(prompt, schema=schema)
                    result = self.agent_result(job, response, data)
                    if cache_key:
                        self._save_cache(cache_key, name, response)
                else:
                    result = provider.generate(prompt)
                    if cache_key:
                        self._save_cache(cache_key, name, result)
            except ValueError:
                if not data:
                    raise
                self.monitor.event(f"agent.{job['agent']}", "warning", "Output did not match the agent contract.", job["id"])
                if job["format_attempts"]:
                    self.finish(job, "failed", name=name, message="Agent output failed validation after one retry.")
                else:
                    self.finish(job, "queued", message="Retrying structured output.", format_retry=True)
                return
            except ProviderError as error:
                if error.state in {"thermal", "ram", "sensor"}:
                    if name == "ollama":
                        provider.unload()
                    self.finish(job, "paused", name=name, message=str(error),
                                ready_at=time.time() + error.retry_after)
                    return
                self.record(name, error, job["id"])
                if error.state == "rejected":
                    self.finish(job, "failed", name=name, message=str(error))
                    return
                retry_times.append(time.time() + error.retry_after)
                continue
            if name == "ollama" and self.settings().get("unload_idle_ollama", 1) and job["routing"] == "cloud_first":
                provider.unload()
            self.record(name, None)
            self.finish(job, "completed", name=name, result=result)
            return
        self.finish(job, "paused", ready_at=min(retry_times),
                    message="Waiting for an eligible provider.")

    def count_attempt(self, name):
        with self.db() as db:
            db.execute("UPDATE providers SET attempts=attempts+1 WHERE name=?", (name,))
            db.execute("""
                INSERT INTO provider_daily_usage VALUES (?,date('now'),1)
                ON CONFLICT(provider,day) DO UPDATE SET attempts=attempts+1
            """, (name,))

    def _idle_delay(self) -> float:
        poll = max(2, min(30, self.settings().get("idle_poll_seconds", 10)))
        now = time.time()
        try:
            with self.db() as db:
                row = db.execute(
                    "SELECT MIN(ready_at) AS next_at FROM jobs WHERE state='paused' AND ready_at>?",
                    (now,),
                ).fetchone()
            if row and row["next_at"]:
                return max(1.0, min(float(poll), row["next_at"] - now))
        except sqlite3.Error:
            pass
        return float(poll)

    def run(self, stop: Event):
        while not stop.is_set():
            self.wake.clear()
            job = None
            try:
                job = self.claim()
                if job is not None:
                    self.execute(job)
                    continue
            except Exception as error:
                self.monitor.event("queue.execute" if job else "queue.claim", "error",
                                   exception_reason(error), job["id"] if job else None)
                if job is not None:
                    try:
                        self.finish(job, "paused", ready_at=time.time() + 60,
                                    message="Temporary worker error. Retrying automatically.")
                    except sqlite3.Error as error:
                        self.monitor.event("queue.recovery", "error", exception_reason(error), job["id"])
            self.wake.wait(self._idle_delay())
