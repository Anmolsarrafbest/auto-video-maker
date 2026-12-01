# Auto Video Maker repository guide

## 1. The idea

Auto Video Maker turns a short, sourced story into a vertical video that can be reviewed locally and published to YouTube Shorts or Instagram Reels. A story can come from the curated topic library, a Gemini discovery request, or a structured idea supplied by Spark. The editorial scope covers subjects such as science, history, nature, art, and everyday engineering, with politics and religion excluded from discovery.

The language model supplies the script and visual direction. The local pipeline synthesizes the voice, finds or reads cached media, produces the motion graphics, and encodes the final video. The project is designed to run on a CPU. Optional services have their own quotas and access requirements.

## 2. How a draft moves through the project

```mermaid
flowchart TD
    A["Curated topic library"] --> D["Validate and prepare topic"]
    B["Gemini discovery request"] --> D
    C["Spark JSON idea"] --> D
    D --> E["Select archive, stock, or generated graphics"]
    D --> F["Synthesize narration and measure timing"]
    E --> G["Render shots and transitions"]
    F --> G
    F --> H["Generate timed captions and mix audio"]
    G --> I["FFmpeg encodes vertical MP4"]
    H --> I
    I --> J["Save preview, metadata, and review files"]
    J --> K["Review draft"]
    K --> L["Optional YouTube or Instagram publish command"]
```

1. **Topic and script.** `src/pipeline/shorts.py` reads a curated topic from `data/topics.json` or asks Gemini for a structured idea. For discovery it sends a target duration, editorial rules, trend titles when available, and titles to avoid repeating. The response includes the title, narration, labels, source URL, visual beats, an icon query, and event details where applicable. Discovery rejects banned generic openings, normalizes minor beat query/callout formatting drift before validation, supports `--hq-script` (`gemini-4-hydrogen` with fallback to `gemini-3.1-flash-lite`) and `--loop` (seamless ending without the outro follow card), and `src/pipeline/spark_job.py` validates a supplied JSON idea and passes it to the same renderer.
2. **Visual selection.** Curated topics can point to reviewed photos and clips. When a discovered story identifies a documented event and year, the search tries event-specific archival media before stock. It prefers relevant clips close to 9:16 and can use landscape clips, stills, or a graphic where available. Pixabay query results are cached for 24 hours (`assets-cache/pixabay_search_cache/`), Pexels is disabled unless `ENABLE_PEXELS=true`, and a single batched Gemini Flash Lite call scores top candidates across all beats for visual relevance. Stock used to illustrate a historical event can carry an on-screen illustration label.
3. **Narration and timing.** Piper or optional Kokoro produces local speech. Captions and visual beats share word-level timings from Faster-whisper or the estimator. The requested duration is a target. A short script can produce a shorter MP4 so the music outro stays brief.
4. **Frames and sound.** Pillow and optional Manim build visuals. Faster-whisper can align words against the audio. The caption module writes ASS subtitles, and FFmpeg burns them into the frames. FFmpeg also mixes narration, music, and sound effects before encoding an H.264 video with stereo AAC.
5. **Draft and review.** Generation saves the MP4, preview, captions, and publishing metadata under a timestamped run folder. Gemini runs also save the actual request and accepted response for inspection. The review queue supports approval and publishing as separate steps. The platform APIs are reached only by publishing flows.

## 3. File structure

