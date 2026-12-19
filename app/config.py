"""Paths, limits, and process settings."""

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FFMPEG = Path("/opt/homebrew/bin/ffmpeg")

MAX_DOWNLOAD_BYTES = 800 * 1024 * 1024
MANIFEST_TTL_SECONDS = 30 * 60
DATA_TTL_SECONDS = 30 * 60
PLAYLIST_CAP = 20
BATCH_CAP = 25
BATCH_VIDEO_HEIGHT = 720
MAX_HEIGHTS = 4
PREVIEW_MAX_BYTES = 12 * 1024 * 1024
INSPECT_CONCURRENCY = 3
INSPECT_TIMEOUT_SECONDS = 150
GALLERY_INSPECT_TIMEOUT_SECONDS = 60
GALLERY_DOWNLOAD_TIMEOUT_SECONDS = 300
DOWNLOAD_TIMEOUT_SECONDS = 600
PREVIEW_TIMEOUT_SECONDS = 15
JOB_WORKERS = 2
RATE_LIMIT_REQUESTS = 60
RATE_LIMIT_WINDOW_SECONDS = 60
PIL_MAX_PIXELS = 40_000_000


def data_dir() -> Path:
    raw = os.environ.get("DATA_DIR")
    path = Path(raw).expanduser() if raw else PROJECT_ROOT / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cookies_path() -> Path | None:
    raw = os.environ.get("COOKIES_FILE")
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.is_file():
        return path
    return None


def ffmpeg_path() -> Path | None:
    raw = os.environ.get("FFMPEG_PATH")
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        return None
    if DEFAULT_FFMPEG.is_file() and os.access(DEFAULT_FFMPEG, os.X_OK):
        return DEFAULT_FFMPEG
    found = shutil.which("ffmpeg")
    if found:
        return Path(found)
    return None


def static_dir() -> Path:
    return PROJECT_ROOT / "static"
