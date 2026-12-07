import json

from .agents import AGENTS, MANUAL_ROUTES, REVISION, compact, prompt_for, schema_for, web_sources


def outputs_before(db, job):
    rows = db.execute("""
        SELECT agent, result FROM jobs WHERE workflow_id=? AND id<? AND state='completed' ORDER BY id
    """, (job["workflow_id"], job["id"]))
    return {row["agent"]: json.loads(row["result"]) for row in rows}


def enqueue(db, workflow_id, routing, stages, revision=0):
    db.executemany("""
        INSERT INTO jobs(prompt,routing,workflow_id,agent,revision) VALUES (?,?,?,?,?)
    """, [(AGENTS[key].label, routing, workflow_id, key, revision) for key in stages])


class Productions:
    def __init__(self, engine):
        self.engine = engine

    def create(self, name, topic, mode, routing, research, project_id):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if project_id is None:
                project_id = db.execute("INSERT INTO projects(name,description) VALUES (?,?)",
                                        (name, topic)).lastrowid
            if db.execute("""
                SELECT 1 FROM productions p JOIN workflows w ON w.id=p.workflow_id
                WHERE w.project_id=? AND p.outcome IS NULL
            """, (project_id,)).fetchone():
                raise ValueError("This project already has an active agent workflow.")
            workflow_id = db.execute("INSERT INTO workflows(project_id,name) VALUES (?,?)",
                                     (project_id, name)).lastrowid
            db.execute("INSERT INTO productions VALUES (?,?,?,?,NULL)",
                       (workflow_id, topic, mode, research))
            enqueue(db, workflow_id, routing, AGENTS)
            return {"id": workflow_id, "project_id": project_id}

    def prepare(self, job):
        if job["agent_input"]:
            return json.loads(job["agent_input"])
        key = job["agent"]
        with self.engine.db() as db:
            production = db.execute("""
                SELECT p.*, m.memory FROM productions p JOIN workflows w ON w.id=p.workflow_id
                LEFT JOIN project_memory m ON m.project_id=w.project_id WHERE p.workflow_id=?
            """, (job["workflow_id"],)).fetchone()
            previous = outputs_before(db, job)
        inputs = {name: previous[name] for name in AGENTS[key].inputs if name in previous}
        if key == "storyboard" and job["revision"]:
            inputs.update(review=previous["review"], previous_storyboard=previous["storyboard"])
        memory = None
        if production["memory"] and key in {"master", "design", "continuity"}:
            memory = json.loads(production["memory"])
            memory = {name: values[-4:] for name, values in memory.items()}
        sources = None
        if key == "research":
            sources = web_sources(production["topic"]) if production["web_research"] else {
                "sources": [], "coverage_notes": ["Web research disabled for this run."],
            }
        shot_count = len(previous["storyboard"]["shots"]) if key == "prompts" else None
        schema = schema_for(key, shot_count)
        prompt = prompt_for(key, production["topic"], production["mode"], inputs, schema, memory, sources)
        data = {"prompt": prompt, "research": sources, "schema": schema}
        with self.engine.db() as db:
            db.execute("UPDATE jobs SET agent_input=?, prompt=? WHERE id=? AND lease_id=?",
                       (compact(data), prompt, job["id"], job["lease_id"]))
        return data

    def completed(self, db, job, result):
        if job["agent"] != "review":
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

    def list(self):
        with self.engine.db() as db:
            db.execute("BEGIN")
            records = {row["id"]: dict(row, stages=[]) for row in db.execute("""
                SELECT w.id,w.name,w.project_id,p.topic,p.mode,p.outcome,p.web_research,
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
            record["memory"] = json.loads(record["memory"]) if record["memory"] else None
        return list(records.values())
