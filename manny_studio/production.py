import json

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
               autonomous=None, request_key=None):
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
            enqueue(db, workflow_id, routing, AGENTS)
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
        inputs = {name: previous[name] for name in AGENTS[key].inputs if name in previous}
        if production["spec"]:
            spec = json.loads(production["spec"])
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
        shot_count = len(previous["storyboard"]["shots"]) if key == "prompts" else None
        compact_board = key == "storyboard" and bool(production["spec"])
        if compact_board:
            shot_count = {"short": 3, "series": 4, "movie": 5}[production["mode"]]
            if job["revision"]:
                inputs["previous_storyboard"] = [shot["action"] for shot in previous["storyboard"]["shots"]]
        schema = schema_for(key, shot_count, compact_board)
        context_tokens = self.engine.settings()["ollama_context"]
        budget = max(900, min(4200, 3 * (context_tokens - 750)))
        prompt = prompt_for(key, production["topic"], production["mode"], inputs, schema, memory, sources, budget)
        data = {"prompt": prompt, "research": sources, "schema": schema}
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
        import shutil
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT project_id FROM workflows WHERE id=?", (workflow_id,)).fetchone()
            if row is None:
                raise LookupError("Production not found.")
            members = tuple(r[0] for r in db.execute(
                "SELECT workflow_id FROM production_chapters WHERE root_id=?", (workflow_id,)
            )) or (workflow_id,)
            slots = ",".join("?" for _ in members)
            if db.execute(f"SELECT 1 FROM jobs WHERE workflow_id IN ({slots}) AND state='running'", members).fetchone():
                raise ValueError("Wait for running tasks to finish or cancel them before deleting.")
            job_ids = tuple(r[0] for r in db.execute(f"SELECT id FROM jobs WHERE workflow_id IN ({slots})", members))
            if job_ids:
                jslots = ",".join("?" for _ in job_ids)
                db.execute(f"DELETE FROM job_dependencies WHERE job_id IN ({jslots}) OR requires IN ({jslots})", (*job_ids, *job_ids))
                db.execute(f"DELETE FROM remote_media WHERE job_id IN ({jslots})", job_ids)
                db.execute(f"DELETE FROM post_tasks WHERE job_id IN ({jslots})", job_ids)
                db.execute(f"DELETE FROM media_tasks WHERE job_id IN ({jslots})", job_ids)
            db.execute(f"DELETE FROM autonomous_shots WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM production_chapters WHERE root_id=? OR workflow_id IN ({slots})", (workflow_id, *members))
            db.execute(f"DELETE FROM autonomous_runs WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM jobs WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM productions WHERE workflow_id IN ({slots})", members)
            db.execute(f"DELETE FROM workflows WHERE id IN ({slots})", members)
        for wid in members:
            folder = self.engine.media.root / f"production-{wid:06d}"
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
