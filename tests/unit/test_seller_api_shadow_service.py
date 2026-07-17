from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from ozon_repair.domain.models import Account, AccountStatus, ScanTarget, Shop
from ozon_repair.seller_api.credentials import SellerApiCredentialError
from ozon_repair.seller_api.models import OfficialScanBatch, SellerApiCredentials
from ozon_repair.seller_api.service import (
    SellerApiShadowFailed,
    SellerApiShadowRejected,
    SellerApiShadowScanService,
)


@dataclass
class FakeAccounts:
    events: list[str]
    account: Account
    shop: Shop

    def get_account(self, account_id: int) -> Account:
        self.events.append("account")
        if account_id != self.account.id:
            raise KeyError(account_id)
        return self.account

    def get_shop(self, shop_id: int) -> Shop:
        self.events.append("shop")
        if shop_id != self.shop.id:
            raise KeyError(shop_id)
        return self.shop


@dataclass
class FakeResolver:
    events: list[str]
    value: SellerApiCredentials | Exception

    def resolve(self, account_id: int) -> SellerApiCredentials:
        self.events.append("credentials")
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


@dataclass
class FakeScanner:
    events: list[str]
    value: OfficialScanBatch | Exception
    calls: list[int] = field(default_factory=list)

    async def scan(self, *, limit: int) -> OfficialScanBatch:
        self.events.append("scan")
        self.calls.append(limit)
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


@dataclass
class FakeRepository:
    events: list[str]
    start_calls: list[tuple[ScanTarget, int]] = field(default_factory=list)
    complete_calls: list[tuple[int, str, str]] = field(default_factory=list)
    fail_calls: list[tuple[int, str, str]] = field(default_factory=list)

    def start(self, target: ScanTarget, limit: int) -> int:
        self.events.append("start")
        self.start_calls.append((target, limit))
        return 9

    def complete(
        self,
        run_id: int,
        batch: OfficialScanBatch,
        snapshot_json: str,
        snapshot_sha256: str,
    ) -> None:
        self.events.append("complete")
        self.complete_calls.append((run_id, snapshot_json, snapshot_sha256))

    def fail(self, run_id: int, error_type: str, error_message: str) -> None:
        self.events.append("fail")
        self.fail_calls.append((run_id, error_type, error_message))

    def get(self, run_id: int) -> dict[str, object]:
        self.events.append("get")
        return {"run": {"id": run_id, "state": "completed"}, "products": [], "errors": []}


def dependencies(
    *,
    account_enabled: bool = True,
    shop_enabled: bool = True,
    shop_account_id: int = 1,
    client_id: str = "company-1",
    scanner_value: OfficialScanBatch | Exception | None = None,
    resolver_value: SellerApiCredentials | Exception | None = None,
):  # type: ignore[no-untyped-def]
    events: list[str] = []
    account = Account(
        id=1,
        account_code="account-1",
        email_hint="masked",
        user_data_dir="profiles/account-1",
        status=AccountStatus.AUTHENTICATED,
        enabled=account_enabled,
        created_at=datetime.now(UTC),
    )
    shop = Shop(1, shop_account_id, "company-1", "Ozon-839", shop_enabled)
    batch = OfficialScanBatch(
        products=(),
        list_item_count=0,
        info_item_count=0,
        explicit_error_item_count=0,
        status_fallback_item_count=0,
        total_error_count=0,
        has_next_page=False,
        raw_responses={"list": [], "info": []},
    )
    scanner = FakeScanner(events, scanner_value if scanner_value is not None else batch)
    repository = FakeRepository(events)
    resolver = FakeResolver(
        events,
        resolver_value
        if resolver_value is not None
        else SellerApiCredentials(client_id=client_id, api_key="secret-1"),
    )

    def client_factory(credentials: SellerApiCredentials) -> object:
        events.append("client")
        assert credentials.api_key == "secret-1"
        return object()

    def scanner_factory(_: object) -> FakeScanner:
        events.append("scanner")
        return scanner

    service = SellerApiShadowScanService(
        accounts=FakeAccounts(events, account, shop),
        repository=repository,
        credentials=resolver,
        client_factory=client_factory,
        scanner_factory=scanner_factory,
    )
    return service, events, repository, scanner


@pytest.mark.asyncio
async def test_service_validates_then_completes_and_returns_detail() -> None:
    service, events, repository, scanner = dependencies()

    detail = await service.scan(ScanTarget(1, 1), limit=100)

    assert detail["run"] == {"id": 9, "state": "completed"}
    assert events == [
        "account",
        "shop",
        "credentials",
        "start",
        "client",
        "scanner",
        "scan",
        "complete",
        "get",
    ]
    assert repository.start_calls == [(ScanTarget(1, 1), 100)]
    assert scanner.calls == [100]
    assert repository.complete_calls[0][0] == 9
    assert repository.complete_calls[0][1] == '{"info":[],"list":[]}'
    assert len(repository.complete_calls[0][2]) == 64


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"account_enabled": False},
        {"shop_enabled": False},
        {"shop_account_id": 2},
        {"client_id": "other-company"},
        {
            "resolver_value": SellerApiCredentialError(
                "Ozon Seller API credentials are not configured"
            )
        },
    ],
)
async def test_service_rejects_preflight_without_network_or_run(kwargs) -> None:  # type: ignore[no-untyped-def]
    service, events, repository, scanner = dependencies(**kwargs)

    with pytest.raises(SellerApiShadowRejected):
        await service.scan(ScanTarget(1, 1), limit=100)

    assert "start" not in events
    assert "client" not in events
    assert scanner.calls == []
    assert repository.start_calls == []


@pytest.mark.asyncio
async def test_service_records_redacted_failure_after_run_start() -> None:
    service, events, repository, _ = dependencies(
        scanner_value=RuntimeError("secret-1 leaked")
    )

    with pytest.raises(SellerApiShadowFailed) as captured:
        await service.scan(ScanTarget(1, 1), limit=100)

    assert events[-1] == "fail"
    assert repository.fail_calls == [(9, "RuntimeError", "[REDACTED] leaked")]
    assert "secret-1" not in str(captured.value)


def test_service_get_delegates_to_shadow_repository() -> None:
    service, events, _, _ = dependencies()

    detail = service.get(9)

    assert detail["run"] == {"id": 9, "state": "completed"}
    assert events == ["get"]