```text
Auto video maker/
  src/
    core/
      paths.py                Shared repo-root and data/cache/state path resolver
      local_secrets.py        Local configuration reader and writer (.env)
      rate_limiter.py         API rate limiting, backoff, and Gemini fallback
      notify.py               Zero-cost ntfy.sh, Discord, and Telegram run notifications
    pipeline/
      shorts.py               Main CLI and shared draft pipeline
      spark_job.py            Spark JSON entry point
      storyboard.py           Shot plans and approved clip catalogue
      production.py           Narrators, palettes, delivery and music choices
      research.py             Research and topic briefing CLI
      pilot.py                Earlier cloud publishing pilot
    media/
      render.py               CPU narration, frame rendering and final encoding
      visuals.py              Search, rank and cache shot-specific media
      archives.py             Reviewed photo cache
      footage.py              Reviewed clip cache and decoder
      hindi_captions.py       Shared timed captions and ASS export
      audio_master.py         Music, effects and audio mastering
      local_voices.py         Kokoro and Windows speech helpers
      manim_diagrams.py       Optional science animations
      remotion_overlays.py    Optional transparent Remotion graphics bridge
    publishing/
      youtube.py              YouTube OAuth and upload
      instagram_publish.py    Instagram account setup and Reel publishing
      queue_publish.py        Review queue, approvals and release controls
    analytics/
      analytics_store.py      Private SQLite storage for receipts & metrics
      analytics_sync.py       YouTube & Instagram stats synchronization CLI
      analytics_engine.py     Editorial category & retention guidance builder
  data/
    topics.json               Curated topic library
    pilot-progress.json       Cloud pilot progress records
    spark-example.json        Example Spark payload
  scripts/
    run-shorts.bat            Interactive Windows launcher for local discovery runs
    setup-publisher.ps1       Windows Task Scheduler setup
    windows-voice.ps1         Windows speech synthesis helper
  assets/
    overlays/                 Optional pre-rendered alpha/screen motion overlays
  remotion/                   Optional Remotion TypeScript project for motion overlays
  tests/
    test_analytics_engine.py  Offline unit tests for analytics guidance & prompt injection
    test_analytics_sync.py    Offline unit tests for YouTube/Instagram insights sync
    test_automation.py        Offline unit tests for discovery, full-bleed visuals, and batch publishing
    test_flux_motion.py       Offline unit tests for FLUX generation & Ken Burns motion
    test_narration_and_sources.py  Offline unit tests for TTS, audio mastering, and sourcing
    test_remotion_overlays.py Offline unit tests for transparent Remotion & FFmpeg overlays
    test_timed_beats.py       Offline unit tests for timed beats and rendering
  .github/workflows/
    ci.yml                    Automated unit test workflow
    discover-shorts.yml       On-demand discovery and publishing workflow
    spark-render.yml          On-demand hosted Spark workflow
    shorts-pilot.yml          Scheduled or manual cloud pilot workflow
  state/
    published_history.json    Tracked chronological log of published Shorts
  requirements.txt            Python dependencies
  README.md                   Setup and operational commands
  PROJECT_GUIDE.md            Architecture and file reference
  .env.example                Template for environment variables
  .gitignore                  Local file exclusions
```

### What each file does

