"""yt-dlp (library) and gallery-dl (subprocess) adapters."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.version import __version__ as YTDLP_VERSION

from app.config import (
    DOWNLOAD_TIMEOUT_SECONDS,
    GALLERY_DOWNLOAD_TIMEOUT_SECONDS,
    GALLERY_INSPECT_TIMEOUT_SECONDS,
    MAX_DOWNLOAD_BYTES,
    MAX_HEIGHTS,
    PLAYLIST_CAP,
    cookies_path,
    ffmpeg_path,
)

# gallery-dl is intentionally not imported. Request handlers shell out to
# ``python -m gallery_dl`` so its config and module state stay out of the app.

IMAGE_EXTENSIONS = frozenset(
    {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff", "avif", "heic", "heif", "jxl", "ico"}
)
VIDEO_EXTENSIONS = frozenset(
    {"mp4", "webm", "mkv", "mov", "avi", "m4v", "flv", "wmv", "mpeg", "mpg", "3gp", "ts", "m3u8"}
)
AUDIO_EXTENSIONS = frozenset({"mp3", "m4a", "wav", "ogg", "opus", "flac", "aac", "wma", "oga", "aiff"})

COOKIES_HINT = (
    "This post looks private, or the site refused an anonymous request. "
    "Set COOKIES_FILE to a Netscape cookies file from a logged-in browser and retry."
)

_TITLE_KEYS = ("title", "album", "caption")
_AUTHOR_KEYS = (
    "author",
    "username",
    "uploader",
    "nickname",
    "account",
    "screen_name",
    "creator",
    "channel",
    "owner",
    "user",
)
_PRIVATE_MARKERS = (
    "login",
    "log in",
    "sign in",
    "cookie",
    "private",
    "unauthorized",
    "authentication",
    "members only",
    "members-only",
)
_SKIP_SUFFIXES = {".part", ".ytdl", ".json", ".temp", ".tmp"}
_version_lock = threading.Lock()
_version_cache: dict[str, object] = {"at": 0.0, "payload": None}


class EngineError(RuntimeError):
    """A media site or downloader failed in a way the operator can act on."""


class GalleryFile:
    def __init__(self, url: str, meta: dict, kind: str, ordinal: int | None) -> None:
        self.url = url
        self.meta = meta
        self.kind = kind
        self.ordinal = ordinal


class GalleryDump:
    def __init__(
        self,
        files: list[GalleryFile],
        errors: list[str],
        title: str | None,
        author: str | None,
    ) -> None:
        self.files = files
        self.errors = errors
        self.error = errors[0] if errors else None
        self.title = title
        self.author = author


@dataclass(slots=True)
class YtImage:
    url: str
    ext: str
    width: int | None
    height: int | None
    ordinal: int | None
    label: str


@dataclass(slots=True)
class YtClip:
    media_kind: str
    ext: str
    label: str
    heights: list[int]
    thumbnail: str | None
    audio: bool
    ordinal: int | None
    duration: float | None


@dataclass(slots=True)
class YtParsed:
    title: str | None
    author: str | None
    duration: float | None
    thumbnail: str | None
    images: list[YtImage]
    clips: list[YtClip]
    truncated: bool
    playlist: bool


def explain_failure(text: str) -> str:
    cleaned = " ".join((text or "").split())
    lowered = cleaned.lower()
    if any(marker in lowered for marker in _PRIVATE_MARKERS):
        return COOKIES_HINT
    if "max_filesize" in lowered or "larger than max" in lowered or "file is larger" in lowered:
        return "This file is larger than the 800 MB limit."
    if "timed out" in lowered or "timeout" in lowered or "took too long" in lowered:
        return "The site took too long to respond."
    if not cleaned:
        return "The download failed."
    if len(cleaned) > 400:
        return cleaned[:400] + "…"
    return cleaned


def parse_gallery_dump(payload: object) -> GalleryDump:
    """Parse a gallery-dl ``-J`` JSON array into files, errors, title, and author."""
    messages = _coerce_messages(payload)
    files: list[GalleryFile] = []
    errors: list[str] = []
    title: str | None = None
    author: str | None = None
    ordinal = 0
    for message in messages:
        if not isinstance(message, (list, tuple)) or not message:
            continue
        code = message[0]
        meta = _meta_dict(message)
        if code == 2:
            title, author = _remember(meta, title, author)
            continue
        if code == -1:
            errors.append(_error_text(message[1] if len(message) > 1 else None))
            continue
        if code not in {3, 6} or len(message) < 2 or not isinstance(message[1], str):
            title, author = _remember(meta, title, author)
            continue
        title, author = _remember(meta, title, author)
        kind = _kind_from_extension(message[1], meta)
        if code == 3:
            ordinal += 1
            files.append(GalleryFile(message[1], meta, kind or "image", ordinal))
            continue
        if kind is not None:
            files.append(GalleryFile(message[1], meta, kind, None))
    return GalleryDump(files, errors, title, author)


def list_playlist_urls(url: str, *, cap: int) -> tuple[list[str], bool]:
    """Return up to ``cap`` entry URLs from a playlist, plus whether it was longer."""
    options = _ytdlp_options(collection=True)
    options["extract_flat"] = "in_playlist"
    options["skip_download"] = True
    options["playlistend"] = max(1, int(cap) + 1)
    options["ignoreerrors"] = True
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            if info is None:
                raise EngineError("No playlist found at that URL")
            sanitized = ydl.sanitize_info(info)
    except EngineError:
        raise
    except Exception as exc:
        raise EngineError(explain_failure(str(exc))) from exc
    if not isinstance(sanitized, dict):
        raise EngineError("No playlist found at that URL")
    entries = sanitized.get("entries")
    dict_entries = [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
    reported = sanitized.get("playlist_count")
    if not isinstance(reported, int):
        reported = sanitized.get("n_entries")
    urls: list[str] = []
    for entry in dict_entries:
        found = _playlist_entry_url(entry)
        if found:
            urls.append(found)
        if len(urls) > cap:
            break
    truncated = len(urls) > cap or (isinstance(reported, int) and reported > cap) or len(dict_entries) > cap
    return urls[:cap], truncated


def extract_ytdlp(url: str, *, collection: bool) -> dict:
    options = _ytdlp_options(collection=collection)
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
            if info is None:
                raise EngineError("No media found at that URL")
            sanitized = ydl.sanitize_info(info)
    except EngineError:
        raise
    except Exception as exc:
        raise EngineError(explain_failure(str(exc))) from exc
    if not isinstance(sanitized, dict):
        raise EngineError("No media found at that URL")
    return sanitized


def read_ytdlp(info: dict) -> YtParsed:
    entries = info.get("entries")
    dict_entries = [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []
    playlist = info.get("_type") in {"playlist", "multi_video"} or len(dict_entries) > 1
    reported = info.get("playlist_count")
    if not isinstance(reported, int):
        reported = info.get("n_entries")
    truncated = (isinstance(reported, int) and reported > PLAYLIST_CAP) or len(dict_entries) > PLAYLIST_CAP
    chosen = dict_entries[:PLAYLIST_CAP] if playlist else [info]
    images: list[YtImage] = []
    clips: list[YtClip] = []
    for position, entry in enumerate(chosen, start=1):
        if entry.get("_type") in {"playlist", "multi_video"}:
            continue
        kind = _classify_entry(entry)
        label = _clip_label(entry, position, kind)
        ordinal = _playlist_ordinal(entry, position) if playlist else None
        if kind == "image":
            images.append(
                YtImage(
                    url=_image_url(entry) or "",
                    ext=_entry_ext(entry) or "jpg",
                    width=_pos_int(entry.get("width")),
                    height=_pos_int(entry.get("height")),
                    ordinal=ordinal,
                    label=label,
                )
            )
            continue
        formats = _formats(entry)
        clips.append(
            YtClip(
                media_kind=kind,
                ext=_entry_ext(entry) or ("m4a" if kind == "audio" else "mp4"),
                label=label,
                heights=real_heights(formats),
                thumbnail=_thumbnail(entry),
                audio=kind == "audio" or _has_audio(entry, formats),
                ordinal=ordinal,
                duration=_duration(entry.get("duration")),
            )
        )
    return YtParsed(
        title=_text(info.get("title") or info.get("fulltitle") or info.get("playlist_title"), 300),
        author=_first_text(info, ("uploader", "channel", "creator", "artist", "uploader_id"), 200),
        duration=None if playlist else _duration(info.get("duration")),
        thumbnail=_thumbnail(info),
        images=images,
        clips=clips,
        truncated=truncated,
        playlist=playlist,
    )


def dump_gallery(url: str) -> GalleryDump:
    command = [sys.executable, "-m", "gallery_dl", "--ignore-config", "-q", "-J"]
    _append_cookies(command)
    command.append(url)
    code, stdout, stderr = _run(command, GALLERY_INSPECT_TIMEOUT_SECONDS, cwd=tempfile.gettempdir())
    if not stdout.strip():
        raise EngineError(explain_failure(stderr or f"gallery-dl failed ({code})"))
    try:
        payload = _load_json_array(stdout)
    except ValueError as exc:
        raise EngineError(explain_failure(stderr or str(exc))) from exc
    dump = parse_gallery_dump(payload)
    if not dump.files and not dump.errors and stderr.strip():
        dump.errors.append(stderr.strip().splitlines()[-1])
        dump.error = dump.errors[0]
    if code != 0 and not dump.files:
        raise EngineError(explain_failure(dump.error or stderr or "gallery-dl failed"))
    return dump


def download_gallery(url: str, dest: Path, *, range_spec: str | None) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "gallery_dl",
        "--ignore-config",
        "-q",
        "-D",
        str(dest),
        "--no-mtime",
    ]
    if range_spec:
        command.extend(["--range", range_spec])
    _append_cookies(command)
    command.append(url)
    code, _stdout, stderr = _run(command, GALLERY_DOWNLOAD_TIMEOUT_SECONDS, cwd=str(dest))
    files = collect_files(dest)
    if not files:
        raise EngineError(explain_failure(stderr or f"gallery-dl failed ({code})"))
    _enforce_size(files)
    return files


def download_ytdlp(
    url: str,
    dest: Path,
    *,
    collection: bool,
    playlist_item: int | None,
    format_spec: str,
    audio_mp3: bool,
    on_progress: Callable[[float], None] | None,
    playlist_items: str | None = None,
) -> list[Path]:
    if audio_mp3 and ffmpeg_path() is None:
        raise EngineError("ffmpeg is not available, so the audio cannot be converted to MP3.")
    dest.mkdir(parents=True, exist_ok=True)
    options = _ytdlp_options(
        collection=collection or playlist_item is not None or bool(playlist_items)
    )
    options.pop("skip_download", None)
    options["format"] = format_spec
    options["outtmpl"] = str(dest / "%(id)s.%(ext)s")
    options["paths"] = {"home": str(dest), "temp": str(dest)}
    options["max_filesize"] = MAX_DOWNLOAD_BYTES
    options["writethumbnail"] = False
    options["writeinfojson"] = False
    options["writesubtitles"] = False
    options["keepvideo"] = False
    if playlist_items:
        options["noplaylist"] = False
        options["playlist_items"] = playlist_items
        options.pop("playlistend", None)
    elif playlist_item is not None:
        options["noplaylist"] = False
        options["playlist_items"] = str(playlist_item)
        options.pop("playlistend", None)
    if audio_mp3:
        options["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    started = time.monotonic()

    def hook(data: dict) -> None:
        if time.monotonic() - started > DOWNLOAD_TIMEOUT_SECONDS:
            raise EngineError("The download took too long and was stopped.")
        if on_progress is None or not isinstance(data, dict):
            return
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            done = data.get("downloaded_bytes") or 0
            if isinstance(total, (int, float)) and total > 0 and isinstance(done, (int, float)):
                on_progress(min(0.99, float(done) / float(total)))
        elif status == "finished":
            on_progress(0.99)

    options["progress_hooks"] = [hook]
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])
    except EngineError:
        raise
    except Exception as exc:
        text = str(exc)
        if "took too long" in text:
            raise EngineError("The download took too long and was stopped.") from exc
        raise EngineError(explain_failure(text)) from exc
    files = collect_files(dest)
    if not files:
        raise EngineError(
            "The download finished without a file. It may be larger than the 800 MB limit, "
            "or the site refused the request."
        )
    _enforce_size(files)
    return files


def video_format(height: int | None) -> str:
    if ffmpeg_path() is None:
        if height is None:
            return "best"
        return f"best[height<={int(height)}]/best"
    if height is None:
        return "bestvideo+bestaudio/best"
    chosen = int(height)
    return (
        f"bestvideo[height={chosen}]+bestaudio/"
        f"bestvideo[height<={chosen}]+bestaudio/"
        f"best[height<={chosen}]/best"
    )


def audio_format() -> str:
    return "bestaudio/best"


def real_heights(formats: list[dict]) -> list[int]:
    found: set[int] = set()
    for fmt in formats:
        if _is_storyboard(fmt):
            continue
        vcodec = fmt.get("vcodec")
        if not isinstance(vcodec, str) or vcodec.lower() in {"", "none"}:
            continue
        ext = str(fmt.get("ext") or "").lower().lstrip(".")
        if ext in IMAGE_EXTENSIONS:
            continue
        height = _pos_int(fmt.get("height"))
        if height is not None:
            found.add(height)
    return sorted(found, reverse=True)[:MAX_HEIGHTS]


def collect_files(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.exists():
        return found
    for path in root.rglob("*"):
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.lower() in _SKIP_SUFFIXES:
            continue
        found.append(path)
    return found


def tool_status() -> dict[str, object]:
    now = time.monotonic()
    with _version_lock:
        cached = _version_cache.get("payload")
        stamp = _version_cache.get("at")
        if isinstance(cached, dict) and isinstance(stamp, float) and now - stamp < 60:
            return dict(cached)
    payload: dict[str, object] = {
        "yt_dlp": YTDLP_VERSION or None,
        "gallery_dl": _gallery_version(),
        "ffmpeg": _ffmpeg_version(),
        "cookies": cookies_path() is not None,
    }
    payload["ok"] = bool(payload["yt_dlp"] and payload["gallery_dl"] and payload["ffmpeg"])
    with _version_lock:
        _version_cache["at"] = now
        _version_cache["payload"] = dict(payload)
    return payload


def _ytdlp_options(*, collection: bool) -> dict:
    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "color": "no_color",
        "noplaylist": not collection,
        "playlistend": PLAYLIST_CAP,
        "skip_download": True,
        "extract_flat": False,
        "socket_timeout": 20,
        "retries": 2,
        "fragment_retries": 2,
        "extractor_retries": 1,
        "ignoreerrors": bool(collection),
        "restrictfilenames": True,
        "windowsfilenames": True,
        "overwrites": True,
    }
    cookies = cookies_path()
    if cookies is not None:
        options["cookiefile"] = str(cookies)
    ffmpeg = ffmpeg_path()
    if ffmpeg is not None:
        options["ffmpeg_location"] = str(ffmpeg)
    return options


def _append_cookies(command: list[str]) -> None:
    cookies = cookies_path()
    if cookies is not None:
        command.extend(["--cookies", str(cookies)])


def _run(command: list[str], timeout: int, *, cwd: str) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        cwd=cwd,
        shell=False,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        raise EngineError("The site took too long to respond.") from None
    return (
        proc.returncode if proc.returncode is not None else 1,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        proc.kill()
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _gallery_version() -> str | None:
    try:
        code, stdout, _stderr = _run(
            [sys.executable, "-m", "gallery_dl", "--version"],
            5,
            cwd=tempfile.gettempdir(),
        )
    except EngineError:
        return None
    line = stdout.strip().splitlines()[0] if stdout.strip() else ""
    if code != 0 and not line:
        return None
    return line or None


def _ffmpeg_version() -> str | None:
    path = ffmpeg_path()
    if path is None:
        return None
    try:
        code, stdout, _stderr = _run([str(path), "-version"], 5, cwd=tempfile.gettempdir())
    except EngineError:
        return None
    line = stdout.strip().splitlines()[0] if stdout.strip() else ""
    if not line:
        return None
    parts = line.split()
    if code == 0 and len(parts) >= 3 and parts[1] == "version":
        return parts[2]
    return line


def _coerce_messages(payload: object) -> list:
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, list):
        raise ValueError("gallery-dl did not return a JSON array")
    return payload


def _load_json_array(stdout: str) -> list:
    text = stdout.strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")
        end = text.rfind("]")
        if start < 0 or end <= start:
            raise ValueError("gallery-dl did not return a JSON array")
        data = json.loads(text[start : end + 1])
    if not isinstance(data, list):
        raise ValueError("gallery-dl did not return a JSON array")
    return data


def _meta_dict(message: Sequence) -> dict:
    if len(message) >= 2 and isinstance(message[1], dict):
        return message[1]
    if len(message) >= 3 and isinstance(message[2], dict):
        return message[2]
    return {}


def _remember(meta: dict, title: str | None, author: str | None) -> tuple[str | None, str | None]:
    if title is None:
        title = _first_text(meta, _TITLE_KEYS, 300)
    if author is None:
        author = _author(meta)
    return title, author


def _author(meta: dict) -> str | None:
    for key in _AUTHOR_KEYS:
        found = _person(meta.get(key))
        if found:
            return found[:200]
    return None


def _person(value: object) -> str | None:
    if isinstance(value, str):
        text = " ".join(value.split())
        return text or None
    if isinstance(value, dict):
        for key in ("username", "nick", "name", "fullname", "screen_name"):
            found = _person(value.get(key))
            if found:
                return found
    return None


def _error_text(payload: object) -> str:
    if isinstance(payload, dict):
        message = _person(payload.get("message"))
        if message:
            return message
        error = _person(payload.get("error"))
        if error:
            return error
    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    return "gallery-dl reported an error"


def _kind_from_extension(url: str, meta: dict) -> str | None:
    ext = extension_of(url, meta)
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return None


def extension_of(url: str, meta: dict | None) -> str:
    if isinstance(meta, dict):
        raw = meta.get("extension") or meta.get("ext")
        if isinstance(raw, str) and raw.strip():
            return raw.lower().lstrip(".")
    leaf = urlsplit(url).path.rsplit("/", 1)[-1]
    if "." in leaf:
        return leaf.rsplit(".", 1)[-1].lower()
    return ""


def _formats(entry: dict) -> list[dict]:
    formats = entry.get("formats")
    if not isinstance(formats, list):
        return []
    return [fmt for fmt in formats if isinstance(fmt, dict)]


def _classify_entry(entry: dict) -> str:
    formats = _formats(entry)
    ext = _entry_ext(entry)
    if real_heights(formats):
        return "video"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    vcodec = entry.get("vcodec")
    if ext in VIDEO_EXTENSIONS or (isinstance(vcodec, str) and vcodec.lower() not in {"", "none"}):
        return "video"
    if _has_audio(entry, formats):
        return "audio"
    if _duration(entry.get("duration")) is not None and ext not in IMAGE_EXTENSIONS:
        return "video"
    return "image"


def _entry_ext(entry: dict) -> str:
    raw = entry.get("ext")
    if isinstance(raw, str) and raw.strip():
        return raw.lower().lstrip(".")
    url = entry.get("url")
    if isinstance(url, str):
        return extension_of(url, entry)
    return ""


def _image_url(entry: dict) -> str | None:
    url = entry.get("url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
    for fmt in _formats(entry):
        candidate = fmt.get("url")
        ext = str(fmt.get("ext") or "").lower().lstrip(".")
        if (
            isinstance(candidate, str)
            and candidate.startswith(("http://", "https://"))
            and (ext in IMAGE_EXTENSIONS or extension_of(candidate, fmt) in IMAGE_EXTENSIONS)
        ):
            return candidate
    return None


def _thumbnail(entry: dict) -> str | None:
    thumb = entry.get("thumbnail")
    if isinstance(thumb, str) and thumb.startswith(("http://", "https://")):
        return thumb
    best_url: str | None = None
    best_height = -1
    thumbs = entry.get("thumbnails")
    if not isinstance(thumbs, list):
        return None
    for item in thumbs:
        if not isinstance(item, dict):
            continue
        candidate = item.get("url")
        if not isinstance(candidate, str) or not candidate.startswith(("http://", "https://")):
            continue
        height = _pos_int(item.get("height")) or 0
        if height >= best_height:
            best_url = candidate
            best_height = height
    return best_url


def _clip_label(entry: dict, position: int, kind: str) -> str:
    title = _text(entry.get("title"), 200)
    if title:
        return title
    if kind == "audio":
        return f"Audio {position}"
    if kind == "image":
        return f"Image {position}"
    return f"Clip {position}"


def _playlist_entry_url(entry: dict) -> str | None:
    for key in ("webpage_url", "original_url", "url"):
        raw = entry.get(key)
        if isinstance(raw, str) and raw.startswith(("http://", "https://")):
            return raw
    video_id = entry.get("id")
    ie_key = str(entry.get("ie_key") or entry.get("extractor_key") or entry.get("extractor") or "")
    if isinstance(video_id, str) and video_id.strip() and "youtube" in ie_key.lower():
        return f"https://www.youtube.com/watch?v={video_id.strip()}"
    if isinstance(video_id, str) and video_id.strip() and not str(entry.get("url") or "").startswith("http"):
        if len(video_id.strip()) == 11:
            return f"https://www.youtube.com/watch?v={video_id.strip()}"
    return None


def _playlist_ordinal(entry: dict, position: int) -> int:
    raw = entry.get("playlist_index")
    if isinstance(raw, int) and raw > 0:
        return raw
    return position


def _is_storyboard(fmt: dict) -> bool:
    note = str(fmt.get("format_note") or "").lower()
    format_id = str(fmt.get("format_id") or "").lower()
    protocol = str(fmt.get("protocol") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    return "storyboard" in note or "storyboard" in format_id or protocol == "mhtml" or ext == "mhtml"


def _has_audio(entry: dict, formats: list[dict]) -> bool:
    for source in (entry, *formats):
        acodec = source.get("acodec")
        if isinstance(acodec, str) and acodec.lower() not in {"", "none"}:
            return True
    return False


def _pos_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        return int(value) if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if number > 0 else None
    return None


def _duration(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0:
        return None
    return float(value)


def _text(value: object, limit: int) -> str | None:
    found = _person(value)
    if found is None:
        return None
    return found[:limit]


def _first_text(source: dict, keys: tuple[str, ...], limit: int) -> str | None:
    for key in keys:
        found = _text(source.get(key), limit)
        if found:
            return found
    return None


def _enforce_size(paths: list[Path]) -> None:
    total = 0
    for path in paths:
        try:
            total += path.stat().st_size
        except OSError:
            continue
        if total > MAX_DOWNLOAD_BYTES:
            for item in paths:
                item.unlink(missing_ok=True)
            raise EngineError("This download is larger than the 800 MB limit.")
