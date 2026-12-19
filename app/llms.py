"""Model notes for Kept: raw llms.txt plus the browser HTML page."""

from fastapi import Request

from app import config

LIVE_BASE_URL = "https://kept-amber-pine-1684.fly.dev"


def llms_wants_html(request: Request) -> bool:
    raw = request.query_params.get("raw", "").strip().lower()
    if raw in {"1", "true", "yes", "md", "markdown", "plain", "txt"}:
        return False
    accept = request.headers.get("accept", "")
    if not accept:
        return False
    html_q = 0.0
    plain_q = 0.0
    markdown_q = 0.0
    for part in accept.split(","):
        media, _, rest = part.strip().partition(";")
        media = media.strip().lower()
        quality = 1.0
        if "q=" in rest:
            try:
                quality = float(rest.split("q=", 1)[1].split(";", 1)[0])
            except ValueError:
                quality = 1.0
        if media in {"text/html", "application/xhtml+xml"}:
            html_q = max(html_q, quality)
        elif media == "text/plain":
            plain_q = max(plain_q, quality)
        elif media in {"text/markdown", "text/x-markdown"}:
            markdown_q = max(markdown_q, quality)
    if html_q <= 0:
        return False
    if max(plain_q, markdown_q) > html_q:
        return False
    return True


def llms_text() -> str:
    base = LIVE_BASE_URL
    rate = config.RATE_LIMIT_REQUESTS
    window = int(config.RATE_LIMIT_WINDOW_SECONDS)
    batch_cap = config.BATCH_CAP
    list_cap = config.PLAYLIST_CAP
    ttl_minutes = int(config.DATA_TTL_SECONDS // 60)
    max_mb = int(config.MAX_DOWNLOAD_BYTES // (1024 * 1024))
    height = config.BATCH_VIDEO_HEIGHT
    return f"""# Kept

> Kept saves public media from a URL. Any model can use the HTTP API or MCP tools without the HTML page.

Base URL: {base}

No API key is required for this public demo. Public http and https URLs only. The same SSRF rules as the website apply. This service does not collect cookies from visitors.

- [OpenAPI schema]({base}/openapi.json): Machine-readable description of the HTTP API
- [MCP over HTTP]({base}/mcp): Streamable HTTP MCP endpoint
- [Raw llms.txt]({base}/llms.txt): These notes as markdown for models
- [Kept website]({base}/): Browser page for people

## Single link

Inspect one public URL, then start a download from the listing id. Send `Content-Type: application/json`.

- [Inspect a URL]({base}/api/inspect): POST `{{"url": "https://soundcloud.com/forss/flickermood"}}`. Returns `id`, `platform`, `kind`, `title`, and the available video, audio, images, or clips.
- [Start a download]({base}/api/download): POST `{{"manifest_id": "<id from inspect>", "action": "file"}}`. `action` is `file`, `audio`, `zip`, or `pdf`. Optional fields: `index`, `height`, and `audio` (`mp3` or `original`). Returns `job_id`.

## Batch

A batch accepts a YouTube playlist or a list of media URLs. Cap: {batch_cap} items. If a playlist is longer, only the first {batch_cap} are processed and the response says so. Playlist videos download as the best video up to {height}p unless `audio_only` is true. One failed item does not cancel the rest. Successful files arrive as a ZIP.

- [Inspect a batch]({base}/api/batch/inspect): POST `{{"urls": ["https://soundcloud.com/forss/flickermood", "https://upload.wikimedia.org/wikipedia/commons/4/47/PNG_transparency_demonstration_1.png"]}}`. A single playlist URL is also accepted as `{{"url": "https://www.youtube.com/playlist?list=PLxxxxxxxx"}}`. Optional fields: `text`, `playlist`, `audio_only`, and `audio`.
- [Batch status]({base}/api/batch/{{batch_id}}): GET per-item inspect status.
- [Download a batch]({base}/api/batch/download): POST `{{"urls": ["https://soundcloud.com/forss/flickermood"], "audio_only": false}}`. Returns `job_id`, `truncated`, `warning`, `cap`, and `count`.

## Jobs

- [Job status]({base}/api/jobs/{{job_id}}): GET `status`, `progress`, `error`, and `filename`. Status is `queued`, `running`, `done`, or `error`. Batch jobs also return `kind`, `truncated`, `warning`, and `items`.
- [Job file]({base}/api/jobs/{{job_id}}/file): GET the finished file when status is `done`.

## MCP

- [MCP over HTTP]({base}/mcp): Connect a model to this endpoint.
- Local MCP: `KEPT_BASE_URL={base} python -m app.mcp_server`

Tools:

- `inspect_url`: Inspect one public media URL. Argument: `url`.
- `download_url`: Inspect one URL, download it, and return the job id and file URL. Arguments: `url`, optional `audio_only`, optional `height`.
- `inspect_batch`: Inspect a YouTube playlist or a list of media URLs. Caps a batch at {batch_cap} items. Arguments: `urls`, `url`, `playlist`.
- `download_batch`: Download a playlist or URL list. One failure does not cancel the rest. Returns a ZIP of successes. Arguments: `urls`, `url`, `playlist`, `audio_only`.

Each tool returns structured JSON with title, platform, kind, job id, file URL, and per-item errors when they apply.

## Limits

- Rate limit: {rate} requests per {window} seconds per client address.
- A single inspect lists at most {list_cap} items.
- A batch saves at most {batch_cap} items.
- Playlist batch videos download up to {height}p unless audio only.
- Listings and files expire after {ttl_minutes} minutes.
- A download stops around {max_mb} MB.
- Public http and https URLs only.
"""
