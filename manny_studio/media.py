import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .media_providers import CloudflareImage, LocalImage, MediaInput, MotionPreview
from .providers import ProviderError
from .postproduction import PostProduction
from .story_cards import StoryCards
from .video_provider import FreeVideo

ACTIVE = ("queued", "running", "paused", "awaiting_input")
IMAGE_LIMIT = 12 * 1024 * 1024
UPLOAD_LIMIT = 64 * 1024 * 1024
MANUAL = "manual_flow"


def file_format(path: Path, kind: str):
    with path.open("rb") as file:
        head = file.read(20)
    formats = (
        (head.startswith(b"\x89PNG\r\n\x1a\n"), ".png", "image/png"),
        (head.startswith(b"\xff\xd8\xff"), ".jpg", "image/jpeg"),
        (head[:4] == b"RIFF" and head[8:12] == b"WEBP", ".webp", "image/webp"),
        (head[4:8] == b"ftyp" and head[8:12] != b"qt  ", ".mp4", "video/mp4"),
        (head.startswith(b"\x1a\x45\xdf\xa3"), ".webm", "video/webm"),
        (head[:4] == b"RIFF" and head[8:12] == b"WAVE", ".wav", "audio/wav"),
        (head.startswith(b"ID3") or (len(head) > 2 and head[0] == 255 and head[1] & 224 == 224),
         ".mp3", "audio/mpeg"),
        (head.startswith(b"OggS"), ".ogg", "audio/ogg"),
    )
    family = ("video/" if kind in {"video", "segment", "export"} else
              "audio/" if kind in {"speech", "music", "effect"} else "image/")
    limit = IMAGE_LIMIT if family == "image/" else UPLOAD_LIMIT
    if kind == "export":
        limit = 2 * 1024 * 1024 * 1024
    for valid, extension, mime in formats:
        if valid and mime.startswith(family) and path.stat().st_size <= limit:
            return extension, mime
    raise ValueError(f"Expected a valid {family.rstrip('/')} file within the size limit.")


