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

## Shot images, references and clips

After storyboard approval, **Queue all shot images** creates image jobs from each storyboard panel and its corresponding visual prompt. To queue images on approval, select the checkbox when starting the agent team. Use each shot card to regenerate an image, import media, or render a clip. A successful regeneration adds a version and keeps previous files. Media is stored under `.manny/productions/production-<id>/` and served through the dashboard.

Add a named character reference to a production and select up to four references for image jobs. The dashboard prepares reference PNGs below 512 × 512. References stay available to later workflows in the same project. A generated image can also be used as a start frame for a clip.

| Route | Capability and setup |
| --- | --- |
| Cloudflare Workers AI | Text-to-image and reference-conditioned images via FLUX.2 Klein 4B. Save a dedicated Workers Free account ID and an account-scoped Workers AI token with Billing Read in Admin. The adapter checks the subscription list before generation, uses the direct Workers AI endpoint, and pauses when the free daily allocation is exhausted. Account credentials are required for live verification. [Pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) · [Model and reference inputs](https://developers.cloudflare.com/changelog/post/2026-01-15-flux-2-klein-4b-workers-ai/) |
| Google Flow | Manual image, text-to-video, and image-to-video handoff. Google AI Pro includes Flow benefits subject to account, region, and quota. Use the supported browser interface and import the result from its download menu. Google's developer image and video APIs have separate pricing. Consumer Google AI Pro sign-in for Gemini CLI was retired, and this project uses no private Flow endpoints or browser scripting. [Flow credits](https://support.google.com/flow/answer/16526234) · [Flow video controls](https://support.google.com/flow/answer/16353334) · [Developer API pricing](https://aistudio.google.com/docs/pricing) · [CLI changes](https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals) |
| Local Stable Diffusion | Optional 512 × 320 text-to-image fallback through an existing workspace `sd-cli` and a suitably sized SD 1.5 checkpoint. Enter both paths in Admin and enable automatic local fallback if desired. A compact checkpoint and free VRAM are important on the 4 GB GPU. Generation and memory use on this laptop remain unverified. [Stable Diffusion CLI and backends](https://github.com/leejet/stable-diffusion.cpp) |
| FFmpeg | Local four-second MP4 pan/zoom preview from a selected still. This is a camera effect. Use FFmpeg on PATH or a workspace executable in `.manny/tools/ffmpeg/`. [FFmpeg downloads](https://ffmpeg.org/download.html) |

The automatic image route prefers configured Cloudflare, then an enabled and configured local fallback when cloud is unconfigured and no references were selected, then a manual import. Cloud rate limits pause the existing queue. Google Flow and other video generators are manual handoffs in this release. Hugging Face offers small router credits with a separate billing path, and Manny Studio leaves that router unconfigured. [Hugging Face billing](https://huggingface.co/docs/inference-providers/pricing)

### Apollo 11 verification

The built-in image generation tool supplied the verification image. Manny Studio imported it into the first storyboard shot and used FFmpeg for the local clip. The sample uses this generation brief.

> Use case: historical-scene. Asset type: landscape storyboard keyframe for Manny Studio, Apollo 11 sample, shot 1. Primary request: A wide shot of the Apollo 11 mission control center, showing the screens and consoles. Scene: period-appropriate 1969 Houston Mission Control, rows of pale consoles, small screens, large wall displays, controllers at work. Style: restrained cinematic historical reconstruction and visually legible storyboard composition. Frame: wide interior establishing shot, 16:9 intent. Avoid modern flat panels, overlay captions, and watermarks.

## Narration, editing and export

Under **Audio and edit**, select English or Hindi and use the storyboard narration or enter dialogue one line at a time as `Speaker | spoken line`. Each project keeps its speaker profiles across workflows. Regenerating speech uses the current profile and creates a new WAV. When a Hindi workflow starts with English storyboard narration, the app uses local Ollama for a draft translation. Paste Hindi text directly to use your own translation.

Select a completed visual for each scene, or use the default selection of the newest completed clip, then still. Scene previews and exports use the selected horizontal, vertical, or square format and short-edge resolution. FFmpeg extends short clips with their last frame, gives stills a gentle camera move, and supports fades and straight cuts. An export reuses completed scene renders when their inputs and settings match. Media is versioned so the original images, clips, and exports stay available.

Use the original synthesized ambient bed and signal cue, or import a licensed WAV, MP3, or Ogg track with provenance. The built-in synthesized music and cue are dedicated to the public domain under CC0. The final mix keeps music and effects below narration. Exports contain selectable subtitles based on measured utterance lengths and also offer an SRT download. The app serves WebVTT for dashboard playback.

eSpeak NG and FFmpeg can be supplied on PATH on either platform. The Windows workspace can use eSpeak NG under `.manny/tools/espeak/` and FFmpeg under `.manny/tools/ffmpeg/`. [eSpeak NG releases](https://github.com/espeak-ng/espeak-ng/releases) · [FFmpeg downloads](https://ffmpeg.org/download.html)

The Apollo 11 sample uses its original generated mission-control shot and NASA archive stills AS11-40-5874, S69-39601, and S69-39815. The speech tracks are newly synthesized sample readings. [NASA image library](https://www.nasa.gov/wp-content/uploads/static/history/alsj/a11/images11.html) · [NASA media guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/)

## Create an autonomous production

Enter a topic, production type, duration from 15 seconds to three hours, language, aspect ratio, and visual style. **Create Production** runs the agent team, then queues visuals and narration independently after storyboard approval. Long projects split into chapters using the selected target length of 60 to 300 seconds. The next chapter can be planned while earlier shots wait for quota or imports. The final MP4 assembles all chapter scenes in order. Technical review checks the streams and captions and samples decoding for exports over ten minutes.

**Cinematic AI video clips** queues generated clips or requests an import. **AI stills with camera motion** uses configured Cloudflare Workers Free or the enabled local Stable Diffusion adapter, with a manual import when neither is available. **Illustrated story cards** is an explicit local mode for new productions. FFmpeg motion renders have their own labels. When footage is shorter than the narration, FFmpeg holds the last frame.

Pause and cancel stop dispatching new work after the current task. Resume continues the same run. Retry requeues failed prerequisites and preserves completed artifacts. The dashboard shows required imports or review decisions when automation cannot proceed. Queue state, job dependencies, and selected asset versions are stored in SQLite. Work interrupted during execution becomes eligible to retry when its lease expires. Repeat submissions using the same request key reuse the production.

### Phase 7 provider and voice setup

- In Admin, use a Gemini key from an unbilled Free project. For Cloudflare Workers AI, use a Workers Free account and a scoped token with Workers AI access and Billing Read. The connection controls check model access or account eligibility. Provider-reported remaining quota may be unavailable.
- The optional BigModel adapter accepts an eligible BigModel API key and submits to CogVideoX-Flash only when the official price table identifies it as free. Its async jobs resume polling after restart. An ambiguous submission is held for review to avoid a duplicate. Google Flow remains an in-product workflow with manual clip import into Manny Studio. [BigModel pricing](https://docs.bigmodel.cn/cn/guide/start/pricing) · [Flow Tools](https://support.google.com/flow/answer/17104535)
- Auto speech selects Piper when its optional package and language voice are installed and falls back to eSpeak. Install `piper-tts==1.9.0` in the workspace virtual environment and place each ONNX voice and its matching JSON beneath `.manny/tools/piper/en/` or `.manny/tools/piper/hi/`. The workspace defaults use Ryan for English and Priyamvada for Hindi. Piper uses one timbre per language with project speaker pacing. Check each model card for its license and permitted use. [Ryan card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/ryan/medium/MODEL_CARD) · [Priyamvada card](https://huggingface.co/rhasspy/piper-voices/blob/main/hi/hi_IN/priyamvada/medium/MODEL_CARD)

### Launch and activate providers

- On Windows, double-click **Start Manny Studio.bat** or **Stop Manny Studio.bat**. On macOS, after creating the virtual environment, run `chmod +x ./*.command` once if Finder does not recognize the launchers as executable, then double-click either `.command` file. Stop waits for the current task. The shortcuts assume the existing workspace virtual environment.
- **Gemini text.** Open AI Studio, create a key for a dedicated, unbilled Free project, and save it in Admin. India is listed as supported. Model and project limits appear in AI Studio. Google's terms restrict the API to professional or business development and require paid services when offering an API client to users in the EEA, Switzerland, or the UK. Check the Free tier data-use terms before sending project content. [Get a key](https://aistudio.google.com/apikey) · [Regions](https://aistudio.google.com/docs/available-regions) · [Rate limits](https://aistudio.google.com/docs/rate-limits) · [Terms](https://aistudio.google.com/docs/terms)
- **Cloudflare images.** Copy the account ID from Workers & Pages. Save a scoped token with Workers AI Read, Workers AI Edit, and Billing Read for a dedicated Workers Free account. The 10,000-Neuron daily allocation resets at 00:00 UTC and FLUX.2 klein 4B draws from it. The model weights use Apache 2.0. Hosted requests and generated outputs also follow Cloudflare's service terms and the license and usage terms linked from its model catalog. [Create a token](https://dash.cloudflare.com/profile/api-tokens) · [Pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) · [Hosted model and terms](https://developers.cloudflare.com/workers-ai/models/flux-2-klein-4b/) · [Open model license](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B)
- **BigModel video.** Save a key from an eligible unfunded account on the BigModel domestic platform. Manny Studio checks the public CogVideoX-Flash price before every new submission. Account access and concurrency limits apply. The free feature is licensed for personal, noncommercial research and learning. Keep provider marks intact and retain the original generated clips. [Create a key](https://bigmodel.cn/usercenter/proj-mgmt/apikeys) · [Registration](https://docs.bigmodel.cn/cn/faq/registration-login) · [Pricing](https://docs.bigmodel.cn/cn/guide/start/pricing) · [Terms](https://docs.bigmodel.cn/cn/terms/user-agreement)
- The dashboard’s **Pending actions** lists agent handoffs, required reviews and asset imports. For Google Flow clips, copy the shot prompt, generate inside Flow, download, and import into the pending shot. Flow's integrated Tools can be reused inside Flow with eligible plans and their credit rules. [Official Flow Tools](https://support.google.com/flow/answer/17104535)
