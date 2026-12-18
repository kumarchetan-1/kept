"""HTTP API for inspecting and downloading public media."""

import asyncio
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app import config
from app.engines import EngineError, tool_status
from app.jobs import Job, cleaner, enqueue, get_job, start_workers
from app.manifest import build_manifest, get_manifest
from app.safety import PreviewError, UnsafeUrl, public_http_url, read_preview

_inspect_slots = asyncio.Semaphore(config.INSPECT_CONCURRENCY)


class InspectIn(BaseModel):
    url: str


class DownloadIn(BaseModel):
    manifest_id: str
    action: Literal["file", "audio", "zip", "pdf"]
    index: int | None = None
    height: int | None = None
    audio: Literal["mp3", "original"] | None = None


class VideoOut(BaseModel):
    available: bool
    heights: list[int]


class AudioOut(BaseModel):
    available: bool


class ImageOut(BaseModel):
    index: int
    width: int | None
    height: int | None
    ext: str
    preview: str | None


class ClipOut(BaseModel):
    index: int
    label: str
    ext: str
    heights: list[int]
    preview: str | None


class InspectOut(BaseModel):
    id: str
    platform: str
    platform_label: str
    kind: Literal["video", "audio", "image", "carousel", "mixed"]
    title: str | None
    author: str | None
    duration_seconds: float | None
    warning: str | None
    truncated: bool
    video: VideoOut
    audio: AudioOut
    images: list[ImageOut]
    clips: list[ClipOut]
    cover: str | None


class JobOut(BaseModel):
    status: Literal["queued", "running", "done", "error"]
    progress: float
    error: str | None
    filename: str | None


class HealthOut(BaseModel):
    ok: bool
    yt_dlp: str | None
    gallery_dl: str | None
    ffmpeg: str | bool
    cookies: bool


class _RateLimiter:
    def __init__(self, limit: int, window: float) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > self.window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests from this address. Wait a minute and try again.",
                )
            bucket.append(now)
            if len(self._hits) > 10000:
                stale = [ip for ip, hits in self._hits.items() if not hits or now - hits[-1] > self.window]
                for ip in stale:
                    self._hits.pop(ip, None)


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    config.data_dir()
    queue: asyncio.Queue[str] = asyncio.Queue()
    app.state.queue = queue
    workers = start_workers(queue)
    cleanup = asyncio.create_task(cleaner(), name="cleanup")
    try:
        yield
    finally:
        cleanup.cancel()
        for task in workers:
            task.cancel()
        await asyncio.gather(cleanup, *workers, return_exceptions=True)


app = FastAPI(title="Media Downloader", lifespan=_lifespan)
_limiter = _RateLimiter(config.RATE_LIMIT_REQUESTS, config.RATE_LIMIT_WINDOW_SECONDS)


@app.get("/api/health", response_model=HealthOut)
async def health() -> HealthOut:
    payload = await asyncio.to_thread(tool_status)
    return HealthOut(
        ok=bool(payload.get("ok")),
        yt_dlp=_optional_str(payload.get("yt_dlp")),
        gallery_dl=_optional_str(payload.get("gallery_dl")),
        ffmpeg=_ffmpeg_status(payload.get("ffmpeg")),
        cookies=bool(payload.get("cookies")),
    )


@app.post("/api/inspect", response_model=InspectOut)
async def inspect(body: InspectIn, request: Request) -> dict:
    _limiter.check(_client_ip(request))
    try:
        public_http_url(body.url)
    except UnsafeUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    acquired = False
    try:
        await asyncio.wait_for(_inspect_slots.acquire(), timeout=30)
        acquired = True
    except TimeoutError as exc:
        raise HTTPException(
            status_code=429,
            detail="The downloader is busy. Try again in a moment.",
        ) from exc
    try:
        try:
            manifest = await asyncio.wait_for(
                asyncio.to_thread(build_manifest, body.url),
                timeout=config.INSPECT_TIMEOUT_SECONDS,
            )
        except UnsafeUrl as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except EngineError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(status_code=504, detail="The site took too long to respond.") from exc
    finally:
        if acquired:
            _inspect_slots.release()
    return manifest.public()


@app.post("/api/download")
async def download(body: DownloadIn, request: Request) -> dict[str, str]:
    _limiter.check(_client_ip(request))
    if body.index is not None and body.index < 0:
        raise HTTPException(status_code=422, detail="index must be zero or greater")
    if body.height is not None and (body.height <= 0 or body.height > 10000):
        raise HTTPException(status_code=422, detail="height is not a real video height")
    try:
        job = enqueue(body.manifest_id, body.action, body.index, body.height, body.audio)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="That listing expired. Inspect the URL again.",
        ) from exc
    except EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    queue = getattr(request.app.state, "queue", None)
    if queue is None:
        job.mark_error("Download workers are not running")
        raise HTTPException(status_code=503, detail="Download workers are not running")
    await queue.put(job.id)
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}", response_model=JobOut)
async def job_status(job_id: str) -> dict:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job")
    return job.public()


@app.get("/api/jobs/{job_id}/file")
async def job_file(job_id: str) -> FileResponse:
    job = _finished_job(job_id)
    return FileResponse(job.path, filename=job.filename or job.path.name)


@app.get("/api/previews/{manifest_id}/cover")
async def preview_cover(manifest_id: str) -> Response:
    manifest = get_manifest(manifest_id)
    if manifest is None or not manifest.cover_url:
        raise HTTPException(status_code=404, detail="Preview not found")
    return await _preview_response(manifest.cover_url)


@app.get("/api/previews/{manifest_id}/{index}")
async def preview_index(manifest_id: str, index: int) -> Response:
    if index < 0:
        raise HTTPException(status_code=404, detail="Preview not found")
    manifest = get_manifest(manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="Preview not found")
    source = manifest.preview_source(index)
    if not source:
        raise HTTPException(status_code=404, detail="Preview not found")
    return await _preview_response(source)


@app.get("/")
async def root() -> FileResponse:
    index = config.static_dir() / "index.html"
    if index.is_file():
        return FileResponse(index)
    raise HTTPException(status_code=404, detail="Frontend is not available yet")


@app.get("/{asset_path:path}")
async def static_asset(asset_path: str) -> FileResponse:
    root = config.static_dir()
    if not root.is_dir() or not asset_path or asset_path == "api" or asset_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    candidate = (root / asset_path).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Not found") from exc
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(candidate)


def _finished_job(job_id: str) -> Job:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job")
    if job.status != "done" or job.path is None or job.filename is None:
        raise HTTPException(status_code=409, detail="The file is not ready")
    path = job.path.resolve()
    root = config.data_dir().resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404, detail="The file is gone")
    return job


async def _preview_response(url: str) -> Response:
    try:
        body, media_type = await asyncio.wait_for(
            asyncio.to_thread(
                read_preview,
                url,
                limit=config.PREVIEW_MAX_BYTES,
                timeout=config.PREVIEW_TIMEOUT_SECONDS,
            ),
            timeout=config.PREVIEW_TIMEOUT_SECONDS + 5,
        )
    except UnsafeUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PreviewError as exc:
        status = 413 if "too large" in str(exc).lower() else 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Preview request timed out") from exc
    return Response(
        content=body,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _ffmpeg_status(value: object) -> str | bool:
    if isinstance(value, str) and value:
        return value
    return False
