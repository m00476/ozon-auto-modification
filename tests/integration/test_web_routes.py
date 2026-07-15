import json
import logging

import pytest
from fastapi.testclient import TestClient

from ozon_repair.browser.company_observer import CompanyObservationFailed
from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.config import AppSettings
from ozon_repair.main import AppDependencies, create_app, run
from ozon_repair.ozon.transport import RateLimited, ServerUnavailable
from ozon_repair.web.services import LoginRequiredForScan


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
        json={"mode": "scan", "account_id": 1, "shop_id": 1},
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


def test_database_only_run_skips_playwright_lifespan(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, object] = {}

    def fake_run(app, **kwargs):  # type: ignore[no-untyped-def]
        captured["app"] = app
        captured.update(kwargs)

    def forbidden_playwright():  # type: ignore[no-untyped-def]
        raise AssertionError("database-only mode must not initialize Playwright")

    monkeypatch.setattr("ozon_repair.main.uvicorn.run", fake_run)
    monkeypatch.setattr("ozon_repair.main.async_playwright", forbidden_playwright)

    run(["--data-dir", str(tmp_path), "--database-only"])

    with TestClient(captured["app"]) as client:  # type: ignore[arg-type]
        assert client.get("/").status_code == 200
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
        json={"mode": "scan", "account_id": 1, "shop_id": 1},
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
        json={"mode": "scan", "account_id": 1, "shop_id": 1},
    )

    assert response.status_code == 409
    assert response.json() == {"error": "Ozon browser session is not configured"}


class FailingControl:
    def __init__(self, message: str) -> None:
        self.message = message

    async def scan(self, target) -> dict[str, str]:  # type: ignore[no-untyped-def]
        raise RuntimeError(self.message)

    async def simulate(self) -> dict[str, str]:
        raise RuntimeError(self.message)

    async def pause(self) -> dict[str, str]:
        return {"state": "paused"}

    async def resume(self) -> dict[str, str]:
        return {"state": "idle"}

    async def stop(self) -> dict[str, str]:
        return {"state": "stopped"}

    async def formal(self) -> dict[str, str]:
        raise AssertionError("formal service must not be called")


def test_sensitive_failure_is_redacted_from_log_api_and_history(
    tmp_path, caplog
) -> None:  # type: ignore[no-untyped-def]
    sensitive_values = (
        "sid-value",
        "bearer-value",
        "ozon-token-value",
        "operator-name",
        "vault-secret-value",
    )
    message = (
        "Cookie: sid=sid-value\n"
        "Authorization: Bearer bearer-value\n"
        "__Secure-access-token=ozon-token-value\n"
        "operator-name@example.test\n"
        "vault-secret-value"
    )
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(
            control=FailingControl(message),
            known_secrets=("vault-secret-value",),
        ),
    )
    client = TestClient(app, raise_server_exceptions=False)

    with caplog.at_level(logging.ERROR, logger="ozon_repair.web"):
        response = client.post(
            "/api/control/scan",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={"mode": "scan", "account_id": 1, "shop_id": 1},
        )

    history = client.get("/api/history")
    outputs = (caplog.text, response.text, json.dumps(history.json()))

    assert response.status_code == 500
    assert history.status_code == 200
    for output in outputs:
        assert "[REDACTED]" in output
        for sensitive in sensitive_values:
            assert sensitive not in output


class FormalActionSpy:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def scan(self, target) -> dict[str, str]:  # type: ignore[no-untyped-def]
        self.calls.append("scan")
        return {"state": "scan"}

    async def simulate(self) -> dict[str, str]:
        self.calls.append("simulate")
        return {"state": "simulate"}

    async def pause(self) -> dict[str, str]:
        self.calls.append("pause")
        return {"state": "pause"}

    async def resume(self) -> dict[str, str]:
        self.calls.append("resume")
        return {"state": "resume"}

    async def stop(self) -> dict[str, str]:
        self.calls.append("stop")
        return {"state": "stop"}

    async def formal(self) -> dict[str, str]:
        self.calls.append("formal")
        return {"state": "formal"}


def test_successful_scan_is_finalized_in_history(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = FormalActionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(control=spy),
    )
    client = TestClient(app)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan", "account_id": 1, "shop_id": 1},
    )
    history = client.get("/api/history")

    assert response.status_code == 200
    assert response.json() == {"state": "scan"}
    assert history.status_code == 200
    assert history.json()[0]["result"] == "succeeded"
    assert history.json()[0]["ended_at"] is not None


def test_formal_repair_and_submit_never_dispatch_to_services(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = FormalActionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(control=spy),
    )
    client = TestClient(app)
    headers = {"X-CSRF-Token": app.state.csrf_token}

    requests = (
        ("/api/control/formal", {"mode": "scan"}),
        ("/api/control/repair", {"mode": "scan"}),
        ("/api/control/submit", {"mode": "scan"}),
        ("/api/control/scan", {"mode": "formal"}),
    )
    for path, payload in requests:
        assert client.post(path, headers=headers, json=payload).status_code == 403

    assert spy.calls == []


class RaisingScanControl(FormalActionSpy):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def scan(self, target) -> dict[str, str]:  # type: ignore[no-untyped-def]
        self.calls.append("scan")
        raise self.error


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (LoginRequiredForScan("verification required"), 409),
        (CompanyObservationFailed("company request missing"), 409),
        (CompanyMismatch("company mismatch"), 409),
        (RateLimited("slow down"), 429),
        (ServerUnavailable("server unavailable"), 503),
        (TimeoutError("scan timeout"), 504),
    ],
)
def test_scan_failures_have_safe_json_statuses(tmp_path, error, status) -> None:  # type: ignore[no-untyped-def]
    control = RaisingScanControl(error)
    app = create_app(AppSettings(data_dir=tmp_path), AppDependencies(control=control))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan", "account_id": 1, "shop_id": 1},
    )

    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"error": str(error)}
    assert control.calls == ["scan"]
