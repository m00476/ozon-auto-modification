from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ozon_repair.browser.login import LoginState
from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.error_contract.guard import ReadOnlyDiscoveryGuard
from ozon_repair.error_contract.models import PageErrorEvidence, ResponseCandidate
from ozon_repair.error_contract.observer import ObservationBuffer
from ozon_repair.error_contract.service import ErrorContractDiscoveryService
from ozon_repair.main import AppDependencies, create_app
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.repositories.error_contracts import ErrorContractRepository

BUSINESS_TABLES = (
    "accounts",
    "shops",
    "product_errors",
    "repair_tasks",
    "translations",
    "candidate_review_batches",
    "candidate_review_samples",
    "submission_runs",
    "submission_run_items",
    "runs",
    "seller_api_shadow_runs",
    "seller_api_shadow_products",
    "seller_api_shadow_errors",
)


def _seed_business_state(factory: Callable):  # type: ignore[type-arg]
    now = "2026-07-20T00:00:00+00:00"
    with closing(factory()) as connection, connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled,
                last_login_verified_at, created_at)
               VALUES (1, 'account-1', 'm***@example.test', 'profiles/account-1',
                       'authenticated', 1, ?, ?)""",
            (now, now),
        )
        connection.execute(
            """INSERT INTO shops
               (id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company-839', 'Ozon-839', 1)"""
        )
        connection.execute(
            """INSERT INTO translations
               (id, normalized_chinese, russian_text, source, approval_state,
                created_at, use_count)
               VALUES (1, '铅笔盒', 'Пеналы', 'fixture', 'approved', ?, 3)""",
            (now,),
        )
        connection.execute(
            """INSERT INTO product_errors
               (id, shop_id, item_id, offer_id, current_name, chinese_category,
                error_code, error_field, description, first_seen_at, last_seen_at)
               VALUES (1, 1, 'old-item', 'old-offer', 'Old title', '铅笔盒',
                       'TITLE_ERROR', 'name', '名称错误', ?, ?)""",
            (now, now),
        )
        connection.execute(
            """INSERT INTO repair_tasks
               (id, shop_id, item_id, rule_version, original_name, proposed_name,
                translation_id, status, attempts, created_at, updated_at)
               VALUES (1, 1, 'old-item', 'rule-v1', 'Old title', 'Пеналы', 1,
                       'processing', 1, ?, ?)""",
            (now, now),
        )
        connection.execute(
            """INSERT INTO candidate_review_batches
               (id, account_id, shop_id, vocabulary_version, sample_policy_version,
                task_count, candidate_digest, status, created_at)
               VALUES (1, 1, 1, 'v1', 'sample-v1', 1, 'digest-1', 'pending', ?)""",
            (now,),
        )
        connection.execute(
            """INSERT INTO candidate_review_samples
               (batch_id, task_id, sample_order, chinese_category, current_name,
                proposed_name)
               VALUES (1, 1, 1, '铅笔盒', 'Old title', 'Пеналы')"""
        )
        connection.execute(
            """INSERT INTO submission_runs
               (id, review_batch_id, account_id, shop_id, candidate_digest, state,
                canary_task_id, stop_requested, created_at, updated_at)
               VALUES (1, 1, 1, 1, 'digest-1', 'canary_running', 1, 0, ?, ?)""",
            (now, now),
        )
        connection.execute(
            """INSERT INTO submission_run_items
               (run_id, task_id, position, item_id, offer_id, original_name,
                proposed_name, state, phase, evidence_json)
               VALUES (1, 1, 1, 'old-item', 'old-offer', 'Old title', 'Пеналы',
                       'processing', 'preflight', '{}')"""
        )
        connection.execute(
            """INSERT INTO runs
               (id, mode, started_at, account_count, shop_count, product_count,
                result)
               VALUES (1, 'scan', ?, 1, 1, 1, 'running')""",
            (now,),
        )
        connection.execute(
            """INSERT INTO seller_api_shadow_runs
               (id, account_id, shop_id, state, requested_limit, started_at)
               VALUES (1, 1, 1, 'running', 100, ?)""",
            (now,),
        )
        connection.execute(
            """INSERT INTO seller_api_shadow_products
               (run_id, product_id, offer_id, name, error_source)
               VALUES (1, 'shadow-item', 'shadow-offer', 'Shadow title', 'errors')"""
        )
        connection.execute(
            """INSERT INTO seller_api_shadow_errors
               (run_id, product_id, position, source, code, field, message)
               VALUES (1, 'shadow-item', 1, 'errors', 'TITLE_ERROR', 'name',
                       'shadow message')"""
        )


