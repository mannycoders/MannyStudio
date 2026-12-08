import hashlib
import json
import re
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from .post_render import LocalSpeech, PiperSpeech, VARIANTS, fit_speech, render_export, render_segment
from .providers import ProviderError

REUSABLE = ("queued", "running", "paused", "completed")


class PostProduction:
    def __init__(self, media):
        self.media = media
        self.engine = media.engine
        self.tts = LocalSpeech()
        self.piper = PiperSpeech()

    def voice(self, db, project, speaker, language):
        key = speaker.casefold()
        index = 0 if key == "narrator" else 1 + hashlib.sha256(key.encode()).digest()[0] % (len(VARIANTS)-1)
        db.execute("INSERT OR IGNORE INTO project_voices VALUES (?,?,?,?,?,?)",
                   (project, key, language, VARIANTS[index], 155, 50))
        return dict(db.execute("""
            SELECT variant,rate,pitch FROM project_voices WHERE project_id=? AND speaker=? AND language=?
        """, (project, key, language)).fetchone())

    def save_voice(self, workflow, speaker, language, variant, rate, pitch):
        key = " ".join(speaker.split()).casefold()
        if not key:
            raise ValueError("Enter a speaker name.")
        with self.engine.db() as db:
            project, _, _ = self.media.storyboard(db, workflow)
            db.execute("""
                INSERT INTO project_voices VALUES (?,?,?,?,?,?)
                ON CONFLICT(project_id,speaker,language) DO UPDATE SET
                variant=excluded.variant,rate=excluded.rate,pitch=excluded.pitch
            """, (project, key, language, variant, rate, pitch))

    def queue(self, db, workflow, shot, kind, options, dependencies=(), source=None):
        job = db.execute("""
            INSERT INTO jobs(prompt,routing,workflow_id,is_media) VALUES (?,?,?,1)
        """, (kind, kind, workflow)).lastrowid
        db.execute("INSERT INTO media_tasks(job_id,shot,kind,source_id) VALUES (?,?,?,?)",
                   (job, shot, kind, source))
        db.execute("INSERT INTO post_tasks(job_id,options) VALUES (?,?)",
                   (job, json.dumps(options, ensure_ascii=False, sort_keys=True)))
        db.executemany("INSERT INTO job_dependencies VALUES (?,?)", [(job, dependency) for dependency in dependencies])
        return job

    def recent(self, db, workflow, shot, kind):
        return db.execute("""
            SELECT j.id,j.state,p.options FROM jobs j JOIN media_tasks m ON m.job_id=j.id
            JOIN post_tasks p ON p.job_id=j.id WHERE j.workflow_id=? AND m.shot=? AND m.kind=? ORDER BY j.id DESC
        """, (workflow, shot, kind)).fetchall()

    def speech(self, db, workflow, project, shot, language, default_text, lines=None, force=False,
               target_frames=None, resume_id=None):
        clean_default = " ".join(re.sub(r"^Narration:\s*", "", default_text, flags=re.I).split())
        if lines is None and not force:
            for row in self.recent(db, workflow, shot, "speech"):
                options = json.loads(row["options"])
                existing_texts = [item.get("text", "") for item in options.get("lines", [])]
                if (row["state"] in REUSABLE and options["language"] == language
                        and options.get("target_frames") == target_frames
                        and existing_texts == ([clean_default] if clean_default else [])):
                    return row["id"]
        translate = bool(clean_default) and lines is None and language == "hi" and not re.search(r"[\u0900-\u097f]", default_text)
        lines = lines or ([{"speaker": "Narrator", "text": clean_default}] if clean_default else [])
        prepared = []
        for line in lines:
            speaker, text = " ".join(line["speaker"].split()), " ".join(line["text"].split())
            if not speaker or not text:
                raise ValueError("Each speech line needs a speaker and spoken text.")
            prepared.append({"speaker": speaker, "text": text, **self.voice(db, project, speaker, language)})
        options = {"language": language, "lines": prepared, "translate": translate, "target_frames": target_frames}
        if resume_id:
            db.execute("UPDATE post_tasks SET options=? WHERE job_id=?",
                       (json.dumps(options, ensure_ascii=False, sort_keys=True), resume_id))
            db.execute("UPDATE jobs SET state='queued',ready_at=0,message='' WHERE id=?", (resume_id,))
            db.execute("""
                UPDATE jobs SET state='queued',ready_at=0,message='' WHERE workflow_id=?
                AND state='blocked' AND routing IN ('segment','export')
            """, (workflow,))
            return resume_id
        return self.queue(db, workflow, shot, "speech", options)

    def segment(self, db, workflow, project, shot, speech_id, visual_id, format_options, force):
        if visual_id is None:
            row = db.execute("""
                SELECT j.id FROM jobs j JOIN media_tasks m ON m.job_id=j.id
                WHERE j.workflow_id=? AND j.state='completed' AND m.shot=? AND m.kind IN ('video','image')
                ORDER BY CASE m.kind WHEN 'video' THEN 0 ELSE 1 END, j.id DESC LIMIT 1
            """, (workflow, shot)).fetchone()
            if row is None:
                raise ValueError(f"Shot {shot} needs a completed image or clip before editing.")
            visual_id = row["id"]
        self.visual(db, visual_id, project, workflow, shot)
        options = {**format_options, "speech_id": speech_id, "visual_id": visual_id}
        if not force:
            for row in self.recent(db, workflow, shot, "segment"):
                if row["state"] in REUSABLE and json.loads(row["options"]) == options:
                    return row["id"]
        return self.queue(db, workflow, shot, "segment", options, (speech_id,), visual_id)

    def visual(self, db, asset_id, project, workflow, shot):
        row = db.execute("SELECT kind FROM media_tasks WHERE job_id=? AND kind IN ('image','video')",
                         (asset_id,)).fetchone()
        if row is None:
            raise ValueError("Choose a completed shot image or clip.")
        return self.media.get_input(db, asset_id, project, row["kind"], workflow, shot)

    def create(self, workflow, options):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            project, shots, _ = self.media.storyboard(db, workflow)
            shot = options.get("shot")
            if shot is not None and not 1 <= shot <= len(shots):
                raise ValueError("Invalid storyboard shot.")
            language, action = options["language"], options["action"]
            if action == "speech":
                waiting = db.execute("""
                    SELECT j.id,j.state,p.options FROM autonomous_shots a JOIN jobs j ON j.id=a.speech_id
                    JOIN post_tasks p ON p.job_id=j.id WHERE a.workflow_id=? AND a.shot=?
                    AND options IS NOT NULL
                """, (workflow, shot)).fetchone()
                waiting_options = json.loads(waiting["options"]) if waiting else {}
                if options["lines"] and waiting and waiting["state"] in {"failed", "paused", "blocked"} and waiting_options.get("language") == language:
                    return self.speech(db, workflow, project, shot, language, shots[shot-1]["audio"], options["lines"],
                                       force=True, target_frames=waiting_options["target_frames"], resume_id=waiting["id"])
                return self.speech(db, workflow, project, shot, language, shots[shot-1]["audio"], options["lines"],
                                   force=True, target_frames=waiting_options.get("target_frames")
                                   if waiting_options.get("language") == language else None)
            ids = []
            formats = {name: options[name] for name in ("language", "layout", "size", "transition")}
            for number in [shot] if shot is not None else range(1, len(shots) + 1):
                speech = self.speech(db, workflow, project, number, language, shots[number-1]["audio"])
                ids.append(self.segment(db, workflow, project, number, speech,
                                        options["visuals"].get(number), formats, action == "segment"))
            if action == "segment":
                return ids[0]
            for kind in ("music", "effect"):
                if isinstance(options[kind], int):
                    self.media.get_input(db, options[kind], project, kind)
            return self.queue(db, workflow, 0, "export", {**formats, "segments": ids,
                              "music": options["music"], "effect": options["effect"]}, ids)

    def add_sound(self, workflow, kind, name, license_name, source):
        label = f"{name.strip()} ({license_name}) · {source.strip()}"
        if not name.strip() or not source.strip():
            raise ValueError("Enter the sound title and attribution source.")
        with self.engine.db() as db:
            self.media.storyboard(db, workflow)
            job = db.execute("""
                INSERT INTO jobs(prompt,routing,workflow_id,is_media,state)
                VALUES (?,'manual_flow',?,1,'awaiting_input')
            """, (label, workflow)).lastrowid
            db.execute("INSERT INTO media_tasks(job_id,shot,kind,label) VALUES (?,0,?,?)", (job, kind, label))
        return job

    def block_failed(self, db):
        db.execute("""
            UPDATE jobs SET state='blocked',message='A prerequisite failed. Regenerate it and queue a new edit.'
            WHERE state IN ('queued','paused') AND id IN (
                SELECT d.job_id FROM job_dependencies d JOIN jobs p ON p.id=d.requires
                WHERE p.state IN ('failed','blocked','cancelled')
            )
        """)

    def describe(self, db, job_id):
        row = db.execute("SELECT details,options FROM post_tasks WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(row["details"]), json.loads(row["options"])

    def translate(self, options, project):
        if not options["translate"]:
            return options["lines"]
        text = options["lines"][0]["text"]
        prompt = (
            "Translate the quoted narration into natural spoken Hindi in Devanagari. "
            "Return only the translation, preserving names and facts.\n" + json.dumps(text)
        )
        settings = self.engine.settings()
        order = ("ollama",) if settings["default_routing"] == "local_only" else (
            ("ollama", "gemini") if settings["default_routing"] == "local_first" else ("gemini", "ollama")
        )
        status = {row["name"]: row for row in self.engine.status()}
        result = ""
        for name in order:
            row = status.get(name)
            if not row or not row["configured"] or row["retry_at"] > time.time():
                continue
            provider = self.engine.providers[name]
            cache_key = self.engine._cache_key(name, provider.model, prompt, None, project)
            cached = self.engine._cached_response(cache_key)
            if cached and re.search(r"[\u0900-\u097f]", cached):
                result = cached
                break
            try:
                if name == "ollama":
                    stop = self.engine._subprocess_thermal_check(gpu_required=True)
                    if stop:
                        raise stop
                provider.check()
                self.engine.count_attempt(name)
                candidate = provider.generate(prompt)
                if re.search(r"[\u0900-\u097f]", candidate):
                    self.engine._save_cache(cache_key, name, candidate)
                    result = candidate
                    if name == "ollama" and settings.get("unload_idle_ollama", 1):
                        provider.unload()
                    break
            except ProviderError as error:
                if error.state in {"thermal", "ram", "sensor"}:
                    if name == "ollama":
                        provider.unload()
                    raise
                self.engine.record(name, error)
                continue
        if not re.search(r"[\u0900-\u097f]", result):
            raise ValueError("Hindi translation was unavailable. Supply Hindi speech text for this shot.")
        return [{**options["lines"][0], "text": " ".join(result.split())}]

    def execute(self, job):
        kind = job["routing"]
        provider = "espeak" if kind == "speech" else "ffmpeg"
        ok, _ = self.engine.check_local_resources(job, provider)
        if not ok:
            return
        try:
            with self.engine.db() as db:
                options = json.loads(db.execute("SELECT options FROM post_tasks WHERE job_id=?",
                                                (job["id"],)).fetchone()[0])
                project = db.execute("SELECT project_id FROM workflows WHERE id=?", (job["workflow_id"],)).fetchone()[0]
            if kind == "speech" and self.engine.settings()["speech_engine"] == "prefer_piper":
                if self.piper.voice_path(options["language"]):
                    provider = "piper"
            adapter = self.media.providers[provider]
            silent = kind == "speech" and not options["lines"]
            if not silent:
                adapter.check()
                self.engine.count_attempt(provider)
            self.media.root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.media.root) as folder:
                scratch = Path(folder)
                output = scratch / ("speech.wav" if kind == "speech" else "video.mp4")
                subtitle = None
                if silent:
                    with wave.open(str(output),"wb") as audio:
                        audio.setparams((1,2,22050,0,"NONE","not compressed"))
                        audio.writeframes(bytes(2))
                    details = {"samples": 1, "rate": 22050, "cues": []}
                    provider = "ffmpeg"
                elif kind == "speech":
                    details = adapter.render(self.translate(options, project), options["language"], output)
                    if options.get("target_frames"):
                        details = fit_speech(self.media.providers["ffmpeg"].binary(), output, details, options["target_frames"])
                elif kind == "segment":
                    with self.engine.db() as db:
                        timing, _ = self.describe(db, options["speech_id"])
                    source = self.media.asset(options["visual_id"])
                    details = render_segment(adapter.binary(), source, self.media.asset(options["speech_id"]),
                                             options, timing, output)
                else:
                    scenes = []
                    cogvideo_source = False
                    with self.engine.db() as db:
                        for segment in options["segments"]:
                            rendered, selection = self.describe(db, segment)
                            narration = selection["speech_id"]
                            timing, _ = self.describe(db, narration)
                            if not cogvideo_source:
                                visual = db.execute("SELECT provider FROM jobs WHERE id=?", (selection["visual_id"],)).fetchone()
                                cogvideo_source = visual["provider"] == "cogvideo"
                            scenes.append((self.media.asset(segment), self.media.asset(narration), rendered["frames"], timing))
                        music = options["music"]
                        if isinstance(music, int):
                            music = self.media.get_input(db, music, project, "music")
                        effect = options["effect"]
                        if isinstance(effect, int):
                            effect = self.media.get_input(db, effect, project, "effect")
                    details, subtitle = render_export(adapter.binary(), scenes, music, effect,
                                                      {**options, "cogvideo_source": cogvideo_source}, scratch, output)
                self.media.save(job["id"], output, job["lease_id"], provider, details, subtitle)
        except ProviderError as error:
            state = "failed" if error.state == "rejected" else "paused"
            if error.state not in {"thermal", "ram", "sensor"}:
                self.engine.record(provider, error, job["id"])
            self.engine.finish(job, state, name=provider, message=str(error), ready_at=time.time() + error.retry_after)
        except (ValueError, LookupError, FileNotFoundError) as error:
            self.engine.finish(job, "failed", name=provider, message=str(error))
        else:
            self.engine.record(provider, None)
