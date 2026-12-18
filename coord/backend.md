# Backend

Local FastAPI app. The process entry point is `app.main:app` (`uvicorn app.main:app --host 127.0.0.1 --port 8080`). This worker did not start the server and did not run pytest.

## Modules

- `app/__init__.py` — package marker
- `app/config.py` — `DATA_DIR`, `COOKIES_FILE`, `FFMPEG_PATH`, size and time limits
- `app/safety.py` — `public_http_url`, `UnsafeUrl`, preview fetch
- `app/detect.py` — `detect_platform`, YouTube collection check
- `app/engines.py` — yt-dlp library calls, gallery-dl subprocess, `parse_gallery_dump`
- `app/manifest.py` — 30-minute in-memory listings
- `app/pdfutil.py` — `images_to_pdf`
- `app/jobs.py` — asyncio queue, two workers, download actions
- `app/main.py` — HTTP routes and static hosting

gallery-dl is never imported. Inspect and download run `[sys.executable, "-m", "gallery_dl", ...]`. `--cookies` is added only when `COOKIES_FILE` is an existing file.

## Pinned versions

Runtime (`requirements.txt`), installed into `.venv` with Python 3.13.1:

- fastapi 0.168.3
- uvicorn[standard] 0.58.0
- yt-dlp 2026.12.12
- gallery-dl 1.32.22
- img2pdf 0.6.3
- pillow 13.0.0

Dev (`requirements-dev.txt`):

- pytest 9.2.0
- httpx 0.29.0

Transitive runtime packages are pinned in `requirements.txt` as well. ffmpeg on this machine is 8.1.1 at `/opt/homebrew/bin/ffmpeg`.

## Environment

- `DATA_DIR` — download root. Default `<project>/data`. Docker already sets `/data`.
- `COOKIES_FILE` — Netscape cookies file. Used only when the path is an existing file.
- `FFMPEG_PATH` — optional override. Otherwise `/opt/homebrew/bin/ffmpeg` when that binary exists, then `ffmpeg` on `PATH`. The Docker image does not need a Dockerfile change for this.

## API notes

- `GET /api/health` returns `ok` (bool), `yt_dlp` and `gallery_dl` (version string or null), `ffmpeg` (version string, or `false` when it is missing), and `cookies` (bool). `ok` is true only when all three tools are available. `ffmpeg: false` is what the page uses to disable MP3.
- Inspect `preview` and `cover` are same-origin paths, or null. Image and clip `index` values do not overlap. A single video or audio item is not repeated in `clips`; the video and audio objects describe it, and `action: "file"` with no index downloads that item. Multiple clips are listed and downloaded by the `index` the inspect response returned. `height` selects a listed video height.
- `progress` on a job is a fraction from 0 to 1.
- Listings and files under `DATA_DIR` expire after 30 minutes. At most 20 items are listed. At most 4 video heights, highest first. A download stops around 800 MB. Previews stop around 12 MB.
- Pillow's pixel cap is 40,000,000.
- Login, cookie, private, or unauthorized failures tell the operator the post looks private or the site refused an anonymous request, and mention `COOKIES_FILE`.
- `parse_gallery_dump` exposes `.errors` (list of messages) and `.error` (the first message, or null). `tests/test_gallery.py` reads `.error`.

## Engine choice

- YouTube, Vimeo, Twitch, SoundCloud: yt-dlp only. `noplaylist` is false only for an obvious YouTube collection (`list=` without `v=`, `/playlist`, `/channel/`, `/c/`, `/@`, `/user/`). `playlistend` is 20.
- Instagram, X, Facebook, LinkedIn, TikTok, Pinterest, Reddit, Threads, Bluesky: both engines. If gallery-dl returns more images than yt-dlp, the listing keeps gallery-dl images and yt-dlp videos. One gallery image plus one video is a cover, not a carousel.
- Snapchat and other hosts: yt-dlp, then gallery-dl if yt-dlp fails or returns no images.
- Downloads re-extract. A stored manifest keeps the engine and index, not a promise that a CDN URL still works.

## Not finished here

- Pytest was left for the packaging worker. A manual import and contract check passed (safety, gallery dump, PDF, health, loopback inspect). No live social-site download was run.
- `tests/test_detect.py` expects the X/Twitter label to be `Twitter`. This backend returns `X`, which is the label in the backend contract. That assertion will fail until the test expects `X`. The platform key remains `twitter`.
- `app/errors.py` and `app/preview.py` were already in the tree. The server does not import them. Preview fetches use the stdlib so the runtime install does not need httpx. `app/preview.py` imports httpx, which is only in `requirements-dev.txt`.
- Docker was not built. The image is Python 3.12 and this venv is 3.13. The app code does not use 3.13-only syntax. Wheels were not installed inside the image.
