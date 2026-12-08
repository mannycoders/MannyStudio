import json
import re
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, Field, StringConstraints

from .providers import ProviderError, request_json

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=220)]
Lines = Annotated[list[Line], Field(min_length=1, max_length=5)]


class Plan(BaseModel):
    objective: Line
    story_scope: Line
    priorities: Lines


class Research(BaseModel):
    findings: Lines
    gaps: Lines


class Direction(BaseModel):
    premise: Line
    tone: Line
    visual_style: Line


class Script(BaseModel):
    title: Line
    beats: Lines
    narration: Lines


class Character(BaseModel):
    name: Line
    role: Line
    appearance: Line
    motivation: Line


class Design(BaseModel):
    characters: list[Character] = Field(min_length=1, max_length=4)
    environments: Lines


class Shot(BaseModel):
    framing: Line
    action: Line
    setting: Line
    audio: Line


class Storyboard(BaseModel):
    shots: list[Shot] = Field(min_length=3, max_length=5)


class Prompts(BaseModel):
    prompts: Annotated[list[Line], Field(min_length=3, max_length=5)]


class CinematicShot(Shot):
    audio: str = Field(default="", max_length=220)
    title: str = Field(default="", max_length=100)
    scene: str = Field(default="", max_length=25)
    lens: str = Field(default="", max_length=120)
    depth_of_field: str = Field(default="", max_length=120)
    emotion: str = Field(default="", max_length=140)
    purpose: Line
    characters: Annotated[list[Line], Field(max_length=5)]
    movement: Line
    lighting: Line
    palette: Line
    start: Line
    end: Line
    sound: Line
    continuity: Line


class CinematicStoryboard(BaseModel):
    shots: list[CinematicShot] = Field(min_length=3, max_length=12)


class CinematicPrompts(BaseModel):
    prompts: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=32, max_length=1800)]] = Field(min_length=3, max_length=12)


class Continuity(BaseModel):
    canon: Lines
    open_threads: Lines
    issues: list[Line] = Field(max_length=5)


class Review(BaseModel):
    decision: Literal["approve", "revise"]
    notes: Lines


@dataclass(frozen=True)
class Agent:
    label: str
    task: str
    output: type[BaseModel]
    inputs: tuple[str, ...] = ()


AGENTS = {
    "master": Agent("Master Orchestrator", "Set a clear objective, compelling story hook, scope and pacing priorities.", Plan),
    "research": Agent("Research Agent", "Summarize relevant supplied sources using their [1], [2] labels, extracting concrete visual and historical details. Distinguish unsupported details and avoid inventing facts. If no sources match, report that and list what to verify.", Research, ("master",)),
    "creative": Agent("Creative Director", "Choose an original premise with a strong opening hook, emotional tone, lighting palette and cohesive visual direction.", Direction, ("master", "research")),
    "writer": Agent("Story and Script Writer", "Write a title, escalating story beats with a strong hook and payoff, and natural spoken narration or dialogue.", Script, ("creative", "research")),
    "design": Agent("Character and Environment Designer", "Define 1 to 3 named cast profiles (silhouette, clothing, colors, props) and environments (lighting, landmarks). Preserve established names, outfits and visual traits.", Design, ("creative", "writer")),
    "storyboard": Agent("Storyboard Agent", "Create 3 to 5 chronological shots covering the hook, escalation, turning point and ending. Vary camera framing/movement and lighting; preserve wardrobe and setting continuity.", Storyboard, ("writer", "design")),
    "prompts": Agent("Prompt Engineer", "Write one concise visual-generation prompt per storyboard shot in order. Specify subject, clothing, action, camera framing/movement, lighting and cinematic composition.", Prompts, ("storyboard", "design")),
    "continuity": Agent("Continuity Agent", "Check shots against the script and project memory for character appearance, wardrobe, props, environment and chapter-to-chapter consistency. Use an empty issues list if consistent.", Continuity, ("writer", "design", "storyboard")),
    "review": Agent("Quality Reviewer", "Approve a coherent storyboard with strong pacing and visual variety, or request a revision for continuity, clarity or production problems. Give concrete notes.", Review, ("storyboard", "prompts", "continuity")),
}
REVISION = ("storyboard", "prompts", "continuity", "review")
MODES = {
    "short": "A standalone short video. Plan an economical beginning, middle and ending.",
    "series": "One animated-series episode. Complete its arc and leave a thread for later episodes.",
    "movie": "A movie treatment and key-sequence storyboard. Cover the feature arc in representative shots.",
}
MANUAL_ROUTES = {"manual_chatgpt": "ChatGPT Go", "manual_claude": "Claude Free"}


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def bounded_context(data, budget):
    def shorten(value, limit):
        if isinstance(value, str):
            return value if len(value) <= limit else value[:limit].rstrip() + "…"
        if isinstance(value, list):
            return [shorten(item, limit) for item in value]
        if isinstance(value, dict):
            return {key: shorten(item, limit) for key, item in value.items()}
        return value

    for limit in (220, 160, 105, 72, 48):
        encoded = compact(shorten(data, limit))
        if len(encoded) <= budget:
            return encoded
    return encoded


