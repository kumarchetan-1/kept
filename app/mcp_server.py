"""MCP tools for Kept. Run locally with ``python -m app.mcp_server``."""

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urljoin

from fastapi import HTTPException
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app.batch_jobs import choose_batch_download
from app.manifest import get_manifest
from app.service import (
    inspect_one,
    limiter,
    prepare_batch,
    start_batch_download,
    start_batch_inspect,
    start_single_download,
    wait_for_batch,
    wait_for_job,
)

TOOL_NAMES = ("inspect_url", "download_url", "inspect_batch", "download_batch")
LIVE_BASE_URL = "https://kept-amber-pine-1684.fly.dev"

mcp = MCPServer(
    "Kept",
    title="Kept",
    description="Inspect and download public media, including batches and YouTube playlists.",
    instructions=(
        "Use inspect_url or inspect_batch before download_url or download_batch. "
        "Public http and https URLs only. No API key. Rate limit: 60 requests per minute."
    ),
)

_inprocess = False
_queue: asyncio.Queue[str] | None = None


def enable_inprocess(queue: asyncio.Queue[str] | None) -> None:
    global _inprocess, _queue
    _inprocess = True
    _queue = queue


def disable_inprocess() -> None:
    global _inprocess, _queue
    _inprocess = False
    _queue = None


class McpHttpApp:
    """ASGI wrapper so the live app can rebuild MCP after a lifespan restart."""

    def __init__(self) -> None:
        self.app = None

    def rebuild(self):
        self.app = http_app()
        return self.app

    async def __call__(self, scope, receive, send):
        if self.app is None:
            self.rebuild()
        await self.app(scope, receive, send)


def http_app():
    security = TransportSecuritySettings(
        allowed_hosts=[
            "kept-amber-pine-1684.fly.dev",
            "kept-amber-pine-1684.fly.dev:*",
            "localhost",
            "localhost:*",
            "127.0.0.1",
            "127.0.0.1:*",
            "testserver",
            "testserver:*",
        ],
        allowed_origins=[
            "https://kept-amber-pine-1684.fly.dev",
            "http://localhost:8080",
            "http://127.0.0.1:8080",
            "http://testserver",
        ],
    )
    return mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )


