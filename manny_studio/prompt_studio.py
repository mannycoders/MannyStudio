import json
import math
import re
import subprocess

from pydantic import BaseModel, Field
from typing import Literal

from .agents import compact
from .post_render import FPS


class CreativeBrief(BaseModel):
    approved: Literal[True]
    target: Literal["flow", "gemini"] = "flow"
    fps: Literal[24, 25, 30] = 24
    references: bool = True
    sections: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=8)


class ShotEdit(BaseModel):
    prompt: str = Field(default="", max_length=9500)
    direction: str = Field(default="", max_length=1000)
    regenerate: bool = False


LABELS = {
    "purpose": "Narrative purpose", "setting": "Environment", "action": "Subject and natural action",
    "framing": "Camera framing", "movement": "Camera movement", "lighting": "Light and atmosphere",
    "palette": "Palette", "start": "Starting visual state", "end": "Ending visual state",
    "continuity": "Continuity", "audio": "Narration or dialogue", "sound": "Sound effects",
    "lens": "Lens", "depth_of_field": "Depth of field", "emotion": "Emotional performance",
}


def shot_window(seconds, count, index):
    span, extra = divmod(seconds * FPS, count)
    return ((span * index + min(index, extra)) / FPS,
            (span * (index + 1) + min(index + 1, extra)) / FPS)


def latest_bible(db, workflow):
    root = db.execute("SELECT root_id FROM production_chapters WHERE workflow_id=?", (workflow,)).fetchone()
    return db.execute("""
        SELECT version,brief FROM production_bibles WHERE workflow_id=? ORDER BY version DESC LIMIT 1
    """, (root[0] if root else workflow,)).fetchone()


