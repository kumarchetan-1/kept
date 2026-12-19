import pytest

from app.batch import cap_batch_urls, collect_batch_urls, expand_batch_urls, split_url_text
from app.config import BATCH_CAP
from app.detect import is_youtube_playlist, is_youtube_watch_with_playlist


def test_split_url_text_reads_one_url_per_line():
    text = """
    https://example.com/a
    https://example.com/b

    https://example.com/c
    """
    assert split_url_text(text) == [
        "https://example.com/a",
        "https://example.com/b",
        "https://example.com/c",
    ]


def test_collect_batch_urls_accepts_list_and_single_playlist_url():
    listed = collect_batch_urls(urls=["https://example.com/a", "https://example.com/b"])
    assert listed == ["https://example.com/a", "https://example.com/b"]
    single = collect_batch_urls(url="https://www.youtube.com/playlist?list=PLabc")
    assert single == ["https://www.youtube.com/playlist?list=PLabc"]
    mixed = collect_batch_urls(
        urls="https://example.com/a\nhttps://example.com/b",
        url="https://example.com/a",
    )
    assert mixed == ["https://example.com/a", "https://example.com/b"]


def test_batch_cap_keeps_first_25_items():
    urls = [f"https://example.com/{index}" for index in range(30)]
    capped, truncated = cap_batch_urls(urls)
    assert BATCH_CAP == 25
    assert len(capped) == 25
    assert capped[0] == "https://example.com/0"
    assert capped[-1] == "https://example.com/24"
    assert truncated is True
    same, over = cap_batch_urls(urls[:25])
    assert same == urls[:25]
    assert over is False


@pytest.mark.parametrize(
    ("url", "playlist", "watch_list"),
    [
        ("https://www.youtube.com/playlist?list=PLabc", True, False),
        ("https://youtube.com/playlist?list=PLabc", True, False),
        ("https://www.youtube.com/watch?v=abcdefghijk&list=PLabc", False, True),
        ("https://youtu.be/abcdefghijk?list=PLabc", False, True),
        ("https://www.youtube.com/watch?v=abcdefghijk", False, False),
        ("https://soundcloud.com/forss/flickermood", False, False),
        ("https://vimeo.com/123", False, False),
    ],
)
def test_playlist_detection(url, playlist, watch_list):
    assert is_youtube_playlist(url) is playlist
    assert is_youtube_watch_with_playlist(url) is watch_list


def test_expand_playlist_url_and_cap(monkeypatch):
    monkeypatch.setattr("app.batch.public_http_url", lambda url: url)

    def fake_lister(url, cap):
        entries = [f"https://www.youtube.com/watch?v=vid{index:02d}aaaa" for index in range(30)]
        return entries[:cap], True

    urls, truncated, warning = expand_batch_urls(
        ["https://www.youtube.com/playlist?list=PLabc"],
        lister=fake_lister,
    )
    assert len(urls) == 25
    assert truncated is True
    assert warning is not None
    assert "25" in warning
    assert urls[0].startswith("https://www.youtube.com/watch?v=")


def test_watch_url_expands_only_when_marked_as_playlist(monkeypatch):
    monkeypatch.setattr("app.batch.public_http_url", lambda url: url)
    called = {"count": 0}

    def fake_lister(url, cap):
        called["count"] += 1
        return ["https://www.youtube.com/watch?v=one", "https://www.youtube.com/watch?v=two"], False

    watch = "https://www.youtube.com/watch?v=abcdefghijk&list=PLabc"
    plain, truncated, _warning = expand_batch_urls([watch], mark_as_playlist=False, lister=fake_lister)
    assert plain == [watch]
    assert truncated is False
    assert called["count"] == 0

    marked, marked_truncated, _marked_warning = expand_batch_urls(
        [watch],
        mark_as_playlist=True,
        lister=fake_lister,
    )
    assert marked == ["https://www.youtube.com/watch?v=one", "https://www.youtube.com/watch?v=two"]
    assert marked_truncated is False
    assert called["count"] == 1