class Media:
    def __init__(self, engine):
        self.engine = engine
        self.providers = {adapter.name: adapter for adapter in (
            CloudflareImage(self.settings, lambda: engine.provider_key("cloudflare")),
            LocalImage(self.settings), MotionPreview(),
        )}
        self.post = PostProduction(self)
        self.providers["espeak"] = self.post.tts
        self.providers["piper"] = self.post.piper
        self.providers["story_card"] = StoryCards(self.providers["ffmpeg"])
        self.providers["cogvideo"] = FreeVideo(lambda: engine.provider_key("cogvideo"))

    @property
    def root(self):
        return self.engine.database.parent / "productions"

    def settings(self):
        with self.engine.db() as db:
            return dict(db.execute("""
                SELECT cloud_account,sd_binary,sd_model,local_fallback FROM media_settings WHERE singleton=1
            """).fetchone())

    def configure(self, settings, token, clear):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                UPDATE media_settings SET cloud_account=:cloud_account,sd_binary=:sd_binary,
                    sd_model=:sd_model,local_fallback=:local_fallback WHERE singleton=1
            """, settings)
            if token or clear:
                encrypted = self.engine.vault.encrypt(token) if token else None
                db.execute("""
                    INSERT INTO provider_credentials VALUES ('cloudflare',?,?)
                    ON CONFLICT(provider) DO UPDATE SET encrypted_key=excluded.encrypted_key,enabled=excluded.enabled
                """, (encrypted, bool(encrypted)))
            db.execute("""
                UPDATE providers SET state='unchecked',retry_at=0,checked_at=NULL,message=''
                WHERE name IN ('cloudflare','sd_cli','ffmpeg') AND state!='quota'
            """)
            db.execute("UPDATE jobs SET ready_at=0 WHERE is_media=1 AND state='paused'")
            if token:
                db.execute("""
                    UPDATE jobs SET state='queued',ready_at=0,message=''
                    WHERE state='awaiting_input' AND id IN (
                        SELECT job_id FROM media_tasks WHERE kind='image' AND (
                            jobs.routing IN ('auto','cloudflare') OR
                            (jobs.routing='auto_production' AND label='ai_stills' AND
                             (SELECT value FROM system_parameters WHERE name='production_visuals')!='manual')
                        )
                    )
                """)

    def storyboard(self, db, workflow_id):
        record = db.execute("""
            SELECT p.outcome,w.project_id FROM productions p JOIN workflows w ON w.id=p.workflow_id
            WHERE p.workflow_id=?
        """, (workflow_id,)).fetchone()
        if not record:
            raise LookupError("Production not found.")
        if record["outcome"] != "approved":
            raise ValueError("An approved storyboard is required.")
        results = {}
        for row in db.execute("""
            SELECT agent,result FROM jobs WHERE workflow_id=? AND state='completed'
            AND agent IN ('storyboard','prompts') ORDER BY id
        """, (workflow_id,)):
            results[row["agent"]] = json.loads(row["result"])
        return record["project_id"], results["storyboard"]["shots"], results["prompts"]["prompts"]

    def create(self, workflow_id, shot, kind, route, refs, source_id, label="", retry=False):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.enqueue(db, workflow_id, shot, kind, route, refs, source_id, label, retry)

    def enqueue(self, db, workflow_id, shot, kind, route, refs=(), source_id=None, label="", retry=False):
        project_id, shots, prompts = self.storyboard(db, workflow_id)
        if kind == "reference":
            shot = 0
            prompt = f"Import an image reference for {label}."
        else:
            if not 1 <= shot <= len(shots):
                raise ValueError("Invalid storyboard shot.")
            panel = shots[shot - 1]
            prompt = f"Shot {shot}. Framing: {panel['framing']} Setting: {panel['setting']} Action: {panel['action']}"
            prompt += f" Visual direction: {prompts[shot - 1]}"
            if kind == "video":
                prompt += f" Sound: {panel['audio']}"
            if route in {"cinematic", "cogvideo", "auto_production"}:
                run = db.execute("SELECT spec FROM autonomous_runs WHERE workflow_id=?", (workflow_id,)).fetchone()
                if run:
                    spec = json.loads(run["spec"])
                    design = db.execute("""
                        SELECT result FROM jobs WHERE workflow_id=? AND agent='design' AND state='completed'
                        ORDER BY id DESC LIMIT 1
                    """, (workflow_id,)).fetchone()
                    cast = json.loads(design["result"])["characters"] if design else []
                    known = ", ".join(f"{item['name']}: {item['appearance'][:75]}" for item in cast
                                      if item["name"].casefold() in prompt.casefold())
                    prompt = f"Style: {spec['style']}. " + prompt + (f" Keep character design: {known}." if known else "")
        if refs and (kind == "reference" or route in {"sd_cli", "ffmpeg", "cogvideo", "cinematic"}):
            raise ValueError("The selected route cannot use character references.")
        references = [self.get_input(db, ref_id, project_id, "reference") for ref_id in refs]
        if references:
            prompt += " Preserve these character identities: " + ", ".join(
                f"reference image {index}: {ref.label}" for index, ref in enumerate(references)
            )
        if source_id is not None:
            if kind != "video":
                raise ValueError("A start frame is only used for a video.")
            self.get_input(db, source_id, project_id, "image", workflow_id, shot)
        if route == "ffmpeg" and source_id is None:
            raise ValueError("Create or import a shot image before generating a motion preview.")
        if kind != "reference":
            rows = db.execute("""
                SELECT j.id,j.state FROM jobs j JOIN media_tasks m ON m.job_id=j.id
                WHERE j.workflow_id=? AND m.shot=? AND m.kind=?
                AND (?!='cinematic' OR (j.routing!='ffmpeg' AND COALESCE(j.provider,'')!='ffmpeg'))
                AND (?!='ai_stills' OR (m.label!='story_cards' AND COALESCE(j.provider,'')!='story_card'))
                ORDER BY j.id DESC
            """, (workflow_id, shot, kind, route, label)).fetchall()
            for row in rows:
                if row["state"] in ACTIVE:
                    if retry and row["state"] in {"paused", "awaiting_input"}:
                        managed = db.execute("SELECT 1 FROM autonomous_shots WHERE image_id=?", (row["id"],)).fetchone()
                        if managed:
                            if route == MANUAL:
                                db.execute("UPDATE jobs SET state='awaiting_input',routing=?,message='',ready_at=0 WHERE id=?",
                                           (MANUAL, row["id"]))
                            return row["id"]
                        db.execute("UPDATE jobs SET state='cancelled',message='Superseded by regeneration.' WHERE id=?",
                                   (row["id"],))
                        continue
                    return row["id"]
            if rows and not retry:
                return rows[0]["id"]
        state = "awaiting_input" if route == MANUAL else "queued"
        job_id = db.execute("""
            INSERT INTO jobs(prompt,routing,workflow_id,is_media,state) VALUES (?,?,?,1,?)
        """, (prompt, route, workflow_id, state)).lastrowid
        db.execute("""
            INSERT INTO media_tasks(job_id,shot,kind,label,reference_ids,source_id) VALUES (?,?,?,?,?,?)
        """, (job_id, shot, kind, label, json.dumps(list(refs)), source_id))
        return job_id

    def queue_all(self, db, workflow_id, route="auto", refs=()):
        _, shots, _ = self.storyboard(db, workflow_id)
        return [self.enqueue(db, workflow_id, index, "image", route, refs) for index in range(1, len(shots) + 1)]

    def get_input(self, db, job_id, project_id, kind, workflow_id=None, shot=None):
        row = db.execute("""
            SELECT m.filename,m.mime,m.label,m.shot,j.workflow_id FROM media_tasks m
            JOIN jobs j ON j.id=m.job_id JOIN workflows w ON w.id=j.workflow_id
            WHERE m.job_id=? AND w.project_id=? AND j.state='completed' AND m.kind=?
        """, (job_id, project_id, kind)).fetchone()
        if not row or (workflow_id is not None and (row["workflow_id"], row["shot"]) != (workflow_id, shot)):
            raise ValueError("Select a completed asset from this project and the matching shot.")
        return self.as_input(row)

    def as_input(self, row):
        path = (self.root / row["filename"]).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            raise ValueError("The stored asset is missing.")
        return MediaInput(path, row["mime"], row["label"])

    def asset(self, job_id):
        with self.engine.db() as db:
            row = db.execute("""
                SELECT m.filename,m.mime,m.label FROM media_tasks m JOIN jobs j ON j.id=m.job_id
                WHERE m.job_id=? AND j.state='completed'
            """, (job_id,)).fetchone()
        if row is None:
            raise LookupError("Asset not found.")
        return self.as_input(row)

    def list(self, db, workflow_id, project_id):
        return [dict(row) for row in db.execute("""
            SELECT j.id,j.workflow_id,j.prompt,j.routing,j.state,j.provider,j.message,j.ready_at,
                   m.shot,m.kind,m.label,m.source_id,m.reference_ids,m.mime,p.details,p.options,p.subtitle
            FROM media_tasks m JOIN jobs j ON j.id=m.job_id JOIN workflows w ON w.id=j.workflow_id
            LEFT JOIN post_tasks p ON p.job_id=j.id
            WHERE j.workflow_id=? OR (m.kind IN ('reference','music','effect') AND j.state='completed' AND w.project_id=?)
            ORDER BY j.id DESC
        """, (workflow_id, project_id))]

    def save(self, job_id, source: Path, lease_id=None, provider="manual import", details=None, subtitle=None):
        expected_state = "running" if lease_id else "awaiting_input"
        destination = None
        try:
            with self.engine.db() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""
                    SELECT j.workflow_id,j.state,j.lease_id,m.shot,m.kind
                    FROM jobs j JOIN media_tasks m ON m.job_id=j.id WHERE j.id=?
                """, (job_id,)).fetchone()
                if not row or row["state"] != expected_state or row["lease_id"] != lease_id:
                    raise LookupError("This asset is no longer waiting for this upload.")
                extension, mime = file_format(source, row["kind"])
                folder = f"shot-{row['shot']:02d}" if row["shot"] else {
                    "export": "exports", "music": "audio", "effect": "audio",
                }.get(row["kind"], "references")
                relative = Path(f"production-{row['workflow_id']:06d}") / folder / f"{row['kind']}-{job_id}-{uuid4().hex[:8]}{extension}"
                destination = self.root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, destination)
                db.execute("UPDATE media_tasks SET filename=?,mime=? WHERE job_id=?", (relative.as_posix(), mime, job_id))
                if details is not None or subtitle is not None:
                    db.execute("UPDATE post_tasks SET details=?,subtitle=? WHERE job_id=?",
                               (json.dumps(details, ensure_ascii=False), subtitle, job_id))
                db.execute("""
                    UPDATE jobs SET state='completed',provider=?,lease_id=NULL,lease_until=NULL,
                        message='',ready_at=0 WHERE id=?
                """, (provider, job_id))
        except Exception:
            if destination is not None:
                destination.unlink(missing_ok=True)
            raise

    def execute(self, job):
        if job["routing"] in {"speech", "segment", "export"}:
            self.post.execute(job)
            return
        try:
            with self.engine.db() as db:
                task = db.execute("""
                    SELECT m.*,w.project_id FROM media_tasks m JOIN workflows w ON w.id=? WHERE job_id=?
                """, (job["workflow_id"], job["id"])).fetchone()
                references = [self.get_input(db, ref, task["project_id"], "reference")
                              for ref in json.loads(task["reference_ids"])]
                source = self.get_input(db, task["source_id"], task["project_id"], "image") if task["source_id"] else None
        except ValueError as error:
            self.engine.finish(job, "failed", message=str(error))
            return
        route = job["routing"]
        if route in {"cinematic", "cogvideo"}:
            self.execute_video(job, source)
            return
        if route in {"auto", "auto_production"}:
            policy = self.engine.settings()["production_visuals"] if route == "auto_production" else "prefer_ai"
            status = {row["name"]: row for row in self.engine.status()}
            candidates = ["cloudflare"]
            if self.settings()["local_fallback"] and not references:
                candidates.append("sd_cli")
            candidates = [status[name] for name in candidates if status[name]["configured"]]
            ready = [row for row in candidates if row["retry_at"] <= time.time()]
            if task["label"] == "story_cards" or (policy == "illustration" and task["label"] != "ai_stills"):
                route = "story_card"
            elif policy != "manual" and ready:
                route = ready[0]["name"]
            elif policy != "manual" and candidates:
                resume = min(candidates, key=lambda row: row["retry_at"])
                self.engine.finish(job, "paused", name=resume["name"], ready_at=resume["retry_at"],
                                   message=resume["message"])
                return
            elif job["routing"] == "auto_production" and policy != "manual" and task["label"] != "ai_stills":
                route = "story_card"
            else:
                self.engine.finish(job, "awaiting_input", message="Import an image generated in Flow or another provider.")
                return
        status = next(row for row in self.engine.status() if row["name"] == route)
        if status["retry_at"] > time.time():
            self.engine.finish(job, "paused", ready_at=status["retry_at"], message=status["message"])
            return
        adapter = self.providers[route]
        prompt = job["prompt"]
        if job["routing"] == "auto_production":
            with self.engine.db() as db:
                spec = json.loads(db.execute("SELECT spec FROM autonomous_runs WHERE workflow_id=?",
                                             (job["workflow_id"],)).fetchone()[0])
                title = db.execute("SELECT name FROM workflows WHERE id=?", (job["workflow_id"],)).fetchone()[0]
                _, panels, _ = self.storyboard(db, job["workflow_id"])
        try:
            if not adapter.configured:
                adapter.check()
            if any(ref.path.stat().st_size > 2 * 1024 * 1024 for ref in references):
                raise ProviderError("rejected", "Cloud reference images must be under 2 MB.")
            if route == "cloudflare" and references:
                for ref in references:
                    with ref.path.open("rb") as file:
                        header = file.read(24)
                    dimensions = (int.from_bytes(header[16:20]), int.from_bytes(header[20:24]))
                    if ref.mime != "image/png" or header[12:16] != b"IHDR" or not all(0 < size < 512 for size in dimensions):
                        raise ProviderError("rejected", "Import references through the dashboard to prepare PNGs under 512 × 512.")
            self.engine.count_attempt(route)
            self.root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.root) as directory:
                output = Path(directory) / ("render.mp4" if task["kind"] == "video" else "render.png")
                if route == "story_card":
                    adapter.render(title, panels[task["shot"] - 1], spec["style"], spec["layout"], task["shot"], output)
                elif route == "cloudflare" and job["routing"] == "auto_production":
                    adapter.render(prompt, output, references, source, layout=spec["layout"])
                else:
                    adapter.render(prompt, output, references, source)
                self.save(job["id"], output, job["lease_id"], route)
        except (ValueError, FileNotFoundError) as error:
            self.engine.finish(job, "failed", name=route, message=str(error))
        except ProviderError as error:
            self.engine.record(route, error, job["id"])
            can_fallback = (route == "cloudflare" and job["routing"] in {"auto", "auto_production"}
                            and any(row["name"] == "sd_cli" for row in ready))
            if can_fallback and error.state in {"quota", "unavailable", "access"}:
                self.engine.finish(job, "queued", name=route, message="Trying the configured local image provider.")
            elif error.state in {"rejected", "unconfigured", "access"}:
                self.engine.finish(job, "awaiting_input", name=route, message=str(error))
            else:
                self.engine.finish(job, "paused", ready_at=time.time() + error.retry_after, name=route, message=str(error))
        else:
            self.engine.record(route, None)

    def execute_video(self, job, source):
        provider = self.providers["cogvideo"]
        with self.engine.db() as db:
            remote = db.execute("SELECT remote_id FROM remote_media WHERE job_id=?", (job["id"],)).fetchone()
        try:
            if remote is None:
                provider.check()
                quota = next(row for row in self.engine.status() if row["name"] == provider.name)
                if quota["retry_at"] > time.time():
                    self.engine.finish(job, "paused", name=provider.name, ready_at=quota["retry_at"], message=quota["message"])
                    return
                if source and (source.mime not in {"image/png", "image/jpeg"} or source.path.stat().st_size > 5_000_000):
                    raise ProviderError("rejected", "Start frames must be PNG or JPEG under 5 MB.")
                with self.engine.db() as db:
                    db.execute("INSERT INTO remote_media VALUES (?,NULL,?)", (job["id"], time.time()))
                try:
                    self.engine.count_attempt(provider.name)
                    task_id = provider.submit(job["prompt"], f"manny-studio-{job['id']}", source)
                except ProviderError as error:
                    if error.state in {"quota", "access"}:
                        with self.engine.db() as db:
                            db.execute("DELETE FROM remote_media WHERE job_id=?", (job["id"],))
                        raise
                    raise ProviderError("rejected", "Video submission could not be confirmed. Check the provider or import a clip.") from None
                with self.engine.db() as db:
                    db.execute("UPDATE remote_media SET remote_id=? WHERE job_id=?", (task_id, job["id"]))
            elif not remote["remote_id"]:
                raise ProviderError("rejected", "Previous video submission is unconfirmed. Check the provider or import a clip.")
            else:
                self.root.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=self.root) as directory:
                    output = Path(directory) / "clip.mp4"
                    if provider.poll(remote["remote_id"], output):
                        self.save(job["id"], output, job["lease_id"], provider.name)
                        self.engine.record(provider.name, None)
                        return
        except ProviderError as error:
            self.engine.record(provider.name, error, job["id"])
            if error.state in {"unconfigured", "rejected", "access"}:
                self.engine.finish(job, "awaiting_input", name=provider.name, message=str(error))
            else:
                self.engine.finish(job, "paused", ready_at=time.time() + error.retry_after,
                                   name=provider.name, message=str(error))
            return
        except ValueError as error:
            self.engine.finish(job, "awaiting_input", name=provider.name, message="Provider clip did not pass file validation.")
            return
        self.engine.finish(job, "paused", ready_at=time.time() + 20, name=provider.name,
                           message="Waiting for the free video provider to render the clip.")