def _base_url() -> str:
    raw = os.environ.get("KEPT_BASE_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    return LIVE_BASE_URL


def _public_file_url(path: str | None) -> str | None:
    if not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return urljoin(_base_url() + "/", path.lstrip("/"))


@mcp.tool()
async def inspect_url(url: str) -> dict[str, Any]:
    """Inspect one public media URL and return title, platform, kind, and listing id."""
    if _inprocess:
        try:
            limiter.check("mcp")
            manifest = await inspect_one(url)
        except HTTPException as exc:
            return {"error": str(exc.detail), "url": url}
        payload = manifest.public()
        return {
            "title": payload.get("title"),
            "platform": payload.get("platform"),
            "kind": payload.get("kind"),
            "id": payload.get("id"),
            "job_id": None,
            "file_url": None,
            "error": None,
            "manifest": payload,
        }
    return await asyncio.to_thread(_http_json, "POST", "/api/inspect", {"url": url})


@mcp.tool()
async def download_url(
    url: str,
    audio_only: bool = False,
    height: int | None = None,
) -> dict[str, Any]:
    """Inspect one URL, download it, and return the job id and file URL."""
    inspected = await inspect_url(url)
    if inspected.get("error") and not inspected.get("id") and not inspected.get("manifest"):
        return {
            "title": None,
            "platform": None,
            "kind": None,
            "job_id": None,
            "file_url": None,
            "error": inspected.get("error"),
        }
    manifest = inspected.get("manifest") if isinstance(inspected.get("manifest"), dict) else inspected
    manifest_id = manifest.get("id") if isinstance(manifest, dict) else None
    if not isinstance(manifest_id, str):
        return {
            "title": inspected.get("title"),
            "platform": inspected.get("platform"),
            "kind": inspected.get("kind"),
            "job_id": None,
            "file_url": None,
            "error": inspected.get("error") or "Inspect did not return a listing id.",
        }
    if _inprocess:
        try:
            limiter.check("mcp")
            stored = get_manifest(manifest_id)
            if stored is None:
                raise HTTPException(status_code=404, detail="That listing expired. Inspect the URL again.")
            action, chosen_height, audio = choose_batch_download(
                stored,
                audio_only=audio_only,
                audio_mode="original",
            )
            if audio_only and audio is None:
                audio = "original"
            if height is not None:
                chosen_height = height
            job = await start_single_download(manifest_id, action, None, chosen_height, audio, _queue)
            result = await wait_for_job(job.id)
        except HTTPException as exc:
            return {
                "title": manifest.get("title"),
                "platform": manifest.get("platform"),
                "kind": manifest.get("kind"),
                "job_id": None,
                "file_url": None,
                "error": str(exc.detail),
            }
        file_url = _public_file_url(result.get("file_url") if isinstance(result.get("file_url"), str) else None)
        return {
            "title": manifest.get("title"),
            "platform": manifest.get("platform"),
            "kind": manifest.get("kind"),
            "job_id": result.get("job_id"),
            "file_url": file_url,
            "error": result.get("error"),
            "status": result.get("status"),
            "filename": result.get("filename"),
        }
    body: dict[str, Any] = {"manifest_id": manifest_id, "action": "audio" if audio_only else "file"}
    if audio_only:
        body["audio"] = "original"
    elif height is not None:
        body["height"] = height
    elif manifest.get("kind") == "video":
        body["height"] = 720
    started = await asyncio.to_thread(_http_json, "POST", "/api/download", body)
    job_id = started.get("job_id")
    if not isinstance(job_id, str):
        return {
            "title": manifest.get("title"),
            "platform": manifest.get("platform"),
            "kind": manifest.get("kind"),
            "job_id": None,
            "file_url": None,
            "error": started.get("error") or started.get("detail") or "The download did not start.",
        }
    result = await asyncio.to_thread(_poll_job, job_id)
    file_path = f"/api/jobs/{job_id}/file" if result.get("status") == "done" else None
    return {
        "title": manifest.get("title"),
        "platform": manifest.get("platform"),
        "kind": manifest.get("kind"),
        "job_id": job_id,
        "file_url": _public_file_url(file_path),
        "error": result.get("error"),
        "status": result.get("status"),
        "filename": result.get("filename"),
    }


@mcp.tool()
async def inspect_batch(
    urls: list[str] | None = None,
    url: str | None = None,
    playlist: bool = False,
) -> dict[str, Any]:
    """Inspect a YouTube playlist or a list of media URLs. Caps a batch at 25 items."""
    body: dict[str, Any] = {"playlist": playlist}
    if urls:
        body["urls"] = urls
    if url:
        body["url"] = url
    if _inprocess:
        try:
            limiter.check("mcp")
            expanded, truncated, warning = await asyncio.to_thread(
                prepare_batch,
                urls=urls,
                url=url,
                playlist=playlist,
            )
            batch = start_batch_inspect(expanded, truncated, warning)
            payload = await wait_for_batch(batch.id)
        except HTTPException as exc:
            return {"error": str(exc.detail), "items": []}
        payload["file_url"] = None
        payload["job_id"] = None
        return payload
    started = await asyncio.to_thread(_http_json, "POST", "/api/batch/inspect", body)
    batch_id = started.get("id")
    if not isinstance(batch_id, str):
        return {"error": started.get("error") or started.get("detail") or "Batch inspect did not start.", "items": []}
    return await asyncio.to_thread(_poll_batch, batch_id)


@mcp.tool()
async def download_batch(
    urls: list[str] | None = None,
    url: str | None = None,
    playlist: bool = False,
    audio_only: bool = False,
) -> dict[str, Any]:
    """Download a playlist or URL list. One failure does not cancel the rest. Returns a ZIP of successes."""
    body: dict[str, Any] = {"playlist": playlist, "audio_only": audio_only}
    if urls:
        body["urls"] = urls
    if url:
        body["url"] = url
    if _inprocess:
        try:
            limiter.check("mcp")
            expanded, truncated, warning = await asyncio.to_thread(
                prepare_batch,
                urls=urls,
                url=url,
                playlist=playlist,
            )
            job = await start_batch_download(
                expanded,
                playlist=playlist,
                audio_only=audio_only,
                audio="original",
                truncated=truncated,
                warning=warning,
                queue=_queue,
            )
            result = await wait_for_job(job.id)
        except HTTPException as exc:
            return {
                "title": None,
                "platform": None,
                "kind": "batch",
                "job_id": None,
                "file_url": None,
                "error": str(exc.detail),
                "items": [],
            }
        file_url = _public_file_url(result.get("file_url") if isinstance(result.get("file_url"), str) else None)
        return {
            "title": "Kept batch",
            "platform": None,
            "kind": "batch",
            "job_id": result.get("job_id"),
            "file_url": file_url,
            "error": result.get("error"),
            "status": result.get("status"),
            "filename": result.get("filename"),
            "truncated": result.get("truncated"),
            "warning": result.get("warning"),
            "items": result.get("items") or [],
        }
    started = await asyncio.to_thread(_http_json, "POST", "/api/batch/download", body)
    job_id = started.get("job_id")
    if not isinstance(job_id, str):
        return {
            "title": None,
            "platform": None,
            "kind": "batch",
            "job_id": None,
            "file_url": None,
            "error": started.get("error") or started.get("detail") or "The batch download did not start.",
            "items": [],
        }
    result = await asyncio.to_thread(_poll_job, job_id)
    file_path = f"/api/jobs/{job_id}/file" if result.get("status") == "done" else None
    return {
        "title": "Kept batch",
        "platform": None,
        "kind": "batch",
        "job_id": job_id,
        "file_url": _public_file_url(file_path),
        "error": result.get("error"),
        "status": result.get("status"),
        "filename": result.get("filename"),
        "truncated": result.get("truncated"),
        "warning": result.get("warning"),
        "items": result.get("items") or [],
    }


def _http_json(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        _base_url() + path,
        data=data,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return {"error": raw or f"HTTP {exc.code}"}
        if isinstance(payload, dict):
            payload.setdefault("error", payload.get("detail") or f"HTTP {exc.code}")
            return payload
        return {"error": f"HTTP {exc.code}"}
    except urllib.error.URLError as exc:
        return {"error": f"Could not reach Kept: {exc.reason}"}
    if isinstance(payload, dict):
        return payload
    return {"error": "Kept returned a non-object response."}


def _poll_job(job_id: str) -> dict[str, Any]:
    started = time.monotonic()
    while time.monotonic() - started < 600:
        payload = _http_json("GET", f"/api/jobs/{job_id}")
        status = payload.get("status")
        if status in {"done", "error"} or payload.get("error") and status is None:
            return payload
        time.sleep(0.8)
    return {"status": "running", "error": "The download is still running.", "job_id": job_id}


def _poll_batch(batch_id: str) -> dict[str, Any]:
    started = time.monotonic()
    while time.monotonic() - started < 600:
        payload = _http_json("GET", f"/api/batch/{batch_id}")
        status = payload.get("status")
        if status in {"done", "error"}:
            return payload
        time.sleep(0.8)
    payload = _http_json("GET", f"/api/batch/{batch_id}")
    payload.setdefault("error", "The batch inspect is still running.")
    return payload


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
