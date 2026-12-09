# Auto Video Maker

## CPU video, captions, and audio setup

### Optional Kokoro narration

Kokoro synthesizes English narration locally on CPU. Install the optional
engine and cache the model once:

```powershell
python -m pip install "kokoro-onnx>=0.4.7,<1"
python -m src.pipeline.shorts setup-kokoro
$env:SHORTS_KOKORO_VOICE = 'af_heart'
python -m src.pipeline.shorts generate --topic moon-distance --seconds 15 --offline
```

Set `SHORTS_KOKORO_VOICE=af_heart` in `.env` to match the narrator used in the
owl Short. Use `auto` if you want rotating voices again. An unset value uses
Piper for standard local jobs and Kokoro for managed Three.js jobs. Explicit
regional voice settings still take precedence. Narration and captions use the
same script and timing plan.

The renderer exports 1080×1920 H.264 with stereo AAC (192 kbps target). Set these
in the ignored project `.env`:

```dotenv
USE_LOCAL_GPU=false
SHORTS_FPS=30
```

Use `SHORTS_FPS=60` for smoother motion if the CPU has enough time to render.
Three.js follows the same frame rate as the final export. The CPU default is 30 FPS.
The GPU flag is reserved for a future backend. All current rendering, narration,
and transcription run on CPU. Install the Python dependencies and cache the
multilingual Whisper tiny model once:

```powershell
python -m pip install -r requirements.txt
python -m src.pipeline.shorts setup-voice
python -m src.pipeline.shorts setup-captions
python -m src.pipeline.shorts generate --topic venus-spin --seconds 12 --offline
```

`setup-captions` makes the initial download. Subsequent renders use the local
model in CPU INT8 mode and retain the verified script text. When the model is
unavailable, captions use estimated word timings from the narration. FFmpeg
burns in the captions via libass. Each draft also includes its editable
`captions.ass` file. A custom `SHORTS_FFMPEG` binary must include libass and
libx264.

### Local music and sound effects

- Put CC0 or royalty-free MP3/WAV tracks you have permission to publish in
  `assets-cache/music/<soundtrack>/`, using the soundtrack names in
  `src/pipeline/production.py` such as `ambient synth` and `felt piano`. Keep license and
  attribution records for the tracks you use.
