import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from traceback import extract_tb

logger = logging.getLogger(__name__)

INTEGRATIONS = {
    "ollama": ("Ollama", "Local AI"),
    "gemini": ("Gemini", "Cloud AI"),
    "chatgpt_go": ("ChatGPT Go", "Cloud AI"),
    "claude_free": ("Claude Free", "Cloud AI"),
    "ffmpeg": ("FFmpeg", "Media processing"),
    "playwright": ("Playwright", "Browser automation"),
    "cloudflare": ("Cloudflare Workers AI", "Cloud image generation"),
    "sd_cli": ("Stable Diffusion CLI", "Local image fallback"),
    "google_flow": ("Google Flow", "Manual image and video handoff"),
    "espeak": ("eSpeak NG", "Offline English and Hindi speech"),
    "story_card": ("Story cards", "Illustrated visual fallback"),
    "cogvideo": ("CogVideoX-Flash", "Disabled (BigModel India registration unavailable)"),
    "piper": ("Piper", "Local neural narration"),
}


def exception_reason(error: Exception) -> str:
    # Exception messages can include secrets, prompts or request data.
    frame = next(iter(extract_tb(error.__traceback__)[-1:]), None)
    location = f" at {Path(frame.filename).name}:{frame.lineno} ({frame.name})" if frame else ""
    code = f" [{error.sqlite_errorname}]" if getattr(error, "sqlite_errorname", None) else ""
    return f"{type(error).__name__}{code}{location}"


class Monitor:
    def __init__(self, engine):
        self.engine = engine
        self.worker = None
        self.started_at = time.time()

    def start(self):
        self.started_at = time.time()
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT stopped_at FROM app_run WHERE singleton=1").fetchone()
            if old is not None and old["stopped_at"] is None:
                db.execute("""
                    INSERT INTO system_events(area,severity,reason) VALUES (
                        'application','warning','Previous process ended without recording shutdown. Exit cause unavailable.')
                """)
            db.execute("INSERT OR REPLACE INTO app_run VALUES (1, ?, NULL)", (self.started_at,))

    def stop(self):
        with self.engine.db() as db:
            db.execute("UPDATE app_run SET stopped_at=? WHERE singleton=1 AND started_at=?",
                       (time.time(), self.started_at))

    def event(self, area, severity, reason, job_id=None):
        try:
            with self.engine.db() as db:
                db.execute("INSERT INTO system_events(area,severity,reason,job_id) VALUES (?,?,?,?)",
                           (area, severity, reason[:500], job_id))
                db.execute("DELETE FROM system_events WHERE id <= "
                           "(SELECT MAX(id) - 500 FROM system_events)")
        except sqlite3.Error:
            logger.error("%s %s %s job=%s", area, severity, reason[:500], job_id)

    def snapshot(self):
        components = {"api": "up", "queue_worker": "up" if self.worker and self.worker.is_alive() else "down"}
        counts, events = {}, []
        try:
            with self.engine.db() as db:
                counts = dict(db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
                events = [dict(row) for row in db.execute("SELECT * FROM system_events ORDER BY id DESC LIMIT 30")]
            components["sqlite"] = "up"
        except sqlite3.Error as error:
            components["sqlite"] = "down"
            self.event("storage.sqlite", "error", exception_reason(error))
        disk = shutil.disk_usage(self.engine.database.parent)
        resources = self.engine.resources.snapshot()
        return {
            "components": components, "queue": counts, "events": events,
            "uptime_seconds": int(time.time() - self.started_at),
            "logical_cpus": os.cpu_count(), "disk_free_bytes": disk.free,
            "resources": resources,
        }
