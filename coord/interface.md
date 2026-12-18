# Kept web interface

Files:

- `static/index.html`
- `static/styles.css`
- `static/app.js`

The API contract is enough for this page. No backend change is required for the UI.

How the page calls it:

- `POST /api/inspect` with `{"url": "<absolute http(s) URL>"}`. The returned `id` is sent later as `manifest_id`.
- Main video uses `action: "file"`. Best omits `height`. Each `video.heights` value is sent as `height`. No `index`, because the video object does not include one.
- Audio uses `action: "audio"` with `audio: "mp3"` or `audio: "original"`.
- One image uses `action: "file"` and that image's `index`.
- ZIP is `action: "zip"`. PDF is `action: "pdf"`. Both are shown when `images` is not empty, and neither sends `index`.
- A clip uses `action: "file"`, that clip's `index`, and `height` only when a listed height is chosen.
- The page polls `GET /api/jobs/{job_id}` about every 800ms. On `done`, it navigates to `/api/jobs/{job_id}/file`.
- `preview` and `cover` are loaded only when they are root-relative (`/path`) or on the page's own origin.
- `progress` from 0 through 1 is treated as a fraction. A number above 1, or a string ending in `%`, is treated as a percent. The value `1` is shown as 100%.
- `truncated: true` is shown as "Only part of this post was returned." A non-empty string is shown as written.
- `ffmpeg: false` shows "Audio conversion and some video merges need ffmpeg." and disables MP3. Original audio stays available.
- Health strings and numbers are printed as versions (`yt-dlp 2025.10.14`). `true` prints the engine name. `false` prints "unavailable", except ffmpeg as above.

Stylesheet and script paths are relative, so these three files can be mounted together at `/`. API paths are root-absolute.
