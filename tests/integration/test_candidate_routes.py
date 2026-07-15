import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import ozon_repair.main as main_module
from ozon_repair.candidates.manual_vocabulary import entries
from ozon_repair.candidates.service import (
    CandidateGenerationConflict,
    CandidateGenerationResult,
    CandidateGenerationService,
)
from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.main import AppDependencies, build_production_dependencies, create_app
from ozon_repair.repositories.candidates import CandidateRepository
from ozon_repair.repositories.translations import VocabularyConflict


@dataclass
class CandidateSpy:
    result: CandidateGenerationResult = CandidateGenerationResult(2, 3, 2, 1)

    def __post_init__(self) -> None:
        self.generated: list[ScanTarget] = []
        self.previewed: list[ScanTarget] = []

    def generate(self, target: ScanTarget) -> CandidateGenerationResult:
        self.generated.append(target)
        return self.result

    def preview(self, target: ScanTarget) -> dict[str, object]:
        self.previewed.append(target)
        return {"notice": "local-only", "tasks": []}


def _client(tmp_path: Path, candidates: object) -> tuple[main_module.FastAPI, TestClient]:
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(candidates=candidates),
    )
    return app, TestClient(app, raise_server_exceptions=False)


def _post(app: main_module.FastAPI, client: TestClient, payload: dict[str, object]):
    return client.post(
        "/api/control/candidates",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json=payload,
    )


def _history_row(client: TestClient) -> dict[str, object]:
    response = client.get("/api/history")
    assert response.status_code == 200
    return response.json()[0]


def test_post_generates_for_explicit_target_and_finalizes_candidate_run(tmp_path: Path) -> None:
    candidates = CandidateSpy()
    app, client = _client(tmp_path, candidates)

    response = _post(
        app,
        client,
        {"mode": "candidate", "account_id": 7, "shop_id": 11},
    )

    assert response.status_code == 200
    assert response.json() == {"categories": 2, "tasks": 3, "created": 2, "reused": 1}
    assert candidates.generated == [ScanTarget(7, 11)]
    row = _history_row(client)
    assert row["mode"] == "candidate_generation"
    assert row["result"] == "succeeded"
    assert row["ended_at"] is not None


def test_get_previews_explicit_target(tmp_path: Path) -> None:
    candidates = CandidateSpy()
    _, client = _client(tmp_path, candidates)

    response = client.get("/api/candidates", params={"account_id": 4, "shop_id": 9})

    assert response.status_code == 200
    assert response.json() == {"notice": "local-only", "tasks": []}
    assert candidates.previewed == [ScanTarget(4, 9)]


@pytest.mark.parametrize(
    "payload",
    [
        {"account_id": 1, "shop_id": 1},
        {"mode": "scan", "account_id": 1, "shop_id": 1},
        {"mode": "candidate", "shop_id": 1},
        {"mode": "candidate", "account_id": 1},
        {"mode": "candidate", "account_id": 0, "shop_id": 1},
        {"mode": "candidate", "account_id": 1, "shop_id": -1},
    ],
)
def test_post_rejects_missing_or_invalid_candidate_contract(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    candidates = CandidateSpy()
    app, client = _client(tmp_path, candidates)

    response = _post(app, client, payload)

    assert response.status_code == 422
    assert candidates.generated == []


@pytest.mark.parametrize(
    "params",
    [
        {"shop_id": 1},
        {"account_id": 1},
        {"account_id": 0, "shop_id": 1},
        {"account_id": 1, "shop_id": -1},
    ],
)
def test_get_rejects_missing_or_invalid_target(
    tmp_path: Path, params: dict[str, int]
) -> None:
    candidates = CandidateSpy()
    _, client = _client(tmp_path, candidates)

    response = client.get("/api/candidates", params=params)

    assert response.status_code == 422
    assert candidates.previewed == []


def test_post_requires_csrf(tmp_path: Path) -> None:
    candidates = CandidateSpy()
    _, client = _client(tmp_path, candidates)

    response = client.post(
        "/api/control/candidates",
        json={"mode": "candidate", "account_id": 1, "shop_id": 1},
    )

    assert response.status_code == 403
    assert candidates.generated == []


@pytest.mark.parametrize(
    "error",
    [
        CandidateGenerationConflict("conflict contains vault-secret"),
        VocabularyConflict("vocabulary contains vault-secret"),
    ],
)
def test_candidate_conflicts_are_safe_json_and_finalize_failed_history(
    tmp_path: Path, error: Exception
) -> None:
    class FailingCandidates(CandidateSpy):
        def generate(self, target: ScanTarget) -> CandidateGenerationResult:
            raise error

    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(
            known_secrets=("vault-secret",),
            candidates=FailingCandidates(),
        ),
    )
    client = TestClient(app, raise_server_exceptions=False)

    response = _post(
        app,
        client,
        {"mode": "candidate", "account_id": 1, "shop_id": 1},
    )

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"error": str(error).replace("vault-secret", "[REDACTED]")}
    row = _history_row(client)
    assert row["result"] == "failed"
    assert row["ended_at"] is not None
    assert row["circuit_reason"] == str(error).replace("vault-secret", "[REDACTED]")
    assert "vault-secret" not in str(row)


