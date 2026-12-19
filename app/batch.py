"""Parse batch URL lists, detect playlists, and cap a batch at 25 items."""

from collections.abc import Callable, Sequence

from app.config import BATCH_CAP
from app.detect import is_youtube_playlist, is_youtube_watch_with_playlist
from app.engines import EngineError, list_playlist_urls
from app.safety import UnsafeUrl, public_http_url

PlaylistLister = Callable[..., tuple[list[str], bool]]


def split_url_text(text: str) -> list[str]:
    """Split a textarea or pasted block into one URL per line."""
    found: list[str] = []
    for raw in (text or "").replace(",", "\n").splitlines():
        item = raw.strip()
        if item:
            found.append(item)
    return found


def collect_batch_urls(
    *,
    urls: Sequence[str] | str | None = None,
    url: str | None = None,
    text: str | None = None,
) -> list[str]:
    """Accept ``{urls: [...]}``, a single playlist URL, or a newline list."""
    collected: list[str] = []
    if isinstance(url, str) and url.strip():
        collected.append(url.strip())
    if isinstance(urls, str) and urls.strip():
        collected.extend(split_url_text(urls) if "\n" in urls else [urls.strip()])
    elif isinstance(urls, Sequence):
        for item in urls:
            if isinstance(item, str) and item.strip():
                collected.append(item.strip())
    if isinstance(text, str) and text.strip():
        collected.extend(split_url_text(text))
    unique: list[str] = []
    seen: set[str] = set()
    for item in collected:
        if item in seen:
            continue
        seen.add(item)
        unique.append(item)
    return unique


def cap_batch_urls(urls: Sequence[str], cap: int = BATCH_CAP) -> tuple[list[str], bool]:
    """Keep the first ``cap`` items. The second value is True when any were dropped."""
    chosen = [item for item in urls if isinstance(item, str) and item.strip()]
    if len(chosen) > cap:
        return chosen[:cap], True
    return chosen, False


def should_expand_playlist(url: str, *, mark_as_playlist: bool) -> bool:
    """Expand a playlist URL, or a watch URL the caller marked as a playlist."""
    if is_youtube_playlist(url):
        return True
    return bool(mark_as_playlist) and is_youtube_watch_with_playlist(url)


def expand_batch_urls(
    urls: Sequence[str],
    *,
    mark_as_playlist: bool = False,
    cap: int = BATCH_CAP,
    lister: PlaylistLister | None = None,
) -> tuple[list[str], bool, str | None]:
    """Expand playlist URLs, then cap the batch.

    Returns ``(urls, truncated, warning)``. A failure to read one playlist
    leaves that original URL in the list so the rest of the batch can continue.
    """
    fetch = lister or list_playlist_urls
    expanded: list[str] = []
    truncated = False
    playlist_seen = False
    pending = [item.strip() for item in urls if isinstance(item, str) and item.strip()]
    for index, candidate in enumerate(pending):
        safe = candidate
        try:
            safe = public_http_url(candidate)
        except UnsafeUrl:
            expanded.append(candidate)
        else:
            if should_expand_playlist(safe, mark_as_playlist=mark_as_playlist):
                playlist_seen = True
                try:
                    entries, longer = fetch(safe, cap=cap)
                except (EngineError, UnsafeUrl, OSError, ValueError):
                    expanded.append(safe)
                else:
                    if longer:
                        truncated = True
                    if not entries:
                        expanded.append(safe)
                    else:
                        expanded.extend(entries)
            else:
                expanded.append(safe)
        if len(expanded) >= cap:
            leftover_inputs = index < len(pending) - 1
            truncated = truncated or len(expanded) > cap or leftover_inputs
            break
    capped, over = cap_batch_urls(expanded, cap)
    truncated = truncated or over
    warning = None
    if truncated:
        warning = f"Only the first {cap} items are included."
        if playlist_seen:
            warning = f"This playlist or list is longer than {cap} items. Only the first {cap} are included."
    return capped, truncated, warning
