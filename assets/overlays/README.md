# Local motion overlays

Create either folder when you have a clip you can use in your published videos.
Portrait 1080×1920 assets work best. The renderer ignores overlay audio.

- **`alpha/`** accepts WebM (VP8/VP9 with alpha) and MOV (such as ProRes 4444).
  To use one, set `"overlay_asset": "your-overlay.webm"` on a visual beat in
  a Spark payload. Only files directly inside this folder are eligible. A
  rendered Remotion graphic takes precedence on the same beat.
- **`screen/`** accepts black-background MP4 files. The renderer picks one
  clip per topic at 30% screen opacity and displays it over timed still-image
  beats, including FLUX images. Empty folders skip this effect.

These folders work with Remotion disabled. Keep licenses and credits for
third-party clips, and include any required attribution when publishing.
