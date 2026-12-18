"""Reject URLs that must not be fetched, and download small previews."""

import ipaddress
import socket
import urllib.error
import urllib.request
from collections.abc import Sequence
from urllib.parse import urljoin, urlsplit

MAX_URL_LENGTH = 4096
_PREVIEW_REDIRECTS = 4


class UnsafeUrl(ValueError):
    """The URL is not a public http(s) address."""


class PreviewError(ValueError):
    """A stored preview could not be fetched safely."""


def public_http_url(url: str) -> str:
    """Return ``url`` when it is a public http(s) URL.

    Raises ``UnsafeUrl`` for other schemes, embedded credentials, localhost,
    ``.local`` names, overlong strings, and any host that is not a global IP.
    """
    if not isinstance(url, str) or not url.strip():
        raise UnsafeUrl("URL is empty")
    if len(url) > MAX_URL_LENGTH:
        raise UnsafeUrl("URL is too long")
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise UnsafeUrl("URL contains invalid characters")

    cleaned = url.strip()
    parts = urlsplit(cleaned)
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise UnsafeUrl("Only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrl("URLs with a username or password are not allowed")

    host = parts.hostname
    if not host:
        raise UnsafeUrl("URL has no host")
    if _is_local_name(host):
        raise UnsafeUrl("Local hostnames are not allowed")

    literal = _literal_ip(host)
    if literal is not None:
        if not _is_global(literal):
            raise UnsafeUrl("Host is not a global IP address")
        return cleaned

    _require_global_resolution(host)
    return cleaned


def read_preview(url: str, *, limit: int, timeout: float) -> tuple[bytes, str]:
    """Fetch one image URL after a fresh SSRF check. Does not follow open redirects."""
    current = public_http_url(url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    )
    for _ in range(_PREVIEW_REDIRECTS):
        request = urllib.request.Request(
            current,
            headers={
                "User-Agent": "media-downloader/1.0",
                "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
            },
            method="GET",
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                content_type = response.headers.get_content_type()
                body = _read_limited(response, limit)
        except _Redirect as redirect:
            current = public_http_url(urljoin(current, redirect.location))
            continue
        except urllib.error.HTTPError as exc:
            raise PreviewError(f"Preview request failed ({exc.code})") from exc
        except (TimeoutError, urllib.error.URLError, socket.timeout) as exc:
            raise PreviewError("Preview request timed out") from exc
        media_type = _image_media_type(body, content_type)
        if media_type is None:
            raise PreviewError("Preview is not an image")
        return body, media_type
    raise PreviewError("Preview redirected too many times")


class _Redirect(Exception):
    def __init__(self, location: str) -> None:
        super().__init__(location)
        self.location = location


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        try:
            fp.close()
        except Exception:
            pass
        raise _Redirect(newurl)


def _read_limited(response: object, limit: int) -> bytes:
    header = getattr(response, "headers", None)
    if header is not None:
        declared = header.get("Content-Length")
        if isinstance(declared, str) and declared.isdigit() and int(declared) > limit:
            raise PreviewError("Preview is too large")
    chunks: list[bytes] = []
    total = 0
    while True:
        block = response.read(64 * 1024)  # type: ignore[attr-defined]
        if not block:
            break
        total += len(block)
        if total > limit:
            raise PreviewError("Preview is too large")
        chunks.append(block)
    return b"".join(chunks)


def _image_media_type(data: bytes, content_type: str) -> str | None:
    sniffed = _sniff_image(data)
    if content_type.startswith("image/") and content_type != "image/svg+xml":
        return sniffed or content_type
    return sniffed


def _sniff_image(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None


def _is_local_name(host: str) -> bool:
    name = host.lower().rstrip(".")
    if name in {"localhost", "local", "localhost.localdomain"}:
        return True
    return name.endswith(".localhost") or name.endswith(".local")


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    bare = host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(bare)
    except ValueError:
        pass
    if bare.isdigit():
        number = int(bare)
        if number > 0xFFFFFFFF:
            raise UnsafeUrl("Host is not a global IP address")
        return ipaddress.IPv4Address(number)
    lowered = bare.lower()
    if lowered.startswith("0x"):
        try:
            number = int(lowered, 16)
        except ValueError:
            return None
        if number > 0xFFFFFFFF:
            raise UnsafeUrl("Host is not a global IP address")
        return ipaddress.IPv4Address(number)
    return None


def _is_global(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global)


def _require_global_resolution(host: str) -> None:
    try:
        infos: Sequence[tuple] = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeUrl("Could not resolve host") from exc
    if not infos:
        raise UnsafeUrl("Could not resolve host")
    for info in infos:
        address = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise UnsafeUrl("Could not resolve host") from exc
        if not _is_global(ip):
            raise UnsafeUrl("Host is not a global IP address")
