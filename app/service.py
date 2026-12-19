"""Shared inspect, download, and batch operations for HTTP and MCP."""

import asyncio
import threading
import time
import uuid
from collections import deque

from fastapi import HTTPException

from app import config
from app.batch import collect_batch_urls, expand_batch_urls
from app.engines import EngineError
from app.jobs import AudioMode, BatchJob, DownloadAction, enqueue, get_job, store_job
from app.manifest import Manifest, build_manifest
from app.safety import UnsafeUrl, public_http_url

inspect_slots = asyncio.Semaphore(config.INSPECT_CONCURRENCY)
_batch_lock = threading.Lock()
_batches: dict[str, "BatchInspect"] = {}


class RateLimiter:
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


limiter = RateLimiter(config.RATE_LIMIT_REQUESTS, config.RATE_LIMIT_WINDOW_SECONDS)


class BatchInspect:
    def __init__(
        self,
        urls: list[str],
        *,
        truncated: bool,
        warning: str | None,
        cap: int,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.created = time.time()
        self.status = "queued"
        self.urls = list(urls)
        self.truncated = truncated
        self.warning = warning
        self.cap = cap
        self.error: str | None = None
        self.items: list[dict] = [
            {
                "url": url,
                "status": "queued",
                "title": None,
                "platform": None,
                "platform_label": None,
                "kind": None,
                "manifest_id": None,
                "error": None,
            }
            for url in self.urls
        ]
        self._lock = threading.Lock()

    def public(self) -> dict:
        with self._lock:
            return {
                "id": self.id,
                "status": self.status,
                "truncated": self.truncated,
                "warning": self.warning,
                "cap": self.cap,
                "error": self.error,
                "items": [dict(item) for item in self.items],
            }

    def set_item(self, index: int, **fields: object) -> None:
        with self._lock:
            if 0 <= index < len(self.items):
                self.items[index].update(fields)

    def mark_running(self) -> None:
        with self._lock:
            self.status = "running"

    def mark_done(self) -> None:
        with self._lock:
            self.status = "done"

    def mark_error(self, message: str) -> None:
        with self._lock:
            self.status = "error"
            self.error = message


def prepare_batch(
    *,
    urls: list[str] | str | None = None,
    url: str | None = None,
    text: str | None = None,
    playlist: bool = False,
) -> tuple[list[str], bool, str | None]:
    collected = collect_batch_urls(urls=urls, url=url, text=text)
    if not collected:
        raise HTTPException(status_code=422, detail="Add at least one public URL.")
    return expand_batch_urls(collected, mark_as_playlist=playlist, cap=config.BATCH_CAP)


async def inspect_one(url: str) -> Manifest:
    try:
        public_http_url(url)
    except UnsafeUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    acquired = False
    try:
        await asyncio.wait_for(inspect_slots.acquire(), timeout=30)
        acquired = True
    except TimeoutError as exc:
        raise HTTPException(
            status_code=429,
            detail="The downloader is busy. Try again in a moment.",
        ) from exc
    try:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(build_manifest, url),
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
            inspect_slots.release()


def start_batch_inspect(urls: list[str], truncated: bool, warning: str | None) -> BatchInspect:
    batch = BatchInspect(urls, truncated=truncated, warning=warning, cap=config.BATCH_CAP)
    with _batch_lock:
        _purge_batches(time.time())
        _batches[batch.id] = batch
    asyncio.create_task(_run_batch_inspect(batch), name=f"batch-inspect-{batch.id}")
    return batch


def get_batch(batch_id: str) -> BatchInspect | None:
    with _batch_lock:
        _purge_batches(time.time())
        return _batches.get(batch_id)


async def start_batch_download(
    urls: list[str],
    *,
    playlist: bool,
    audio_only: bool,
    audio: AudioMode | None,
    truncated: bool,
    warning: str | None,
    queue: asyncio.Queue[str] | None,
) -> BatchJob:
    job = BatchJob(
        urls,
        mark_as_playlist=playlist,
        audio_only=audio_only,
        audio_mode=audio or "original",
        truncated=truncated,
        warning=warning,
    )
    store_job(job)
    if queue is None:
        job.mark_error("Download workers are not running")
        raise HTTPException(status_code=503, detail="Download workers are not running")
    await queue.put(job.id)
    return job


async def start_single_download(
    manifest_id: str,
    action: DownloadAction,
    index: int | None,
    height: int | None,
    audio: AudioMode | None,
    queue: asyncio.Queue[str] | None,
):
    try:
        job = enqueue(manifest_id, action, index, height, audio)
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail="That listing expired. Inspect the URL again.",
        ) from exc
    except EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if queue is None:
        job.mark_error("Download workers are not running")
        raise HTTPException(status_code=503, detail="Download workers are not running")
    await queue.put(job.id)
    return job


async def wait_for_batch(batch_id: str, timeout: float = 600) -> dict:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        batch = get_batch(batch_id)
        if batch is None:
            return {"error": "Unknown batch", "id": batch_id}
        payload = batch.public()
        if payload["status"] in {"done", "error"}:
            return payload
        await asyncio.sleep(0.4)
    batch = get_batch(batch_id)
    if batch is None:
        return {"error": "Unknown batch", "id": batch_id}
    payload = batch.public()
    payload["error"] = payload.get("error") or "The batch inspect is still running."
    return payload


async def wait_for_job(job_id: str, timeout: float = 600) -> dict:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        job = get_job(job_id)
        if job is None:
            return {"error": "Unknown job", "job_id": job_id}
        payload = job.public()
        payload["job_id"] = job_id
        if payload["status"] in {"done", "error"}:
            if payload["status"] == "done":
                payload["file_url"] = f"/api/jobs/{job_id}/file"
            return payload
        await asyncio.sleep(0.4)
    job = get_job(job_id)
    if job is None:
        return {"error": "Unknown job", "job_id": job_id}
    payload = job.public()
    payload["job_id"] = job_id
    payload["error"] = payload.get("error") or "The download is still running."
    return payload


async def _run_batch_inspect(batch: BatchInspect) -> None:
    batch.mark_running()
    try:
        for index, url in enumerate(batch.urls):
            batch.set_item(index, status="running")
            try:
                manifest = await inspect_one(url)
            except HTTPException as exc:
                detail = exc.detail if isinstance(exc.detail, str) else "That link could not be read."
                batch.set_item(index, status="error", error=detail)
                continue
            except Exception as exc:
                batch.set_item(index, status="error", error=str(exc))
                continue
            public = manifest.public()
            batch.set_item(
                index,
                status="ok",
                title=public.get("title"),
                platform=public.get("platform"),
                platform_label=public.get("platform_label"),
                kind=public.get("kind"),
                manifest_id=public.get("id"),
                error=None,
            )
        batch.mark_done()
    except Exception as exc:
        batch.mark_error(str(exc))


def _purge_batches(now: float) -> None:
    expired = [
        key
        for key, batch in _batches.items()
        if now - batch.created > config.MANIFEST_TTL_SECONDS
    ]
    for key in expired:
        del _batches[key]
