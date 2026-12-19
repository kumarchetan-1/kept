"""Map a page URL to a platform key and label."""

from urllib.parse import parse_qs, urlsplit

_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "twitter": "X",
    "facebook": "Facebook",
    "linkedin": "LinkedIn",
    "reddit": "Reddit",
    "pinterest": "Pinterest",
    "vimeo": "Vimeo",
    "twitch": "Twitch",
    "soundcloud": "SoundCloud",
    "threads": "Threads",
    "bluesky": "Bluesky",
    "snapchat": "Snapchat",
    "other": "Web",
}

_HOSTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("youtube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("instagram", ("instagram.com", "instagr.am")),
    ("tiktok", ("tiktok.com",)),
    ("twitter", ("twitter.com", "x.com", "t.co")),
    ("facebook", ("facebook.com", "fb.com", "fb.watch", "fb.me")),
    ("linkedin", ("linkedin.com", "lnkd.in")),
    ("reddit", ("reddit.com", "redd.it")),
    ("vimeo", ("vimeo.com",)),
    ("twitch", ("twitch.tv",)),
    ("soundcloud", ("soundcloud.com",)),
    ("threads", ("threads.net", "threads.com")),
    ("bluesky", ("bsky.app", "bsky.social")),
    ("snapchat", ("snapchat.com",)),
)


def detect_platform(url: str) -> tuple[str, str]:
    """Return ``(key, label)`` for a page URL. Unknown hosts are ``other`` / ``Web``."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if _is_pinterest(host):
        return "pinterest", _LABELS["pinterest"]
    for key, domains in _HOSTS:
        if any(_matches(host, domain) for domain in domains):
            return key, _LABELS[key]
    return "other", _LABELS["other"]


def is_youtube_collection(url: str) -> bool:
    """True for a YouTube playlist, channel, or list URL that is not one video."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    youtube = any(
        _matches(host, domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )
    if not youtube:
        return False
    path = parts.path or "/"
    query = parse_qs(parts.query)
    if "list" in query and "v" not in query:
        return True
    return (
        path == "/playlist"
        or path.startswith("/playlist/")
        or path.startswith("/channel/")
        or path.startswith("/c/")
        or path.startswith("/user/")
        or path.startswith("/@")
    )


def is_youtube_playlist(url: str) -> bool:
    """True for a YouTube playlist URL that should expand to its entries."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    youtube = any(
        _matches(host, domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )
    if not youtube:
        return False
    path = parts.path or "/"
    query = parse_qs(parts.query)
    list_ids = [value for value in query.get("list", []) if value.strip()]
    if path == "/playlist" or path.startswith("/playlist/"):
        return True
    if not list_ids or "v" in query:
        return False
    if _matches(host, "youtu.be") and path not in {"", "/"}:
        return False
    if path == "/watch" or path.startswith("/shorts/") or path.startswith("/embed/") or path.startswith("/live/"):
        return False
    return True


def is_youtube_watch_with_playlist(url: str) -> bool:
    """True for a YouTube watch URL that also carries a playlist id."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    youtube = any(
        _matches(host, domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )
    if not youtube:
        return False
    query = parse_qs(parts.query)
    list_ids = [value for value in query.get("list", []) if value.strip()]
    if not list_ids:
        return False
    video_ids = [value for value in query.get("v", []) if value.strip()]
    if video_ids:
        return True
    path = (parts.path or "/").rstrip("/")
    if _matches(host, "youtu.be") and path not in {"", "/"}:
        return True
    return path.startswith("/shorts/") or path.startswith("/embed/") or path.startswith("/live/")


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _is_pinterest(host: str) -> bool:
    if _matches(host, "pin.it") or _matches(host, "pinimg.com"):
        return True
    return "pinterest" in host.split(".")
