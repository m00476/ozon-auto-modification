import json
import sqlite3
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ozon_repair.db import migrate
from ozon_repair.domain.models import ProductError
from ozon_repair.ozon.classifier import TitleErrorClassifier
from ozon_repair.repair.browser_requests import (
    BrowserResponse,
    CapturedBrowserRequest,
    CapturedTemplates,
    ReplayResult,
)
from ozon_repair.repositories.tasks import TaskRepository

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def load_json_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def title_error() -> dict:
    return load_json_fixture("list_by_filter_title_and_image.json")["products"][0]["part_errors"][
        "errors"
    ][0]


@pytest.fixture
def image_error() -> dict:
    return load_json_fixture("list_by_filter_title_and_image.json")["products"][0]["part_errors"][
        "errors"
    ][1]


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self._visible_text: set[str] = set()

    def set_visible_text(self, text: str) -> None:
        self._visible_text.add(text)

    async def has_visible_text(self, text: str) -> bool:
        return text in self._visible_text


@pytest.fixture
def fake_page() -> FakePage:
    return FakePage()


class FakeTransport:
    """Deterministic, redacted transport used by scanner tests."""

    def __init__(self) -> None:
        self._responses: list[dict] = []
        self._repeated_cursor: str | None = None
        self.requests: list[dict] = []

    def queue_fixture(self, name: str) -> None:
        self._responses.append(load_json_fixture(name))

    def queue_response(self, response: dict) -> None:
        self._responses.append(response)

    def repeat_cursor(self, cursor: str) -> None:
        self._repeated_cursor = cursor

    async def post_list_by_filter(self, body: dict, *, company_id: str) -> dict:
        self.requests.append(body)
        if self._repeated_cursor is not None:
            return {
                "total_items": 1,
                "cursor": self._repeated_cursor,
                "products": [
                    {
                        "company_id": company_id,
                        "item_id": "item-loop",
                        "part_errors": {"errors": []},
                    }
                ],
            }
        return self._responses.pop(0)


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()


class FakeScanner:
    def __init__(self, errors: list[ProductError]) -> None:
        self.errors = errors
        self.company_ids: list[str] = []

    async def scan(self, *, company_id: str) -> AsyncIterator[ProductError]:
        self.company_ids.append(company_id)
        for error in self.errors:
            yield error


