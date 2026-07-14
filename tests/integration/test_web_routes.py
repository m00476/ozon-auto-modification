from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.main import create_app


def test_dashboard_is_local_redacted_and_mutations_require_csrf(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert "127.0.0.1" in dashboard.text
    assert "@example.test" not in dashboard.text

    assert client.post("/api/accounts", json={}).status_code == 403
    token = app.state.csrf_token
    created = client.post(
        "/api/accounts",
        headers={"X-CSRF-Token": token},
        json={"account_code": "operator-1", "email_hint": "op***@example.test"},
    )
    assert created.status_code == 201
    assert "op***" not in created.text


def test_formal_submission_is_rejected_by_backend(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/control/start",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "formal"},
    )
    assert response.status_code == 403
