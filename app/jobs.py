"""Small download queue. Listings are re-extracted when a job runs."""

import asyncio
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Literal, assert_never

from app.config import DATA_TTL_SECONDS, JOB_WORKERS, data_dir
from app.engines import (
    IMAGE_EXTENSIONS,
    EngineError,
    audio_format,
    download_gallery,
    download_ytdlp,
    explain_failure,
    video_format,
)
from app.manifest import ClipItem, ImageItem, Manifest, get_manifest, purge_manifests
from app.pdfutil import images_to_pdf

DownloadAction = Literal["file", "audio", "zip", "pdf"]
AudioMode = Literal["mp3", "original"]
_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_lock = threading.Lock()
_jobs: dict[str, "Job | BatchJob"] = {}


class Job:
    def __init__(
        self,
        manifest: Manifest,
        action: DownloadAction,
        index: int | None,
        height: int | None,
        audio_mode: AudioMode,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.created = time.time()
        self.status = "queued"
        self.progress = 0.0
        self.error: str | None = None
        self.filename: str | None = None
        self.path: Path | None = None
        self.url = manifest.url
        self.title = manifest.title
        self.collection = manifest.collection
        self.playlist = manifest.playlist
        self.action: DownloadAction = action
        self.index = index
        self.height = height
        self.audio_mode: AudioMode = audio_mode
        self.images = list(manifest.images)
        self.clips = list(manifest.clips)
        self._lock = threading.Lock()

    def public(self) -> dict:
        with self._lock:
            return {
                "status": self.status,
                "progress": self.progress,
                "error": self.error,
                "filename": self.filename,
            }

    def mark_running(self) -> None:
        with self._lock:
            self.status = "running"
            if self.progress < 0.01:
                self.progress = 0.01

    def set_progress(self, value: float) -> None:
        bounded = min(0.99, max(0.0, value))
        with self._lock:
            if bounded > self.progress and self.status == "running":
                self.progress = bounded

    def mark_done(self, path: Path, filename: str) -> None:
        with self._lock:
            self.status = "done"
            self.progress = 1.0
            self.error = None
            self.path = path
            self.filename = filename

    def mark_error(self, message: str) -> None:
        with self._lock:
            if self.status == "done":
                return
            self.status = "error"
            self.error = message


def enqueue(
    manifest_id: str,
    action: DownloadAction,
    index: int | None,
    height: int | None,
    audio: AudioMode | None,
) -> Job:
    manifest = get_manifest(manifest_id)
    if manifest is None:
        raise KeyError(manifest_id)
    audio_mode: AudioMode = audio or "original"
    job = Job(manifest, action, index, height, audio_mode)
    store_job(job)
    return job


def store_job(job: "Job | BatchJob") -> None:
    with _lock:
        _jobs[job.id] = job


def get_job(job_id: str) -> "Job | BatchJob | None":
    with _lock:
        return _jobs.get(job_id)


def worker(queue: asyncio.Queue[str]) -> asyncio.Task[None]:
    return asyncio.create_task(_worker(queue), name="download-worker")


async def _worker(queue: asyncio.Queue[str]) -> None:
    while True:
        job_id = await queue.get()
        try:
            await asyncio.to_thread(run_job, job_id)
        except Exception as exc:  # pragma: no cover - worker isolates job failures
            job = get_job(job_id)
            if job is not None:
                job.mark_error(explain_failure(str(exc)))
        finally:
            queue.task_done()


async def cleaner() -> None:
    while True:
        await asyncio.sleep(60)
        await asyncio.to_thread(cleanup_data)


def run_job(job_id: str) -> None:
    job = get_job(job_id)
    if job is None:
        return
    if isinstance(job, BatchJob):
        # batch_jobs imports jobs, so this import stays inside the worker path.
        from app.batch_jobs import run_batch_job

        run_batch_job(job)
        return
    job.mark_running()
    try:
        _dispatch(job)
    except EngineError as exc:
        job.mark_error(str(exc))
        _remove_partial(job)
    except Exception as exc:
        job.mark_error(explain_failure(str(exc)))
        _remove_partial(job)


def cleanup_data() -> None:
    purge_manifests()
    root = _jobs_root()
    if not root.exists():
        return
    cutoff = time.time() - DATA_TTL_SECONDS
    root_resolved = root.resolve()
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(root_resolved):
            continue
        job = get_job(child.name)
        if job is not None and job.status in {"queued", "running"}:
            continue
        try:
            modified = child.stat().st_mtime
        except OSError:
            continue
        if modified >= cutoff and (job is None or time.time() - job.created < DATA_TTL_SECONDS):
            continue
        shutil.rmtree(resolved, ignore_errors=True)
        _drop(child.name)


def _dispatch(job: Job) -> None:
    action: DownloadAction = job.action
    match action:
        case "file":
            _download_file(job)
        case "audio":
            _download_audio(job)
        case "zip":
            _download_zip(job)
        case "pdf":
            _download_pdf(job)
        case _ as unreachable:
            assert_never(unreachable)


def _download_file(job: Job) -> None:
    target = _select_file_target(job)
    incoming = _incoming(job)
    if isinstance(target, ImageItem):
        files = _download_images(job, [target], incoming)
    else:
        files = _download_clip(job, target, incoming, audio_mp3=False)
    _finish_single(job, files, incoming)


def _download_audio(job: Job) -> None:
    clip = _select_clip(job)
    if clip is None:
        raise EngineError("This post has no audio to save.")
    incoming = _incoming(job)
    files = _download_clip(job, clip, incoming, audio_mp3=job.audio_mode == "mp3")
    preferred = "mp3" if job.audio_mode == "mp3" else None
    _finish_single(job, files, incoming, preferred_ext=preferred)


def _download_zip(job: Job) -> None:
    incoming = _incoming(job)
    if job.images:
        files = _download_images(job, job.images, incoming)
    elif job.clips:
        files = _download_many_clips(job, incoming)
    else:
        raise EngineError("Nothing to put in a zip.")
    if not files:
        raise EngineError("Nothing to put in a zip.")
    filename = safe_filename(f"{job.title or 'download'}.zip")
    dest = _job_dir(job) / filename
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        used: set[str] = set()
        for number, path in enumerate(files, start=1):
            arcname = safe_filename(f"{number:02d}-{path.name}")
            while arcname in used:
                arcname = safe_filename(f"{number:02d}-{len(used)}-{path.name}")
            used.add(arcname)
            archive.write(path, arcname=arcname)
    shutil.rmtree(incoming, ignore_errors=True)
    job.mark_done(dest, filename)


def _download_pdf(job: Job) -> None:
    images = [item for item in job.images if item.engine]
    if not images:
        raise EngineError("No images to put in a PDF.")
    incoming = _incoming(job)
    files = _image_files(_download_images(job, images, incoming))
    if not files:
        raise EngineError("No images to put in a PDF.")
    filename = safe_filename(f"{job.title or 'download'}.pdf")
    dest = _job_dir(job) / filename
    try:
        images_to_pdf(files, dest)
    except Exception as exc:
        raise EngineError(f"Could not build the PDF: {exc}") from exc
    shutil.rmtree(incoming, ignore_errors=True)
    job.mark_done(dest, filename)


def _download_images(job: Job, images: list[ImageItem], incoming: Path) -> list[Path]:
    if not images:
        return []
    engine = images[0].engine
    if engine == "gallery":
        ordinals = [image.ordinal for image in images if image.ordinal is not None]
        if len(images) == 1 and ordinals:
            range_spec = f"{ordinals[0]}-{ordinals[0]}"
        elif ordinals:
            range_spec = f"1-{max(ordinals)}"
        else:
            range_spec = None
        job.set_progress(0.05)
        files = download_gallery(job.url, incoming, range_spec=range_spec)
        job.set_progress(0.9)
        return _image_files(files) or files
    ordinals = [image.ordinal for image in images if image.ordinal is not None]
    playlist_item = ordinals[0] if len(ordinals) == 1 else None
    if len(ordinals) > 1:
        return _download_ytdlp_items(job, incoming, ordinals, video_format(None), audio_mp3=False)
    return download_ytdlp(
        job.url,
        incoming,
        collection=job.collection,
        playlist_item=playlist_item if job.playlist or job.collection else None,
        format_spec="best",
        audio_mp3=False,
        on_progress=job.set_progress,
    )


def _download_clip(job: Job, clip: ClipItem, incoming: Path, *, audio_mp3: bool) -> list[Path]:
    if clip.engine == "gallery" and not audio_mp3:
        if clip.ordinal is None:
            raise EngineError("This item cannot be downloaded again.")
        job.set_progress(0.05)
        files = download_gallery(job.url, incoming, range_spec=f"{clip.ordinal}-{clip.ordinal}")
        job.set_progress(0.9)
        return files
    playlist_item = clip.ordinal if (job.playlist or job.collection) else None
    if audio_mp3 or clip.media_kind == "audio":
        format_spec = audio_format()
    else:
        format_spec = video_format(job.height)
    return download_ytdlp(
        job.url,
        incoming,
        collection=job.collection,
        playlist_item=playlist_item,
        format_spec=format_spec,
        audio_mp3=audio_mp3,
        on_progress=job.set_progress,
    )


def _download_many_clips(job: Job, incoming: Path) -> list[Path]:
    ordinals = [clip.ordinal for clip in job.clips if clip.ordinal is not None and clip.engine == "ytdlp"]
    gallery = [clip for clip in job.clips if clip.engine == "gallery" and clip.ordinal is not None]
    files: list[Path] = []
    if ordinals and (job.playlist or job.collection):
        files.extend(
            _download_ytdlp_items(job, incoming, ordinals, video_format(job.height), audio_mp3=False)
        )
    elif job.clips and job.clips[0].engine == "ytdlp":
        files.extend(
            download_ytdlp(
                job.url,
                incoming,
                collection=job.collection,
                playlist_item=None,
                format_spec=video_format(job.height),
                audio_mp3=False,
                on_progress=job.set_progress,
            )
        )
    if gallery:
        last = max(clip.ordinal for clip in gallery if clip.ordinal is not None)
        files.extend(download_gallery(job.url, incoming / "gallery", range_spec=f"1-{last}"))
    return files


def _download_ytdlp_items(
    job: Job,
    incoming: Path,
    ordinals: list[int],
    format_spec: str,
    *,
    audio_mp3: bool,
) -> list[Path]:
    spec = ",".join(str(number) for number in ordinals)
    return download_ytdlp(
        job.url,
        incoming,
        collection=True,
        playlist_item=None,
        format_spec=format_spec,
        audio_mp3=audio_mp3,
        on_progress=job.set_progress,
        playlist_items=spec,
    )


def _select_file_target(job: Job) -> ImageItem | ClipItem:
    if job.index is not None:
        for image in job.images:
            if image.index == job.index:
                return image
        for clip in job.clips:
            if clip.index == job.index:
                return clip
        raise EngineError("That item is not in the listing. Inspect the URL again.")
    # The main video button sends file with no index. Height is optional.
    for clip in job.clips:
        if clip.media_kind == "video":
            return clip
    if job.clips and not job.images:
        return job.clips[0]
    if job.images:
        return job.images[0]
    if job.clips:
        return job.clips[0]
    raise EngineError("Nothing to download.")


def _select_clip(job: Job) -> ClipItem | None:
    if not job.clips:
        return None
    if job.index is None:
        return job.clips[0]
    for clip in job.clips:
        if clip.index == job.index:
            return clip
    return None


def _finish_single(
    job: Job,
    files: list[Path],
    incoming: Path,
    preferred_ext: str | None = None,
) -> None:
    if not files:
        raise EngineError("The download finished without a file.")
    chosen = _choose(files, preferred_ext)
    ext = chosen.suffix.lstrip(".") or "bin"
    filename = safe_filename(f"{job.title or 'download'}.{ext}")
    dest = _job_dir(job) / filename
    if chosen.resolve() != dest.resolve():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(chosen), dest)
    shutil.rmtree(incoming, ignore_errors=True)
    job.mark_done(dest, filename)