| File | Responsibility |
| --- | --- |
| `src/core/paths.py` | Defines shared repository-root constants (`ROOT`, `DATA_DIR`, `SCRIPTS_DIR`, `ASSETS_DIR`, `REMOTION_DIR`, `CACHE_DIR`, `STATE_DIR`, `OUTPUT_DIR`, `SECRETS_DIR`, `VOICES_DIR`) and bootstraps optional `.deps/` imports. |
| `src/core/local_secrets.py` | Reads configuration from the process environment or the ignored `.env` file and writes local values during setup. |
| `src/core/rate_limiter.py` | Enforces per-provider request rate limits, retries HTTP 429/5xx responses with backoff, and falls back from `gemini-4-hydrogen` to `gemini-3.1-flash-lite` on quota/rate-limit/timeout errors. |
| `src/core/notify.py` | Reads run summaries and dispatches optional run notifications via ntfy.sh, Discord, and Telegram. |
| `src/pipeline/shorts.py` | Owns the main CLI (`python -m src.pipeline.shorts`) for setup, generation, daily runs, batch discovery/publishing (`publish-both`), and upload. Selects topics, calls Gemini (`--hq-script`, `--loop`), normalizes discovery beat fields, checks the structured response, and writes descriptions, tags, and draft metadata. |
| `src/pipeline/spark_job.py` | Validates the Spark request identifier, duration, script, citations, and shot fields. Supports validation and local draft mode, plus hosted publication modes when configured. |
| `src/pipeline/storyboard.py` | Maps topics to layouts and shot instructions. Holds reviewed clip URLs and credits. Exports a human-readable shot and timing brief to `flow-prompt.txt`. |
| `src/pipeline/production.py` | Selects palettes, voices, delivery styles, and music arrangements. Holds narration attribution and discovery layout choices. |
| `src/pipeline/research.py` | Searches NASA media, builds YouTube research watchlists, and exports a topic brief. |
| `src/pipeline/pilot.py` | Implements the earlier cloud pilot with a fixed topic plan and Git upload checkpoints (`data/pilot-progress.json`). |
| `src/media/render.py` | Makes the narration timeline, draws frames at the target resolution (full-bleed 9:16 video/photos and inset diagrams), composites overlays, and applies Ken Burns camera moves and transitions. Feeds frames and audio to FFmpeg and writes a preview image. |
| `src/media/visuals.py` | Searches Wikimedia Commons, NASA archives, Library of Congress, Internet Archive, Coverr, Pixabay (with a 24h search cache), and optional Pexels (`ENABLE_PEXELS=true`). Ranks subject-anchored candidates, runs a batched Gemini Flash Lite visual relevance gate across beats, enforces reuse caps, caches assets by beat ID, and handles optional FLUX / Pollinations fallbacks. |
| `src/media/archives.py` | Downloads and retrieves explicitly reviewed archival photos for curated topics. |
| `src/media/footage.py` | Downloads curated clips and uses FFmpeg to decode footage into frames sized for the compositor. |
| `src/media/hindi_captions.py` | Provides shared caption timing and ASS styling for the renderer (supporting both English and Hindi captions with Faster-whisper or estimated fallback). |
| `src/media/audio_master.py` | Selects local tracks and effects, can render MIDI arrangements with FluidSynth, and uses FFmpeg to duck music under speech and master the mix. |
| `src/media/local_voices.py` | Downloads and loads optional Kokoro models through ONNX Runtime on CPU and calls `scripts/windows-voice.ps1` for supported Windows voices. |
| `src/media/manim_diagrams.py` | Provides prewritten science scenes and reusable CPU Cairo templates for timelines, numerical comparisons, and processes. |
| `src/media/remotion_overlays.py` | Invokes the optional local Node/Remotion CLI in `remotion/` to cache transparent kinetic graphics (`StatCard`, `ComparisonChart`, `HookTitle`). |
| `src/publishing/youtube.py` | Handles Google OAuth credentials, resumable uploads, title hashtag formatting, and local upload receipts. |
| `src/publishing/instagram_publish.py` | Connects a professional Instagram account via Meta Graph API v27.0, builds the Reel caption, uploads the video, and tracks container and publication state. |
| `src/publishing/queue_publish.py` | Prepares review drafts, refreshes them, runs QA/editorial gates, publishes eligible drafts, and records metrics. |
| `src/analytics/analytics_store.py` | Manages the private SQLite database (`state/performance.db`) for video metadata, publishing receipts, dated metrics, and hosted quota state. |
| `src/analytics/analytics_sync.py` | Collects YouTube Analytics / Data API and Instagram Insights metrics into `state/performance.db`. |
| `src/analytics/analytics_engine.py` | Aggregates comparable observations into category/hashtag exploration vs. exploitation guidance and mid-video retention notes. |
| `data/topics.json` | Stores curated identifiers, titles, narration, source URLs, visual labels, categories, and optional archival image references. |
| `data/pilot-progress.json` | Records cloud pilot topic upload checkpoints. |
| `data/spark-example.json` | Shows the expected JSON format for an externally generated idea. |
| `scripts/run-shorts.bat` | Interactive Windows batch launcher for local discovery drafts and publishing. |
| `scripts/setup-publisher.ps1` | Registers local Windows scheduled publishing tasks using the selected workflow and options. |
| `scripts/windows-voice.ps1` | Synthesizes speech using installed Windows voices for the Python renderer. |
| `requirements.txt` and `.gitignore` | List shared Python dependencies and exclude credentials, downloaded models/media, local state, and rendered outputs from Git. |
| `tests/` | Runs offline mocked unit tests across discovery, visual sourcing, rendering, captions, Remotion overlays, analytics sync, and publishing gates. |
| `.github/workflows/` | Automated CI (`ci.yml`), on-demand discovery/publishing (`discover-shorts.yml`), Spark intake (`spark-render.yml`), and pilot (`shorts-pilot.yml`). |

### Local files created during setup or a run

| Path | Purpose |
| --- | --- |
| `.env` and `secrets/` | Local configuration and credentials for APIs and publishing. |
| `voices/` and `voiceovers/` | Downloaded speech models and any local recorded lines. |
| `assets-cache/` | Downloaded photos, clips, shot manifests, 24h Pixabay query cache (`pixabay_search_cache/`), SVGs, audio assets, SoundFont, and caption model assets. |
| `state/` | Worker locks, temporary renders, and persistent local workflow records. |
| `.deps/` or `.venv/` | Local Python dependency installations where applicable. |
| `output/output_<date>_<time>_<microseconds>_IST/` | One run folder, with a subfolder per draft. Existing drafts can also live directly under `output/`. |

