from contextlib import closing
from dataclasses import dataclass, field

from fastapi.testclient import TestClient

from ozon_repair.browser.rendered_products import RenderedProductText
from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.main import AppDependencies, create_app
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.web.services import LocalScanControlService
from tests.conftest import load_json_fixture


@dataclass
class FakePage:
    payload: dict[str, object]
    url: str = "https://seller.ozon.ru/app/products/?filter=validation_state_fail"
    fetches: list[dict[str, object]] = field(default_factory=list)

    async def has_visible_text(self, text: str) -> bool:
        return text == "商品列表"

    async def evaluate(self, script: str, argument: dict[str, object]) -> dict[str, object]:
        assert "fetch" in script
        self.fetches.append(argument)
        return {"status": 200, "json": self.payload}


@dataclass
class FakeContext:
    pages: list[FakePage]


@dataclass
class FakeSessions:
    page: FakePage

    async def get_or_activate(self, *, account_id: int) -> FakeContext:
        assert account_id == 1
        return FakeContext([self.page])


@dataclass
class FakeObserver:
    async def observe(self, page: FakePage) -> str:
        return "shop-1"


@dataclass
class FakeRenderedCollector:
    async def collect(
        self, offer_ids: list[str]
    ) -> dict[str, RenderedProductText]:
        assert offer_ids == ["offer-mixed"]
        return {
            "offer-mixed": RenderedProductText(
                current_name="Правильное название",
                chinese_category="正确类目",
            )
        }


def test_api_runs_one_page_through_real_scan_pipeline(tmp_path) -> None:  # type: ignore[no-untyped-def]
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
    page = FakePage(load_json_fixture("list_by_filter_title_and_image.json"))
    control = LocalScanControlService(
        repository=repository,
        factory=factory,
        sessions=FakeSessions(page),  # type: ignore[arg-type]
        observer=FakeObserver(),
        rendered_collector_factory=lambda _page: FakeRenderedCollector(),
    )
    app = create_app(AppSettings(data_dir=tmp_path), AppDependencies(control=control))
    client = TestClient(app)

    response = client.post(
        "/api/control/scan",
        headers={"X-CSRF-Token": app.state.csrf_token},
        json={"mode": "scan", "account_id": account.id, "shop_id": shop.id},
    )

    assert response.status_code == 200
    assert response.json() == {
        "state": "completed",
        "account_code": "operator-1",
        "shop": "Test shop",
        "products_seen": 1,
        "errors_seen": 2,
        "tasks_created": 1,
    }
    assert len(page.fetches) == 1
    assert page.fetches[0]["path"] == "/api/v1/products/list-by-filter"
    with closing(factory()) as connection:
        assert connection.execute("SELECT count(*) FROM product_errors").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM repair_tasks").fetchone()[0] == 1
        stored = connection.execute(
            "SELECT current_name, chinese_category FROM product_errors LIMIT 1"
        ).fetchone()
        assert tuple(stored) == ("Правильное название", "正确类目")
