from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import ozon_repair.main as main_module
from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.main import (
    AppDependencies,
    build_production_dependencies,
    create_app,
)
from ozon_repair.reviews.service import (
    ApprovedReview,
    CandidateReviewConflict,
    CandidateReviewService,
    PreparedReview,
    ReviewSample,
)


def _prepared(batch_id: int = 17) -> PreparedReview:
    return PreparedReview(
        batch_id=batch_id,
        status="pending",
        task_count=64,
        vocabulary_version="manual-v1",
        sample_policy_version="category-spread-v1",
        candidate_digest="a" * 64,
        reviewer_name=None,
        approved_at=None,
        samples=(
            ReviewSample(11, "item-11", "旧标题", "钱包", "Кошелек", 1, None),
            ReviewSample(20, "item-20", "旧标题2", "铅笔盒", "Пенал", 2, None),
        ),
    )


@dataclass
class ReviewSpy:
    failure: Exception | None = None
    has_current: bool = True

    def __post_init__(self) -> None:
        self.prepared: list[ScanTarget] = []
        self.current_targets: list[ScanTarget] = []
        self.gotten: list[tuple[ScanTarget, int]] = []
        self.approved: list[tuple[ScanTarget, int, str, tuple[int, ...], bool]] = []

    def prepare(self, target: ScanTarget) -> PreparedReview:
        self.prepared.append(target)
        return _prepared()

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview:
        self.gotten.append((target, batch_id))
        return _prepared(batch_id)

    def current(self, target: ScanTarget) -> PreparedReview | None:
        self.current_targets.append(target)
        return _prepared(23) if self.has_current else None

    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview:
        if self.failure:
            raise self.failure
        self.approved.append(
            (target, batch_id, reviewer_name, confirmed_sample_ids, confirmed)
        )
        samples = tuple(
            ReviewSample(
                sample.task_id,
                sample.item_id,
                sample.current_name,
                sample.chinese_category,
                sample.proposed_name,
                sample.sample_order,
                "2026-07-15T12:00:00+00:00",
            )
            for sample in _prepared(batch_id).samples
        )
        return ApprovedReview(
            batch_id,
            "approved",
            64,
            reviewer_name,
            "2026-07-15T12:00:00+00:00",
            samples,
        )


def _client(tmp_path: Path, reviews: object) -> tuple[object, TestClient]:
    app = create_app(AppSettings(data_dir=tmp_path), AppDependencies(reviews=reviews))
    return app, TestClient(app, raise_server_exceptions=False)


def test_review_routes_use_explicit_target_and_record_approval_run(tmp_path: Path) -> None:
    reviews = ReviewSpy()
    app, client = _client(tmp_path, reviews)
    headers = {"X-CSRF-Token": app.state.csrf_token}

    prepared = client.post(
        "/api/candidate-reviews/prepare",
        headers=headers,
        json={"account_id": 4, "shop_id": 9},
    )
    gotten = client.get(
        "/api/candidate-reviews/17",
        params={"account_id": 4, "shop_id": 9},
    )
    approved = client.post(
        "/api/candidate-reviews/17/approve",
        headers=headers,
        json={
            "account_id": 4,
            "shop_id": 9,
            "reviewer_name": "员工-17",
            "confirmed_sample_ids": [11, 20],
            "confirmed": True,
        },
    )

    assert prepared.status_code == gotten.status_code == approved.status_code == 200
    assert reviews.prepared == [ScanTarget(4, 9)]
    assert reviews.gotten == [(ScanTarget(4, 9), 17)]
    assert reviews.approved == [(ScanTarget(4, 9), 17, "员工-17", (11, 20), True)]
    row = client.get("/api/history").json()[0]
    assert (row["mode"], row["result"]) == ("candidate_review_approval", "succeeded")


def test_current_review_route_is_target_scoped_and_returns_null(tmp_path: Path) -> None:
    reviews = ReviewSpy()
    _, client = _client(tmp_path, reviews)

    current = client.get(
        "/api/candidate-reviews/current",
        params={"account_id": 4, "shop_id": 9},
    )

    assert current.status_code == 200
    assert current.json()["batch_id"] == 23
    assert reviews.current_targets == [ScanTarget(4, 9)]

    empty_reviews = ReviewSpy(has_current=False)
    _, empty_client = _client(tmp_path, empty_reviews)
    empty = empty_client.get(
        "/api/candidate-reviews/current",
        params={"account_id": 4, "shop_id": 9},
    )
    assert empty.status_code == 200
    assert empty.json() is None