def studio_snapshot(engine, db, workflow):
    bible = latest_bible(db, workflow)
    if not bible:
        raise LookupError("This production has no approved creative brief.")
    brief = json.loads(bible["brief"])
    stages = {row["agent"]: json.loads(row["result"]) for row in db.execute("""
        SELECT agent,result FROM jobs WHERE workflow_id=? AND state='completed'
        AND agent IN ('design','storyboard','prompts','continuity','review','research') ORDER BY id
    """, (workflow,))}
    run = db.execute("""
        SELECT a.spec,a.control,p.outcome,w.project_id FROM autonomous_runs a JOIN productions p ON p.workflow_id=a.workflow_id
        JOIN workflows w ON w.id=a.workflow_id WHERE a.workflow_id=?
    """, (workflow,)).fetchone()
    spec = json.loads(run["spec"])
    assets = engine.media.list(db, workflow, run["project_id"])
    editions = {row["shot"]: row for row in db.execute("""
        SELECT s.*,j.result,j.state,j.message FROM studio_shot_edits s LEFT JOIN jobs j ON j.id=s.prompt_job
        WHERE s.workflow_id=?
    """, (workflow,))}
    plans = dict(db.execute("SELECT shot,image_id FROM autonomous_shots WHERE workflow_id=?", (workflow,)))
    shots = stages.get("storyboard", {}).get("shots", [])
    pitches = stages.get("prompts", {}).get("prompts", [])
    cast = stages.get("design", {}).get("characters", [])
    shared = list({asset["label"].casefold(): asset for asset in reversed(assets)
                   if asset["kind"] == "reference" and asset["state"] == "completed"}.values())
    sections = brief["sections"]
    output = []
    for index, shot in enumerate(shots):
        number = index + 1
        start, end = shot_window(spec["duration"], len(shots), index)
        edition = editions.get(number)
        edits = json.loads(edition["edits"]) if edition else {}
        characters = shot.get("characters", [])
        matching = [item for item in cast if item["name"].casefold() in " ".join(characters).casefold()]
        references = [asset for asset in shared if asset["label"].casefold() in " ".join(characters).casefold()]
        references += [asset for asset in assets if asset["kind"] == "image" and asset["shot"] == number and asset["state"] == "completed"][:1]
        prompt = ""
        if index < len(pitches):
            target = "Google Flow" if brief["target"] == "flow" else "Gemini video generation"
            fields = [
                f"Create a single cinematic clip for {target}. {spec['layout'].capitalize()} composition.",
                f"Plan {math.ceil(end-start)} seconds of usable action. Keep the opening and closing poses clear.",
                "Shot direction: " + (edition["result"] if edition and edition["state"] == "completed"
                                      and edition["result"] else pitches[index]),
                *[f"{label}: {shot[key]}" for key, label in LABELS.items() if shot.get(key)],
            ]
            if matching:
                fields.append("On-screen identity and wardrobe: " + " / ".join(
                    f"{item['name']}: {item['appearance']}" for item in matching))
            for person in brief.get("treatment", {}).get("characters", []):
                if person["name"].casefold() in " ".join(characters).casefold():
                    fields.append("Approved character " + person["name"] + ": " + "; ".join(
                        f"{key.replace('_',' ')}: {value}" for key,value in person.items()
                        if value and key not in {"name","character_id"}))
            if brief.get("source_use"):
                fields.append("Source-use boundaries: " + brief["source_use"])
            for group in ("characters", "scene", "cinematography", "story", "audio"):
                values = sections.get(group, {})
                if values:
                    fields.append(group.capitalize() + ": " + "; ".join(
                        f"{key.replace('_', ' ')}: {value}" for key, value in values.items()))
            if references:
                fields.append("Attach the supplied reference images: " + ", ".join(asset["label"] or f"Shot {number} reference" for asset in references))
            if edits.get("direction"):
                fields.append("Shot-specific direction: " + edits["direction"])
            fields.append("Use plausible motion and stable identities. Follow creative restrictions throughout the shot.")
            prompt = "\n\n".join(fields) if brief["target"] == "gemini" else "\n".join(fields)
        if edits.get("prompt"):
            prompt = edits["prompt"]
        clips = [asset for asset in assets if asset["kind"] == "video" and asset["shot"] == number]
        output.append({
            **shot, "id": number, "scene": shot.get("scene") or f"S{number:02}", "start_at": start, "end_at": end,
            "duration": end-start, "requested_duration": math.ceil(end-start),
            "prompt": prompt, "direction": edits.get("direction", ""), "references": references,
            "clips": clips, "selected": plans.get(number),
            "prompt_state": edition["state"] if edition else None,
        })
    warnings = list(stages.get("continuity", {}).get("issues", []))
    for shot in output:
        if len(re.findall(r"\w+", shot.get("audio", ""))) > shot["duration"] * 2.7:
            warnings.append(f"Shot {shot['id']}: shorten the spoken line or review the planned speaking pace.")
    if run["outcome"] == "needs_review":
        warnings.extend(stages.get("review", {}).get("notes", []))
    return {"bible": brief, "version": bible["version"], "shots": output, "duration": spec["duration"],
            "ready": run["outcome"] == "approved" and run["control"] != "cancelled", "warnings": warnings,
            "research": stages.get("research", {}), "references": shared,
            "reference_history": [asset for asset in assets if asset["kind"] == "reference" and asset["state"] == "completed"]}


def clip_metadata(binary, path):
    if not binary:
        raise ValueError("Install FFmpeg to validate imported cinematic clips.")
    with path.open("rb") as source:
        header = source.read(12)
    if header[4:8] == b"ftyp" and header[8:12] != b"qt  ":
        container = "mov"
    elif header.startswith(b"\x1a\x45\xdf\xa3"):
        container = "matroska"
    else:
        raise ValueError("Choose an MP4 or WebM clip.")
    try:
        result = subprocess.run(
            [binary, "-nostdin", "-hide_banner", "-protocol_whitelist", "file",
             "-probesize", "1000000", "-analyzeduration", "1000000", "-f", container, "-i", str(path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=8, text=True, encoding="utf-8", errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("The clip could not be inspected.") from None
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    size = re.search(r"Stream[^\n]*Video:[^\n]*?\b([1-9]\d{1,4})x([1-9]\d{1,4})\b", result.stderr)
    if not duration or not size:
        raise ValueError("The clip needs a readable video stream with a known duration.")
    hours, minutes, seconds = map(float, duration.groups())
    return {"duration": 3600*hours + 60*minutes + seconds,
            "width": int(size[1]), "height": int(size[2])}
