import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ozon_repair.domain.models import Account, AccountStatus, ScanTarget, Shop
from ozon_repair.error_contract.service import ErrorContractDiscoveryService
from ozon_repair.orchestration.account_operations import (
    AccountOperationConflict,
    AccountOperationCoordinator,
)
from ozon_repair.submissions.models import SubmissionState
from ozon_repair.web.services import (
    LocalLoginService,
    LocalScanControlService,
    LocalSubmissionService,
)


@dataclass
class Accounts:
    reads: int = 0

    def get_account(self, account_id: int) -> Account:
        self.reads += 1
        assert account_id == 1
        return Account(
            id=1,
            account_code="account-1",
            email_hint="masked",
            user_data_dir="profiles/account-1",
            status=AccountStatus.AUTHENTICATED,
            enabled=True,
            created_at=datetime(2026, 7, 20, tzinfo=UTC),
        )

    def get_shop(self, shop_id: int) -> Shop:
        self.reads += 1
        assert shop_id == 1
        return Shop(1, 1, "company-1", "Ozon-839", True)


class BlockingSessions:
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def get_or_activate(self, *, account_id: int):  # type: ignore[no-untyped-def]
        assert account_id == 1
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return type("Context", (), {"pages": []})()


class DiscoveryRepository:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def start(self, target: ScanTarget, requested_samples: int) -> int:
        self.calls.append(("start", target, requested_samples))
        return 1

    def fail(self, *args: object) -> None:
        self.calls.append(("fail", *args))

    def complete(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("complete", *args, kwargs))

    def get(self, run_id: int) -> dict[str, object]:
        return {"run": {"id": run_id}}


class SubmissionRepositoryMarker:
    def __init__(self) -> None:
        self.touched = False

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        self.touched = True
        raise AssertionError(f"submission repository must remain untouched: {name}")


class ConfirmationRepositoryMarker:
    def __init__(self) -> None:
        self.get_calls = 0
        self.written = False

    def get(self, run_id: int):  # type: ignore[no-untyped-def]
        assert run_id == 7
        self.get_calls += 1
        return SimpleNamespace(
            run=SimpleNamespace(
                state=SubmissionState.AWAITING_CANARY_CONFIRMATION,
                account_id=1,
                shop_id=1,
            )
        )

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        self.written = True
        raise AssertionError(f"submission repository must not write: {name}")


@pytest.mark.asyncio
async def test_discovery_blocks_other_browser_operations_before_side_effects() -> None:
    coordinator = AccountOperationCoordinator()
    accounts = Accounts()
    sessions = BlockingSessions()
    discovery_repository = DiscoveryRepository()
    submission_repository = SubmissionRepositoryMarker()
    discovery = ErrorContractDiscoveryService(
        accounts=accounts,
        repository=discovery_repository,
        sessions=sessions,  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    login = LocalLoginService(
        accounts, sessions, coordinator=coordinator  # type: ignore[arg-type]
    )
    scan = LocalScanControlService(
        repository=accounts,  # type: ignore[arg-type]
        factory=lambda: (_ for _ in ()).throw(AssertionError("db must not open")),
        sessions=sessions,  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    submission = LocalSubmissionService(
        repository=submission_repository,  # type: ignore[arg-type]
        accounts=accounts,  # type: ignore[arg-type]
        sessions=sessions,  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    confirmation_repository = ConfirmationRepositoryMarker()
    confirmation = LocalSubmissionService(
        repository=confirmation_repository,  # type: ignore[arg-type]
        accounts=accounts,  # type: ignore[arg-type]
        sessions=sessions,  # type: ignore[arg-type]
        coordinator=coordinator,
    )

    task = asyncio.create_task(discovery.discover(ScanTarget(1, 1)))
    await sessions.entered.wait()
    reads_while_held = accounts.reads

    with pytest.raises(AccountOperationConflict):
        await login.initialize(1)
    with pytest.raises(AccountOperationConflict):
        await login.reverify(1)
    with pytest.raises(AccountOperationConflict):
        await scan.scan(ScanTarget(1, 1))
    with pytest.raises(AccountOperationConflict):
        await submission.submit_canary(ScanTarget(1, 1), 1)
    submission.real_contract_diagnostic = True
    with pytest.raises(AccountOperationConflict):
        submission.reserve_three_item_pilot(
            ScanTarget(1, 1),
            1,
            reviewer_name="Reviewer",
            expected_selection_digest="0" * 64,
        )
    with pytest.raises(AccountOperationConflict):
        await confirmation.confirm_and_continue(7, "Reviewer")

    assert sessions.calls == 1
    assert accounts.reads == reads_while_held
    assert submission_repository.touched is False
    assert confirmation_repository.get_calls == 1
    assert confirmation_repository.written is False
    assert discovery_repository.calls == []

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["scan", "submission"])
async def test_scan_or_submission_blocks_discovery_before_run_start(holder: str) -> None:
    coordinator = AccountOperationCoordinator()
    accounts = Accounts()
    sessions = BlockingSessions()
    discovery_repository = DiscoveryRepository()
    discovery = ErrorContractDiscoveryService(
        accounts=accounts,
        repository=discovery_repository,
        sessions=sessions,  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    if holder == "scan":
        service = LocalScanControlService(
            repository=accounts,  # type: ignore[arg-type]
            factory=lambda: (_ for _ in ()).throw(AssertionError("db must not open")),
            sessions=sessions,  # type: ignore[arg-type]
            coordinator=coordinator,
        )
        task = asyncio.create_task(service.scan(ScanTarget(1, 1)))
    else:
        service = LocalSubmissionService(
            repository=SubmissionRepositoryMarker(),  # type: ignore[arg-type]
            accounts=accounts,  # type: ignore[arg-type]
            sessions=sessions,  # type: ignore[arg-type]
            coordinator=coordinator,
        )
        task = asyncio.create_task(service.submit_canary(ScanTarget(1, 1), 1))

    await sessions.entered.wait()
    with pytest.raises(AccountOperationConflict):
        await discovery.discover(ScanTarget(1, 1))
    assert discovery_repository.calls == []
    assert sessions.calls == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async with coordinator.hold(1):
        pass
