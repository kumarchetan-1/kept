import httpx

from app.config import PREVIEW_MAX_BYTES
from app.errors import AppError
from app.safety import public_http_url

_REDIRECTS = {301, 302, 303, 307, 308}


def fetch_preview(url: str) -> tuple[bytes, str]:
    current = url
    with httpx.Client(timeout=20.0, follow_redirects=False) as client:
        for _hop in range(5):
            public_http_url(current)
            try:
                response = client.get(current)
            except httpx.HTTPError as exc:
                raise AppError("The preview image could not be loaded.") from exc
            if response.status_code in _REDIRECTS:
                location = response.headers.get("location")
                if not location:
                    raise AppError("The preview image could not be loaded.")
                current = str(httpx.URL(current).join(location))
                continue
            if response.status_code >= 400:
                raise AppError("The preview image could not be loaded.")
            body = _read_capped(response)
            media = _sniff_image(body)
            if media is None:
                raise AppError("The preview was not an image.")
            return body, media
    raise AppError("The preview image could not be loaded.")


def _read_capped(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > PREVIEW_MAX_BYTES:
            raise AppError("The preview image is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


def _sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and b"WEBP" in data[:16]:
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None