def _choose(files: list[Path], preferred_ext: str | None) -> Path:
    if preferred_ext:
        matches = [path for path in files if path.suffix.lower() == f".{preferred_ext.lower()}"]
        if matches:
            return max(matches, key=_size)
    return max(files, key=_size)


def _image_files(files: list[Path]) -> list[Path]:
    return [path for path in files if path.suffix.lower().lstrip(".") in IMAGE_EXTENSIONS]


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _incoming(job: Job) -> Path:
    path = _job_dir(job) / "incoming"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _job_dir(job: Job) -> Path:
    path = _jobs_root() / job.id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _jobs_root() -> Path:
    path = data_dir() / "jobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _remove_partial(job: Job) -> None:
    root = _jobs_root() / job.id
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)


def _drop(job_id: str) -> None:
    with _lock:
        _jobs.pop(job_id, None)


def safe_filename(name: str, default: str = "download") -> str:
    base = Path(name or "").name.replace("\x00", "")
    cleaned = _FILENAME.sub("_", base).strip("._")
    if not cleaned:
        cleaned = default
    if len(cleaned) > 120:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and 0 < len(ext) <= 8:
            cleaned = f"{stem[:100]}.{ext}"
        else:
            cleaned = cleaned[:120]
    return cleaned


def start_manifest_download(
    manifest: Manifest,
    action: DownloadAction,
    index: int | None,
    height: int | None,
    audio: AudioMode | None,
) -> Job:
    """Run one listing download on this thread and return the finished job."""
    audio_mode: AudioMode = audio or "original"
    job = Job(manifest, action, index, height, audio_mode)
    store_job(job)
    run_job(job.id)
    return job