def _snapshot_business(factory: Callable) -> dict[str, tuple[tuple[object, ...], ...]]:  # type: ignore[type-arg]
    with closing(factory()) as connection:
        return {
            table: tuple(
                tuple(row)
                for row in connection.execute(
                    f'SELECT * FROM "{table}" ORDER BY rowid'  # noqa: S608
                ).fetchall()
            )
            for table in BUSINESS_TABLES
        }


def _assert_business_unchanged(
    before: dict[str, tuple[tuple[object, ...], ...]],
    after: dict[str, tuple[tuple[object, ...], ...]],
) -> None:
    assert after == before


def _candidate(index: int) -> ResponseCandidate:
    return ResponseCandidate(
        item_id=str(5_000_000_000 + index),
        offer_id=f"offer-{index}",
        error_text="名称：标题错误",
        response_method="POST",
        response_path="/api/v1/products/list-by-filter",
        response_field_path="$.products[0].errors[0].description",
        error_code="TITLE_ERROR",
        error_field="name",
    )


class _HtmlLocator:
    async def get_attribute(self, name: str) -> str | None:
        assert name == "lang"
        return "zh-Hans"


class _Route:
    def __init__(self, sent: list[str]) -> None:
        self.sent = sent
        self.aborted = False

    async def abort(self, reason: str) -> None:
        assert reason == "blockedbyclient"
        self.aborted = True

    async def continue_(self) -> None:
        self.sent.append("network-send")


class _CDPSession:
    async def send(self, method: str, params: object | None = None) -> None:
        assert method in {"Network.enable", "Network.setBypassServiceWorker"}

    async def detach(self) -> None:
        pass


class _BrowserContext:
    async def new_cdp_session(self, page: object) -> _CDPSession:
        return _CDPSession()


class _Page:
    def __init__(self) -> None:
        self.url = "https://seller.ozon.ru/app/products/?filter=validation_state_fail"
        self.sent: list[str] = []
        self._handler = None
        self.context = _BrowserContext()

    def locator(self, selector: str) -> _HtmlLocator:
        assert selector == "html"
        return _HtmlLocator()

    async def route(self, pattern: str, handler) -> None:  # type: ignore[no-untyped-def]
        assert pattern == "**/*"
        self._handler = handler

    async def unroute(self, pattern: str, handler) -> None:  # type: ignore[no-untyped-def]
        assert pattern == "**/*"
        assert handler is self._handler
        self._handler = None

    async def attempt_write(self) -> None:
        assert self._handler is not None
        route = _Route(self.sent)
        request = SimpleNamespace(
            method="POST",
            url="https://seller.ozon.ru/api/example?token=secret#fragment",
        )
        await self._handler(route, request)
        assert route.aborted is True


class _Sessions:
    def __init__(self, page: _Page) -> None:
        self.context = SimpleNamespace(pages=[page])

    async def get_or_activate(self, account_id: int):  # type: ignore[no-untyped-def]
        assert account_id == 1
        return self.context


class _NetworkObserver:
    def __init__(self) -> None:
        self.buffer = ObservationBuffer()

    @asynccontextmanager
    async def capture(self, page: object) -> AsyncIterator[ObservationBuffer]:
        yield self.buffer


class _CompanyObserver:
    def __init__(
        self,
        network: _NetworkObserver,
        page: _Page,
        *,
        attempt_write: bool = False,
    ) -> None:
        self.network = network
        self.page = page
        self.attempt_write = attempt_write

    async def observe(self, page: object) -> str:
        assert page is self.page
        if self.attempt_write:
            await self.page.attempt_write()
        values = tuple(_candidate(index) for index in range(1, 31))
        self.network.buffer._mark_arrived(0)
        self.network.buffer._mark_observed(0)
        self.network.buffer._settle(0, values)
        return "company-839"


class _PageReader:
    async def read(
        self, page: object, candidate: ResponseCandidate
    ) -> PageErrorEvidence:
        return PageErrorEvidence(
            item_id=candidate.item_id,
            offer_id=candidate.offer_id,
            visible_error_texts=(candidate.error_text,),
        )


