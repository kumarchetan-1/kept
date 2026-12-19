"""HTTP API for inspecting and downloading public media."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel
from starlette.types import ASGIApp, Receive, Scope, Send

from app import config
from app.engines import EngineError, tool_status
from app.jobs import BatchJob, Job, cleaner, enqueue, get_job, start_workers
from app.llms import llms_text, llms_wants_html
from app.manifest import get_manifest
from app.mcp_server import McpHttpApp, disable_inprocess, enable_inprocess, mcp
from app.safety import PreviewError, UnsafeUrl, read_preview
from app.service import (
    get_batch,
    inspect_one,
    limiter,
    prepare_batch,
    start_batch_download,
    start_batch_inspect,
)

MCP_HTTP = McpHttpApp()
_RESERVED_ASSETS = {
    "api",
    "mcp",
    "llms.txt",
    "openapi.json",
    "docs",
    "redoc",
    "docs/oauth2-redirect",
    "privacy",
    "terms",
    "disclaimer",
    "contact",
}
_HTML_PAGES = {
    "privacy": "privacy.html",
    "terms": "terms.html",
    "disclaimer": "disclaimer.html",
    "contact": "contact.html",
}


class InspectIn(BaseModel):
    url: str


class DownloadIn(BaseModel):
    manifest_id: str
    action: Literal["file", "audio", "zip", "pdf"]
    index: int | None = None
    height: int | None = None
    audio: Literal["mp3", "original"] | None = None


class BatchIn(BaseModel):
    urls: list[str] | str | None = None
    url: str | None = None
    text: str | None = None
    playlist: bool = False
    audio_only: bool = False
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
    enable_inprocess(queue)
    MCP_HTTP.rebuild()
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        disable_inprocess()
        cleanup.cancel()
        for task in workers:
            task.cancel()
        await asyncio.gather(cleanup, *workers, return_exceptions=True)


app = FastAPI(
    title="Kept",
    description=(
        "Save public media from a URL. No API key is required. "
        "Requests are rate limited so one client cannot fill the disk."
    ),
    version="1.1.0",
    lifespan=_lifespan,
)


class _McpSlash:
    """Serve MCP at both /mcp and /mcp/."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
        await self.app(scope, receive, send)


app.add_middleware(_McpSlash)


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
    limiter.check(_client_ip(request))
    manifest = await inspect_one(body.url)
    return manifest.public()


@app.post("/api/download")
async def download(body: DownloadIn, request: Request) -> dict[str, str]:
    limiter.check(_client_ip(request))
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


@app.post("/api/batch/inspect")
async def batch_inspect(body: BatchIn, request: Request) -> dict:
    limiter.check(_client_ip(request))
    urls, truncated, warning = await asyncio.to_thread(
        prepare_batch,
        urls=body.urls,
        url=body.url,
        text=body.text,
        playlist=body.playlist,
    )
    batch = start_batch_inspect(urls, truncated, warning)
    return batch.public()


@app.get("/api/batch/{batch_id}")
async def batch_status(batch_id: str) -> dict:
    batch = get_batch(batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Unknown batch")
    return batch.public()


@app.post("/api/batch/download")
async def batch_download(body: BatchIn, request: Request) -> dict:
    limiter.check(_client_ip(request))
    urls, truncated, warning = await asyncio.to_thread(
        prepare_batch,
        urls=body.urls,
        url=body.url,
        text=body.text,
        playlist=body.playlist,
    )
    queue = getattr(request.app.state, "queue", None)
    job = await start_batch_download(
        urls,
        playlist=body.playlist,
        audio_only=body.audio_only,
        audio=body.audio,
        truncated=truncated,
        warning=warning,
        queue=queue,
    )
    return {
        "job_id": job.id,
        "truncated": truncated,
        "warning": warning,
        "cap": config.BATCH_CAP,
        "count": len(urls),
    }


@app.get("/api/jobs/{job_id}")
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


@app.api_route("/llms.txt", methods=["GET", "HEAD"], include_in_schema=False)
async def llms_txt(request: Request) -> Response:
    headers = {"Vary": "Accept", "Cache-Control": "no-cache"}
    if llms_wants_html(request):
        page = config.static_dir() / "llms.html"
        if not page.is_file():
            raise HTTPException(status_code=404, detail="Model notes are not available yet")
        if request.method == "HEAD":
            return HTMLResponse("", headers=headers)
        return FileResponse(
            page,
            media_type="text/html; charset=utf-8",
            headers=headers,
        )
    body = llms_text()
    if request.method == "HEAD":
        return PlainTextResponse("", media_type="text/plain; charset=utf-8", headers=headers)
    return PlainTextResponse(body, media_type="text/plain; charset=utf-8", headers=headers)


@app.get("/")
async def root() -> FileResponse:
    index = config.static_dir() / "index.html"
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    raise HTTPException(status_code=404, detail="Frontend is not available yet")


def _html_page(filename: str) -> FileResponse:
    page = config.static_dir() / filename
    if not page.is_file():
        raise HTTPException(status_code=404, detail="Page is not available yet")
    return FileResponse(
        page,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@app.api_route("/privacy", methods=["GET", "HEAD"], include_in_schema=False)
async def privacy_page() -> FileResponse:
    return _html_page(_HTML_PAGES["privacy"])


@app.api_route("/terms", methods=["GET", "HEAD"], include_in_schema=False)
async def terms_page() -> FileResponse:
    return _html_page(_HTML_PAGES["terms"])


@app.api_route("/disclaimer", methods=["GET", "HEAD"], include_in_schema=False)
async def disclaimer_page() -> FileResponse:
    return _html_page(_HTML_PAGES["disclaimer"])


@app.api_route("/contact", methods=["GET", "HEAD"], include_in_schema=False)
async def contact_page() -> FileResponse:
    return _html_page(_HTML_PAGES["contact"])


app.mount("/mcp", MCP_HTTP)


@app.get("/{asset_path:path}")
async def static_asset(asset_path: str) -> FileResponse:
    root = config.static_dir()
    if (
        not root.is_dir()
        or not asset_path
        or asset_path in _RESERVED_ASSETS
        or asset_path.startswith("api/")
        or asset_path.startswith("mcp/")
        or asset_path.startswith("docs/")
    ):
        raise HTTPException(status_code=404, detail="Not found")
    candidate = (root / asset_path).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Not found") from exc
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    headers = {}
    if candidate.suffix.lower() in {".js", ".css", ".html"}:
        headers["Cache-Control"] = "no-cache"
    return FileResponse(candidate, headers=headers)


def _finished_job(job_id: str) -> Job | BatchJob:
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