class BatchJob:
    def __init__(
        self,
        urls: list[str],
        *,
        mark_as_playlist: bool,
        audio_only: bool,
        audio_mode: AudioMode,
        truncated: bool,
        warning: str | None,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.created = time.time()
        self.status = "queued"
        self.progress = 0.0
        self.error: str | None = None
        self.filename: str | None = None
        self.path: Path | None = None
        self.urls = list(urls)
        self.mark_as_playlist = mark_as_playlist
        self.audio_only = audio_only
        self.audio_mode: AudioMode = audio_mode
        self.truncated = truncated
        self.warning = warning
        self.items: list[dict] = [
            {
                "url": url,
                "status": "queued",
                "title": None,
                "platform": None,
                "kind": None,
                "error": None,
                "filename": None,
            }
            for url in self.urls
        ]
        self._lock = threading.Lock()

    def public(self) -> dict:
        with self._lock:
            return {
                "status": self.status,
                "progress": self.progress,
                "error": self.error,
                "filename": self.filename,
                "kind": "batch",
                "truncated": self.truncated,
                "warning": self.warning,
                "items": [dict(item) for item in self.items],
            }

    def mark_running(self) -> None:
        with self._lock:
            self.status = "running"
            if self.progress < 0.01:
                self.progress = 0.01

    def set_progress(self, value: float) -> None:
        bounded = min(0.99, max(0.0, value))
        with self._lock:
            if bounded > self.progress and self.status == "running":
                self.progress = bounded

    def set_item(self, index: int, **fields: object) -> None:
        with self._lock:
            if 0 <= index < len(self.items):
                self.items[index].update(fields)

    def mark_done(self, path: Path, filename: str) -> None:
        with self._lock:
            self.status = "done"
            self.progress = 1.0
            self.error = None
            self.path = path
            self.filename = filename

    def mark_error(self, message: str) -> None:
        with self._lock:
            if self.status == "done":
                return
            self.status = "error"
            self.error = message


def start_workers(queue: asyncio.Queue[str]) -> list[asyncio.Task[None]]:
    return [worker(queue) for _ in range(JOB_WORKERS)]
