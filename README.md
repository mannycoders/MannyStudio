# Manny Studio

The localhost dashboard can queue text jobs and run them with Ollama or the Gemini Developer API free tier.

## Start Manny Studio

Use Python 3.12 from the workspace root. Create the virtual environment and install the requirements once per machine.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn manny_studio.main:app --host 127.0.0.1 --port 8000
```

macOS:

```sh
python3.12 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python -m uvicorn manny_studio.main:app --host 127.0.0.1 --port 8000
```

Open [Manny Studio](http://127.0.0.1:8000). SQLite stores prompts, results, provider cooldowns and job state in the ignored `.manny/` folder.

## Configure providers

**Ollama.** Start the local service on its default loopback port, then run `ollama pull qwen2.5:1.5b`. The roughly 1 GB model uses a 2,048-token context in Manny Studio to limit memory use. On Windows with the workspace-local portable runtime, use these commands from the workspace root:

```powershell
.\.venv\Scripts\python.exe -m manny_studio.local_ollama
```

In a second PowerShell window, run `.\.ollama\portable\ollama.exe pull qwen2.5:1.5b` if the model is missing. On macOS, start the Ollama app or run `ollama serve`, then pull the same model.

**Gemini.** In [Admin](http://127.0.0.1:8000/admin), enter a key from a dedicated [Google AI Studio](https://aistudio.google.com/api-keys) project that shows **Free** and has no Cloud Billing account attached. Google’s model endpoint does not report billing status, so keep billing disabled. The adapter uses Gemini 3.5 Flash-Lite for text. An existing `MANNY_GEMINI_FREE_API_KEY` is imported on startup if Gemini has no saved credential record. [Google billing tiers](https://ai.google.dev/gemini-api/docs/billing) · [Model pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite)

Choose **Check connections** on the dashboard. The initial default route is Ollama only. Selecting or configuring a route that includes Gemini allows those prompts to go to Google. If an eligible provider is unavailable or rate limited, the worker tries the other eligible provider, or pauses until the next retry. The dashboard shows Manny Studio’s recorded generation attempts and quota responses. [AI Studio rate limits](https://aistudio.google.com/rate-limit) shows the project’s provider-side limits.

## Admin and workflow storage

Admin manages the default route, generation limits, Gemini credentials, and projects. Create a project, then save and queue a workflow with ordered text prompts. Jobs in a workflow run in order and retain their prompts, routing, statuses, errors, and results in SQLite. A failed step blocks later steps in that workflow.

The Gemini API key is encrypted in `.manny/studio.sqlite3`. Its separate encryption key is `.manny/credentials.key`. Keep that file private and back it up separately if you need to restore credentials. A database backup without that key retains projects and settings, and Gemini can be configured again with a new API key.

Admin also stores setup placeholders for Ollama, Gemini, ChatGPT Go, Claude Free, FFmpeg, and Playwright. Planned versions, endpoints, executables, request estimates, and notes do not change live configuration. Use the dedicated credentials section for secrets. The provider list shows the last connection result, Manny Studio's recorded attempts, quota responses, and retry time. A planning estimate uses app attempts since midnight UTC and has no effect on routing or billing. Provider-reported remaining quota stays unavailable unless the provider exposes it.

System health shows the API, SQLite, queue worker, job counts, uptime, and workspace disk space. The incident list shows the area, reason, timestamp, and job ID when available. Unexpected Python exceptions are recorded with their type and code location. If SQLite cannot accept an incident, it goes to the application log. After an abrupt shutdown, the next startup can report the interruption, but a killed process may leave no exit cause.

## Agent pre-production

From the dashboard, enter a name and topic and choose a short video, animated-series episode, or movie treatment. The nine agents prepare a plan, sourced research notes, creative direction, script beats and narration, character and environment designs, a text storyboard, visual prompts, continuity notes, and a review. A revision request runs one additional storyboard-through-review pass. If the second review still requests changes, the workflow is marked **needs review** and both versions stay visible.

Agents share structured outputs through the existing sequential SQLite queue. Select an existing project to reuse its approved character profiles, canon, and open threads. Work completed before a restart remains available, and any interrupted agent job can be reclaimed when its lease expires.

Ollama-only is the default. Gemini routes use the encrypted credential managed in Admin. The manual ChatGPT Go and Claude Free routes pause each step for you to copy its prompt and paste back the structured response. Manny Studio makes no requests to either of those services.

The optional web research checkbox sends the topic to public catalog search APIs. It retrieves only descriptive metadata and source links. If a catalog is unavailable or lacks coverage, the research output identifies that gap. [Library of Congress JSON API](https://www.loc.gov/apis/json-and-yaml/) · [NASA Image and Video Library API](https://api.nasa.gov/)

Phase 3 delivers pre-production text. Episode and movie modes cover the story arc with representative storyboard shots.
