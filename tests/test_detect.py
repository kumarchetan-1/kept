import pytest

from app.detect import detect_platform


@pytest.mark.parametrize(
    ("url", "platform", "label"),
    [
        ("https://youtube.com/watch?v=abc", "youtube", "YouTube"),
        ("https://www.youtube.com/watch?v=abc", "youtube", "YouTube"),
        ("https://youtu.be/abc", "youtube", "YouTube"),
        ("https://instagram.com/p/abc/", "instagram", "Instagram"),
        ("https://www.instagram.com/p/abc/", "instagram", "Instagram"),
        ("https://tiktok.com/@ada/video/1", "tiktok", "TikTok"),
        ("https://www.tiktok.com/@ada/video/1", "tiktok", "TikTok"),
        ("https://twitter.com/ada/status/1", "twitter", "X"),
        ("https://x.com/ada/status/1", "twitter", "X"),
        ("https://facebook.com/ada", "facebook", "Facebook"),
        ("https://www.facebook.com/ada", "facebook", "Facebook"),
        ("https://linkedin.com/in/ada", "linkedin", "LinkedIn"),
        ("https://www.linkedin.com/in/ada", "linkedin", "LinkedIn"),
        ("https://example.com/article", "other", "Web"),
    ],
)
def test_detect_platform(url, platform, label):
    assert detect_platform(url) == (platform, label)
