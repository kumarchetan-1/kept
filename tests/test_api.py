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
    assert llms.headers["content-type"].startswith("text/plain")
    assert home.status_code == 200
    assert "Paste a public link" in home.text
    assert "Playlist or a list of media links" in home.text
    assert "YouTube playlist" in home.text
    assert "one URL per line" in home.text
    assert "app.js?v=glass1" in home.text
    assert "styles.css?v=legal1" in home.text
    assert "Kept is a product of" in home.text
    assert "Chetaverse Consulting" in home.text
    assert 'href="https://chetaverseconsulting.com"' in home.text
    assert 'href="/privacy"' in home.text
    assert 'href="/terms"' in home.text
    assert 'href="/disclaimer"' in home.text
    assert 'href="/contact"' in home.text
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


def test_llms_txt_raw_markdown_headings_and_content_type():
    with TestClient(app) as client:
        raw = client.get("/llms.txt")
        plain = client.get("/llms.txt", headers={"Accept": "text/plain"})
        markdown = client.get("/llms.txt", headers={"Accept": "text/markdown"})
        forced = client.get("/llms.txt?raw=1", headers={"Accept": "text/html"})
        head = client.head("/llms.txt")
    for response in (raw, plain, markdown, forced):
        assert response.status_code == 200
        content_type = response.headers["content-type"]
        assert "text/plain" in content_type or "markdown" in content_type
        assert "text/html" not in content_type
        text = response.text
        assert text.startswith("# Kept\n")
        assert "\n> " in text
        assert "## Single link" in text
        assert "## Batch" in text
        assert "## Jobs" in text
        assert "## MCP" in text
        assert "## Limits" in text
        assert "https://kept-amber-pine-1684.fly.dev/api/inspect" in text
        assert "https://kept-amber-pine-1684.fly.dev/openapi.json" in text
        assert "<html" not in text.lower()
    assert head.status_code == 200
    head_type = head.headers["content-type"]
    assert "text/plain" in head_type or "markdown" in head_type


def test_llms_txt_serves_html_when_browser_asks():
    with TestClient(app) as client:
        response = client.get("/llms.txt", headers={"Accept": "text/html"})
        head = client.head("/llms.txt", headers={"Accept": "text/html"})
        browser = client.get(
            "/llms.txt",
            headers={
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            },
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    page = response.text
    assert "<html" in page.lower()
    assert "Kept for models" in page
    assert "What Kept does" in page
    assert "/api/inspect" in page
    assert "/api/batch/inspect" in page
    assert "/api/jobs/{job_id}" in page
    assert "inspect_url" in page
    assert "download_batch" in page
    assert "Rate limit" in page
    assert 'href="/llms.txt?raw=1"' in page
    assert 'href="/openapi.json"' in page
    assert "glass" in page
    assert head.status_code == 200
    assert head.headers["content-type"].startswith("text/html")
    assert browser.status_code == 200
    assert browser.headers["content-type"].startswith("text/html")
    assert "Single link" in browser.text
    assert "Kept is a product of" in browser.text
    assert "Chetaverse Consulting" in browser.text
    assert 'href="https://chetaverseconsulting.com"' in browser.text
    assert 'href="/privacy"' in browser.text
    assert 'href="/terms"' in browser.text
    assert 'href="/disclaimer"' in browser.text
    assert 'href="/contact"' in browser.text


def test_legal_pages_and_footer_routes_return_html():
    pages = {
        "/privacy": "Privacy Policy",
        "/terms": "Terms of Use",
        "/disclaimer": "Disclaimer",
        "/contact": "Contact",
    }
    with TestClient(app) as client:
        home = client.get("/")
        docs = client.get("/llms.txt", headers={"Accept": "text/html"})
        for path, heading in pages.items():
            response = client.get(path)
            head = client.head(path)
            assert response.status_code == 200
            assert head.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
            assert heading in response.text
            assert "Kept is a product of" in response.text
            assert "Chetaverse Consulting" in response.text
            assert 'href="https://chetaverseconsulting.com"' in response.text
        privacy = client.get("/privacy").text
        terms = client.get("/terms").text
        disclaimer = client.get("/disclaimer").text
        contact = client.get("/contact").text
    assert home.status_code == 200
    assert "Kept is a product of" in home.text
    assert "Chetaverse Consulting" in home.text
    assert docs.status_code == 200
    assert "Kept is a product of" in docs.text
    assert "Chetaverse Consulting" in docs.text
    assert "30 minutes" in privacy
    assert "does not ask for social passwords" in privacy.lower()
    assert "not a substitute for legal advice" in privacy.lower()
    assert "30 minutes" in terms
    assert "right to save" in terms.lower()
    assert "not a substitute for legal advice" in terms.lower()
    assert "anonymous" in disclaimer.lower()
    assert "https://chetaverseconsulting.com" in contact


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