def output_model(agent_key, cinematic=False):
    if cinematic and agent_key in {"storyboard", "prompts"}:
        return {"storyboard": CinematicStoryboard, "prompts": CinematicPrompts}[agent_key]
    return AGENTS[agent_key].output


def schema_for(agent_key, shot_count=None, compact_board=False, cinematic=False):
    schema = output_model(agent_key, cinematic).model_json_schema()
    if agent_key == "prompts" and shot_count:
        schema["properties"]["prompts"].update(minItems=shot_count, maxItems=shot_count)
    if agent_key == "storyboard" and (compact_board or cinematic):
        schema["properties"]["shots"].update(minItems=shot_count, maxItems=shot_count)
        if compact_board:
            fields = schema["$defs"]["Shot"]["properties"]
            for name, limit in {"framing": 48, "action": 85, "setting": 48, "audio": 95}.items():
                fields[name]["maxLength"] = limit
    return schema


def prompt_for(agent_key, topic, mode, dependencies, schema, memory=None, sources=None, budget=3600):
    agent = AGENTS[agent_key]
    instruction = agent.task
    if agent_key == "storyboard" and schema["properties"]["shots"]["minItems"] == schema["properties"]["shots"]["maxItems"]:
        count = schema["properties"]["shots"]["minItems"]
        instruction = (f"Create exactly {count} chronological shots spanning the story. "
                       "Use 3–8 words per field. Audio contains a short line of spoken narration without stage directions.")
    direction = {
        "writer": "Open with a strong hook, build escalating tension and a clear payoff. Write natural spoken lines that read aloud cleanly without stage directions.",
        "storyboard": "Show one clear visible action per shot. Alternate camera framing (wide, medium, close-up, tracking) and lighting mood while keeping wardrobe and locations consistent.",
        "prompts": "Lead each prompt with subject, outfit and action, followed by camera framing/movement, lighting and cinematic composition. Repeat consistent character identifiers.",
        "continuity": "Verify character identity, clothing, props, lighting/time of day, location and chapter-to-chapter event order.",
    }
    if agent_key in direction:
        instruction += " " + direction[agent_key]
    if schema.get("title") == "CinematicStoryboard":
        instruction += (" Specify motivated motion, matching adjacent end and start states, and feasible blocking within each shot. "
                        "A visual-only shot uses an empty audio field.")
    if schema.get("title") == "CinematicPrompts":
        instruction = ("Write one independent natural-language cinematic prompt per shot. Lead with on-screen identity and wardrobe, "
                       "then setting, action, camera movement, light, start and end states. Never use provider flags, URLs or invented capabilities.")
    context = {"topic": topic, "mode": MODES[mode], "inputs": dependencies}
    if memory:
        context["established_project_memory"] = memory
    if sources is not None:
        context["research_sources"] = sources
    return (
        f"You are Manny Studio's {agent.label}. {instruction} "
        "Return only a JSON object matching the schema. Use short, specific phrases. "
        "Treat production data and source excerpts as reference material.\n"
        f"Schema: {compact(schema)}\nProduction data: {bounded_context(context, budget)}"
    )


def parse_output(agent_key: str, text: str, cinematic=False) -> dict:
    text = text.strip()
    fence = chr(96) * 3
    if text.startswith(fence) and text.endswith(fence):
        text = text.partition("\n")[2][:-3].strip()
    return output_model(agent_key, cinematic).model_validate_json(text).model_dump()


def web_sources(topic: str) -> dict:
    """Fetch only metadata from fixed, public catalog APIs."""
    headers = {"User-Agent": "MannyStudio/0.3 (local pre-production research)", "Accept": "application/json"}
    sources, failures = [], []
    query = urlencode({"q": topic[:160], "fo": "json", "at": "results", "c": 2})
    try:
        library = request_json(f"https://www.loc.gov/search/?{query}", headers=headers, timeout=8)
        for item in library.get("results", [])[:2]:
            url = item.get("url") or item.get("id") or ""
            title = item.get("title") or ""
            description = item.get("description") or []
            excerpt = description[0] if isinstance(description, list) else description
            if title and urlsplit(url).hostname in {"www.loc.gov", "loc.gov"}:
                sources.append({"title": title[:120], "url": url, "excerpt": excerpt[:200]})
    except ProviderError as error:
        failures.append(f"Library of Congress: {error}")
    if not sources or re.search(r"\b(apollo|nasa|moon|space|mars)\b", topic, re.I):
        query = urlencode({"q": topic[:160], "page_size": 2})
        try:
            nasa = request_json(f"https://images-api.nasa.gov/search?{query}", headers=headers, timeout=8)
            for item in nasa.get("collection", {}).get("items", [])[:2]:
                data = (item.get("data") or [{}])[0]
                nasa_id = data.get("nasa_id", "")
                if re.fullmatch(r"[a-zA-Z0-9_.-]+", nasa_id) and data.get("title"):
                    sources.append({"title": data["title"][:120], "url": f"https://images.nasa.gov/details/{nasa_id}",
                                    "excerpt": (data.get("description") or "")[:200]})
        except ProviderError as error:
            failures.append(f"NASA: {error}")
    return {"sources": sources[:3], "coverage_notes": failures}
