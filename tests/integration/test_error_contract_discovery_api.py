from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.domain.models import ScanTarget
from ozon_repair.error_contract.service import (
    ErrorContractDiscoveryFailed,
    ErrorContractDiscoveryRejected,
)
from ozon_repair.main import (
    AppDependencies,
    build_production_dependencies,
    create_app,
)
from ozon_repair.orchestration.account_operations import AccountOperationConflict
from ozon_repair.repositories.error_contracts import ErrorContractConflict

EVIDENCE_XSS = '<img src=x onerror="window.apiInjected=true">'


@dataclass
class DiscoverySpy:
    error: Exception | None = None
    calls: list[ScanTarget] = field(default_factory=list)

    async def start(self, target: ScanTarget) -> dict[str, object]:
        self.calls.append(target)
        if self.error is not None:
            raise self.error
        return {
            "run": {
                "id": 7,
                "state": "running",
                "stage": "listening",
                "accepted": True,
                "completed_at": None,
            },
            "samples": [],
        }

    def get(self, run_id: int) -> dict[str, object]:
        if run_id == 404:
            raise KeyError(run_id)
        return {
            "run": {
                "id": run_id,
                "state": "validated",
                "accepted": False,
                "error_type": None,
            },
            "samples": [
                {
                    "offer_id": "offer-1",
                    "interface_error_text": EVIDENCE_XSS,
                    "page_error_text": None,
                    "comparison_result": "page_missing",
                    "interface_text_sha256": "safe-hash",
                    "contains_title_keyword": True,
                }
            ],
        }


def _client(tmp_path, spy: DiscoverySpy):  # type: ignore[no-untyped-def]
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(error_contract_discovery=spy),
    )
    return app, TestClient(app, raise_server_exceptions=False)


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "account_id": 1,
        "shop_id": 1,
        "requested_samples": 30,
        "confirmed": True,
    }
    payload.update(overrides)
    return payload


def test_discovery_post_requires_csrf_and_exact_fixed_confirmation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = DiscoverySpy()
    app, web = _client(tmp_path, spy)

    assert web.post("/api/error-contract-discoveries", json=_payload()).status_code == 403
    assert web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": "invalid"},
        json=_payload(),
    ).status_code == 403
    missing_confirmation = _payload()
    missing_confirmation.pop("confirmed")
    assert web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json=missing_confirmation,
    ).status_code == 422
    assert spy.calls == []
    for invalid in (
        _payload(account_id=2),
        _payload(account_id=True),
        _payload(shop_id=2),
        _payload(shop_id=True),
        _payload(requested_samples=29),
        _payload(requested_samples="30"),
        _payload(confirmed=False),
        _payload(confirmed=1),
    ):
        response = web.post(
            "/api/error-contract-discoveries",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=invalid,
        )
        assert response.status_code == 422

    assert spy.calls == []

    # Match the established request-model convention: unknown fields are ignored.
    assert web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json=_payload(extra="ignored"),
    ).status_code == 202
    assert spy.calls == [ScanTarget(1, 1)]


def test_discovery_post_calls_injected_service_once_with_fixed_target(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = DiscoverySpy()
    app, web = _client(tmp_path, spy)

    response = web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json=_payload(),
    )

    assert response.status_code == 202
    assert response.json()["run"] == {
        "id": 7,
        "state": "running",
        "stage": "listening",
        "accepted": True,
        "completed_at": None,
    }
    assert type(response.json()["run"]["id"]) is int
    assert type(response.json()["run"]["accepted"]) is bool
    assert spy.calls == [ScanTarget(1, 1)]


def test_discovery_get_returns_isolated_safe_detail_and_validates_id(tmp_path) -> None:  # type: ignore[no-untyped-def]
    _, web = _client(tmp_path, DiscoverySpy())

    response = web.get("/api/error-contract-discoveries/7")

    assert response.status_code == 200
    assert response.json()["run"] == {
        "id": 7,
        "state": "validated",
        "accepted": False,
        "error_type": None,
    }
    assert response.json()["samples"] == [
        {
            "offer_id": "offer-1",
            "interface_error_text": EVIDENCE_XSS,
            "page_error_text": None,
            "comparison_result": "page_missing",
            "interface_text_sha256": "safe-hash",
            "contains_title_keyword": True,
        }
    ]
    assert type(response.json()["run"]["id"]) is int
    assert type(response.json()["samples"][0]["contains_title_keyword"]) is bool
    assert response.json()["samples"][0]["interface_error_text"] == EVIDENCE_XSS
    assert response.headers["content-type"].startswith("application/json")
    assert "raw_response" not in response.text
    assert "authorization" not in response.text.casefold()
    assert "cookie" not in response.text.casefold()
    assert web.get("/api/error-contract-discoveries/0").status_code == 422
    assert web.get("/api/error-contract-discoveries/404").status_code == 404


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (AccountOperationConflict("account browser operation is already active"), 409),
        (ErrorContractDiscoveryRejected("secret rejection"), 409),
        (ErrorContractConflict("secret conflict"), 409),
        (ErrorContractDiscoveryFailed("secret failure"), 502),
    ],
)
def test_discovery_failures_use_safe_redacted_json(
    tmp_path, error: Exception, status: int
) -> None:  # type: ignore[no-untyped-def]
    spy = DiscoverySpy(error)
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(
            error_contract_discovery=spy,
            known_secrets=("secret",),
        ),
    )
    web = TestClient(app, raise_server_exceptions=False)

    response = web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json=_payload(),
    )

    assert response.status_code == status
    assert "secret" not in response.text
    assert response.headers["content-type"].startswith("application/json")
    if isinstance(error, AccountOperationConflict):
        assert response.json() == {
            "error": "account browser operation is already active"
        }


def test_production_discovery_binds_navigator_to_observer_identity_reader(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    dependencies = build_production_dependencies(AppSettings(data_dir=tmp_path))
    service = dependencies.error_contract_discovery

    assert service.list_navigator._identity_reader is service.network_observer
