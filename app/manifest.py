"""In-memory inspect results. CDN URLs are not a promise they still work."""

import threading
import time
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.config import MANIFEST_TTL_SECONDS, PLAYLIST_CAP
from app.detect import detect_platform, is_youtube_collection
from app.engines import (
    COOKIES_HINT,
    EngineError,
    GalleryDump,
    GalleryFile,
    YtClip,
    YtImage,
    YtParsed,
    dump_gallery,
    explain_failure,
    extract_ytdlp,
    read_ytdlp,
)
from app.safety import public_http_url

_YTDLP_ONLY = frozenset({"youtube", "vimeo", "twitch", "soundcloud"})
_BOTH = frozenset(
    {
        "instagram",
        "twitter",
        "facebook",
        "linkedin",
        "tiktok",
        "pinterest",
        "reddit",
        "threads",
        "bluesky",
    }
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
_lock = threading.Lock()
_manifests: dict[str, "Manifest"] = {}


@dataclass(slots=True)
class ImageItem:
    index: int
    width: int | None
    height: int | None
    ext: str
    preview_url: str | None
    engine: str
    ordinal: int | None
    label: str


@dataclass(slots=True)
class ClipItem:
    index: int
    label: str
    ext: str
    heights: list[int]
    preview_url: str | None
    audio: bool
    media_kind: str
    engine: str
    ordinal: int | None
    duration: float | None


@dataclass(slots=True)
class Manifest:
    id: str
    url: str
    platform: str
    platform_label: str
    kind: str
    title: str | None
    author: str | None
    duration_seconds: float | None
    warning: str | None
    truncated: bool
    video_available: bool
    video_heights: list[int]
    audio_available: bool
    images: list[ImageItem]
    clips: list[ClipItem]
    cover_url: str | None
    collection: bool
    playlist: bool
    created: float

    def public(self) -> dict:
        return {
            "id": self.id,
            "platform": self.platform,
            "platform_label": self.platform_label,
            "kind": self.kind,
            "title": self.title,
            "author": self.author,
            "duration_seconds": self.duration_seconds,
            "warning": self.warning,
            "truncated": self.truncated,
            "video": {"available": self.video_available, "heights": list(self.video_heights)},
            "audio": {"available": self.audio_available},
            "images": [
                {
                    "index": image.index,
                    "width": image.width,
                    "height": image.height,
                    "ext": image.ext,
                    "preview": _preview_path(self.id, image.index, image.preview_url),
                }
                for image in self.images
            ],
            "clips": [
                {
                    "index": clip.index,
                    "label": clip.label,
                    "ext": clip.ext,
                    "heights": list(clip.heights),
                    "preview": _preview_path(self.id, clip.index, clip.preview_url),
                }
                for clip in (self.clips if len(self.clips) > 1 else [])
            ],
            "cover": f"/api/previews/{self.id}/cover" if self.cover_url else None,
        }

    def preview_source(self, index: int) -> str | None:
        for image in self.images:
            if image.index == index and image.preview_url:
                return image.preview_url
        for clip in self.clips:
            if clip.index == index and clip.preview_url:
                return clip.preview_url
        return None


def build_manifest(url: str) -> Manifest:
    safe = public_http_url(url)
    platform, label = detect_platform(safe)
    mode = _mode(platform)
    collection = is_youtube_collection(safe)
    parsed, parsed_error, gallery, gallery_error = _extract(safe, mode, collection)
    if parsed is None and (gallery is None or not _downloadable(gallery)):
        raise EngineError(_failure_text(parsed_error, gallery_error, gallery))

    ytdlp_images = parsed.images if parsed else []
    ytdlp_clips = parsed.clips if parsed else []
    gallery_images, gallery_clips = _gallery_items(gallery)
    videos = [clip for clip in ytdlp_clips if clip.media_kind == "video"]
    # One extra gallery image beside a single video is the cover, not a carousel.
    cover_from_gallery: GalleryFile | None = None
    if len(gallery_images) > len(ytdlp_images) and len(gallery_images) == 1 and len(videos) == 1:
        cover_from_gallery = gallery_images[0]
        chosen_gallery_images: list[GalleryFile] = []
        use_gallery_images = False
    else:
        use_gallery_images = len(gallery_images) > len(ytdlp_images)
        chosen_gallery_images = gallery_images if use_gallery_images else []

    images = (
        [_from_gallery_image(item) for item in chosen_gallery_images]
        if use_gallery_images
        else [_from_ytdlp_image(item) for item in ytdlp_images]
    )
    clips = [_from_ytdlp_clip(item) for item in ytdlp_clips]
    if not clips and gallery_clips:
        clips = [_from_gallery_clip(item) for item in gallery_clips]

    truncated = bool(parsed and parsed.truncated)
    if len(gallery_images) > PLAYLIST_CAP or len(gallery_clips) > PLAYLIST_CAP:
        truncated = True
    if len(images) > PLAYLIST_CAP:
        images = images[:PLAYLIST_CAP]
        truncated = True
    if len(clips) > PLAYLIST_CAP:
        clips = clips[:PLAYLIST_CAP]
        truncated = True

    if not images and not clips and cover_from_gallery is None:
        raise EngineError(_failure_text(parsed_error, gallery_error, gallery))

    _assign_indexes(images, clips)
    video_clips = [clip for clip in clips if clip.media_kind == "video"]
    kind = _kind(images, clips, bool(video_clips))
    cover_url = _cover_url(cover_from_gallery, parsed, images, kind)
    title = _prefer(parsed.title if parsed else None, gallery.title if gallery else None)
    author = _prefer(parsed.author if parsed else None, gallery.author if gallery else None)
    duration = _duration_for(parsed, images, clips)
    warning = _warning(truncated, gallery)
    manifest = Manifest(
        id=uuid.uuid4().hex,
        url=safe,
        platform=platform,
        platform_label=label,
        kind=kind,
        title=title,
        author=author,
        duration_seconds=duration,
        warning=warning,
        truncated=truncated,
        video_available=bool(video_clips),
        video_heights=list(video_clips[0].heights) if video_clips else [],
        audio_available=any(clip.audio or clip.media_kind == "audio" for clip in clips),
        images=images,
        clips=clips,
        cover_url=cover_url,
        collection=collection,
        playlist=bool(parsed and parsed.playlist),
        created=time.time(),
    )
    _store(manifest)
    return manifest


def get_manifest(manifest_id: str) -> Manifest | None:
    now = time.time()
    with _lock:
        _purge(now)
        return _manifests.get(manifest_id)


def purge_manifests() -> None:
    with _lock:
        _purge(time.time())


def _extract(
    url: str,
    mode: str,
    collection: bool,
) -> tuple[YtParsed | None, EngineError | None, GalleryDump | None, EngineError | None]:
    parsed: YtParsed | None = None
    parsed_error: EngineError | None = None
    gallery: GalleryDump | None = None
    gallery_error: EngineError | None = None
    try:
        parsed = read_ytdlp(extract_ytdlp(url, collection=collection))
    except EngineError as exc:
        parsed_error = exc
    need_gallery = mode == "both" or (mode == "fallback" and (parsed is None or not parsed.images))
    if need_gallery:
        try:
            gallery = dump_gallery(url)
        except EngineError as exc:
            gallery_error = exc
    return parsed, parsed_error, gallery, gallery_error


def _mode(platform: str) -> str:
    if platform in _YTDLP_ONLY:
        return "ytdlp"
    if platform in _BOTH:
        return "both"
    return "fallback"


def _downloadable(gallery: GalleryDump) -> bool:
    return any(item.ordinal is not None for item in gallery.files)


def _gallery_items(gallery: GalleryDump | None) -> tuple[list[GalleryFile], list[GalleryFile]]:
    images: list[GalleryFile] = []
    clips: list[GalleryFile] = []
    if gallery is None:
        return images, clips
    for item in gallery.files:
        if item.ordinal is None:
            continue
        if item.kind == "image":
            images.append(item)
        elif item.kind in {"video", "audio"}:
            clips.append(item)
    return images, clips


def _from_ytdlp_image(item: YtImage) -> ImageItem:
    return ImageItem(
        index=0,
        width=item.width,
        height=item.height,
        ext=item.ext,
        preview_url=_http_url(item.url),
        engine="ytdlp",
        ordinal=item.ordinal,
        label=item.label,
    )


def _from_gallery_image(item: GalleryFile) -> ImageItem:
    return ImageItem(
        index=0,
        width=_pos_int(item.meta.get("width")),
        height=_pos_int(item.meta.get("height")),
        ext=_ext(item),
        preview_url=_http_url(item.url),
        engine="gallery",
        ordinal=item.ordinal,
        label=_label(item.meta, "Image"),
    )


def _from_ytdlp_clip(item: YtClip) -> ClipItem:
    return ClipItem(
        index=0,
        label=item.label,
        ext=item.ext,
        heights=list(item.heights),
        preview_url=_http_url(item.thumbnail),
        audio=item.audio,
        media_kind=item.media_kind,
        engine="ytdlp",
        ordinal=item.ordinal,
        duration=item.duration,
    )


def _from_gallery_clip(item: GalleryFile) -> ClipItem:
    kind = item.kind if item.kind in {"video", "audio"} else "video"
    return ClipItem(
        index=0,
        label=_label(item.meta, "Clip" if kind == "video" else "Audio"),
        ext=_ext(item) or ("m4a" if kind == "audio" else "mp4"),
        heights=[],
        preview_url=None,
        audio=kind == "audio",
        media_kind=kind,
        engine="gallery",
        ordinal=item.ordinal,
        duration=None,
    )


def _assign_indexes(images: list[ImageItem], clips: list[ClipItem]) -> None:
    number = 0
    for image in images:
        image.index = number
        number += 1
    for clip in clips:
        clip.index = number
        number += 1


def _kind(images: list[ImageItem], clips: list[ClipItem], has_video: bool) -> str:
    if images and clips:
        return "mixed"
    if len(images) > 1:
        return "carousel"
    if len(images) == 1:
        return "image"
    if has_video:
        return "video"
    if clips:
        return "audio"
    return "image"


def _cover_url(
    cover_file: GalleryFile | None,
    parsed: YtParsed | None,
    images: list[ImageItem],
    kind: str,
) -> str | None:
    if cover_file is not None:
        return _http_url(cover_file.url)
    if parsed is not None and parsed.thumbnail and kind in {"video", "audio", "mixed"}:
        return _http_url(parsed.thumbnail)
    if images and images[0].preview_url:
        return images[0].preview_url
    return None


def _duration_for(
    parsed: YtParsed | None,
    images: list[ImageItem],
    clips: list[ClipItem],
) -> float | None:
    if parsed is not None and parsed.duration is not None and not images and len(clips) <= 1:
        return parsed.duration
    if len(clips) == 1 and not images:
        return clips[0].duration
    return None


def _warning(truncated: bool, gallery: GalleryDump | None) -> str | None:
    notes: list[str] = []
    if truncated:
        notes.append("Only the first 20 items are listed.")
    if gallery is not None and gallery.error and _looks_private(gallery.error):
        notes.append(COOKIES_HINT)
    if not notes:
        return None
    return " ".join(notes)


def _failure_text(
    parsed_error: EngineError | None,
    gallery_error: EngineError | None,
    gallery: GalleryDump | None,
) -> str:
    parts: list[str] = []
    if parsed_error is not None:
        parts.append(str(parsed_error))
    if gallery_error is not None:
        parts.append(str(gallery_error))
    elif gallery is not None and gallery.error:
        parts.append(explain_failure(gallery.error))
    unique: list[str] = []
    for part in parts:
        if part and part not in unique:
            unique.append(part)
    if unique:
        return " ".join(unique)
    return "No media found at that URL."


def _looks_private(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _PRIVATE_MARKERS)


def _prefer(primary: str | None, secondary: str | None) -> str | None:
    return primary or secondary


def _http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return text


def _preview_path(manifest_id: str, index: int, url: str | None) -> str | None:
    if not url:
        return None
    return f"/api/previews/{manifest_id}/{index}"


def _ext(item: GalleryFile) -> str:
    raw = item.meta.get("extension") or item.meta.get("ext")
    if isinstance(raw, str) and raw.strip():
        return raw.lower().lstrip(".")
    leaf = item.url.rsplit("?", 1)[0].rsplit("/", 1)[-1]
    if "." in leaf:
        return leaf.rsplit(".", 1)[-1].lower()
    return "jpg" if item.kind == "image" else ""


def _label(meta: dict, fallback: str) -> str:
    title = meta.get("title")
    if isinstance(title, str) and title.strip():
        return " ".join(title.split())[:200]
    return fallback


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


def _store(manifest: Manifest) -> None:
    now = time.time()
    with _lock:
        _purge(now)
        _manifests[manifest.id] = manifest


def _purge(now: float) -> None:
    expired = [
        key
        for key, manifest in _manifests.items()
        if now - manifest.created > MANIFEST_TTL_SECONDS
    ]
    for key in expired:
        del _manifests[key]