- If the music cache is empty, the renderer generates a MIDI arrangement with
  a drum groove, syncopated bass, and subtle stereo echo, then
  plays it through FluidSynth and `assets-cache/soundfont.sf2`. The
  [GeneralUser GS SoundFont](https://github.com/mrbumpy409/GeneralUser-GS) is a
  free option. Install [FluidSynth](https://github.com/FluidSynth/fluidsynth/releases)
  on your PATH, set `FLUIDSYNTH_EXE`, or extract its Windows release into
  `assets-cache/fluidsynth/`. PyFluidSynth can also use an installed native
  library. If the SoundFont or runtime is unavailable, narration still renders.
- Put CC0 `whoosh.wav`, `pop.wav`, and `chime.wav` in `assets-cache/sfx/`.
  The [Starter Sound Kit](https://alfredmakes.com/guides/starter-sound-kit/) has
  all three. The renderer levels them and cues them at the opening, reveal,
  and end card. FFmpeg ducks
  the music under the narration and normalizes the mix to a −14 LUFS target.

### Optional visual sources

Cached catalogue media takes priority. To use another asset, search, review
its relevance and license, then run the same command with `--use ID`:

```powershell
python -m src.media.visuals venus-spin "Venus atmosphere" --provider nasa
python -m src.media.visuals venus-spin "Venus atmosphere" --provider nasa --use REVIEWED_ID
python -m src.media.visuals venus-spin "Venus atmosphere" --auto
```

NASA, Wikimedia Commons, and Internet Archive require no key. Pixabay uses
`PIXABAY_API_KEY`. To opt into Pexels, set `ENABLE_PEXELS=true` and supply
`PEXELS_API_KEY`. Coverr is optional with `COVERR_API_KEY` and a local
50-request-per-hour limit. Confirm Coverr's applicable attribution and use
terms before publishing its footage.
Search responses are cached on the runner or local machine for 24 hours.
Selected assets are cached with their credits for offline rendering.
With `--auto`, the tool filters for relevance, prioritizes video, and prefers
9:16 footage among suitable clips. Pass `--provider` to restrict the search.

Gemini discovery and Spark build a visual mix across timed beats. For plans
with at least three beats, the resolver makes room for relevant footage,
photos, FLUX illustrations, and local B-roll when available. Each beat still
gets one main visual. A beat's optional `fallback_video_query` gives a broader
video search. Diagrams and animated cards cover beats without suitable media.
They put the results and credits in
`assets-cache/visuals/<topic_id>.json`. A matching Iconify SVG can appear on
fallback cards. Pass `--no-auto-visuals` to use cached assets only. Standard
topic generation stays offline with `--offline`. To render an existing Spark
idea offline, use `python -m src.pipeline.spark_job --mode draft --offline --input data/spark-example.json`.
An explicit `python -m src.pipeline.shorts generate --discover --offline` still calls Gemini for
the script and skips trends and visual searches.

For optional FLUX studio illustrations, use a Cloudflare Workers Free
account and a token scoped to Workers AI on that account. Set
`CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` in your ignored `.env`
or add them as GitHub Actions repository secrets. Discovery and Spark
can use FLUX when a beat requests `3d_render` or has no suitable footage.
Generated images are cached by prompt in `assets-cache/cf_3d/` on the
machine or runner. The resolver budgets at most four requests per Short
and the local quota file caps requests at 24 per UTC day. Cloudflare
enforces the shared 10,000-neuron free allocation across runners.
Missing credentials and request failures fall back to the other media
sources. Rendered illustrations are credited and disclosed in the
upload metadata.

To preview Remotion graphics locally, install Node and run
`npm ci --prefix remotion` once. Then generate a local draft with
`python -m src.pipeline.shorts generate --topic venus-spin --seconds 12 --offline --enable-remotion`.
For a discovery draft use `python -m src.pipeline.shorts generate --discover --count 1 --enable-remotion`.

### Local Three.js explanation scenes

Install the locked Node dependencies and cache Playwright Chromium once.

```powershell
npm ci --prefix threejs
npm exec --prefix threejs -- playwright install chromium
python -m src.pipeline.shorts --threejs-qa
```

QA writes one portrait frame per template to `qa_frames/`. Run
`python -m src.pipeline.shorts threejs-qa --landscape` for the 1920×1080 layout.
Run `python -m src.pipeline.shorts threejs-qa --quality` to review all five templates and nine dynamic effects.
Three.js uses full-resolution multisample antialiasing where Chromium supports it, ACES filmic tone mapping,
and a high-quality 4:4:4 scene cache. Hybrid exports use 1080×1920 H.264 with Rec.709 color.
CPU renders take longer at this setting.

The managed Director workflow validates a measured 45–60 second runtime and locks Kokoro word timings
before sourcing and directing shots. It writes temporary scene adapters and clips beneath
`tmp_runs/<run_id>/scenes`. Scene adapters use a validated recipe with fixed `init` and `renderAt`
entry points. Chromium sends the render frames directly to FFmpeg without saving a PNG sequence.

```powershell
python -m src.pipeline.shorts discover-batch --platform draft --seconds 52 --threejs-mode ephemeral
python -m src.pipeline.shorts threejs-pilot --managed
python -m src.pipeline.shorts publish-run --retry-run-id <run_id>
```

Managed dual-platform runs keep their workspace until YouTube confirms a processed, public upload and
Instagram returns the Reel's permalink and timestamp. When both are verified, the job preserves a bounded
metadata file and five JPEG review frames under `output/verified/<run_id>`. Draft and single-platform
workspaces stay on disk. Hosted discovery uses `ephemeral` mode when `ENABLE_THREEJS=true` and saves retained
workspaces as private release assets when the private performance store is configured.

The Director uses `GEMINI_FREE_API_KEY` for supported free model pools with local SQLite usage ceilings.
Discovery uses three requests for a draft that passes on the first try. Flash-Lite picks a topic,
the pipeline fetches at least 120 words of article text, Gemini 3 Flash Preview writes the narration
with Flash-Lite available as fallback, and Flash-Lite plans visuals from the finished narration.
A 50–52 second draft targets 110–120 spoken words and accepts 105–125. The writer gets one revision for
word count, style or evidence violations. An unresolved issue leaves the draft in `pending_approval`.
Discovery requires approval for unchecked claims, and flags always block unattended publication.
The storyboard uses 9–11 beats with up to 14 words per planned beat at this duration. After narration alignment,
long beats get one timing-aware storyboard retry if the retry is still available and the cuts can fit.
The renderer can split or reframe longer beats to keep individual shots at or below 6.5 seconds.
Source rejection can trigger one more topic-picker request. These logical request counts exclude HTTP
retries, discarded pitches, analytics, visual selection and Three.js generation.
The versioned prompts live in `prompts/`. Discovery records `prompt_version` in the draft and the analytics database.
Gemini 4 Hydrogen is preferred for custom Three.js modules. Three.js captures at up to 30 FPS
with a 15-minute capture timeout per attempt. The final export uses the configured Shorts frame rate.
An offline managed pilot requires no API calls and exercises the four routes with reviewed local assets.
For experimental Lyria RealTime, install `google-genai` separately and set `ENABLE_LYRIA_REALTIME=true` only
on a project with suitable free access. Local music remains the fallback. Windows hardware encoding and
ANGLE D3D11 are opt-in through `USE_LOCAL_GPU=true`.
To render the draft-only pilot, cache the two reviewed sequences once, then run the pilot.

```powershell
python -m src.pipeline.shorts setup-footage --topic jupiter-spin
python -m src.pipeline.shorts setup-footage --topic mars-sunset
python -m src.pipeline.shorts threejs-pilot
```

Use `python -m src.pipeline.shorts generate --discover --count 1 --threejs` for a new Gemini draft,
or add `--threejs` to an existing Spark draft invocation. Set `ENABLE_THREEJS=true` in the
local `.env` to opt in across supported runs. Leave `THREEJS_GL_BACKEND=swiftshader` for CPU rendering.
The optional Windows `d3d11` backend only changes Chromium's graphics backend. Narration,
captions, and encoding continue using CPU tools. Three.js scenes are rendered and cached
locally alongside the footage, with stock or diagram fallbacks if Chromium is unavailable.
Scheduled publishing stays on its existing configuration.

Three.js beat fields are optional. A beat with `visual_mode: "threejs"` requires a template,
registered subject, one effect, a cue phrase spoken within the beat, and labels. For example:

```json
{"template":"orbital_mechanism","subject":"sun","effect":"eruption_arc","cue_word":"the Sun erupts","props":{"title":"A solar eruption","labels":["Plasma loop","Sun"]}}
```

This object goes in `threejs_spec`. Keep `anchor_text`, `visual_type`, and `search_query` on the beat
for timing and fallback sourcing. Set `camera_punch: true` inside the spec for an optional dolly accent.
If footage substitutes for an unavailable capability, pass `desired_threejs_subject` or
`desired_threejs_effect` on the beat. The finished draft records the visual that actually ran.

```powershell
python -m src.pipeline.shorts threejs-qa --cme
python -m src.analytics.analytics_sync --comments
python -m src.analytics.threejs_backlog
python -m src.analytics.threejs_backlog --review subject:magnetosphere --boost 2 --mentions 3
```

Comment collection is opt-in, with one page from up to five recent posts per platform per run.
Viewer text is kept in the private performance database for up to 30 days of collection time and stays
out of public history, render metadata, and Gemini requests. Use `--clear-comments` on the backlog command
to clear the samples. The report displays native views, retention, and verbatim comment samples beside
the editorial score. Only local gaps and explicitly reviewed inputs contribute to the score.

GitHub Actions can enable Three.js with the repository variable `ENABLE_THREEJS=true`. Discovery and Spark
use 25-minute jobs, SwiftShader, and full-size output with bloom. Public Actions caches contain locked
dependencies, the browser and static bundles. Scene MP4s that contain unreleased material are cached locally.
Hosted discovery comment collection also uses `THREEJS_SYNC_COMMENTS=true` and the existing private
performance-state repository.
The editor can request up to two transparent graphics, using a rolling stat,
a two-bar comparison, or an opening title. Remotion stays off unless the CLI
flag is present or `ENABLE_REMOTION=true` is set in `.env`. GitHub discovery
uses a repository **Actions variable** named `ENABLE_REMOTION` and installs
Node dependencies only when enabled. The final video and audio still run
through the CPU renderer.

See [local overlay assets](assets/overlays/README.md) for pre-made alpha clips
and optional screen-blended effects.

Video durations are targets. Synthesized narration defaults to natural speed.
Set `NARRATION_SPEED` in `.env` or as a GitHub Actions variable to tune it.
The measured narration determines the export length, with two seconds reserved
for the follow card in regular mode. The target, actual duration, and
narration end time are recorded in `metadata.json`. Successful Gemini discovery drafts
also include `gemini-discovery.json` with the topic picker, narration and storyboard
requests and responses, along with any accepted revisions. The file contains no API key.

Each generation run creates one `output/output_YYYY-MM-DD_HH-MM-SS_microseconds_IST/`
folder. A batch puts all its draft folders under that timestamp. Publishing
commands still accept the individual draft folder name for older and newer drafts.
Gemini batches also include `gemini-requests.json` with the request bodies sent
for each draft, including retries. API keys are kept out of that file.
Failed slots are recorded with a short traceback in the batch summary. The console keeps the full traceback,
and `NTFY_TOPIC` enables failure and pending-approval alerts through ntfy.

For a documented event, discovery looks for event-specific archival media first.
If the archive search comes up short, it can use relevant stock footage and labels
that footage as illustrative on screen.

Pollinations is optional. Leave `POLLINATIONS_API_KEY` and
`POLLINATIONS_ZERO_COST_MODEL` blank for the keyless media pipeline. If you
configure them, generation runs only when the live catalog confirms that the
chosen image model has zero rates. This also applies to the manual
`--pollinations-fallback` and `--provider pollinations --use generate`
options. Generated images are credited and flagged as synthetic in metadata.

## How the Shorts pipeline works

To discover a new Short with Gemini across general history, science, arts,
sports, and other subjects, run
`python -m src.pipeline.shorts generate --discover --seconds 15`. This uses the configured
Gemini key and recent trend titles from India and the US, avoids previous
titles, and writes a dialogue script and timed Flow prompt. The local
renderer uses Kokoro or Piper and animated graphics. Review the draft and
check the cited article before publishing. Add `--offline` to skip Trends
and ask for an evergreen idea. Discovery still calls Gemini and returns a
proposed source for editorial review.

Use `--seconds 30` through `--seconds 45` to request a longer single discovery
draft with five to eight visual beats. The resolved segments in `metadata.json`
share word timings with the captions and last at most 4.5 seconds each.

For five discovery drafts, run `python -m src.pipeline.shorts generate --discover --count 5`.
The app chooses five distinct lengths from 15 to 25 seconds before requesting
the scripts and includes earlier batch titles in its duplicate check.
Gemini acts as the scriptwriter and excludes politics and religion.

To generate five new drafts and publish them publicly to the connected
YouTube channel and Instagram Creator account in one local run:

```powershell
python -m src.pipeline.shorts generate --discover --count 5 --publish-both
```

Leave off `--publish-both` to review drafts first. Publish or resume exact
drafts later with `python -m src.pipeline.shorts publish-both JOB_FOLDER [JOB_FOLDER ...]`.
Use `--platform youtube` or `--platform instagram` to retry only one
destination. If Meta returns code 190, reconnect with a fresh Page token.
The Instagram caption uses up to five distinct hashtags, including a relevant
matched Google trend when present and topic-specific tags. Google Trends
matches are signals from search, and the app does not measure Instagram
hashtag popularity.

### Spark JSON intake on GitHub

The `spark-render.yml` workflow accepts one idea per GitHub Actions dispatch.
After the workflow is on `main`, callers send an authenticated
`POST /repos/Anmolsarrafbest/auto-video-maker/actions/workflows/spark-render.yml/dispatches`
to `api.github.com`. Use `{"ref":"main","inputs":{"idea_json":"<serialized idea>"}}`.
See [data/spark-example.json](data/spark-example.json) for the inner JSON. The endpoint
requires a repository-scoped fine-grained token with **Actions: write**.
Keep that token in the caller's credential store.

Use `source` for a direct citation supporting the narration, from an institution
or publication appropriate to the subject. A modern payload uses a `beats` array
with consecutive integer `beat_id` values, 2–5 word `anchor_text` phrases copied
from the narration in order, a `visual_type` of `archival`, `stock_video`,
`diagram`, or `callout_card`, a 2–4 word `search_query`, and optional
`callout_stat`. The array needs five to eight beats for 30–45 second targets.
An optional `icon_query` takes one or two words. The existing three-shot payload
in `data/spark-example.json` remains valid. Optional `media_url` and `media_relevance`
can identify an exact Commons photo or clip for the archive beat.

For a Manim insert, set `visual_type` to `diagram` and supply a `diagram`
object. Set its `template` to `timeline`, `comparison`, or `process`, and
provide two to four `items` with short `label` strings. You can add a `title`.
For `comparison`, give every item a nonnegative numeric `value` and use an
optional shared `unit`. Manim is optional and renders these scenes with Cairo.
Drafts include a pre-review report under `qa` in `metadata.json` with measured
runtime, integrated loudness, and any threshold warnings.
GitHub Actions can use the optional repository secrets `PEXELS_API_KEY` and
`PIXABAY_API_KEY`. Keyless sources work with empty secrets.

Set the repository Actions variable `SPARK_RENDER_ENABLED=true` after checking
your included compute and configuring a hard spending stop. The default run creates a private
GitHub Actions draft artifact with one-day retention. To enable publishing, set
`SPARK_PUBLISH_MODE` to `youtube`, `instagram`, or `both`. Configure
`SPARK_YOUTUBE_CHANNEL_ID` and/or `SPARK_INSTAGRAM_ACCOUNT_ID` plus
`SPARK_INSTAGRAM_USERNAME` as Actions variables, and set the corresponding
`YOUTUBE_TOKEN_JSON` or `INSTAGRAM_PAGE_ACCESS_TOKEN` as Actions secrets.
The cloud runner uses CPU-only Kokoro. Without cached music or a SoundFont,
the render uses narration audio. Credentials stay in Actions secrets.

### Before making the repository public

- Copy `.env.example` to a local `.env` for development. Store live API keys,
  credentials and tokens in Actions secrets for hosted runs.
- Review Git history, Actions logs, artifacts, and release attachments before
  switching visibility. Rotate any credential that has previously been shared.
  [GitHub's visibility checklist](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility)
- Public Spark runs default to draft mode even if `SPARK_PUBLISH_MODE` is set.
  Public publishing requires `SPARK_PUBLIC_PUBLISH_ENABLED=true`.
  Public preview artifacts require `SPARK_SAVE_PUBLIC_ARTIFACTS=true`.
  Use Actions secrets for account identifiers if you prefer to mask them in logs.
- The earlier scheduled YouTube pilot requires `SHORTS_PILOT_ENABLED=true`
  and a configured `PILOT_YOUTUBE_CHANNEL_ID`. Leave the pilot disabled for
  a public source release unless you intend to resume its fixed upload plan.

```powershell
python -m src.pipeline.spark_job --mode validate --input data/spark-example.json
$request = @{ ref = 'main'; inputs = @{ idea_json = (Get-Content .\data\spark-example.json -Raw) } } |
    ConvertTo-Json -Depth 4 -Compress
$request | gh api --method POST repos/Anmolsarrafbest/auto-video-maker/actions/workflows/spark-render.yml/dispatches --input -
```

Give each idea a unique `request_id` and reuse the same ID for any retry. Before
publishing, the worker reserves the ID with a repository tag to prevent duplicate
uploads. If publication fails after a reservation, check both platforms before
any manual retry. The intake validates the category and citation URL format.
Verify the scientific claim and asset context before enabling public
publishing. Google documents Spark custom external apps as MCP connections
with regional and write-confirmation requirements.
[Spark custom app requirements](https://support.google.com/gemini/answer/17209137?hl=en)
[GitHub workflow dispatch API](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)

```mermaid
flowchart TD
    A["Choose a topic from the sourced catalogue or Google Trends"] --> B["Load verified facts and cached, credited archive media"]
    R["Optional research with NASA and YouTube search"] -.-> B
    B --> C{"Gemini episode planner enabled?"}
    C -->|Yes| D["One Gemini request returns narration, shot direction, archive cut, motion and sound choices"]
    C -->|No or unavailable| E["Use catalogue narration and the built-in storyboard"]
    D --> F["Synthesize narration and measure speech timing"]
    E --> F
    F --> G["Piper or Windows speech plus original music and timed sound effects"]
    F --> H["Pillow composites supersampled graphics and archival media"]
    M["Manim draws supported diagrams on CPU when installed"] --> H
    G --> I["FFmpeg combines audio and visuals into a vertical MP4"]
    H --> I
    W["Whisper CPU INT8 aligns words and libass burns captions"] --> I
    I --> J["Local draft with preview, captions, metadata, research prompt and Flow prompt"]
    J --> K["Review the result and approve it for queue publishing"]
    K --> L["YouTube Data API uploads or schedules the Short"]
    J -.-> N["Optional manual use of the shot prompt in Google Flow"]
```

Generate vertical science Shorts with an episode-specific duration and shot plan. Use `--seconds` to override the default (10, 12, 15, 18, 20, or 25), provided the script fits. Draft generation works without a Gemini key or a YouTube account. Uploading uses the free YouTube Data API after you connect your channel.

Quiz Shorts ask a question, say “Think about it,” then wait 1.5 seconds. Science-history stories, myth checks, and visual demonstrations use different timing. Archive, laboratory, observatory, and ocean treatments use different palettes and custom illustrations. The app selects one of three local Piper voices and composes an instrumental score for each episode. The exported Flow prompt and upload metadata record the selected treatment and narration credit.

## Run locally on Windows

From this folder in PowerShell, using Python 3.11 or newer on 64-bit Windows:

```powershell
python -m pip install --target .deps -r requirements.txt
python -m src.pipeline.shorts setup-voice
python -m src.pipeline.shorts generate --topic venus-spin --seconds 12 --offline
```

The first two commands download open-source dependencies and three English Piper voice models, including Scottish and U.S. English narrators. The Python package supplies FFmpeg. `setup-voice` saves each pinned model card, and video descriptions credit the voice used.

Topics can use `en-IN` with the installed Windows English (India) voice Microsoft Heera. Hindi production is paused. The recorded-narration and Devanagari caption support is retained for later.

Run `python -m src.pipeline.shorts setup-footage` to cache the reviewed lunar and Mars assets. The Moon episode uses a credited NASA SVS turntable followed by an original 3D-projected diagram. The Mars episode opens with an edited camera sequence from Curiosity, followed by an original explanation. The storyboard export includes shot timing, framing, narration timing, and factual constraints for Flow. The renderer can run offline after asset setup.

### Free research before rendering

```powershell
python -m src.pipeline.research brief mars-sunset
python -m src.pipeline.research nasa "Mars sunset" --limit 5
python -m src.pipeline.research youtube "Mars blue sunset" --region IN --days 90
python -m src.pipeline.shorts generate --offline --topic mars-sunset
```

The brief estimates pacing from the script. NASA search lists candidate archive pages without a key. Review each asset's credit and terms before adding it to the renderer's footage catalogue. YouTube search uses the existing Google sign-in or an optional `YOUTUBE_API_KEY` and displays public titles, dates, and view counts without downloading creator footage. The results are short-duration matches and can include regular videos. US and India can be queried separately. No paid research service is required.

History topics can use an archival photograph from a catalogue entry in `data/topics.json`. The entry records the real image, its archive page, its credit, and its caption. Download the verified files once, then the renderer can use the cache offline:

```powershell
python -m src.pipeline.shorts setup-assets --topic katherine-johnson --topic wright-first-flight
```

Run `python -m src.pipeline.shorts setup-assets` to try all the listed archives. If a source is unavailable, the video uses its original diagram and leaves the image credit out. When footage is available, the opening photo is identified on screen, followed by the original explanatory animation. Check usage terms before adding a new archive entry.

Open the printed `short.mp4` path. The same folder contains `preview.png`, `metadata.json`, and `flow-prompt.txt`. The Flow prompt is optional and can be pasted into Google Flow manually.

```powershell
python -m src.pipeline.shorts generate --seconds 15 --region IN
python -m src.pipeline.shorts daily --count 2 --seconds 12 --region IN
```

`generate` tries Google Trends and renders one draft. `daily` creates dated slots in India time by default. Re-running it on the same date reuses the existing slots. The worker only picks exact matches from its sourced science, space, and ocean topic library. Without an eligible match, it picks an unused evergreen topic. Add fresh entries to [data/topics.json](data/topics.json) when the library runs out. Each entry needs a unique ID, factual source, two short narration beats, two labels, and one of the existing scene names. Political and religious topics should stay outside the library.

## Optional Gemini drafts

Use this only if you have a separate Gemini API key from a project on the free tier with billing disabled. Your Jio Google AI Pro chat and Flow access work independently of the API.

Set `GEMINI_FREE_API_KEY` in your shell or save it in the ignored project `.env` file:

```powershell
python -c "from getpass import getpass; from src.core.local_secrets import store_secret; store_secret('GEMINI_FREE_API_KEY', getpass('Gemini API key: ').strip())"
```

Then run:

```powershell
python -m src.pipeline.shorts generate --topic saturn-rings --seconds 15 --gemini
```

Gemini rewrites the narration using the sourced fact supplied by the app. Review the result before upload. Daily jobs use the curated scripts and need no Gemini key. [Gemini API pricing](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite)

## Connect YouTube and test a private upload

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable **YouTube Data API v3**. This uses an API project for authentication, with no Cloud Run deployment, VM, paid model, or billing setup needed for this app.
2. Configure the OAuth consent screen. For external Testing, add the Google account that owns the channel as a test user. Create a **Desktop app** OAuth client and download its JSON.
3. Run `python -m src.pipeline.shorts connect-youtube --client "C:\path\to\downloaded-client.json"` with the actual downloaded file path, and sign in to the intended channel. You can also save the file as `secrets/youtube-client.json` and omit `--client`. Copy the channel ID shown in the terminal. Tokens stay in `secrets/`.
4. Review the draft and its metadata, including the audience and synthetic content settings. Use the printed output folder name in the example below.

```powershell
python -m src.pipeline.shorts upload 'venus-spin-REPLACE_WITH_ACTUAL_SUFFIX' --visibility private
```

For a Gemini draft, add `--reviewed` after checking its facts and narration. Uploads default to private. If an upload is interrupted, rerun with the same job, visibility, and metadata. The app saves the resumable session and then the YouTube video ID. If a session expires, check YouTube Studio before clearing the local record. A private test job stays associated with that upload. You can change its visibility directly in Studio.

External OAuth consent screens in Testing issue refresh tokens that usually expire in seven days. For recurring use, switch the app to In production as appropriate for your account and Google’s OAuth requirements, then reconnect. See [Google OAuth refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration).

## Run on a schedule

Each upload includes a question headline, a short explanation, a source link, and topic-specific tags and hashtags. For every new draft, the app checks Google Trends in the U.S. and India, plus the selected region if different. It adds a trend to the description only when it matches a vetted alias for that topic. The standard hashtags are used when there are no matches, a feed is unavailable, or you pass `--offline`. Review or edit the draft's `metadata.json` before starting its upload.

After connecting the channel, register the daily Windows task from PowerShell. The first example uses private visibility. After verifying a private upload in YouTube Studio, run the second command to switch the schedule to public:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-publisher.ps1 -At 18:30 -Count 1 -Seconds 15
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-publisher.ps1 -At 18:30 -Count 1 -Seconds 15 -Visibility public
```

The second registration replaces the first schedule. The PC needs to be on with your Windows user signed in. Use `-Count 2` to upload two videos in the same daily run. Use `-WhatIf` to preview the schedule, or disable **Auto Video Maker - YouTube Shorts** in Task Scheduler to pause future runs. If you already ran today's slots privately, the public schedule applies to new slots. You can change a private video's visibility directly in YouTube Studio.

To run the daily publisher manually:

```powershell
python -m src.pipeline.shorts daily --count 1 --seconds 12 --upload public --channel-id 'UC_REPLACE_WITH_YOUR_CHANNEL_ID'
```

Use `--count 2` for two slots per run. Keep `--upload private` for continued private testing or omit `--upload` for local drafts. Review the applicable defaults in each draft’s `metadata.json`. The standard renderer produces stylized illustrations for a general audience.

If an upload fails, rerun the task on the same day, or resume an older job explicitly with `upload`.

The project is local. Credentials, generated videos, voice files, and upload records are ignored by Git. Keep those files on the same machine so daily counts, the used-topic history, and upload resumption survive restarts.

## No-bill publishing queue

Run the queue on your Windows PC. It uses local Piper narration, audio, illustrations, and FFmpeg. GitHub stores the code. The hosted pilot is paused. To resume its remaining topics locally, prepare them for review:

```powershell
python -m src.publishing.queue_publish prepare --topic rainbow-split --topic moon-distance --topic mars-sunset
python -m src.publishing.queue_publish status
```

Use `python -m src.publishing.queue_publish prepare --count 4` to prepare a mixed batch of unused topics. Preview each MP4 in `output/` and confirm its factual claim, source, and visuals. Approve individual drafts after checking them. Editing the video or metadata clears the effective approval until you approve again.

For a pending discovery draft, run `python -m src.publishing.queue_publish approve <job-or-run-id>` after review.
For a managed upload, resume with `python -m src.pipeline.shorts publish-run --retry-run-id <run-id>`.

To update older unpublished drafts after installing the voice set, run `python -m src.publishing.queue_publish refresh`. Older media and any prior approvals are saved in `state/previous-renders/`. Review the new version as its own draft. At review time, check that the explanation or demonstration teaches something distinct. A change of voice, music, or colors alone is not an editorial reason to publish.

```powershell
python -m src.publishing.queue_publish approve queue-katherine-johnson
python -m src.publishing.queue_publish publish --count 1 --visibility public --channel-id 'YOUR_CONNECTED_CHANNEL_ID'
```

For daily uploads from the approved queue, use the Windows scheduler installer with `-Queue`. The PC needs to be on and signed in. The scheduler skips drafts that still need review.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-publisher.ps1 -Queue -At 18:30 -Count 1 -Visibility public
```

Start with at most one approved public Short a day. Skip days when a draft needs more work. After 10–15 releases, compare their viewer retention and decide which topics and formats merit more episodes. Keep this on your PC while the budget is zero. Archive credits, sensible pacing, and editorial review reduce risk, but there is no guaranteed strike-free cadence. [YouTube spam policy](https://support.google.com/youtube/answer/2801973)

Record YouTube Studio metrics at the same age after upload so you can compare formats in `status`. Use your actual numbers:

```powershell
python -m src.publishing.queue_publish metrics queue-katherine-johnson --age-hours 48 --stayed 55 --average 81 --engaged 120
```

### Performance feedback

Run `python -m src.analytics.analytics_sync` to collect metrics for up to 60 days of tracked
posts. The SQLite database lives in ignored `state/performance.db`. It stores
video metadata, platform receipts, dated observations, and sync attempts.
Failed requests leave earlier observations intact. YouTube observations expire
after 30 days unless collected again from the API.

1. Enable **YouTube Analytics API** in the Google Cloud project used for
   YouTube OAuth. Run `python -m src.pipeline.shorts connect-youtube` and consent to the
   additional read-only analytics scope. Replace the GitHub Actions secret
   `YOUTUBE_TOKEN_JSON` with the updated local value. Existing tokens still
   support uploads and basic statistics. Instagram reports require
   `instagram_manage_insights`.
2. For persistent Actions state, initialize a **separate private repository**.
   Create a release tagged `performance-state` there, for example with
   `gh release create performance-state --repo OWNER/PRIVATE-REPO --title "Performance state" --notes "Private workflow storage"`.
   In the video maker repository, set the Actions variable
   `PERFORMANCE_STATE_REPOSITORY` to `OWNER/PRIVATE-REPO` and the Actions secret
   `PERFORMANCE_STATE_TOKEN` to a fine-grained token restricted to that private
   repository with **Contents: Read and write**. The workflow validates the
   repository's visibility, uploads a replacement SQLite backup, then removes
   older backups. Without these settings, Actions uses temporary runner state.
3. For a partial upload, retry the original draft with
   `python -m src.pipeline.shorts publish-both JOB_FOLDER --qa-gate`. On GitHub Actions, use
   the original run's ID in `retry_run_id` while its `discovered-shorts`
   artifact is available and private state is configured. Confirm any pending
   upload with a missing original receipt in the platform dashboard before
   attempting it again.

YouTube Day 2 and Day 7 use report dates in Pacific time and allow for
reporting lag. Instagram checkpoints use the observed age after publication.
Discovery compares within platform, checkpoint, and 15-second runtime bands.
A category needs at least three comparable posts to qualify for a
recommendation. Gemini receives category guidance, sample sizes, and editing
briefs. Owner-only metrics and retention curves stay in SQLite.

### Editorial review and hosted audio

Discovery and Spark drafts with unresolved claim evidence or media rights
are saved for review. Automatic verification expects a spoken core claim
quoted in a passage on an approved primary-source page. Paraphrased claims
and citations outside the approved source list can be reviewed manually.
Check the evidence and every visual's usage terms, then approve the existing
draft before retrying it.

```powershell
python -m src.publishing.queue_publish approve JOB_FOLDER
python -m src.pipeline.shorts publish-both JOB_FOLDER --qa-gate
```

The discovery workflow installs FluidSynth and the verified FluidR3 GM
SoundFont, builds the repository's checksum-checked SFX pack, and renders
original MIDI backing music when no local track is supplied. Run summaries
include the music mode and count of effects actually mixed. The discovery
workflow saves quota counters with private SQLite state when configured and
uses a runner cache otherwise. Cache eviction can reset runner-cache counters.
The SoundFont package ships its license at
`/usr/share/doc/fluid-soundfont-gm/copyright`.

For strict zero GitHub runner spend, keep the cloud workflow disabled. If you later want to run hosted Actions, first check [GitHub Billing](https://github.com/settings/billing). GitHub blocks overages when the account has no valid payment method. If you use a payment method, verify an Actions budget with **Stop usage when budget limit is reached** before enabling hosted runs. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) · [GitHub budget settings](https://docs.github.com/en/billing/how-tos/set-up-budgets)

## Five-Short cloud pilot

The private GitHub repository's **Five-Short cloud pilot** workflow tests the uploader on a hosted Linux runner. It is specific to the Skill_issue channel and uses the repository Actions secret `YOUTUBE_TOKEN_JSON`. The Git history contains only pilot topic IDs, dates, and public video IDs. Keep the secret out of source control.

When enabled, the pilot can run on demand or around 6:37 p.m. India time, uploads at most two public Shorts per India calendar day, and disables itself after five. See `data/pilot-progress.json` for completed uploads. A reservation with no video ID stops further uploads until the channel owner checks YouTube Studio and reconciles the record. This protects against a second upload after a runner interruption. Finish the outstanding topics through either the local queue or the hosted pilot, since they use separate upload records.

## Prepare Instagram Reels

The local publisher uses **Instagram API with Facebook Login** so it can send local MP4 files directly. Create an Instagram profile, switch it to a **professional Creator** account, and link it to a free Facebook Page you manage. Create a Meta developer app with the Instagram API with Facebook Login publishing use case. Use a Page access token for the linked Page and the numeric Instagram professional account ID returned by `instagram_business_account`. Follow Meta’s current steps and permission requirements for the app mode you use. [Meta setup](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login/get-started) · [Meta Reels publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing)

```powershell
python -m src.publishing.instagram_publish preview queue-katherine-johnson
python -m src.publishing.instagram_publish connect --account-id YOUR_NUMERIC_ID --username YOUR_PROFILE_NAME
python -m src.publishing.instagram_publish approve queue-katherine-johnson
python -m src.publishing.instagram_publish publish-next
```

Enter the Page token at the hidden prompt. It is saved as `INSTAGRAM_PAGE_ACCESS_TOKEN` in the ignored project `.env` file. The Instagram account ID and username are stored in `secrets/instagram.json`. YouTube OAuth sign-in saves the channel and credentials as `YOUTUBE_TOKEN_JSON` in `.env`. Review the video in the local queue first, then approve it explicitly for Instagram. `publish-next` can publish one approved Reel per India calendar day. It publishes immediately when Meta finishes processing. Start with one manual test, then use Windows Task Scheduler to run `python.exe` with `-m src.publishing.instagram_publish publish-next` and the project root folder for **Start in**. The PC must be on and signed in. If an earlier publish has an uncertain outcome, reconcile it on the Instagram profile before changing the local receipt.

From the repo, register the Instagram task with:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup-publisher.ps1 -Instagram -At 19:15
```

Use the YouTube `-Queue` task to publish the same reviewed drafts on both
platforms. Register separate start times because both commands share a local
publishing lock. The non-queue YouTube task can generate its own draft and
publish directly. Add `-Offline` to that task to skip trend lookup during
generation. Uploads still require the internet. Add `-WhatIf` to preview
either registration.
# Optional Manim science diagrams

Install Manim Community to use CPU-rendered diagrams for supported Shorts.
The main renderer adds the diagram at the narration reveal and keeps the existing
captions, music, sound cues, and end card.

```powershell
python -m pip install manim==0.22.1
python -m src.pipeline.shorts generate --topic rainbow-split --offline
```

The job's `metadata.json` records the diagram renderer and a suggested
`pinned_comment` for manual posting. It does not post the comment.
Manim also animates Mercury's solar day, lunar eclipses, Saturn's rings,
and the forces in a white dwarf. The white dwarf scene is available for the
catalogue's Hindi draft when Hindi production resumes. These topics use
their built-in illustrations when Manim is absent.