class SnapshotRepositorySpy:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self.snapshot_count = 0

    def upsert(self, error: ProductError) -> None:
        self.snapshot_count += 1
        self._connection.execute(
            """INSERT INTO product_errors
            (shop_id, item_id, offer_id, current_name, chinese_category, error_code,
             attribute_id, attribute_name, description, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                error.shop_id,
                error.item_id,
                error.offer_id,
                error.current_name,
                error.chinese_category,
                error.error_code,
                error.attribute_id,
                error.attribute_name,
                error.description,
                error.discovered_at.isoformat(),
                error.discovered_at.isoformat(),
            ),
        )
        self._connection.commit()


class TaskRepositorySpy(TaskRepository):
    def __init__(self, connection: sqlite3.Connection) -> None:
        super().__init__(lambda: connection)
        self.manual_count = 0

    def create_manual(self, **kwargs: object):  # type: ignore[no-untyped-def]
        self.manual_count += 1
        return super().create_manual(**kwargs)


@dataclass
class ScanDeps:
    scanner: FakeScanner
    classifier: TitleErrorClassifier
    snapshot_repository: SnapshotRepositorySpy
    task_repository: TaskRepositorySpy
    shop_company_ids: dict[int, str]


def _error(
    item_id: str,
    *,
    chinese_category: str = "测试类目",
    attribute_id: str | None = "4180",
    attribute_name: str = "名称",
    description: str = "название слишком длинное",
) -> ProductError:
    from datetime import UTC, datetime

    return ProductError(
        shop_id=1,
        item_id=item_id,
        offer_id=f"offer-{item_id}",
        current_name="Исходное название",
        chinese_category=chinese_category,
        error_code="DESCRIPTION_DECLINE",
        attribute_id=attribute_id,
        attribute_name=attribute_name,
        description=description,
        discovered_at=datetime.now(UTC),
    )


@pytest.fixture
def deps() -> ScanDeps:
    connection = sqlite3.connect(":memory:")
    migrate(connection)
    connection.execute(
        "INSERT INTO accounts(account_code, email_hint, user_data_dir, status, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("account-1", "a***@example.test", "profile-account-1", "authenticated", "2026-07-14"),
    )
    connection.execute(
        "INSERT INTO shops(account_id, company_id, display_name) VALUES (?, ?, ?)",
        (1, "company-1", "Test shop"),
    )
    connection.commit()
    return ScanDeps(
        scanner=FakeScanner(
            [
                _error("item-supported"),
                _error("item-missing-category", chinese_category=""),
                _error(
                    "item-conflict",
                    attribute_name="图片",
                    description="название слишком длинное",
                ),
            ]
        ),
        classifier=TitleErrorClassifier(),
        snapshot_repository=SnapshotRepositorySpy(connection),
        task_repository=TaskRepositorySpy(connection),
        shop_company_ids={1: "company-1"},
    )


@dataclass(frozen=True)
class FakeTranslationRecord:
    normalized_chinese: str
    russian_text: str
    provider: str
    approval_state: str
    vocabulary_version: str | None
    created_at: datetime


@dataclass
class MemoryTranslationRepository:
    records: list[FakeTranslationRecord] = field(default_factory=list)
    unique_terms_seen: int = 0

    def get_vocabulary(self, normalized_chinese: str) -> FakeTranslationRecord | None:
        return next(
            (
                record
                for record in self.records
                if record.normalized_chinese == normalized_chinese
                and record.provider == "vocabulary"
                and record.approval_state == "approved"
            ),
            None,
        )

    def get_cache(self, normalized_chinese: str) -> FakeTranslationRecord | None:
        return next(
            (
                record
                for record in self.records
                if record.normalized_chinese == normalized_chinese
                and record.approval_state not in {"rejected", "disabled"}
            ),
            None,
        )

    def approve(self, chinese: str, russian: str, *, vocabulary_version: str) -> None:
        self.cache(
            chinese,
            russian,
            provider="vocabulary",
            approval_state="approved",
            vocabulary_version=vocabulary_version,
        )

    def cache(
        self,
        chinese: str,
        russian: str,
        *,
        provider: str,
        approval_state: str,
        vocabulary_version: str | None,
    ) -> None:
        import re
        import unicodedata

        normalized = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", chinese)).strip()
        self.records.append(
            FakeTranslationRecord(
                normalized,
                russian,
                provider,
                approval_state,
                vocabulary_version,
                datetime.now(UTC),
            )
        )

    def store(self, record: FakeTranslationRecord) -> None:
        self.records.append(record)
        self.unique_terms_seen += 1

    def count_unique(self) -> int:
        return self.unique_terms_seen

    def count_created_on(self, day: str) -> int:
        return sum(record.created_at.date().isoformat() == day for record in self.records)


@dataclass
class FakeTranslationProvider:
    name: str
    return_value: str = "Оборудование"
    error: Exception | None = None
    calls: int = 0

    async def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.return_value


@dataclass
class TranslationDeps:
    repository: MemoryTranslationRepository
    primary: FakeTranslationProvider
    backup: FakeTranslationProvider

    def _values(self) -> dict[str, object]:
        return {
            "repository": self.repository,
            "primary": self.primary,
            "backup": self.backup,
        }

    def keys(self):  # type: ignore[no-untyped-def]
        return self._values().keys()

    def __getitem__(self, key: str) -> object:
        return self._values()[key]


@pytest.fixture
def translation_deps() -> TranslationDeps:
    return TranslationDeps(
        repository=MemoryTranslationRepository(),
        primary=FakeTranslationProvider("deepl"),
        backup=FakeTranslationProvider("google"),
    )


class FakeRequest:
    def __init__(self, payload: object | None = None) -> None:
        self.post_data_json = payload


class FakeResponse:
    def __init__(
        self,
        url: str,
        payload: object,
        *,
        ok: bool = True,
        status: int | None = None,
        request_payload: object | None = None,
    ) -> None:
        self.url = url
        self._payload = payload
        self.ok = ok
        self.status = status if status is not None else (200 if ok else 400)
        self.request = FakeRequest(request_payload)

    async def json(self) -> object:
        return self._payload


class FakeResponseExpectation:
    def __init__(self, page: "FakeEditPage", predicate, *, kind: str) -> None:  # type: ignore[no-untyped-def]
        import asyncio

        self._page = page
        self._predicate = predicate
        self._kind = kind
        self._future: asyncio.Future[FakeResponse] = asyncio.get_running_loop().create_future()

    async def __aenter__(self) -> "FakeResponseExpectation":
        self._page.expectations.append(self)
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:  # type: ignore[no-untyped-def]
        self._page.expectations.remove(self)
        return None

    @property
    def value(self):  # type: ignore[no-untyped-def]
        if self._kind == "draft_update" and self._page.rewrite_after_draft_ack_once:
            self._page.current_name = self._page.rewrite_after_draft_ack_once
            self._page.rewrite_after_draft_ack_once = None
        if not self._future.done():
            self._future.set_exception(TimeoutError("matching response was not observed"))
        return self._future

    def accept(self, response: FakeResponse) -> None:
        if self._predicate(response) and not self._future.done():
            self._future.set_result(response)


class FakeNameInput:
    def __init__(self, page: "FakeEditPage") -> None:
        self._page = page

    async def wait_for(self, *, state: str) -> None:
        if state != "visible":
            raise AssertionError("worker must wait for a visible name field")

    async def input_value(self) -> str:
        if self._page.name_read_values:
            return self._page.name_read_values.pop(0)
        if self._page.current_name == "Новый заголовок":
            self._page.event_order.append("candidate_read")
        return self._page.current_name

    async def get_attribute(self, name: str) -> str | None:
        return self._page.maxlength if name == "maxlength" else None

    async def evaluate(self, expression: str, arg: object | None = None) -> bool | None:
        if "validity.valid" in expression:
            return (
                self._page.title_is_valid
                and self._page.current_name not in self._page.invalid_values
            )
        if "maskRef" in expression:
            assert isinstance(arg, str)
            self._page.masked_evaluation_expressions.append(expression)
            self._page.masked_set_values.append(arg)
            if not self._page.masked_input_available:
                return False
            if self._page.masked_input_fallback_succeeds:
                self._page.current_name = arg
                self._page.draft_update_request_payload = {"name": arg}
                self._page.emit_draft_update()
                return True
            return False
        assert "HTMLInputElement.prototype" in expression
        assert isinstance(arg, str)
        self._page.controlled_evaluation_expressions.append(expression)
        self._page.controlled_set_values.append(arg)
        if self._page.controlled_input_fallback_succeeds:
            self._page.current_name = arg
            self._page.draft_update_request_payload = {"name": arg}
            self._page.emit_draft_update()
        return None

    async def fill(self, value: str) -> None:
        self._page.current_name = value
        self._page.name_fills.append(value)

    async def click(self) -> None:
        self._page.name_clicks += 1

    async def press(self, key: str) -> None:
        self._page.name_key_presses.append(key)
        if key == "Control+A":
            self._page.name_selection_all = True
        elif key == "Backspace" and self._page.name_selection_all:
            self._page.current_name = ""
            self._page.name_selection_all = False
        elif key == "Tab" and self._page.rewrite_after_blur_once is not None:
            self._page.current_name = self._page.rewrite_after_blur_once
            self._page.rewrite_after_blur_once = None
        if key == "Tab":
            self._page.emit_draft_update()

    async def press_sequentially(self, value: str, *, delay: int) -> None:
        assert delay >= 0
        self._page.current_name += value
        self._page.name_fills.append(value)
        if value != "Original":
            self._page.event_order.append("title_input")


class FakeSubmitButton:
    def __init__(self, page: "FakeEditPage") -> None:
        self._page = page

    async def wait_for(self, *, state: str) -> None:
        if state != "visible":
            raise AssertionError("worker must wait for visible submit action")

    async def click(self) -> None:
        self._page.waiters_ready_before_click = len(self._page.expectations) == 2
        self._page.submit_clicks += 1
        self._page.event_order.append("submit")
        self._page.emit(
            FakeResponse("https://seller.test/api/v1/item/update", self._page.update_response)
        )
        self._page.emit(
            FakeResponse(
                "https://seller.test/api/draft_storage/complete",
                self._page.complete_response,
            )
        )


class FakeEditPage:
    def __init__(self) -> None:
        self.current_name = "Original"
        self.name_read_values: list[str] = []
        self.controlled_input_fallback_succeeds = True
        self.controlled_evaluation_expressions: list[str] = []
        self.controlled_set_values: list[str] = []
        self.masked_input_available = False
        self.masked_input_fallback_succeeds = True
        self.masked_evaluation_expressions: list[str] = []
        self.masked_set_values: list[str] = []
        self.maxlength: str | None = "120"
        self.title_is_valid = True
        self.invalid_values: set[str] = set()
        self.missing_name = False
        self.missing_submit = False
        self.update_response: object = [{"item_id": "item-1"}]
        self.complete_response: object = {}
        self.expectations: list[FakeResponseExpectation] = []
        self.name_fills: list[str] = []
        self.name_clicks = 0
        self.name_key_presses: list[str] = []
        self.name_selection_all = False
        self.rewrite_after_blur_once: str | None = None
        self.rewrite_after_draft_ack_once: str | None = None
        self.draft_update_ok = True
        self.draft_update_payload: object = {}
        self.draft_update_status: int | None = None
        self.draft_update_redirect_status: int | None = None
        self.draft_update_request_payload: object = {"name": "Новый заголовок"}
        self.draft_update_prior_request_payloads: list[object] = []
        self.event_order: list[str] = []
        self.final_listener_count = 0
        self.submit_clicks = 0
        self.waiters_ready_before_click = False
        self.replayed_paths: list[str] = []
        self.ui_remote_write_calls: list[str] = []
        self.visited_paths: list[str] = []
        self.untouched_fields = {
            "price": "100",
            "dimensions": "10x20x30",
            "images": "image-1,image-2",
            "attributes": "colour=blue",
        }

    async def goto(self, path: str, *, wait_until: str) -> None:
        assert wait_until == "domcontentloaded"
        self.visited_paths.append(path)

    def get_by_label(self, label: str, *, exact: bool = False) -> FakeNameInput:
        assert label == "名称" and exact is True
        if self.missing_name:
            raise RuntimeError("name input unavailable")
        return FakeNameInput(self)

    def get_by_role(self, role: str, *, name) -> FakeSubmitButton:  # type: ignore[no-untyped-def]
        assert role == "button"
        assert name.search("发送进行审核")
        if self.missing_submit:
            raise RuntimeError("submit action unavailable")
        return FakeSubmitButton(self)

    def expect_response(  # type: ignore[no-untyped-def]
        self, predicate, *, timeout: int | None = None
    ) -> FakeResponseExpectation:
        draft = FakeResponse(
            "https://seller.test/api/draft_storage/update",
            self.draft_update_payload,
            ok=self.draft_update_ok,
            status=self.draft_update_status,
            request_payload={"name": "Новый заголовок"},
        )
        kind = "draft_update" if predicate(draft) else "final"
        if kind == "draft_update":
            assert timeout == 45_000
            self.event_order.append("draft_listener")
        else:
            self.final_listener_count += 1
            if self.final_listener_count == 2:
                self.event_order.append("final_listeners")
        return FakeResponseExpectation(self, predicate, kind=kind)

    def emit_draft_update(self) -> None:
        for payload in self.draft_update_prior_request_payloads:
            self.emit(
                FakeResponse(
                    "https://seller.test/api/draft_storage/update",
                    {},
                    request_payload=payload,
                )
            )
        if self.draft_update_redirect_status is not None:
            self.emit(
                FakeResponse(
                    "https://seller.test/api/draft_storage/update",
                    {},
                    ok=False,
                    status=self.draft_update_redirect_status,
                    request_payload=self.draft_update_request_payload,
                )
            )
        response = FakeResponse(
            "https://seller.test/api/draft_storage/update",
            self.draft_update_payload,
            ok=self.draft_update_ok,
            status=self.draft_update_status,
            request_payload=self.draft_update_request_payload,
        )
        matched = any(
            expectation._kind == "draft_update"  # noqa: SLF001
            for expectation in self.expectations
        )
        self.emit(response)
        if matched:
            self.event_order.append("draft_ack")

    def emit(self, response: FakeResponse) -> None:
        for expectation in self.expectations:
            expectation.accept(response)

    async def content(self) -> str:
        return "<main>diagnostic-only</main>"

    async def wait_for_timeout(self, milliseconds: int) -> None:
        assert milliseconds >= 0


class FakeBrowserRequestTransport:
    def __init__(self, page: FakeEditPage, *, expected_origin: str) -> None:
        self._page = page
        self._capture_count = 0

    @asynccontextmanager
    async def capture_templates(self, *, item_id: str):  # type: ignore[no-untyped-def]
        self._capture_count += 1
        captured = CapturedTemplates()
        yield captured
        headers = {
            "content-type": "application/json",
            "x-o3-company-id": "company-1",
        }
        if self._capture_count == 1:
            payload = self._page.draft_update_request_payload
            if isinstance(payload, dict):
                captured.requests.append(
                    CapturedBrowserRequest(
                        path="/api/draft_storage/update",
                        method="POST",
                        headers=headers,
                        payload=payload,
                    )
                )
        else:
            captured.requests.extend(
                (
                    CapturedBrowserRequest(
                        path="/api/v1/item/update",
                        method="POST",
                        headers=headers,
                        payload={
                            "item_id": item_id,
                            "name": self._page.current_name,
                        },
                    ),
                    CapturedBrowserRequest(
                        path="/api/draft_storage/complete",
                        method="POST",
                        headers=headers,
                        payload={"guid": "draft-1"},
                    ),
                )
            )

    async def replay_draft(
        self, request: CapturedBrowserRequest, *, company_id: str
    ) -> BrowserResponse:
        assert company_id == "company-1"
        self._page.replayed_paths.append(request.path)
        return BrowserResponse(ok=True, status=200, body={})

    async def replay_final(
        self,
        update_request: CapturedBrowserRequest,
        complete_request: CapturedBrowserRequest,
        *,
        item_id: str,
        company_id: str,
    ) -> ReplayResult:
        assert item_id == "item-1"
        assert company_id == "company-1"
        self._page.replayed_paths.extend(
            (update_request.path, complete_request.path)
        )
        return ReplayResult(update_ack=True, complete_ack=True)


@dataclass
class FakeScreenshotRecorder:
    captures: list[str] = field(default_factory=list)

    async def capture(self, page: FakeEditPage, reason: str) -> None:
        self.captures.append(reason)


@dataclass
class FakeDomDiagnostic:
    entries: list[tuple[str, str]] = field(default_factory=list)

    async def record(self, page: FakeEditPage, reason: str) -> None:
        self.entries.append((reason, await page.content()))


@dataclass
class WorkerDeps(Mapping[str, object]):
    page: FakeEditPage
    screenshots: FakeScreenshotRecorder
    diagnostics: FakeDomDiagnostic
    verified_company_ids: list[str] = field(default_factory=list)

    async def verify_company(self, company_id: str) -> None:
        self.verified_company_ids.append(company_id)

    def _values(self) -> dict[str, object]:
        return {
            "page": self.page,
            "verify_company": self.verify_company,
            "screenshots": self.screenshots,
            "diagnostics": self.diagnostics,
            "request_transport_factory": FakeBrowserRequestTransport,
        }

    def __getitem__(self, key: str) -> object:
        return self._values()[key]

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._values())

    def __len__(self) -> int:
        return len(self._values())


@pytest.fixture
def worker_deps() -> WorkerDeps:
    return WorkerDeps(
        page=FakeEditPage(),
        screenshots=FakeScreenshotRecorder(),
        diagnostics=FakeDomDiagnostic(),
    )
