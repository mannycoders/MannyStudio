import json
import shutil
from contextlib import contextmanager

from .agents import AGENTS, MANUAL_ROUTES, REVISION, compact, prompt_for, schema_for, web_sources


def outputs_before(db, job):
    rows = db.execute("""
        SELECT agent, result FROM jobs WHERE workflow_id=? AND id<? AND state='completed'
        AND agent IS NOT NULL ORDER BY id
    """, (job["workflow_id"], job["id"]))
    return {row["agent"]: json.loads(row["result"]) for row in rows}


def enqueue(db, workflow_id, routing, stages, revision=0):
    db.executemany("""
        INSERT INTO jobs(prompt,routing,workflow_id,agent,revision) VALUES (?,?,?,?,?)
    """, [(AGENTS[key].label, routing, workflow_id, key, revision) for key in stages])


class Productions:
    def __init__(self, engine):
        self.engine = engine

    def create(self, name, topic, mode, routing, research, project_id, auto_assets=False,
               autonomous=None, request_key=None, bible=None):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if request_key:
                existing = db.execute("""
                    SELECT w.id,w.project_id FROM autonomous_runs a JOIN workflows w ON w.id=a.workflow_id
                    WHERE request_key=?
                """, (request_key,)).fetchone()
                if existing:
                    return dict(existing)
            if project_id is None:
                project_id = db.execute("INSERT INTO projects(name,description) VALUES (?,?)",
                                        (name, topic)).lastrowid
            if db.execute("""
                SELECT 1 FROM productions p JOIN workflows w ON w.id=p.workflow_id
                WHERE w.project_id=? AND p.outcome IS NULL AND NOT EXISTS (
                    SELECT 1 FROM autonomous_runs a WHERE a.workflow_id=w.id AND a.control='cancelled'
                )
            """, (project_id,)).fetchone():
                raise ValueError("This project already has an active agent workflow.")
            workflow_id = db.execute("INSERT INTO workflows(project_id,name) VALUES (?,?)",
                                     (project_id, name)).lastrowid
            db.execute("""
                INSERT INTO productions(workflow_id,topic,mode,web_research,auto_assets) VALUES (?,?,?,?,?)
            """, (workflow_id, topic, mode, research, auto_assets))
            if not autonomous or not autonomous.get("source_mode"):
                enqueue(db, workflow_id, routing, AGENTS)
            if bible:
                db.execute("INSERT INTO production_bibles VALUES (?,1,?)", (workflow_id, compact(bible)))
            if autonomous:
                chapter_length = autonomous.get("chapter_length", 180)
                total = autonomous["duration"]
                count = (total + chapter_length - 1) // chapter_length
                if count > 1:
                    span, extra = divmod(total, count)
                    autonomous = {**autonomous, "duration": span + bool(extra),
                                  "total_duration": total, "chapter_count": count, "chapter": 1}
                db.execute("INSERT INTO autonomous_runs(workflow_id,spec,request_key) VALUES (?,?,?)",
                           (workflow_id, compact(autonomous), request_key))
                if count > 1:
                    db.execute("INSERT INTO production_chapters VALUES (?,1,?)", (workflow_id, workflow_id))
            return {"id": workflow_id, "project_id": project_id}

    def prepare(self, job):
        if job["agent_input"]:
            return json.loads(job["agent_input"])
        key = job["agent"]
        with self.engine.db() as db:
            production = db.execute("""
                SELECT p.*, m.memory,a.spec FROM productions p JOIN workflows w ON w.id=p.workflow_id
                LEFT JOIN autonomous_runs a ON a.workflow_id=p.workflow_id
                LEFT JOIN project_memory m ON m.project_id=w.project_id WHERE p.workflow_id=?
            """, (job["workflow_id"],)).fetchone()
            previous = outputs_before(db, job)
            spec = json.loads(production["spec"]) if production["spec"] else {}
            biblical = db.execute("""
                SELECT brief FROM production_bibles WHERE workflow_id=? ORDER BY version DESC LIMIT 1
            """, (spec.get("root_id",job["workflow_id"]),)).fetchone()
        inputs = {name: previous[name] for name in AGENTS[key].inputs if name in previous}
        if production["spec"]:
            inputs["production_direction"] = {
                "duration_seconds": spec["duration"], "visual_style": spec["style"],
                "layout": spec["layout"], "narration_language": spec["language"],
                "audio_instruction": "Use short spoken lines in the selected language, with room for pauses.",
            }
            if spec.get("chapter_count"):
                inputs["production_direction"]["chapter"] = (
                    f"Chapter {spec['chapter']} of {spec['chapter_count']}. "
                    "Focus on this chapter's new events. Continue established facts and characters."
                )
            if spec.get("visual_only"):
                inputs["production_direction"]["audio_instruction"] = "Tell the story entirely through visuals. Leave audio empty in every shot."
        if key == "storyboard" and job["revision"]:
            inputs.update(review=previous["review"], previous_storyboard=previous["storyboard"])
        memory = None
        if production["memory"] and key in {"master", "writer", "design", "storyboard", "prompts", "continuity"}:
            loaded_memory = json.loads(production["memory"])
            if key in {"writer", "storyboard", "prompts"}:
                memory = {name: loaded_memory[name][-3:] for name in ("characters", "environments", "canon") if name in loaded_memory}
            else:
                memory = {name: values[-4:] for name, values in loaded_memory.items()}
        sources = None
        if key == "research":
            root_id = spec.get("root_id") if production["spec"] else None
            with self.engine.db() as db:
                inherited = db.execute("""
                    SELECT result FROM jobs WHERE workflow_id=? AND agent='research' AND state='completed'
                    ORDER BY id DESC LIMIT 1
                """, (root_id,)).fetchone() if root_id else None
            if inherited:
                source_record = json.loads(inherited["result"])
                sources = {name: source_record[name] for name in ("sources", "coverage_notes")}
            else:
                sources = web_sources(production["topic"]) if production["web_research"] else {
                    "sources": [], "coverage_notes": ["Web research disabled for this run."],
                }
        cinematic = bool(biblical)
        if cinematic:
            inputs = {"approved_bible": json.loads(biblical["brief"]), **inputs}
            inputs["production_direction"]["shot_duration_guidance"] = "Each shot should work as a short standalone clip."
        shot_count = len(previous["storyboard"]["shots"]) if key == "prompts" else None
        compact_board = key == "storyboard" and bool(production["spec"]) and not cinematic
        if cinematic and key == "storyboard":
            shot_count = max(3, min(12, round(spec["duration"] / 6)))
        if compact_board:
            shot_count = {"short": 3, "series": 4, "movie": 5}[production["mode"]]
            if job["revision"]:
                inputs["previous_storyboard"] = [shot["action"] for shot in previous["storyboard"]["shots"]]
        schema = schema_for(key, shot_count, compact_board, cinematic)
        context_tokens = self.engine.settings()["ollama_context"]
        budget = 18000 if cinematic else max(900, min(4200, 3 * (context_tokens - 750)))
        prompt = prompt_for(key, production["topic"], production["mode"], inputs, schema, memory, sources, budget)
        data = {"prompt": prompt, "research": sources, "schema": schema, "cinematic": cinematic,
                "shot_count": shot_count}
        with self.engine.db() as db:
            db.execute("UPDATE jobs SET agent_input=?, prompt=? WHERE id=? AND lease_id=?",
                       (compact(data), prompt, job["id"], job["lease_id"]))
        return data

    def completed(self, db, job, result):
        if job["agent"] != "review":
            return
        run = db.execute("SELECT control FROM autonomous_runs WHERE workflow_id=?", (job["workflow_id"],)).fetchone()
        if run and run["control"] == "cancelled":
            return
        if result["decision"] == "revise" and not job["revision"]:
            enqueue(db, job["workflow_id"], job["routing"], REVISION, revision=1)
            return
        outcome = "approved" if result["decision"] == "approve" else "needs_review"
        db.execute("UPDATE productions SET outcome=? WHERE workflow_id=?", (outcome, job["workflow_id"]))
        if outcome == "needs_review":
            return
        project = db.execute("SELECT project_id FROM workflows WHERE id=?", (job["workflow_id"],)).fetchone()
        previous = outputs_before(db, job)
        saved = db.execute("SELECT memory FROM project_memory WHERE project_id=?",
                           (project["project_id"],)).fetchone()
        old = json.loads(saved["memory"]) if saved else {}
        characters = {item["name"].casefold(): item for item in old.get("characters", [])}
        for item in previous["design"]["characters"]:
            characters[item["name"].casefold()] = item
        memory = {
            "characters": list(characters.values()),
            "environments": list(dict.fromkeys(old.get("environments", []) + previous["design"]["environments"])),
            "canon": list(dict.fromkeys(old.get("canon", []) + previous["continuity"]["canon"])),
            "open_threads": previous["continuity"]["open_threads"],
        }
        db.execute("""
            INSERT INTO project_memory VALUES (?,?,?) ON CONFLICT(project_id) DO UPDATE SET
                workflow_id=excluded.workflow_id, memory=excluded.memory
        """, (project["project_id"], job["workflow_id"], compact(memory)))
        if db.execute("SELECT auto_assets FROM productions WHERE workflow_id=?",
                      (job["workflow_id"],)).fetchone()["auto_assets"]:
            self.engine.media.queue_all(db, job["workflow_id"])

    def list(self):
        with self.engine.db() as db:
            db.execute("BEGIN")
            records = {row["id"]: dict(row, stages=[]) for row in db.execute("""
                SELECT w.id,w.name,w.project_id,w.created_at,p.topic,p.mode,p.outcome,p.web_research,
                m.memory FROM productions p JOIN workflows w ON w.id=p.workflow_id
                LEFT JOIN project_memory m ON m.project_id=w.project_id
                ORDER BY w.id DESC
            """)}
            for row in db.execute("""
                SELECT id,workflow_id,agent,revision,state,provider,routing,message,result,prompt,ready_at
                FROM jobs WHERE agent IS NOT NULL ORDER BY id
            """):
                stage = dict(row)
                stage["label"] = AGENTS[stage["agent"]].label
                stage["manual_provider"] = MANUAL_ROUTES.get(stage.pop("routing"))
                if stage["state"] != "awaiting_input":
                    stage.pop("prompt")
                if stage["result"]:
                    stage["result"] = json.loads(stage["result"])
                records[row["workflow_id"]]["stages"].append(stage)
            for record in records.values():
                record["assets"] = self.engine.media.list(db, record["id"], record["project_id"])
                record["automation"] = self.engine.autonomy.status(db, record)
        for record in records.values():
            record["memory"] = json.loads(record["memory"]) if record["memory"] else None
        return list(records.values())

    def rename(self, workflow_id: int, name: str):
        clean = " ".join(name.split())
        if not clean:
            raise ValueError("Enter a production name.")
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT project_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
            if row is None:
                raise LookupError("Production not found.")
            db.execute("UPDATE workflows SET name=? WHERE id=?", (clean[:120], workflow_id))
            db.execute("UPDATE projects SET name=? WHERE id=?", (clean[:120], row["project_id"]))

    def delete(self, workflow_id: int):
        with self._stage_deletion() as staged, self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT w.project_id FROM workflows w JOIN productions p ON p.workflow_id=w.id WHERE w.id=?
            """, (workflow_id,)).fetchone()
            if row is None:
                raise LookupError("Production not found.")
            if db.execute("SELECT 1 FROM production_chapters WHERE workflow_id=? AND root_id!=?",
                          (workflow_id, workflow_id)).fetchone():
                raise ValueError("Delete this production from its parent workflow.")
            members = tuple(r[0] for r in db.execute(
                "SELECT workflow_id FROM production_chapters WHERE root_id=?", (workflow_id,)
            )) or (workflow_id,)
            slots = ",".join("?" for _ in members)
            if db.execute(f"SELECT 1 FROM jobs WHERE workflow_id IN ({slots}) AND state='running'", members).fetchone():
                raise ValueError("Wait for running tasks to finish or cancel them before deleting.")
            # Refuse deletion if another workflow's media_tasks still references a job in this workflow (shared reference/music/effect).
            job_ids = tuple(r[0] for r in db.execute(f"SELECT id FROM jobs WHERE workflow_id IN ({slots})", members))
            if job_ids:
                jslots = ",".join("?" for _ in job_ids)
                job_id_set = set(job_ids)
                if db.execute(
                    f"SELECT 1 FROM media_tasks m JOIN jobs j ON j.id=m.job_id "
                    f"WHERE m.source_id IN ({jslots}) AND j.workflow_id NOT IN ({slots})",
                    (*job_ids, *members),
                ).fetchone():
                    raise ValueError("Cannot delete: another production still references an asset from this workflow.")
                for ref_row in db.execute(
                    f"SELECT m.reference_ids, p.options FROM media_tasks m "
                    f"JOIN jobs j ON j.id=m.job_id LEFT JOIN post_tasks p ON p.job_id=j.id "
                    f"WHERE j.workflow_id NOT IN ({slots})",
                    members,
                ):
                    refs = json.loads(ref_row["reference_ids"] or "[]")
                    if any(rid in job_id_set for rid in refs):
                        raise ValueError("Cannot delete: another production still uses a character reference from this workflow.")
                    if ref_row["options"]:
                        opts = json.loads(ref_row["options"])
                        attached = [opts.get(key) for key in ("music", "effect", "speech_id", "visual_id")]
                        attached.extend(opts.get("segments") or [])
                        if any(isinstance(value, int) and value in job_id_set for value in attached):
                            raise ValueError("Cannot delete: another production still uses an edit asset from this workflow.")
                if db.execute(
                    f"SELECT 1 FROM job_dependencies d WHERE d.requires IN ({jslots}) AND d.job_id NOT IN ({jslots})",
                    (*job_ids, *job_ids),
                ).fetchone():
                    raise ValueError("Cannot delete: another production depends on tasks from this workflow.")
                db.execute(f"DELETE FROM job_dependencies WHERE job_id IN ({jslots}) OR requires IN ({jslots})", (*job_ids, *job_ids))
                db.execute(f"DELETE FROM remote_media WHERE job_id IN ({jslots})", job_ids)
                db.execute(f"DELETE FROM post_tasks WHERE job_id IN ({jslots})", job_ids)
                db.execute(f"DELETE FROM media_tasks WHERE job_id IN ({jslots})", job_ids)
            replacement = db.execute(f"""
                SELECT w.id FROM workflows w JOIN productions p ON p.workflow_id=w.id
                WHERE w.project_id=? AND w.id NOT IN ({slots}) ORDER BY w.id DESC LIMIT 1
            """, (row["project_id"], *members)).fetchone()
            if replacement:
                db.execute(f"UPDATE project_memory SET workflow_id=? WHERE workflow_id IN ({slots})",
                           (replacement[0], *members))
            else:
                db.execute(f"DELETE FROM studio_shot_edits WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM production_bibles WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM source_batches WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM source_treatments WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM source_documents WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM project_memory WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM autonomous_shots WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM production_chapters WHERE root_id=? OR workflow_id IN ({slots})", (workflow_id, *members))
            db.execute(f"DELETE FROM autonomous_runs WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM jobs WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM productions WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM workflows WHERE id IN ({slots})", members)
            root = self.engine.media.root.absolute()
            if root.resolve() != root:
                raise ValueError("The production storage folder is redirected. Deletion stopped.")
            for wid in members:
                folder = root / f"production-{wid:06d}"
                if folder.resolve() != folder:
                    raise ValueError("A production asset folder is redirected. Deletion stopped.")
                if folder.is_dir():
                    target = root / f".deleting-{wid:06d}"
                    if target.exists() or target.is_symlink():
                        raise ValueError("A previous deletion needs cleanup before retrying.")
                    try:
                        folder.rename(target)
                    except OSError:
                        raise ValueError("Could not move the asset folder. Close open media and retry.") from None
                    staged.append((folder, target))

    @contextmanager
    def _stage_deletion(self):
        staged = []
        try:
            yield staged
        except BaseException:
            for folder, target in reversed(staged):
                target.rename(folder)
            raise
        else:
            for _, target in staged:
                self._clean_deleted_folder(target)

    def _clean_deleted_folder(self, target):
        try:
            shutil.rmtree(target)
        except OSError:
            self.engine.monitor.event("production.delete", "warning", "Deleted asset folder could not be cleaned up.")

    def recover_deletions(self):
        root = self.engine.media.root.absolute()
        if root.resolve() != root:
            return
        for folder in root.glob(".deleting-*"):
            suffix = folder.name.removeprefix(".deleting-")
            if not suffix.isascii() or not suffix.isdecimal() or folder.resolve() != folder or not folder.is_dir():
                continue
            original = root / f"production-{suffix}"
            with self.engine.db() as db:
                exists = db.execute("SELECT 1 FROM workflows WHERE id=?", (int(suffix),)).fetchone()
            if not exists:
                self._clean_deleted_folder(folder)
            elif not original.exists() and not original.is_symlink():
                try:
                    folder.rename(original)
                except OSError:
                    self.engine.monitor.event("production.delete", "error", "Could not restore a staged asset folder.")
