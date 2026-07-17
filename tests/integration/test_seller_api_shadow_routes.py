from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.domain.models import ScanTarget
from ozon_repair.main import AppDependencies, create_app
from ozon_repair.repositories.seller_api_shadow import SellerApiShadowConflict
from ozon_repair.seller_api.service import (
    SellerApiShadowFailed,
    SellerApiShadowRejected,
)


@dataclass
class ShadowSpy:
    error: Exception | None = None
    calls: list[tuple[ScanTarget, int]] = field(default_factory=list)

    async def scan(
        self, target: ScanTarget, *, limit: int
    ) -> dict[str, object]:
        self.calls.append((target, limit))
        if self.error is not None:
            raise self.error
        return {
            "run": {"id": 9, "state": "completed", "requested_limit": limit},
            "products": [],
            "errors": [],
        }

    def get(self, run_id: int) -> dict[str, object]:
        return {
            "run": {"id": run_id, "state": "completed"},
            "products": [],
            "errors": [],
        }


def client(tmp_path, spy: ShadowSpy):  # type: ignore[no-untyped-def]
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(seller_api_shadow=spy),
    )
    return app, TestClient(app, raise_server_exceptions=False)


def test_shadow_scan_route_requires_csrf_confirmation_and_target(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = ShadowSpy()
    app, web = client(tmp_path, spy)
    payload = {"account_id": 1, "shop_id": 1, "limit": 100, "confirmed": True}

    assert web.post("/api/seller-api-shadow-scans", json=payload).status_code == 403
    assert web.post(
        "/api/seller-api-shadow-scans",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={**payload, "confirmed": False},
    ).status_code == 422
    assert web.post(
        "/api/seller-api-shadow-scans",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={**payload, "limit": 101},
    ).status_code == 422
    assert spy.calls == []


def test_shadow_scan_route_passes_explicit_target_and_limit(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = ShadowSpy()
    app, web = client(tmp_path, spy)

    response = web.post(
        "/api/seller-api-shadow-scans",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"account_id": 1, "shop_id": 1, "limit": 100, "confirmed": True},
    )

    assert response.status_code == 200
    assert response.json()["run"] == {
        "id": 9,
        "state": "completed",
        "requested_limit": 100,
    }
    assert spy.calls == [(ScanTarget(1, 1), 100)]


def test_shadow_detail_never_exposes_raw_snapshot(tmp_path) -> None:  # type: ignore[no-untyped-def]
    _, web = client(tmp_path, ShadowSpy())

    response = web.get("/api/seller-api-shadow-scans/9")

    assert response.status_code == 200
    assert response.json()["run"] == {"id": 9, "state": "completed"}
    assert "raw_snapshot_json" not in response.text


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SellerApiShadowRejected("target rejected"), 409),
        (SellerApiShadowConflict("already running"), 409),
        (SellerApiShadowFailed("upstream failed"), 502),
    ],
)
def test_shadow_failures_return_safe_json(tmp_path, error: Exception, status: int) -> None:  # type: ignore[no-untyped-def]
    spy = ShadowSpy(error)
    app, web = client(tmp_path, spy)

    response = web.post(
        "/api/seller-api-shadow-scans",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"account_id": 1, "shop_id": 1, "limit": 100, "confirmed": True},
    )

    assert response.status_code == status
    assert response.json() == {"error": str(error)}


def test_shadow_dependency_does_not_start_playwright(monkeypatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    def forbidden_playwright():
        raise AssertionError("Seller API shadow route must not initialize Playwright")

    monkeypatch.setattr("ozon_repair.main.async_playwright", forbidden_playwright)
    app, _ = client(tmp_path, ShadowSpy())

    with TestClient(app) as web:
        response = web.get("/api/seller-api-shadow-scans/9")

    assert response.status_code == 200
