from fastapi.testclient import TestClient
from app.main import app


def client():
    return TestClient(app)


def test_health():
    with client() as c:
        response = c.get("/health")
        assert response.status_code == 200
        assert response.json()["ok"] is True


def test_home_renders():
    with client() as c:
        response = c.get("/")
        assert response.status_code == 200
        assert 'data-testid="app-shell"' in response.text
        assert "htmx" in response.text


def test_foreign_host_is_rejected():
    with client() as c:
        response = c.get("/health", headers={"host": "evil.example"})
        assert response.status_code == 400


def test_cross_site_post_is_rejected():
    with client() as c:
        response = c.post("/", headers={"origin": "https://evil.example"})
        assert response.status_code == 403