def test_generation_is_finalized_before_result_is_converted_for_response(tmp_path: Path) -> None:
    database = tmp_path / "repair.sqlite3"

    class FinalizationProbe(int):
        def __deepcopy__(self, memo: dict[int, object]) -> int:
            with sqlite3.connect(database) as connection:
                row = connection.execute(
                    "SELECT result, ended_at FROM runs ORDER BY id DESC LIMIT 1"
                ).fetchone()
            assert row is not None
            assert row[0] == "succeeded"
            assert row[1] is not None
            return int(self)

    result = CandidateGenerationResult(
        FinalizationProbe(1), FinalizationProbe(1), FinalizationProbe(1), FinalizationProbe(0)
    )
    app, client = _client(tmp_path, CandidateSpy(result))

    response = _post(
        app,
        client,
        {"mode": "candidate", "account_id": 1, "shop_id": 1},
    )

    assert response.status_code == 200
    assert response.json()["created"] == 1


def test_production_candidate_dependency_is_database_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("browser or external provider must not initialize")

    monkeypatch.setattr(main_module, "BrowserSessionManager", forbidden)
    monkeypatch.setattr(main_module, "NativeChromeLauncher", forbidden)
    monkeypatch.setattr(main_module, "async_playwright", forbidden)

    dependencies = build_production_dependencies(AppSettings(data_dir=tmp_path))

    assert isinstance(dependencies.candidates, CandidateGenerationService)


def test_candidate_routes_never_call_browser_ozon_or_external_translation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def forbidden(name: str):
        def fail(*args: object, **kwargs: object) -> None:
            calls.append(name)
            raise AssertionError(f"forbidden candidate dependency: {name}")

        return fail

    monkeypatch.setattr("ozon_repair.web.services.ProductScanner", forbidden("ozon scanner"))
    monkeypatch.setattr("ozon_repair.web.services.PageFetchTransport", forbidden("ozon transport"))
    monkeypatch.setattr(main_module, "BrowserSessionManager", forbidden("browser session"))
    monkeypatch.setattr(main_module, "NativeChromeLauncher", forbidden("chrome launcher"))
    monkeypatch.setattr(main_module, "async_playwright", forbidden("playwright"))
    monkeypatch.setattr(
        "ozon_repair.translation.providers.DeepLTranslationProvider.translate",
        forbidden("deepl"),
    )
    monkeypatch.setattr(
        "ozon_repair.translation.providers.GoogleTranslationProvider.translate",
        forbidden("google"),
    )
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    category, proposed_name = next(iter(entries().items()))
    with factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'a', 'a', 'a', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company', 'shop', 1)"""
        )
        connection.execute(
            """INSERT INTO product_errors
               (shop_id, item_id, offer_id, current_name, chinese_category, error_code,
                description, first_seen_at, last_seen_at)
               VALUES (1, 'item-1', 'offer-1', 'Original', ?, 'DESCRIPTION_DECLINE',
                       'title error', '2026-07-15', '2026-07-15')""",
            (category,),
        )
        connection.execute(
            """INSERT INTO repair_tasks
               (shop_id, item_id, rule_version, original_name, status, created_at, updated_at)
               VALUES (1, 'item-1', 'rule-v1', 'Original', 'discovered',
                       '2026-07-15', '2026-07-15')"""
        )

    app, client = _client(
        tmp_path,
        CandidateGenerationService(CandidateRepository(factory)),
    )

    post = _post(
        app,
        client,
        {"mode": "candidate", "account_id": 1, "shop_id": 1},
    )
    preview = client.get("/api/candidates", params={"account_id": 1, "shop_id": 1})

    assert post.status_code == 200
    assert preview.status_code == 200
    assert calls == []
    with factory() as connection:
        task = connection.execute(
            "SELECT status, proposed_name, translation_id FROM repair_tasks WHERE item_id='item-1'"
        ).fetchone()
        translation = connection.execute(
            """SELECT russian_text, source, approval_state
               FROM translations WHERE normalized_chinese=?""",
            (category,),
        ).fetchone()
    assert tuple(task) == ("awaiting_translation", proposed_name, 1)
    assert tuple(translation) == (proposed_name, "vocabulary", "approved")


def test_production_route_rejects_disabled_or_cross_account_pair(tmp_path: Path) -> None:
    app = create_app(AppSettings(data_dir=tmp_path))
    database = tmp_path / "repair.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'a', 'a', 'a', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (2, 'b', 'b', 'b', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            "INSERT INTO shops(id, account_id, company_id, display_name, enabled) "
            "VALUES (10, 1, 'company', 'shop', 1)"
        )
    client = TestClient(app, raise_server_exceptions=False)

    response = _post(
        app,
        client,
        {"mode": "candidate", "account_id": 2, "shop_id": 10},
    )

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/json")
    assert set(response.json()) == {"error"}
    assert _history_row(client)["result"] == "failed"