A draft folder typically includes `short.mp4`, `preview.png`, `captions.ass`, `metadata.json`, `flow-prompt.txt`, and `research-prompt.txt`. `metadata.json` stores the title, description, tags, target and actual duration, narration timing, source links, and review and synthetic-media flags. Gemini discovery adds `gemini-discovery.json` to each draft and `gemini-requests.json` to the run folder. API credentials are passed separately from the logged request body.

## 4. Technologies by pipeline stage

| Stage | Technology |
| --- | --- |
| Orchestration and data | Python, JSON, Requests, FileLock, and zoneinfo/tzdata for timestamps. |
| Ideas and writing | Gemini API (`gemini-3.1-flash-lite` default, optional `gemini-4-hydrogen` via `--hq-script`) with a JSON response schema and `src/core/rate_limiter.py` backoff/fallback, optional Ollama shot planning, curated JSON, and Spark-supplied JSON. Google Trends titles can inform online discovery. |
| Media sources | Wikimedia Commons Action API, NASA Image and Video Library, Pixabay API (24h cached), and optional Pexels API (`ENABLE_PEXELS=true`), filtered in one batched Gemini Flash Lite relevance pass. Iconify provides SVG icons. Pollinations is optional and gated by its configured model and catalog pricing. |
| Narration | Piper TTS, optional Kokoro ONNX with the CPU execution provider, Windows speech through PowerShell, and recorded WAV support. |
| Rendering and animation | Pillow for compositing and procedural drawings, NumPy for audio sample work, resvg-py for SVG rasterization, and optional Manim with Cairo for selected diagrams. |
| Captions | Faster-whisper on CPU, ASS subtitle files, and FFmpeg libass for rendering captions. |
| Music and sound effects | Local audio assets, Mido for MIDI, FluidSynth and a SoundFont for synthesized tracks, and FFmpeg filters for mixing, ducking, and loudness. |
| Final video | FFmpeg via imageio-ffmpeg or a configured binary. Output uses 1080×1920 H.264, stereo AAC, and 30 or 60 FPS. |
| Publishing | YouTube Data API with Google OAuth and resumable upload, and Meta Graph API with a Facebook Page token for Instagram Reels. |
| Execution | Local Windows PowerShell and Task Scheduler or configured GitHub Actions workflows. |

## 5. Timed visual beats

Discovery and modern Spark payloads supply ordered beats with a `beat_id`, an `anchor_text` copied from the narration, a `visual_type`, a focused `search_query`, and an optional `callout_stat`. Targets of 30–45 seconds require five to eight beats. Old Spark payloads and cached three-shot plans still work, and curated topics keep their dedicated scenes.

The renderer matches each anchor in narration order and limits each segment to 4.5 seconds. It can use footage, a photo with a camera move, an animated callout, or a reframed earlier photo. With no icon or usable photo, the renderer can still animate typography and change the card layout. Existing topic-specific Manim scenes are available where applicable. The resolved segment times and rendering choices appear in `metadata.json`.

The active subtitle word uses a contrasting accent for its measured speech interval. Timed cuts can use quiet local whooshes, pops, or an available shutter effect, with space between cues. The actual transition sound timestamps are stored in the draft's audio metadata. Landscape media sits in a rounded frame with a soft shadow over the blurred background, and a thin progress bar tracks the video along the top edge.

A diagram beat can supply a `diagram` object with a `template` of `timeline`,
`comparison`, or `process` and two to four labeled items. It can also specify
a title. A comparison uses numeric `value` fields and an optional shared
`unit`. Manim renders these inserts with Cairo on CPU when installed. Older
diagram beats can use the existing scene or media and animated cards as fallbacks.

Before review, the app records FFmpeg's measured export duration and integrated
loudness under `qa` in `metadata.json`. It flags visual segments longer than
5 seconds, runtime deviations over 25%, and audio outside −16 to −12 LUFS.
The reviewer can inspect the warnings alongside the draft.

## 6. Useful entry points

```powershell
# Interactive local discovery launcher (Windows)
.\scripts\run-shorts.bat

# Generate one offline draft from the curated library
python -m src.pipeline.shorts generate --topic wright-first-flight --seconds 18 --offline

# Generate one Gemini discovery draft for local review (or add --hq-script / --loop)
python -m src.pipeline.shorts generate --discover --count 1

# Run the offline unit test suite
python -m unittest discover -s tests -v

# Validate a Spark payload
python -m src.pipeline.spark_job --mode validate --input data/spark-example.json

# Inspect the local review queue
python -m src.publishing.queue_publish status
```

See [README.md](README.md) for voice and asset setup, API configuration, and publishing commands.
