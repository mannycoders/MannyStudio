import os

from cryptography.fernet import Fernet


DEFAULT_SETTINGS = {
    "default_routing": "local_only",
    "ollama_context": 2048,
    "ollama_output": 512,
    "gemini_output": 1024,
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
            outcome TEXT
        );
        CREATE TABLE IF NOT EXISTS project_memory (
            project_id INTEGER PRIMARY KEY REFERENCES projects(id),
            workflow_id INTEGER NOT NULL REFERENCES workflows(id), memory TEXT NOT NULL
        );
    """)
    db.execute("BEGIN IMMEDIATE")
    if "workflow_id" not in {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}:
        db.execute("ALTER TABLE jobs ADD COLUMN workflow_id INTEGER REFERENCES workflows(id)")
    job_columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
    for name, definition in (
        ("agent", "TEXT"), ("agent_input", "TEXT"), ("revision", "INTEGER NOT NULL DEFAULT 0"),
        ("format_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in job_columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")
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