def _build_harness(tmp_path: Path, *, attempt_write: bool = False):
    settings = AppSettings(data_dir=tmp_path)
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    _seed_business_state(factory)
    page = _Page()
    network = _NetworkObserver()
    service = ErrorContractDiscoveryService(
        accounts=AccountRepository(factory),
        repository=ErrorContractRepository(factory),
        sessions=_Sessions(page),  # type: ignore[arg-type]
        login_detector=lambda page: __import__("asyncio").sleep(
            0, result=LoginState.AUTHENTICATED
        ),
        company_observer=_CompanyObserver(
            network, page, attempt_write=attempt_write
        ),
        network_observer=network,
        guard=ReadOnlyDiscoveryGuard(),
        page_reader=_PageReader(),
    )
    app = create_app(
        settings,
        AppDependencies(error_contract_discovery=service),
    )
    return app, factory, page


def _post(app, web: TestClient):  # type: ignore[no-untyped-def]
    return web.post(
        "/api/error-contract-discoveries",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={
            "account_id": 1,
            "shop_id": 1,
            "requested_samples": 30,
            "confirmed": True,
        },
    )


def _wait_terminal(web: TestClient, run_id: int):  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = web.get(f"/api/error-contract-discoveries/{run_id}")
        if response.json()["run"]["state"] != "running":
            return response
        time.sleep(0.05)
    raise AssertionError("discovery did not finish")


def test_fake_thirty_sample_discovery_changes_only_isolated_tables(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, factory, page = _build_harness(tmp_path)
    before = _snapshot_business(factory)

    with TestClient(app, raise_server_exceptions=False) as web:
        started = _post(app, web)
        assert started.status_code == 202
        assert started.json()["run"]["state"] == "running"
        response = _wait_terminal(web, started.json()["run"]["id"])

    assert response.status_code == 200
    assert response.json()["run"]["state"] == "validated"
    assert len(response.json()["samples"]) == 30
    assert page.sent == []
    _assert_business_unchanged(before, _snapshot_business(factory))
    with closing(factory()) as connection:
        assert tuple(
            connection.execute(
                "SELECT state, stage, valid_sample_count, matched_count, mismatch_count, "
                "missing_count FROM error_contract_discovery_runs"
            ).fetchone()
        ) == ("validated", "finished", 30, 30, 0, 0)
        assert connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples"
        ).fetchone()[0] == 30


def test_real_guard_blocks_write_before_send_and_safely_fails_run(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, factory, page = _build_harness(tmp_path, attempt_write=True)
    before = _snapshot_business(factory)

    with TestClient(app, raise_server_exceptions=False) as web:
        started = _post(app, web)
        assert started.status_code == 202
        response = _wait_terminal(web, started.json()["run"]["id"])

    assert response.status_code == 200
    assert response.json()["run"]["state"] == "failed"
    assert response.json()["run"]["blocked_request_method"] == "POST"
    assert response.json()["run"]["blocked_request_path"] == "/api/example"
    assert "token" not in response.text
    assert "secret" not in response.text
    assert "https://seller.ozon.ru" not in response.text
    assert page.sent == []
    _assert_business_unchanged(before, _snapshot_business(factory))
    with closing(factory()) as connection:
        assert tuple(
            connection.execute(
                "SELECT state, stage, error_type, error_message, "
                "blocked_request_method, blocked_request_path "
                "FROM error_contract_discovery_runs"
            ).fetchone()
        ) == (
            "failed",
            "finished",
            "write_request_blocked",
            "seller write request was blocked",
            "POST",
            "/api/example",
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples"
        ).fetchone()[0] == 0


def test_business_snapshot_assertion_detects_same_count_state_mutation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    _, factory, _ = _build_harness(tmp_path)
    before = _snapshot_business(factory)
    with closing(factory()) as connection, connection:
        connection.execute(
            "UPDATE repair_tasks SET status='ready' WHERE id=1"
        )

    with pytest.raises(AssertionError):
        _assert_business_unchanged(before, _snapshot_business(factory))


def test_operations_document_states_the_discovery_stop_boundary() -> None:
    text = Path("docs/operations.md").read_text(encoding="utf-8")

    assert "Ozon-839 页面错误契约发现" in text
    assert "30/30" in text
    assert "insufficient_samples" in text
    assert "write_request_blocked" in text
    assert "不修改商品标题" in text
    assert "不授权提交" in text
    assert "SQLite 本地证据" in text
    assert "GET API 安全投影" in text
    for retained_field in (
        "item_id",
        "offer_id",
        "interface_error_text",
        "page_error_text",
        "精确响应路径",
        "精确字段路径",
    ):
        assert retained_field in text
    assert "规范化后的 `interface_error_text` 和 `page_error_text`" in text
    assert "不返回原始响应、请求体、请求头或任何登录秘密" in text
    assert "`textContent`" in text
