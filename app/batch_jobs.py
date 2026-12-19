"""Inspect and download a batch one item at a time, then zip the successes."""

import shutil
import zipfile
from pathlib import Path
from typing import Literal, assert_never

from app.config import BATCH_VIDEO_HEIGHT, data_dir
from app.engines import EngineError, explain_failure
from app.jobs import BatchJob, safe_filename, start_manifest_download
from app.manifest import Manifest, build_manifest
from app.safety import UnsafeUrl, public_http_url

BatchKind = Literal["video", "audio", "image", "carousel", "mixed"]


def run_batch_job(job: BatchJob) -> None:
    job.mark_running()
    successes: list[tuple[int, Path, str]] = []
    try:
        total = max(1, len(job.urls))
        for index, url in enumerate(job.urls):
            job.set_item(index, status="running")
            try:
                manifest = _inspect_item(url)
            except (UnsafeUrl, EngineError) as exc:
                job.set_item(index, status="error", error=str(exc))
                job.set_progress((index + 1) / total)
                continue
            except Exception as exc:
                job.set_item(
                    index,
                    status="error",
                    error=explain_failure(str(exc)),
                )
                job.set_progress((index + 1) / total)
                continue
            job.set_item(
                index,
                title=manifest.title,
                platform=manifest.platform,
                kind=manifest.kind,
            )
            try:
                saved = _download_item(job, manifest)
            except (EngineError, OSError) as exc:
                job.set_item(index, status="error", error=str(exc))
                job.set_progress((index + 1) / total)
                continue
            except Exception as exc:
                job.set_item(index, status="error", error=explain_failure(str(exc)))
                job.set_progress((index + 1) / total)
                continue
            filename = saved.name
            successes.append((index, saved, filename))
            job.set_item(index, status="done", filename=filename, error=None)
            job.set_progress((index + 1) / total)
        if not successes:
            job.mark_error("None of the batch items could be saved.")
            _remove_partial(job)
            return
        archive = _write_zip(job, successes)
        job.mark_done(archive, archive.name)
    except Exception as exc:
        job.mark_error(explain_failure(str(exc)))
        _remove_partial(job)


def choose_batch_download(
    manifest: Manifest,
    *,
    audio_only: bool,
    audio_mode: str,
) -> tuple[Literal["file", "audio", "zip", "pdf"], int | None, Literal["mp3", "original"] | None]:
    """Pick a practical default action for one batch item."""
    if audio_only:
        mode = audio_mode if audio_mode in {"mp3", "original"} else "original"
        return "audio", None, mode
    kind = _batch_kind(manifest.kind)
    match kind:
        case "video":
            return "file", BATCH_VIDEO_HEIGHT, None
        case "audio":
            return "audio", None, "original"
        case "image":
            return "file", None, None
        case "carousel":
            return "zip", None, None
        case "mixed":
            if manifest.images:
                return "zip", None, None
            return "file", BATCH_VIDEO_HEIGHT, None
        case _ as unreachable:
            assert_never(unreachable)


def _batch_kind(value: str) -> BatchKind:
    match value:
        case "video":
            return "video"
        case "audio":
            return "audio"
        case "image":
            return "image"
        case "carousel":
            return "carousel"
        case "mixed":
            return "mixed"
        case _:
            return "mixed"


def _inspect_item(url: str) -> Manifest:
    public_http_url(url)
    return build_manifest(url)


def _download_item(job: BatchJob, manifest: Manifest) -> Path:
    action, height, audio = choose_batch_download(
        manifest,
        audio_only=job.audio_only,
        audio_mode=job.audio_mode,
    )
    finished = start_manifest_download(manifest, action, None, height, audio)
    if finished.status != "done" or finished.path is None:
        raise EngineError(finished.error or "The download failed.")
    dest_dir = _job_dir(job) / "files"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_filename(finished.filename or finished.path.name)
    if dest.exists():
        dest = dest_dir / safe_filename(f"{finished.id[:8]}-{dest.name}")
    shutil.copy2(finished.path, dest)
    return dest


def _write_zip(job: BatchJob, successes: list[tuple[int, Path, str]]) -> Path:
    filename = safe_filename("kept-batch.zip")
    dest = _job_dir(job) / filename
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        used: set[str] = set()
        for number, (_index, path, name) in enumerate(successes, start=1):
            arcname = safe_filename(f"{number:02d}-{name}")
            while arcname in used:
                arcname = safe_filename(f"{number:02d}-{len(used)}-{name}")
            used.add(arcname)
            archive.write(path, arcname=arcname)
    files_dir = _job_dir(job) / "files"
    shutil.rmtree(files_dir, ignore_errors=True)
    return dest


def _job_dir(job: BatchJob) -> Path:
    path = data_dir() / "jobs" / job.id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _remove_partial(job: BatchJob) -> None:
    root = data_dir() / "jobs" / job.id
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
