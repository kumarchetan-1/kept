import socket

import pytest

import app.safety as safety
from app.safety import UnsafeUrl, public_http_url

OVERLONG_URL = "https://example.com/" + ("a" * 20000)

REJECTED_WITHOUT_NETWORK = [
    "file:///etc/passwd",
    "ftp://example.com/a",
    "http://127.0.0.1/a",
    "http://localhost/a",
    "http://user:pass@example.com/a",
    OVERLONG_URL,
    "",
]

PRIVATE_URLS = [
    "https://192.168.1.1/",
    "http://10.0.0.1/",
]


def _block_name_resolution(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("name resolution should not run for this URL")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket, "gethostbyname", blocked)
    monkeypatch.setattr(socket, "gethostbyname_ex", blocked)
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        if hasattr(safety, name):
            monkeypatch.setattr(safety, name, blocked)


def _url_text(value) -> str:
    geturl = getattr(value, "geturl", None)
    if callable(geturl):
        return geturl()
    return str(value)


@pytest.mark.parametrize("url", REJECTED_WITHOUT_NETWORK)
def test_rejects_unsafe_urls_without_network(monkeypatch, url):
    _block_name_resolution(monkeypatch)
    with pytest.raises(UnsafeUrl):
        public_http_url(url)


@pytest.mark.parametrize("url", PRIVATE_URLS)
def test_private_ip_literals_raise_unsafe_url(monkeypatch, url):
    _block_name_resolution(monkeypatch)
    with pytest.raises(UnsafeUrl):
        public_http_url(url)


def test_global_ip_literal_is_accepted_without_dns(monkeypatch):
    _block_name_resolution(monkeypatch)
    accepted = public_http_url("http://1.1.1.1/a")
    assert _url_text(accepted) == "http://1.1.1.1/a"


def test_https_hostname_is_accepted_only_after_public_dns(monkeypatch):
    looked_up: list[str] = []

    def public_dns(host, port, *args, **kwargs):
        looked_up.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", public_dns)
    if hasattr(safety, "getaddrinfo"):
        monkeypatch.setattr(safety, "getaddrinfo", public_dns)

    accepted = public_http_url("https://example.com/a")
    assert looked_up == ["example.com"]
    assert _url_text(accepted) == "https://example.com/a"
