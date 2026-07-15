from contextlib import closing
from dataclasses import dataclass, field

import pytest

from ozon_repair.browser.rendered_products import RenderedProductText
from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.ozon.transport import RateLimited, ServerUnavailable
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.web.services import (
    LocalScanControlService,
    LoginRequiredForScan,
    ScanTargetRejected,
)
from tests.conftest import load_json_fixture


@dataclass
class ObserverSpy:
    company_id: str = "shop-1"
    calls: int = 0

    async def observe(self, page: object) -> str:
        self.calls += 1
        return self.company_id


@dataclass
class FakeScanPage:
    effects: list[object]
    url: str = "https://seller.ozon.ru/app/products/?filter=validation_state_fail"
    fetch_arguments: list[dict[str, object]] = field(default_factory=list)

    async def has_visible_text(self, text: str) -> bool:
        return text == "商品列表"

    async def evaluate(self, script: str, argument: dict[str, object]) -> dict[str, object]:
        assert "fetch" in script
        self.fetch_arguments.append(argument)
        effect = self.effects.pop(0)
        if isinstance(effect, BaseException):
            raise effect
        status, payload = effect
        return {"status": status, "json": payload}


@dataclass
class FakeContext:
    pages: list[FakeScanPage]

    async def new_page(self) -> FakeScanPage:
        raise AssertionError("the configured context already has a page")


@dataclass
class SessionSpy:
    page: FakeScanPage
    calls: list[int] = field(default_factory=list)

    async def get_or_activate(self, *, account_id: int) -> FakeContext:
        self.calls.append(account_id)
        return FakeContext([self.page])


@dataclass
class SleepSpy:
    calls: list[float] = field(default_factory=list)

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@dataclass
class CollectorSpy:
    values: dict[str, RenderedProductText]
    offer_calls: list[list[str]] = field(default_factory=list)

    async def collect(self, offer_ids: list[str]) -> dict[str, RenderedProductText]:
        self.offer_calls.append(offer_ids)
        return self.values


@dataclass
class CollectorFactorySpy:
    collector: CollectorSpy
    pages: list[object] = field(default_factory=list)

    def __call__(self, page: object) -> CollectorSpy:
        self.pages.append(page)
        return self.collector


@dataclass
class ServiceDeps:
    service: LocalScanControlService
    repository: AccountRepository
    factory: object
    page: FakeScanPage
    sessions: SessionSpy
    observer: ObserverSpy
    sleep: SleepSpy
    collector: CollectorSpy
    collector_factory: CollectorFactorySpy
    account_id: int
    shop_id: int


@pytest.fixture
def service_deps(tmp_path) -> ServiceDeps:  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
    repository = AccountRepository(factory)
    account = repository.create_account(
        account_code="operator-1",
        email_hint="operator***@example.test",
        user_data_dir="profiles/operator-1",
    )
    shop = repository.create_shop(account.id, "shop-1", "Test shop")
    page = FakeScanPage([(200, load_json_fixture("list_by_filter_title_and_image.json"))])
    sessions = SessionSpy(page)
    observer = ObserverSpy()
    sleep = SleepSpy()
    collector = CollectorSpy(
        {
            "offer-mixed": RenderedProductText(
                current_name="Правильное название",
                chinese_category="正确类目",
            )
        }
    )
    collector_factory = CollectorFactorySpy(collector)
    service = LocalScanControlService(
        repository=repository,
        factory=factory,
        sessions=sessions,  # type: ignore[arg-type]
        observer=observer,
        sleep=sleep,
        rendered_collector_factory=collector_factory,
    )
    return ServiceDeps(
        service,
        repository,
        factory,
        page,
        sessions,
        observer,
        sleep,
        collector,
        collector_factory,
        account.id,
        shop.id,
    )


