import json
import time

from .monitor import exception_reason
from .post_render import FPS
from .agents import AGENTS, compact
from .production import enqueue


class Automation:
    def __init__(self, engine):
        self.engine = engine

    def advance(self, db):
        db.execute("""
            UPDATE jobs SET state='cancelled',lease_id=NULL,lease_until=NULL,message='Production cancelled.'
            WHERE state='running' AND lease_until<=? AND workflow_id IN (
                SELECT workflow_id FROM autonomous_runs WHERE control='cancelled'
            )
        """, (time.time(),))
        self.advance_chapters(db)
        rows = db.execute("""
            SELECT a.*,p.outcome FROM autonomous_runs a JOIN productions p ON p.workflow_id=a.workflow_id
            WHERE a.control='active' AND p.outcome='approved' AND a.export_id IS NULL AND a.problem=''
        """).fetchall()
        for row in rows:
            db.execute("SAVEPOINT plan_production")
            try:
                self.plan(db, row)
            except Exception as error:
                db.execute("ROLLBACK TO plan_production")
                reason = str(error) if isinstance(error, (ValueError, LookupError)) else exception_reason(error)
                db.execute("UPDATE autonomous_runs SET problem=? WHERE workflow_id=?",
                           (reason, row["workflow_id"]))
            db.execute("RELEASE plan_production")
        self.assemble_chapters(db)

    def advance_chapters(self, db):
        roots = db.execute("""
            SELECT a.*,p.topic,p.mode,p.web_research,w.name,w.project_id
            FROM production_chapters c JOIN autonomous_runs a ON a.workflow_id=c.root_id
            JOIN productions p ON p.workflow_id=a.workflow_id JOIN workflows w ON w.id=a.workflow_id
            WHERE c.ordinal=1 AND a.control='active' AND a.export_id IS NULL
        """).fetchall()
        for root in roots:
            spec = json.loads(root["spec"])
            last = db.execute("""
                SELECT c.ordinal,p.outcome FROM production_chapters c JOIN productions p ON p.workflow_id=c.workflow_id
                WHERE c.root_id=? ORDER BY c.ordinal DESC LIMIT 1
            """, (root["workflow_id"],)).fetchone()
            number = last["ordinal"] + 1
            if last["outcome"] != "approved" or number > spec["chapter_count"]:
                continue
            span, extra = divmod(spec["total_duration"], spec["chapter_count"])
            chapter = {**spec, "duration": span + int(number <= extra), "chapter": number, "root_id": root["workflow_id"]}
            workflow = db.execute("INSERT INTO workflows(project_id,name) VALUES (?,?)",
                                   (root["project_id"], f"{root['name']} · Chapter {number}")).lastrowid
            db.execute("INSERT INTO productions(workflow_id,topic,mode,web_research) VALUES (?,?,?,?)",
                       (workflow, root["topic"], root["mode"], root["web_research"]))
            db.execute("INSERT INTO autonomous_runs(workflow_id,spec) VALUES (?,?)", (workflow, compact(chapter)))
            db.execute("INSERT INTO production_chapters VALUES (?,?,?)", (root["workflow_id"], number, workflow))
            route = db.execute("SELECT routing FROM jobs WHERE workflow_id=? AND agent='master'",
                               (root["workflow_id"],)).fetchone()["routing"]
            enqueue(db, workflow, route, AGENTS)

    def assemble_chapters(self, db):
        roots = db.execute("""
            SELECT a.* FROM autonomous_runs a JOIN production_chapters c ON c.workflow_id=a.workflow_id
            WHERE c.ordinal=1 AND a.control='active' AND a.export_id IS NULL
        """).fetchall()
        for root in roots:
            spec = json.loads(root["spec"])
            chapters = db.execute("SELECT workflow_id FROM production_chapters WHERE root_id=? ORDER BY ordinal",
                                  (root["workflow_id"],)).fetchall()
            if len(chapters) != spec["chapter_count"]:
                continue
            segments = []
            for chapter in chapters:
                ids = [row["segment_id"] for row in db.execute(
                    "SELECT segment_id FROM autonomous_shots WHERE workflow_id=? ORDER BY shot",
                    (chapter["workflow_id"],)
                )]
                if not ids or not all(ids):
                    break
                segments.extend(ids)
            else:
                self.schedule_export(db, root["workflow_id"], spec, segments)

    def schedule_export(self, db, workflow, spec, segments):
        export = self.engine.media.post.queue(db, workflow, 0, "export", {
            "language": spec["language"], "layout": spec["layout"], "size": spec.get("final_size", 540),
            "segments": segments, "music": spec.get("music","builtin"), "effect": spec.get("effect"),
            "fps": spec.get("fps",FPS), "subtitles": spec.get("subtitles",True), "quality_check": True,
        }, segments)
        db.execute("UPDATE autonomous_runs SET export_id=? WHERE workflow_id=?", (export, workflow))

    def plan(self, db, run):
        workflow = run["workflow_id"]
        spec = json.loads(run["spec"])
        media = self.engine.media
        post = media.post
        project, storyboard, _ = media.storyboard(db, workflow)
        layout = {"language": spec["language"], "layout": spec["layout"], "size": spec.get("final_size", 540)}
        mode = spec.get("visual_mode", "legacy")
        span, extra = divmod(spec["duration"] * FPS, len(storyboard))
        plans = {row["shot"]: dict(row) for row in db.execute(
            "SELECT * FROM autonomous_shots WHERE workflow_id=?", (workflow,)
        )}
        if spec.get("prompt_studio") and spec.get("generate_references") and not plans:
            row = db.execute("""
                SELECT result FROM jobs WHERE workflow_id=? AND agent='design' AND state='completed' ORDER BY id DESC
            """, (workflow,)).fetchone()
            design = json.loads(row[0]) if row else {}
            for character in design.get("characters", []):
                label = character["name"]
                if not db.execute("""
                    SELECT 1 FROM media_tasks m JOIN jobs j ON j.id=m.job_id JOIN workflows w ON w.id=j.workflow_id
                    WHERE w.project_id=? AND m.kind='reference' AND m.label=? COLLATE NOCASE
                    AND j.state NOT IN ('cancelled','failed')
                """, (project, label)).fetchone():
                    media.enqueue(db, workflow, 0, "reference", "cloudflare", label=label,
                                  prompt_override=f"Character reference sheet. {label}: {character['appearance']}. Full costume and accessories, neutral lighting, plain background.")
            for index, setting in enumerate(design.get("environments", [])[:2], 1):
                media.enqueue(db, workflow, 0, "reference", "cloudflare", label=f"Environment {index}",
                              prompt_override=f"Cinematic environment reference. {setting}. Clear lighting, visual landmarks and accurate period details.")
        for shot, panel in enumerate(storyboard, 1):
            frames = span + int(shot <= extra)
            if shot not in plans:
                if spec.get("prompt_studio") and spec.get("generate_references"):
                    character_names = " ".join(panel.get("characters", [])).casefold()
                    references = [row["id"] for row in db.execute("""
                        SELECT j.id,m.label FROM jobs j JOIN media_tasks m ON m.job_id=j.id
                        JOIN workflows w ON w.id=j.workflow_id WHERE w.project_id=? AND m.kind='reference'
                        AND j.state='completed' AND j.provider='manual import' ORDER BY j.id DESC
                    """, (project,)) if row["label"].casefold() in character_names][:4]
                    media.enqueue(db, workflow, shot, "image", "cloudflare", references,
                                  label="Shot start frame")
                kinds = ("video",) if mode == "cinematic" else (("image",) if mode == "ai_stills" else ("video", "image"))
                placeholders = ",".join("?" for _ in kinds)
                existing = db.execute("""
                    SELECT j.id FROM jobs j JOIN media_tasks m ON m.job_id=j.id
                    WHERE j.workflow_id=? AND m.shot=? AND j.state='completed'
                    AND m.kind IN (""" + placeholders + """)
                    AND (?!='cinematic' OR COALESCE(j.provider,'')!='ffmpeg')
                    AND (?!='ai_stills' OR COALESCE(j.provider,'')!='story_card')
                    ORDER BY CASE m.kind WHEN 'video' THEN 0 ELSE 1 END,j.id DESC LIMIT 1
                """, (workflow, shot, *kinds, mode, mode)).fetchone()
                refs = []
                if mode == "ai_stills" and spec.get("reuse_references"):
                    refs = [row["id"] for row in db.execute("""
                        SELECT j.id FROM jobs j JOIN media_tasks m ON m.job_id=j.id
                        JOIN workflows w ON w.id=j.workflow_id WHERE w.project_id=? AND m.kind='reference'
                        AND j.state='completed' ORDER BY j.id DESC LIMIT 4
                    """, (project,))]
                source = None
                if mode == "cinematic" and spec.get("reuse_references"):
                    approved = db.execute("""
                        SELECT j.id FROM media_tasks m JOIN jobs j ON j.id=m.job_id
                        WHERE j.workflow_id=? AND m.shot=? AND m.kind='image'
                          AND j.state='completed' AND j.provider IN ('cloudflare','sd_cli','manual import')
                          AND m.mime IN ('image/png','image/jpeg')
                        ORDER BY j.id DESC LIMIT 1
                    """, (workflow, shot)).fetchone()
                    source = approved["id"] if approved else None
                image = existing["id"] if existing else media.enqueue(
                    db, workflow, shot, "video" if mode == "cinematic" else "image",
                    "manual_flow" if spec.get("prompt_studio") else "cinematic" if mode == "cinematic" else "auto_production",
                    refs, source_id=source, label=mode,
                )
                narration = "" if spec.get("visual_only") else panel["audio"]
                speech = post.speech(db, workflow, project, shot, spec["language"], narration, target_frames=frames)
                db.execute("INSERT INTO autonomous_shots VALUES (?,?,?,?,NULL)", (workflow, shot, image, speech))
                plans[shot] = {"image_id": image, "speech_id": speech, "segment_id": None}
            plan = plans[shot]
            visual_state = db.execute("SELECT state FROM jobs WHERE id=?", (plan["image_id"],)).fetchone()
            if plan["segment_id"] is None and visual_state["state"] == "completed":
                segment = post.segment(db, workflow, project, shot, plan["speech_id"], plan["image_id"],
                                       {**layout, "frames": frames, "motion": "pull_back" if shot % 2 == 0 else "push_in",
                                        "transition": "fade" if shot in {1, len(storyboard)} else "cut"}, False)
                db.execute("UPDATE autonomous_shots SET segment_id=? WHERE workflow_id=? AND shot=?",
                           (segment, workflow, shot))
                plan["segment_id"] = segment
        segments = [plans[shot]["segment_id"] for shot in range(1, len(storyboard) + 1)]
        if all(segments) and not spec.get("chapter_count"):
            self.schedule_export(db, workflow, spec, segments)

    def control(self, workflow, action):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            link = db.execute("SELECT root_id FROM production_chapters WHERE workflow_id=?", (workflow,)).fetchone()
            root = link["root_id"] if link else workflow
            members = tuple(row[0] for row in db.execute(
                "SELECT workflow_id FROM production_chapters WHERE root_id=?", (root,)
            )) or (workflow,)
            slots = ",".join("?" for _ in members)
            run = db.execute("SELECT * FROM autonomous_runs WHERE workflow_id=?", (root,)).fetchone()
            if run is None:
                raise LookupError("This production does not use autonomous scheduling.")
            old = run["control"]
            export_row = db.execute("SELECT state FROM jobs WHERE id=?", (run["export_id"],)).fetchone() if run["export_id"] else None
            if old == "cancelled" or (export_row and export_row["state"] == "completed"):
                raise ValueError("This production is already finished.")
            if action == "approve":
                outcome = db.execute("SELECT outcome FROM productions WHERE workflow_id=?", (workflow,)).fetchone()
                if outcome["outcome"] != "needs_review":
                    raise ValueError("This production is not awaiting storyboard approval.")
                review = db.execute("""
                    SELECT * FROM jobs WHERE workflow_id=? AND agent='review' AND state='completed' ORDER BY id DESC LIMIT 1
                """, (workflow,)).fetchone()
                self.engine.productions.completed(db, review, {"decision": "approve"})
            elif action == "retry":
                db.execute(f"""
                    UPDATE jobs SET agent_input=NULL WHERE workflow_id IN ({slots}) AND state='failed' AND agent IS NOT NULL
                """, members)
                db.execute(f"""
                    UPDATE jobs SET state='queued',ready_at=0,message='',format_attempts=0
                    WHERE workflow_id IN ({slots}) AND state IN ('failed','blocked')
                """, members)
                db.execute(f"""
                    UPDATE jobs SET ready_at=0 WHERE workflow_id IN ({slots}) AND state='paused'
                    AND NOT EXISTS (SELECT 1 FROM providers WHERE name=jobs.provider AND state='quota' AND retry_at>?)
                """, (*members, time.time()))
                db.execute(f"UPDATE productions SET outcome=NULL WHERE workflow_id IN ({slots}) AND outcome='failed'", members)
                db.execute(f"UPDATE autonomous_runs SET problem='' WHERE workflow_id IN ({slots})", members)
            elif action == "cancel":
                db.execute(f"UPDATE autonomous_runs SET control='cancelled' WHERE workflow_id IN ({slots})", members)
                db.execute(f"""
                    UPDATE jobs SET state='cancelled',message='Production cancelled.'
                    WHERE workflow_id IN ({slots}) AND state NOT IN ('completed','running')
                """, members)
            else:
                db.execute(f"UPDATE autonomous_runs SET control=? WHERE workflow_id IN ({slots})",
                           ("paused" if action == "pause" else "active", *members))

    def use_asset(self, workflow, asset):
        with self.engine.db() as db:
            db.execute("BEGIN IMMEDIATE")
            item = db.execute("""
                SELECT m.shot,m.kind,j.provider,a.spec,a.control,s.image_id,s.speech_id,s.segment_id
                FROM media_tasks m JOIN jobs j ON j.id=m.job_id
                JOIN autonomous_runs a ON a.workflow_id=j.workflow_id
                JOIN autonomous_shots s ON s.workflow_id=j.workflow_id AND s.shot=m.shot
                WHERE j.id=? AND j.workflow_id=? AND j.state='completed' AND m.kind IN ('image','video','speech')
            """, (asset, workflow)).fetchone()
            if item is None:
                raise ValueError("Choose a completed visual or narration from an autonomous shot in this production.")
            speech = item["kind"] == "speech"
            column = "speech_id" if speech else "image_id"
            previous = item[column]
            if previous == asset:
                return
            spec = json.loads(item["spec"])
            mode = spec.get("visual_mode")
            if item["control"] == "cancelled":
                raise ValueError("This production was cancelled.")
            if not speech and mode == "cinematic" and (item["kind"] != "video" or item["provider"] == "ffmpeg"):
                raise ValueError("A cinematic shot needs a generated or imported video clip.")
            if not speech and mode == "ai_stills" and (item["kind"] != "image" or item["provider"] == "story_card"):
                raise ValueError("This production needs an AI still or an imported image.")
            if speech:
                tracks = {row["job_id"]: json.loads(row["options"]) for row in db.execute(
                    "SELECT job_id,options FROM post_tasks WHERE job_id IN (?,?)", (previous, asset)
                )}
                if any(tracks[previous].get(key) != tracks[asset].get(key) for key in ("language", "target_frames")):
                    raise ValueError("Regenerate the narration in the production language and at its planned duration.")
            root = spec.get("root_id", workflow)
            export = db.execute("SELECT export_id FROM autonomous_runs WHERE workflow_id=?", (root,)).fetchone()[0]
            changed = (previous, item["segment_id"], export)
            if db.execute("SELECT 1 FROM jobs WHERE id IN (?,?,?) AND state='running'", changed).fetchone():
                raise ValueError("Wait for the current render to finish, then select the new version.")
            db.execute("""
                UPDATE jobs SET state='cancelled',message='Replaced by another selected asset version.'
                WHERE id IN (?,?,?) AND state IN ('queued','paused','blocked','failed','awaiting_input')
            """, changed)
            db.execute(f"UPDATE autonomous_shots SET {column}=?,segment_id=NULL WHERE workflow_id=? AND shot=?",
                       (asset, workflow, item["shot"]))
            db.execute("UPDATE autonomous_runs SET export_id=NULL,problem='' WHERE workflow_id=?", (root,))

    def status(self, db, record):
        workflow = record["id"]
        run = db.execute("SELECT * FROM autonomous_runs WHERE workflow_id=?", (workflow,)).fetchone()
        if run is None:
            return None
        spec = json.loads(run["spec"])
        group = db.execute("""
            SELECT c.workflow_id,c.ordinal,p.outcome,a.problem FROM production_chapters c
            JOIN productions p ON p.workflow_id=c.workflow_id JOIN autonomous_runs a ON a.workflow_id=c.workflow_id
            WHERE c.root_id=? ORDER BY c.ordinal
        """, (workflow,)).fetchall()
        members = tuple(row["workflow_id"] for row in group) or (workflow,)
        slots = ",".join("?" for _ in members)
        rows = db.execute(f"""
            SELECT j.id,j.workflow_id,j.state,j.agent,j.routing,j.prompt,j.message,j.ready_at,m.kind,m.shot,m.filename
            FROM jobs j LEFT JOIN media_tasks m ON m.job_id=j.id WHERE j.workflow_id IN ({slots}) ORDER BY j.id
        """, members).fetchall()
        planned = {run["export_id"]}
        for row in db.execute(f"""
            SELECT image_id,speech_id,segment_id FROM autonomous_shots WHERE workflow_id IN ({slots})
        """, members):
            planned.update(row)
        source_routes = {"source_pages", "source_treatment"}
        relevant = [row for row in rows if row["agent"] or row["id"] in planned or row["routing"] in source_routes]
        export = next((row for row in relevant if row["id"] == run["export_id"]), None)
        state = run["control"]
        required = []
        if state == "active":
            if export and export["state"] == "completed":
                state = "completed"
            elif record["outcome"] == "needs_review":
                state = "awaiting_input"
                required.append("Review the storyboard and approve it to continue.")
            elif any(row["outcome"] == "needs_review" for row in group):
                state = "awaiting_input"
                required.append("A chapter needs storyboard approval. Open the indicated chapter.")
            elif run["problem"] or any(row["problem"] for row in group) or any(row["state"] in {"failed", "blocked"} for row in relevant):
                state = "failed"
                required.append(run["problem"] or next((row["problem"] for row in group if row["problem"]), "")
                                or "Check the failed task and retry after resolving the issue.")
            elif any(row["state"] == "running" for row in relevant):
                state = "running"
            elif any(row["state"] == "awaiting_input" for row in relevant):
                state = "awaiting_input"
            elif any(row["state"] == "paused" for row in relevant):
                state = "waiting"
            elif spec.get("source_mode") and not rows:
                state = "awaiting_input"
                required.append("Upload and authorize processing of a PDF in Source.")
            elif spec.get("source_mode") and rows and not any(row["agent"] or row["state"] == "queued" for row in rows):
                state = "awaiting_input"
                required.append("Review and approve the cinematic treatment in Creative Direction.")
            elif spec.get("root_id") and relevant and all(row["state"] == "completed" for row in relevant):
                state = "chapter_ready"
            else:
                state = "queued"
        required.extend(
            f"Shot {row['shot']}: import the required {row['kind']}." if row["kind"]
            else "Paste the response for the manual agent handoff."
            for row in relevant if row["state"] == "awaiting_input"
        )
        boards = {}
        for row in db.execute(f"""
            SELECT workflow_id,result FROM jobs WHERE workflow_id IN ({slots})
            AND agent='storyboard' AND state='completed' ORDER BY id
        """, members):
            boards[row["workflow_id"]] = len(json.loads(row["result"])["shots"])
        chapter_count = spec.get("chapter_count", 1) if group else 1
        template = round(sum(boards.values()) / len(boards)) if boards else (
            max(3, min(12, round(spec["duration"] / 6))) if spec.get("prompt_studio") else 4
        )
        estimate = len(boards) < chapter_count
        shots = sum(boards.values()) + (chapter_count - len(boards)) * template
        expected = (sum(bool(row["agent"]) for row in rows) + (chapter_count - len(members)) * len(AGENTS)
                    + shots * 3 + int(not spec.get("root_id")))
        activity = next((row for row in relevant if row["state"] == "running"), None)
        expected += sum(row["routing"] in source_routes for row in rows)
        return {"spec": spec, "chapters": [dict(row) for row in group], "state": state, "control": run["control"],
                "completed": sum(row["state"] == "completed" for row in relevant), "expected": expected,
                "estimated": estimate,
                "pending": [dict(row) for row in relevant if row["state"] not in {"completed", "cancelled"}],
                "activity": dict(activity) if activity else None, "required": required, "export_id": run["export_id"]}
