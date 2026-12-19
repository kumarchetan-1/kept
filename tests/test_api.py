from fastapi.testclient import TestClient

from app.main import app


def test_inspect_rejects_loopback_without_network():
    with TestClient(app) as client:
        response = client.post(
            "/api/inspect",
            json={"url": "http://127.0.0.1/secret"},
        )
    assert response.status_code == 400


def test_health_reports_local_tools():
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert "yt_dlp" in body
    assert "gallery_dl" in body
    assert "ffmpeg" in body


def test_openapi_and_llms_txt_are_published():
    with TestClient(app) as client:
        openapi = client.get("/openapi.json")
        llms = client.get("/llms.txt")
        home = client.get("/")
    assert openapi.status_code == 200
    spec = openapi.json()
    assert spec["info"]["title"] == "Kept"
    assert "/api/batch/inspect" in spec["paths"]
    assert "/api/batch/download" in spec["paths"]
    assert llms.status_code == 200
    text = llms.text
    assert "https://kept-amber-pine-1684.fly.dev" in text
    assert "/api/batch/inspect" in text
    assert "Rate limit" in text
    assert home.status_code == 200
    assert "Paste a public link" in home.text
    assert "Playlist or a list of media links" in home.text
    assert "YouTube playlist" in home.text
    assert "one URL per line" in home.text
    assert "app.js?v=glass1" in home.text
    assert "styles.css?v=glass1" in home.text
    assert "tinypng" not in home.text.lower()
    assert "panda" not in home.text.lower()
    assert 'src="logos/youtube.svg"' in home.text
    assert 'src="logos/instagram.svg"' in home.text
    assert 'src="logos/web.svg"' in home.text
    with TestClient(app) as client:
        for name in (
            "youtube",
            "instagram",
            "tiktok",
            "x",
            "facebook",
            "linkedin",
            "reddit",
            "pinterest",
            "vimeo",
            "twitch",
            "soundcloud",
            "threads",
            "bluesky",
            "snapchat",
            "web",
        ):
            logo = client.get(f"/logos/{name}.svg")
            assert logo.status_code == 200
            assert "svg" in logo.headers.get("content-type", "")


def test_mcp_http_lists_tools_without_trailing_slash():
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with TestClient(app) as client:
        response = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert names >= {"inspect_url", "download_url", "inspect_batch", "download_batch"}


def test_batch_inspect_records_per_item_errors_for_loopback_urls():
    with TestClient(app) as client:
        started = client.post(
            "/api/batch/inspect",
            json={"urls": ["http://127.0.0.1/secret", "http://localhost/also-secret"]},
        )
        assert started.status_code == 200
        batch_id = started.json()["id"]
        body = started.json()
        for _ in range(40):
            if body.get("status") in {"done", "error"}:
                break
            body = client.get(f"/api/batch/{batch_id}").json()
    assert body["status"] == "done"
    assert len(body["items"]) == 2
    assert all(item["status"] == "error" for item in body["items"])