@pytest.mark.asyncio
async def test_live_scan_uses_real_read_only_pipeline(service_deps: ServiceDeps) -> None:
    result = await service_deps.service.scan(
        ScanTarget(service_deps.account_id, service_deps.shop_id)
    )

    assert result == {
        "state": "completed",
        "account_code": "operator-1",
        "shop": "Test shop",
        "products_seen": 1,
        "errors_seen": 2,
        "tasks_created": 1,
    }
    assert service_deps.sessions.calls == [service_deps.account_id]
    assert service_deps.observer.calls == 1
    assert len(service_deps.page.fetch_arguments) == 1
    request = service_deps.page.fetch_arguments[0]
    assert request["companyId"] == "shop-1"
    assert request["body"]["limit"] == 100  # type: ignore[index]
    assert service_deps.collector_factory.pages == [service_deps.page]
    assert service_deps.collector.offer_calls == [["offer-mixed"]]
    with closing(service_deps.factory()) as connection:  # type: ignore[operator]
        assert connection.execute("SELECT count(*) FROM product_errors").fetchone()[0] == 2
        assert (
            connection.execute(
                "SELECT count(*) FROM repair_tasks WHERE status='discovered'"
            ).fetchone()[0]
            == 1
        )
        rows = connection.execute(
            "SELECT current_name, chinese_category FROM product_errors ORDER BY id"
        ).fetchall()
        assert {tuple(row) for row in rows} == {("Правильное название", "正确类目")}


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", ["account", "shop"])
async def test_disabled_target_stops_before_browser(
    service_deps: ServiceDeps, disabled: str
) -> None:
    if disabled == "account":
        service_deps.repository.set_account_enabled(service_deps.account_id, False)
    else:
        service_deps.repository.set_shop_enabled(service_deps.shop_id, False)

    with pytest.raises(ScanTargetRejected, match="enabled pair"):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert service_deps.sessions.calls == []
    assert service_deps.observer.calls == 0
    assert service_deps.page.fetch_arguments == []


@pytest.mark.asyncio
async def test_shop_from_another_account_stops_before_browser(service_deps: ServiceDeps) -> None:
    other = service_deps.repository.create_account(
        account_code="operator-2",
        email_hint="other***@example.test",
        user_data_dir="profiles/operator-2",
    )

    with pytest.raises(ScanTargetRejected, match="enabled pair"):
        await service_deps.service.scan(ScanTarget(other.id, service_deps.shop_id))

    assert service_deps.sessions.calls == []
    assert service_deps.observer.calls == 0
    assert service_deps.page.fetch_arguments == []


@pytest.mark.asyncio
async def test_login_required_stops_before_company_observation(service_deps: ServiceDeps) -> None:
    service_deps.page.url = "https://id.ozon.ru/login"

    with pytest.raises(LoginRequiredForScan, match="verification"):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert service_deps.observer.calls == 0
    assert service_deps.page.fetch_arguments == []


@pytest.mark.asyncio
async def test_company_mismatch_stops_before_api_fetch(service_deps: ServiceDeps) -> None:
    service_deps.observer.company_id = "other-shop"

    with pytest.raises(CompanyMismatch):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert service_deps.observer.calls == 1
    assert service_deps.page.fetch_arguments == []


@pytest.mark.asyncio
async def test_unauthorized_fetch_becomes_login_required(service_deps: ServiceDeps) -> None:
    service_deps.page.effects = [(401, {})]

    with pytest.raises(LoginRequiredForScan, match="verification"):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert len(service_deps.page.fetch_arguments) == 1
    assert service_deps.sleep.calls == []


@pytest.mark.asyncio
async def test_rate_limit_is_not_retried(service_deps: ServiceDeps) -> None:
    service_deps.page.effects = [(429, {})]

    with pytest.raises(RateLimited):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert len(service_deps.page.fetch_arguments) == 1
    assert service_deps.sleep.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("first_failure", [(500, {}), TimeoutError("slow response")])
async def test_transient_failure_retries_once(
    service_deps: ServiceDeps, first_failure: object
) -> None:
    service_deps.page.effects = [
        first_failure,
        (200, load_json_fixture("list_by_filter_title_and_image.json")),
    ]

    result = await service_deps.service.scan(
        ScanTarget(service_deps.account_id, service_deps.shop_id)
    )

    assert result["state"] == "completed"
    assert len(service_deps.page.fetch_arguments) == 2
    assert service_deps.sleep.calls == [1.0]


@pytest.mark.asyncio
async def test_second_server_failure_is_returned(service_deps: ServiceDeps) -> None:
    service_deps.page.effects = [(500, {}), (503, {})]

    with pytest.raises(ServerUnavailable):
        await service_deps.service.scan(
            ScanTarget(service_deps.account_id, service_deps.shop_id)
        )

    assert len(service_deps.page.fetch_arguments) == 2
    assert service_deps.sleep.calls == [1.0]


@pytest.mark.asyncio
async def test_live_scan_rejects_unconfigured_browser_before_network() -> None:
    service = LocalScanControlService()

    with pytest.raises(ScanTargetRejected, match="not configured"):
        await service.scan(ScanTarget(account_id=1, shop_id=1))
