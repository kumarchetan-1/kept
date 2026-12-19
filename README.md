# Kept

Local app that fetches a public page and saves its media. The live demo is https://kept-amber-pine-1684.fly.dev/.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

## Run

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Open http://127.0.0.1:8080.

## Engines

- **yt-dlp** downloads video and audio.
- **gallery-dl** downloads carousel images.
- **img2pdf** builds the PDF from those images.

## Cookies

Instagram and LinkedIn sometimes refuse anonymous requests. Set `COOKIES_FILE` to the operator's own Netscape `cookies.txt`.

## Batch

The page has a **Playlist or a list of media links** section at the bottom. It accepts a YouTube playlist, or a list of media links, one URL per line. A batch saves at most 25 items. If a playlist is longer, only the first 25 are used. Playlist videos download as the best quality up to 720p unless you choose audio only. One failed item does not cancel the rest. Successful files are packed into a ZIP.

- `POST /api/batch/inspect` with `{"urls": ["https://…", "https://…"]}` or a single playlist URL in `url`
- `GET /api/batch/{batch_id}` for per-item inspect status
- `POST /api/batch/download` with the same URL body
- `GET /api/jobs/{job_id}` then `GET /api/jobs/{job_id}/file` for the ZIP

## AI and MCP

Any model can use Kept without the HTML page.

- OpenAPI: `/openapi.json`
- Model notes: `/llms.txt`
- MCP over HTTP on the live app: `https://kept-amber-pine-1684.fly.dev/mcp`
- Local MCP server:

```bash
KEPT_BASE_URL=https://kept-amber-pine-1684.fly.dev python -m app.mcp_server
```

MCP tools: `inspect_url`, `download_url`, `inspect_batch`, `download_batch`. Each tool returns structured JSON with title, platform, kind, job id, file URL, and per-item errors when they apply.

No API key is required for the public demo. The rate limit is 60 requests per 60 seconds per client address.

## Limits

The app fetches public pages only. The user is responsible for rights. Files expire after 30 minutes. A single process queue can later move to Redis plus object storage. One single-link request lists at most 20 items. A batch saves at most 25 items.

## Docker

```bash
docker compose up --build
```

The `kept` service listens on port 8080 and stores files in the `kept-data` volume mounted at `/data`. To send cookies, uncomment the `COOKIES_FILE` environment entry and the cookies file mount in `docker-compose.yml`.

## CI/CD

GitHub Actions runs on pull requests and on pushes to `main`.

On a pull request, the workflow installs Python dependencies, installs ffmpeg, and runs pytest. Pull requests do not deploy.

On a push to `main`, the same tests run first. If they pass, the workflow deploys the app to Fly with `flyctl deploy --remote-only`.

Deploy needs the `FLY_API_TOKEN` repository secret.

Watch a run with:

```bash
gh run list
```

The live app is https://kept-amber-pine-1684.fly.dev/.

