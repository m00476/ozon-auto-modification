from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.main import AppDependencies, create_app, run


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


def test_scan_control_calls_injected_service(tmp_path) -> None:  # type: ignore[no-untyped-def]
    calls: list[str] = []

    async def control(action: str) -> None:
        calls.append(action)

    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(control=control),
    )
    client = TestClient(app)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan"},
    )

    assert response.status_code == 200
    assert calls == ["scan"]


def test_run_binds_uvicorn_to_loopback(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, object] = {}

    def fake_run(app, **kwargs):  # type: ignore[no-untyped-def]
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr("ozon_repair.main.uvicorn.run", fake_run)

    run(["--data-dir", str(tmp_path)])

    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8765


def test_account_code_cannot_escape_profiles(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/accounts",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"account_code": "../escape", "email_hint": "safe***@example.test"},
    )

    assert response.status_code == 422


def test_default_production_scan_refuses_without_contract_profile(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan"},
    )

    assert response.status_code == 409
    assert "not configured" in response.text


def test_missing_account_login_is_json_not_success(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/accounts/999/login/initialize",
        headers={"X-CSRF-Token": app.state.csrf_token},
    )

    assert response.status_code == 404
    assert response.json() == {"error": "record not found: 999"}


def test_scan_error_is_json_for_browser_display(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    client = TestClient(app)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan"},
    )

    assert response.status_code == 409
    assert response.json() == {"error": "Ozon contract profile not configured"}
