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
