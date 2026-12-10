"""Shared repository path resolution and local dependency bootstrap."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
SCRIPTS_DIR = ROOT / "scripts"
ASSETS_DIR = ROOT / "assets"
REMOTION_DIR = ROOT / "remotion"
THREEJS_DIR = ROOT / "threejs"
HYPERFRAMES_DIR = ROOT / "hyperframes"
CACHE_DIR = ROOT / "assets-cache"
STATE_DIR = ROOT / "state"
OUTPUT_DIR = ROOT / "output"
SECRETS_DIR = ROOT / "secrets"
VOICES_DIR = ROOT / "voices"
DEPS_DIR = ROOT / ".deps"
ENV_FILE = ROOT / ".env"


def ensure_repo_paths():
    """Ensure the repository root and optional local .deps directory are on sys.path."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if DEPS_DIR.is_dir() and str(DEPS_DIR) not in sys.path:
        sys.path.insert(0, str(DEPS_DIR))
