import os

from cryptography.fernet import Fernet


DEFAULT_SETTINGS = {
    "default_routing": "cloud_first",
    "ollama_context": 2048,
    "ollama_output": 512,
    "gemini_output": 1024,
    "production_visuals": "prefer_ai",
    "speech_engine": "prefer_piper",
    "min_free_ram_mb": 768,
    "max_gpu_temp_c": 75,
    "resource_cooldown_seconds": 60,
    "unload_idle_ollama": 1,
    "idle_poll_seconds": 10,
    "source_max_mb": 48,
    "source_max_pages": 80,
}


def initialize_storage(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS system_parameters (
            name TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS provider_credentials (
            provider TEXT PRIMARY KEY REFERENCES providers(name),
            encrypted_key TEXT, enabled INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS workflows (
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
            name TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS integration_parameters (
            name TEXT PRIMARY KEY, planned_model TEXT NOT NULL DEFAULT '',
            daily_plan INTEGER, notes TEXT NOT NULL DEFAULT '', setup_target TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS provider_daily_usage (
            provider TEXT NOT NULL, day TEXT NOT NULL, attempts INTEGER NOT NULL,
            PRIMARY KEY(provider, day)
        );
        CREATE TABLE IF NOT EXISTS system_events (
            id INTEGER PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            area TEXT NOT NULL, severity TEXT NOT NULL, reason TEXT NOT NULL, job_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS app_run (
            singleton INTEGER PRIMARY KEY CHECK (singleton=1), started_at REAL NOT NULL,
            stopped_at REAL
        );
        CREATE TABLE IF NOT EXISTS productions (
            workflow_id INTEGER PRIMARY KEY REFERENCES workflows(id),
            topic TEXT NOT NULL, mode TEXT NOT NULL, web_research INTEGER NOT NULL,
            outcome TEXT, auto_assets INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS project_memory (
            project_id INTEGER PRIMARY KEY REFERENCES projects(id),
            workflow_id INTEGER NOT NULL REFERENCES workflows(id), memory TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS media_settings (
            singleton INTEGER PRIMARY KEY CHECK (singleton=1),
            cloud_account TEXT NOT NULL DEFAULT '', sd_binary TEXT NOT NULL DEFAULT '',
            sd_model TEXT NOT NULL DEFAULT '', local_fallback INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO media_settings(singleton) VALUES (1);
        CREATE TABLE IF NOT EXISTS media_tasks (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
            shot INTEGER NOT NULL, kind TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '', reference_ids TEXT NOT NULL DEFAULT '[]',
            source_id INTEGER REFERENCES media_tasks(job_id), filename TEXT, mime TEXT
        );
        CREATE INDEX IF NOT EXISTS media_shot ON media_tasks(shot,kind);
        CREATE TABLE IF NOT EXISTS post_tasks (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id), options TEXT NOT NULL,
            details TEXT, subtitle TEXT
        );
        CREATE TABLE IF NOT EXISTS job_dependencies (
            job_id INTEGER NOT NULL REFERENCES jobs(id), requires INTEGER NOT NULL REFERENCES jobs(id),
            PRIMARY KEY(job_id,requires)
        );
        CREATE TABLE IF NOT EXISTS project_voices (
            project_id INTEGER NOT NULL REFERENCES projects(id), speaker TEXT NOT NULL,
            language TEXT NOT NULL, variant TEXT NOT NULL, rate INTEGER NOT NULL, pitch INTEGER NOT NULL,
            PRIMARY KEY(project_id,speaker,language)
        );
        CREATE TABLE IF NOT EXISTS autonomous_runs (
            workflow_id INTEGER PRIMARY KEY REFERENCES productions(workflow_id),
            spec TEXT NOT NULL, request_key TEXT UNIQUE, control TEXT NOT NULL DEFAULT 'active',
            export_id INTEGER REFERENCES jobs(id), problem TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS autonomous_shots (
            workflow_id INTEGER NOT NULL REFERENCES autonomous_runs(workflow_id),
            shot INTEGER NOT NULL, image_id INTEGER NOT NULL REFERENCES jobs(id),
            speech_id INTEGER NOT NULL REFERENCES jobs(id), segment_id INTEGER REFERENCES jobs(id),
            PRIMARY KEY(workflow_id,shot)
        );
        CREATE TABLE IF NOT EXISTS production_chapters (
            root_id INTEGER NOT NULL REFERENCES autonomous_runs(workflow_id),
            ordinal INTEGER NOT NULL, workflow_id INTEGER NOT NULL UNIQUE REFERENCES autonomous_runs(workflow_id),
            PRIMARY KEY(root_id,ordinal)
        );
        CREATE TABLE IF NOT EXISTS remote_media (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id), remote_id TEXT, started_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_cache (
            cache_key TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            response TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS production_bibles (
            workflow_id INTEGER NOT NULL REFERENCES productions(workflow_id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            brief TEXT NOT NULL,
            PRIMARY KEY(workflow_id,version)
        );
        CREATE TABLE IF NOT EXISTS studio_shot_edits (
            workflow_id INTEGER NOT NULL REFERENCES productions(workflow_id) ON DELETE CASCADE,
            shot INTEGER NOT NULL,
            edits TEXT NOT NULL DEFAULT '{}',
            prompt_job INTEGER,
            PRIMARY KEY(workflow_id,shot)
        );
        CREATE TABLE IF NOT EXISTS source_documents (
            workflow_id INTEGER PRIMARY KEY REFERENCES productions(workflow_id) ON DELETE CASCADE,
            digest TEXT NOT NULL, title TEXT NOT NULL, page_count INTEGER NOT NULL,
            first_page INTEGER NOT NULL, last_page INTEGER NOT NULL,
            source_type TEXT NOT NULL, rights TEXT NOT NULL, attribution TEXT NOT NULL,
            preferences TEXT NOT NULL DEFAULT '{}', proposal TEXT,
            proposal_version INTEGER NOT NULL DEFAULT 0, approved INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS source_treatments (
            workflow_id INTEGER NOT NULL REFERENCES source_documents(workflow_id) ON DELETE CASCADE,
            version INTEGER NOT NULL, treatment TEXT NOT NULL, PRIMARY KEY(workflow_id,version)
        );
        CREATE TABLE IF NOT EXISTS source_batches (
            workflow_id INTEGER NOT NULL REFERENCES source_documents(workflow_id) ON DELETE CASCADE,
            first_page INTEGER NOT NULL, last_page INTEGER NOT NULL,
            job_id INTEGER NOT NULL, analysis TEXT, PRIMARY KEY(workflow_id,first_page)
        );
    """)
    db.execute("BEGIN IMMEDIATE")
    if "workflow_id" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
        db.execute("ALTER TABLE jobs ADD COLUMN workflow_id INTEGER REFERENCES workflows(id)")
    job_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
    for name, definition in (
        ("agent", "TEXT"), ("agent_input", "TEXT"), ("revision", "INTEGER NOT NULL DEFAULT 0"),
        ("format_attempts", "INTEGER NOT NULL DEFAULT 0"), ("is_media", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in job_columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
    if "auto_assets" not in {row["name"] for row in db.execute("PRAGMA table_info(productions)")}:
        db.execute("ALTER TABLE productions ADD COLUMN auto_assets INTEGER NOT NULL DEFAULT 0")
    if "checked_at" not in {row["name"] for row in db.execute("PRAGMA table_info(providers)")}:
        db.execute("ALTER TABLE providers ADD COLUMN checked_at REAL")
    if "setup_target" not in {row["name"] for row in db.execute("PRAGMA table_info(integration_parameters)")}:
        db.execute("ALTER TABLE integration_parameters ADD COLUMN setup_target TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE INDEX IF NOT EXISTS jobs_workflow ON jobs(workflow_id, id)")
    db.executemany("INSERT OR IGNORE INTO system_parameters VALUES (?, ?)",
                   [(name, str(value)) for name, value in DEFAULT_SETTINGS.items()])


class CredentialVault:
    def __init__(self, path):
        self.path = path

    def encrypt(self, value: str) -> str:
        if not self.path.exists():
            # Creation is serialized by the caller's SQLite write transaction.
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(Fernet.generate_key())
        return Fernet(self.path.read_bytes()).encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        return Fernet(self.path.read_bytes()).decrypt(value.encode()).decode()
