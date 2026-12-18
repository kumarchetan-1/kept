# Media downloader

Local app that fetches a public page and saves its media.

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

## Limits

The app fetches public pages only. The user is responsible for rights. Files expire after 30 minutes. A single process queue can later move to Redis plus object storage. One request saves at most 20 items.

## Docker

```bash
docker compose up --build
```

The `kept` service listens on port 8080 and stores files in the `kept-data` volume mounted at `/data`. To send cookies, uncomment the `COOKIES_FILE` environment entry and the cookies file mount in `docker-compose.yml`.
