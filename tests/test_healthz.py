"""Tests for the /healthz endpoint."""
import pytest

from dashboard.app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_healthz_returns_ok_with_server(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "ok"
    assert "server" in data


@pytest.mark.parametrize("software, expected", [
    ("gunicorn/23.0.0", "gunicorn"),
    ("Werkzeug/3.0.0", "other"),
])
def test_healthz_reports_server(client, software, expected):
    resp = client.get("/healthz", environ_overrides={"SERVER_SOFTWARE": software})
    assert resp.get_json()["server"] == expected