def test_review_mutations_require_csrf_and_validate_contract(tmp_path: Path) -> None:
    reviews = ReviewSpy()
    app, client = _client(tmp_path, reviews)

    assert client.post(
        "/api/candidate-reviews/prepare", json={"account_id": 1, "shop_id": 1}
    ).status_code == 403
    invalid = client.post(
        "/api/candidate-reviews/17/approve",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={
            "account_id": 0,
            "shop_id": 1,
            "reviewer_name": "",
            "confirmed_sample_ids": [],
            "confirmed": True,
        },
    )
    assert invalid.status_code == 422
    assert reviews.prepared == []
    assert reviews.approved == []


def test_review_conflict_is_redacted_and_records_failed_run(tmp_path: Path) -> None:
    reviews = ReviewSpy(CandidateReviewConflict("changed vault-secret"))
    app = create_app(
        AppSettings(data_dir=tmp_path),
        AppDependencies(reviews=reviews, known_secrets=("vault-secret",)),
    )
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/api/candidate-reviews/17/approve",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={
            "account_id": 1,
            "shop_id": 1,
            "reviewer_name": "员工-17",
            "confirmed_sample_ids": [11, 20],
            "confirmed": True,
        },
    )

    assert response.status_code == 409
    assert response.json() == {"error": "changed [REDACTED]"}
    row = client.get("/api/history").json()[0]
    assert (row["result"], row["circuit_reason"]) == (
        "failed",
        "changed [REDACTED]",
    )


def test_production_review_path_is_database_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def forbidden(name: str):
        def fail(*args: object, **kwargs: object) -> None:
            calls.append(name)
            raise AssertionError(f"forbidden review dependency: {name}")

        return fail

    monkeypatch.setattr(main_module, "BrowserSessionManager", forbidden("browser"))
    monkeypatch.setattr(main_module, "NativeChromeLauncher", forbidden("chrome"))
    monkeypatch.setattr(main_module, "async_playwright", forbidden("playwright"))
    monkeypatch.setattr(
        "ozon_repair.web.services.ProductScanner", forbidden("ozon scanner")
    )
    monkeypatch.setattr(
        "ozon_repair.translation.providers.DeepLTranslationProvider.translate",
        forbidden("translator"),
    )
    settings = AppSettings(data_dir=tmp_path)
    dependencies = build_production_dependencies(settings)
    assert isinstance(dependencies.reviews, CandidateReviewService)
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'a', '', 'profiles/a', 'authenticated', 1, '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO shops (id, account_id, company_id, display_name, enabled)
               VALUES (10, 1, 'company-10', 'Shop 10', 1)"""
        )
        translation_id = connection.execute(
            """INSERT INTO translations
               (normalized_chinese, russian_text, source, approval_state,
                vocabulary_version, created_at, approved_at)
               VALUES ('钱包', 'Кошелек', 'vocabulary', 'approved', 'manual-v1',
                       '2026-07-15', '2026-07-15')"""
        ).lastrowid
        connection.execute(
            """INSERT INTO product_errors
               (shop_id, item_id, offer_id, current_name, chinese_category,
                error_code, description, first_seen_at, last_seen_at)
               VALUES (10, 'item-1', 'offer-1', 'Old', '钱包', 'title', 'bad',
                       '2026-07-15', '2026-07-15')"""
        )
        connection.execute(
            """INSERT INTO repair_tasks
               (shop_id, item_id, rule_version, original_name, proposed_name,
                translation_id, status, created_at, updated_at)
               VALUES (10, 'item-1', 'rule-v1', 'Old', 'Кошелек', ?,
                       'awaiting_translation', '2026-07-15', '2026-07-15')""",
            (translation_id,),
        )

    app = create_app(settings, dependencies)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"X-CSRF-Token": app.state.csrf_token}
    prepared = client.post(
        "/api/candidate-reviews/prepare",
        headers=headers,
        json={"account_id": 1, "shop_id": 10},
    )
    assert prepared.status_code == 200
    batch = prepared.json()
    approved = client.post(
        f"/api/candidate-reviews/{batch['batch_id']}/approve",
        headers=headers,
        json={
            "account_id": 1,
            "shop_id": 10,
            "reviewer_name": "员工-17",
            "confirmed_sample_ids": [batch["samples"][0]["task_id"]],
            "confirmed": True,
        },
    )
    assert approved.status_code == 200
    assert approved.json()["approved_tasks"] == 1
    assert calls == []
