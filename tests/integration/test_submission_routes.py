import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.domain.models import ScanTarget
from ozon_repair.main import (
    AppDependencies,
    _finalize_submission_task,
    create_app,
    run,
)
from ozon_repair.orchestration.account_operations import (
    AccountOperationConflict,
    AccountOperationCoordinator,
)
from ozon_repair.submissions.models import (
    SubmissionBatchPreview,
    SubmissionCandidate,
    SubmissionDiagnosticPreview,
    SubmissionItem,
    SubmissionItemState,
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.web.services import LocalSubmissionService

NOW = datetime(2026, 7, 15, tzinfo=UTC)


def _detail(state: SubmissionState) -> SubmissionRunDetail:
    run = SubmissionRun(
        id=7,
        review_batch_id=3,
        account_id=1,
        shop_id=9,
        candidate_digest="digest",
        state=state,
        total_count=1,
        canary_task_id=11,
        stop_requested=False,
        confirmed_by=None,
        created_at=NOW,
        updated_at=NOW,
        canary_confirmed_at=None,
        completed_at=None,
        last_error_type=None,
        last_error_message=None,
    )
    item = SubmissionItem(
        run_id=7,
        task_id=11,
        position=1,
        item_id="item-11",
        offer_id="offer-11",
        original_name="Old",
        proposed_name="New",
        state=SubmissionItemState.SUBMITTED,
        update_ack=True,
        draft_ack=True,
        started_at=NOW,
        finished_at=NOW,
        error_type=None,
        error_message=None,
    )
    return SubmissionRunDetail(run, (item,))


@dataclass
class SubmissionSpy:
    def __post_init__(self) -> None:
        self.canaries: list[tuple[ScanTarget, int]] = []
        self.confirmations: list[tuple[int, str]] = []
        self.stops: list[int] = []
        self.gets: list[int] = []
        self.reservations: list[int] = []
        self.batch_previews: list[tuple[ScanTarget, int, int]] = []
        self.diagnostic_previews: list[tuple[ScanTarget, int]] = []
        self.pilot_previews: list[tuple[ScanTarget, int]] = []

    async def submit_canary(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionRunDetail:
        self.canaries.append((target, review_batch_id))
        return _detail(SubmissionState.AWAITING_CANARY_CONFIRMATION)

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        self.confirmations.append((run_id, reviewer_name))
        return _detail(SubmissionState.COMPLETED)

    def request_stop(self, run_id: int) -> SubmissionRunDetail:
        self.stops.append(run_id)
        return _detail(SubmissionState.STOPPED)

    def get(self, run_id: int) -> SubmissionRunDetail:
        self.gets.append(run_id)
        return _detail(SubmissionState.AWAITING_CANARY_CONFIRMATION)

    def reserve_confirmation(self, run_id: int):  # type: ignore[no-untyped-def]
        service = self
        self.reservations.append(run_id)

        class Reservation:
            async def execute(self, reviewer_name: str) -> SubmissionRunDetail:
                return await service.confirm_and_continue(run_id, reviewer_name)

            def release(self) -> None:
                return None

        return Reservation()

    def preview_batch(
        self, target: ScanTarget, review_batch_id: int, *, limit: int
    ) -> SubmissionBatchPreview:
        self.batch_previews.append((target, review_batch_id, limit))
        return SubmissionBatchPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            limit=limit,
            approved_digest="b" * 64,
            selection_digest="a" * 64,
            items=tuple(
                SubmissionCandidate(
                    position=position,
                    task_id=position,
                    item_id=f"item-{position}",
                    offer_id=f"offer-{position}",
                    original_name=f"Old {position}",
                    proposed_name=f"New {position}",
                )
                for position in range(1, 11)
            ),
        )

    def preview_single_diagnostic(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionDiagnosticPreview:
        self.diagnostic_previews.append((target, review_batch_id))
        return SubmissionDiagnosticPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            approved_digest="b" * 64,
            selection_digest="a" * 64,
            candidate=SubmissionCandidate(
                position=1,
                task_id=4,
                item_id="5481489522",
                offer_id="offer-4",
                original_name="Old",
                proposed_name="New",
            ),
        )

    def preview_three_item_pilot(
        self, target: ScanTarget, review_batch_id: int
    ) -> SubmissionBatchPreview:
        self.pilot_previews.append((target, review_batch_id))
        return SubmissionBatchPreview(
            account_id=target.account_id,
            shop_id=target.shop_id,
            review_batch_id=review_batch_id,
            limit=3,
            approved_digest="b" * 64,
            selection_digest="a" * 64,
            items=tuple(
                SubmissionCandidate(
                    position=position,
                    task_id=position,
                    item_id=f"item-{position}",
                    offer_id=f"offer-{position}",
                    original_name=f"Old {position}",
                    proposed_name=f"New {position}",
                )
                for position in range(1, 4)
            ),
        )


class CompletedTask:
    def __init__(self, error: Exception | None = None) -> None:
        self.result_consumed = False
        self.error = error

    def result(self) -> SubmissionRunDetail:
        self.result_consumed = True
        if self.error is not None:
            raise self.error
        return _detail(SubmissionState.COMPLETED)


class LeaseReservation:
    def __init__(self, lease) -> None:  # type: ignore[no-untyped-def]
        self.lease = lease
        self.release_calls = 0

    def release(self) -> None:
        self.release_calls += 1
        self.lease.release()


class ConfirmationRepository:
    def __init__(self) -> None:
        self.get_calls = 0
        self.stop_calls = 0
        self.stop_error: Exception | None = None

    def get(self, run_id: int) -> SubmissionRunDetail:
        assert run_id == 7
        self.get_calls += 1
        return _detail(SubmissionState.AWAITING_CANARY_CONFIRMATION)

    def request_stop(self, run_id: int) -> None:
        assert run_id == 7
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error


class GatedConfirmationCore:
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def confirm_and_continue(
        self, run_id: int, reviewer_name: str
    ) -> SubmissionRunDetail:
        assert (run_id, reviewer_name) == (7, "Reviewer")
        self.entered.set()
        await self.release.wait()
        return _detail(SubmissionState.COMPLETED)


def _local_confirmation_app(tmp_path):  # type: ignore[no-untyped-def]
    repository = ConfirmationRepository()
    coordinator = AccountOperationCoordinator()
    service = LocalSubmissionService(
        repository=repository,  # type: ignore[arg-type]
        accounts=object(),  # type: ignore[arg-type]
        coordinator=coordinator,
    )
    core = GatedConfirmationCore()

    async def service_for(target: ScanTarget) -> GatedConfirmationCore:
        assert target == ScanTarget(1, 9)
        return core

    service._service_for = service_for  # type: ignore[method-assign]
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=service),
    )
    return app, repository, coordinator, core


def _confirmation_payload() -> dict[str, object]:
    return {"reviewer_name": "Reviewer", "confirmed": True}


def _batch_payload() -> dict[str, object]:
    return {
        "account_id": 1,
        "shop_id": 1,
        "review_batch_id": 1,
        "limit": 10,
        "reviewer_name": "马允杰",
        "selection_digest": "a" * 64,
        "confirmed": True,
    }


class GatedBatchReservation:
    run_id = 7

    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        self.lease = coordinator.acquire(1)
        self.entered = asyncio.Event()
        self.release_event = asyncio.Event()

    async def execute(self) -> SubmissionRunDetail:
        self.entered.set()
        try:
            await self.release_event.wait()
            return _detail(SubmissionState.COMPLETED)
        finally:
            self.lease.release()

    def release(self) -> None:
        self.lease.release()


class BatchSubmissionSpy(SubmissionSpy):
    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.reservation: GatedBatchReservation | None = None

    def reserve_batch(self, *args: object, **kwargs: object) -> GatedBatchReservation:
        self.reservation = GatedBatchReservation(self.coordinator)
        return self.reservation


class ThreeItemPilotSubmissionSpy(SubmissionSpy):
    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.reservation: GatedBatchReservation | None = None

    def reserve_three_item_pilot(
        self, *args: object, **kwargs: object
    ) -> GatedBatchReservation:
        self.reservation = GatedBatchReservation(self.coordinator)
        return self.reservation


class GatedDiagnosticReservation:
    run_id = 7

    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        self.lease = coordinator.acquire(1)
        self.entered = asyncio.Event()
        self.release_event = asyncio.Event()

    async def execute(self) -> SubmissionRunDetail:
        self.entered.set()
        try:
            await self.release_event.wait()
            return _detail(SubmissionState.STOPPED)
        finally:
            self.lease.release()

    def release(self) -> None:
        self.lease.release()


class DiagnosticSubmissionSpy(SubmissionSpy):
    def __init__(self, coordinator: AccountOperationCoordinator) -> None:
        super().__init__()
        self.coordinator = coordinator
        self.reservation: GatedDiagnosticReservation | None = None
        self.starts: list[tuple[ScanTarget, int, int, str, str]] = []

    def reserve_single_diagnostic(
        self,
        target: ScanTarget,
        review_batch_id: int,
        *,
        expected_task_id: int,
        expected_item_id: str,
        expected_selection_digest: str,
    ) -> GatedDiagnosticReservation:
        self.starts.append(
            (
                target,
                review_batch_id,
                expected_task_id,
                expected_item_id,
                expected_selection_digest,
            )
        )
        self.reservation = GatedDiagnosticReservation(self.coordinator)
        return self.reservation


def _local_batch_app(tmp_path):  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    service = BatchSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=service),
    )
    return app, coordinator, service


def _local_diagnostic_app(tmp_path):  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    service = DiagnosticSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(
            data_dir=tmp_path,
            submission_enabled=True,
            real_contract_diagnostic=True,
        ),
        AppDependencies(submissions=service),
    )
    return app, coordinator, service


def _local_three_item_pilot_app(tmp_path):  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    service = ThreeItemPilotSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(
            data_dir=tmp_path,
            submission_enabled=True,
            real_contract_diagnostic=True,
        ),
        AppDependencies(submissions=service),
    )
    return app, coordinator, service


def _three_item_pilot_preview_payload() -> dict[str, object]:
    return {
        "account_id": 1,
        "shop_id": 1,
        "review_batch_id": 1,
        "limit": 3,
        "confirmed": True,
    }


def _three_item_pilot_start_payload() -> dict[str, object]:
    return {
        **_three_item_pilot_preview_payload(),
        "reviewer_name": "马允杰",
        "selection_digest": "a" * 64,
    }


def _diagnostic_preview_payload() -> dict[str, object]:
    return {
        "account_id": 1,
        "shop_id": 1,
        "review_batch_id": 1,
        "confirmed": True,
    }


def _diagnostic_start_payload() -> dict[str, object]:
    return {
        **_diagnostic_preview_payload(),
        "task_id": 4,
        "item_id": "5481489522",
        "selection_digest": "a" * 64,
    }


def test_single_diagnostic_preview_is_fixed_to_839(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, _, spy = _local_diagnostic_app(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/single-diagnostic-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=_diagnostic_preview_payload(),
        )

    assert response.status_code == 200
    assert response.json()["candidate"]["task_id"] == 4
    assert response.json()["candidate"]["item_id"] == "5481489522"
    assert spy.diagnostic_previews == [(ScanTarget(1, 1), 1)]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("account_id", 2),
        ("shop_id", 2),
        ("review_batch_id", 2),
        ("confirmed", False),
        ("task_id", 0),
        ("item_id", "not-numeric"),
        ("selection_digest", "A" * 64),
    ],
)
def test_single_diagnostic_start_rejects_scope_expansion(
    tmp_path, field: str, value: object
) -> None:  # type: ignore[no-untyped-def]
    app, _, spy = _local_diagnostic_app(tmp_path)
    payload = _diagnostic_start_payload()
    payload[field] = value

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/single-diagnostic",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=payload,
        )

    assert response.status_code == 422
    assert spy.starts == []


@pytest.mark.asyncio
async def test_single_diagnostic_start_schedules_only_one_reserved_run(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    app, coordinator, service = _local_diagnostic_app(tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
            first = await web.post(
                "/api/submission-runs/single-diagnostic",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_diagnostic_start_payload(),
            )
            assert first.status_code == 202
            assert first.json() == {"run_id": 7, "state": "scheduled"}
            assert service.reservation is not None
            await asyncio.wait_for(service.reservation.entered.wait(), timeout=0.5)
            second = await web.post(
                "/api/submission-runs/single-diagnostic",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_diagnostic_start_payload(),
            )
            assert second.status_code == 409
            with pytest.raises(AccountOperationConflict):
                coordinator.acquire(1)
            service.reservation.release_event.set()
            await app.state.submission_tasks[7]

    assert service.starts == [
        (ScanTarget(1, 1), 1, 4, "5481489522", "a" * 64),
        (ScanTarget(1, 1), 1, 4, "5481489522", "a" * 64),
    ]


def test_single_diagnostic_routes_require_diagnostic_mode(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    headers = {"X-CSRF-Token": app.state.csrf_token}

    with TestClient(app, raise_server_exceptions=False) as client:
        preview = client.post(
            "/api/submission-runs/single-diagnostic-preview",
            headers=headers,
            json=_diagnostic_preview_payload(),
        )
        start = client.post(
            "/api/submission-runs/single-diagnostic",
            headers=headers,
            json=_diagnostic_start_payload(),
        )

    assert preview.status_code == start.status_code == 409
    assert spy.diagnostic_previews == []


def test_single_diagnostic_routes_are_disabled_by_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    headers = {"X-CSRF-Token": app.state.csrf_token}

    with TestClient(app, raise_server_exceptions=False) as client:
        preview = client.post(
            "/api/submission-runs/single-diagnostic-preview",
            headers=headers,
            json=_diagnostic_preview_payload(),
        )
        start = client.post(
            "/api/submission-runs/single-diagnostic",
            headers=headers,
            json=_diagnostic_start_payload(),
        )

    assert preview.status_code == start.status_code == 403
    assert preview.json() == start.json() == {
        "error": "formal repair and submission are disabled"
    }


def test_three_item_pilot_preview_is_fixed_to_839_and_three(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, _, spy = _local_three_item_pilot_app(tmp_path)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=_three_item_pilot_preview_payload(),
        )

    assert response.status_code == 200
    assert response.json()["limit"] == 3
    assert len(response.json()["items"]) == 3
    assert spy.pilot_previews == [(ScanTarget(1, 1), 1)]


@pytest.mark.parametrize(
    "field,value",
    [("account_id", 2), ("shop_id", 2), ("review_batch_id", 2), ("limit", 4)],
)
def test_three_item_pilot_rejects_scope_expansion(
    tmp_path, field: str, value: int
) -> None:  # type: ignore[no-untyped-def]
    app, _, spy = _local_three_item_pilot_app(tmp_path)
    payload = _three_item_pilot_preview_payload()
    payload[field] = value
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=payload,
        )

    assert response.status_code == 422
    assert spy.pilot_previews == []


def test_three_item_pilot_routes_require_diagnostic_mode(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/three-item-pilot-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=_three_item_pilot_preview_payload(),
        )

    assert response.status_code == 409
    assert spy.pilot_previews == []


@pytest.mark.asyncio
async def test_three_item_pilot_start_holds_reservation_until_finished(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    app, coordinator, service = _local_three_item_pilot_app(tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
            response = await web.post(
                "/api/submission-runs/three-item-pilot",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_three_item_pilot_start_payload(),
            )
            assert response.status_code == 202
            assert response.json() == {"run_id": 7, "state": "scheduled"}
            assert service.reservation is not None
            await asyncio.wait_for(service.reservation.entered.wait(), timeout=0.5)
            with pytest.raises(AccountOperationConflict):
                coordinator.acquire(1)
            service.reservation.release_event.set()
            await app.state.submission_tasks[7]


def test_batch_preview_is_fixed_to_839_and_ten_items(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/batch-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={
                "account_id": 1,
                "shop_id": 1,
                "review_batch_id": 1,
                "limit": 10,
                "confirmed": True,
            },
        )

    assert response.status_code == 200
    assert len(response.json()["items"]) == 10
    assert spy.batch_previews == [(ScanTarget(1, 1), 1, 10)]


@pytest.mark.parametrize(
    "field,value",
    [("account_id", 2), ("shop_id", 2), ("review_batch_id", 2), ("limit", 100)],
)
def test_batch_routes_reject_scope_expansion(
    tmp_path, field: str, value: int
) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    payload = {
        "account_id": 1,
        "shop_id": 1,
        "review_batch_id": 1,
        "limit": 10,
        "confirmed": True,
    }
    payload[field] = value
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/batch-preview",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=payload,
        )

    assert response.status_code == 422
    assert spy.batch_previews == []


@pytest.mark.asyncio
async def test_batch_start_holds_account_reservation_until_task_finishes(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    app, coordinator, service = _local_batch_app(tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as web:
            first = await web.post(
                "/api/submission-runs/batch",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_batch_payload(),
            )
            assert first.status_code == 202
            assert first.json() == {"run_id": 7, "state": "scheduled"}
            assert service.reservation is not None
            await asyncio.wait_for(service.reservation.entered.wait(), timeout=0.5)
            second = await web.post(
                "/api/submission-runs/batch",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_batch_payload(),
            )
            assert second.status_code == 409
            with pytest.raises(AccountOperationConflict):
                coordinator.acquire(1)
            service.reservation.release_event.set()
            await app.state.submission_tasks[7]


@pytest.mark.asyncio
async def test_confirm_route_rejects_active_account_before_scheduling(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    app, repository, coordinator, _ = _local_confirmation_app(tmp_path)
    lease = coordinator.acquire(1)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as web:
                response = await web.post(
                    "/api/submission-runs/7/confirm-canary",
                    headers={"X-CSRF-Token": app.state.csrf_token},
                    json=_confirmation_payload(),
                )

            assert response.status_code == 409
            assert response.json() == {
                "error": "account browser operation is already active"
            }
            assert app.state.submission_tasks == {}
            assert repository.get_calls == 1
            assert repository.stop_calls == 0
    finally:
        lease.release()


@pytest.mark.asyncio
async def test_confirm_route_holds_reservation_until_background_task_finishes(
    tmp_path,
) -> None:  # type: ignore[no-untyped-def]
    app, _, coordinator, core = _local_confirmation_app(tmp_path)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as web:
            response = await web.post(
                "/api/submission-runs/7/confirm-canary",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_confirmation_payload(),
            )
        assert response.status_code == 202
        await asyncio.wait_for(core.entered.wait(), timeout=0.5)
        with pytest.raises(AccountOperationConflict):
            coordinator.acquire(1)

        core.release.set()
        task = app.state.submission_tasks[7]
        await task
        await asyncio.sleep(0)
        lease = coordinator.acquire(1)
        lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_fails", [False, True])
async def test_shutdown_cancels_confirmation_and_releases_reservation(
    tmp_path, stop_fails: bool,
) -> None:  # type: ignore[no-untyped-def]
    app, repository, coordinator, core = _local_confirmation_app(tmp_path)
    if stop_fails:
        repository.stop_error = RuntimeError("stop failed")
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as web:
            response = await web.post(
                "/api/submission-runs/7/confirm-canary",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_confirmation_payload(),
            )
        assert response.status_code == 202
        await asyncio.wait_for(core.entered.wait(), timeout=0.5)

    assert repository.stop_calls == 1
    lease = coordinator.acquire(1)
    lease.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("old_fails", [False, True])
async def test_late_old_callback_preserves_and_shutdown_tracks_retried_task(
    tmp_path, old_fails: bool,
) -> None:  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    old_lease = coordinator.acquire(1)
    old_lease.release()
    old_reservation = LeaseReservation(old_lease)
    new_lease = coordinator.acquire(1)
    new_entered = asyncio.Event()

    async def retried_confirmation() -> SubmissionRunDetail:
        new_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            new_lease.release()
        raise AssertionError("unreachable")

    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    async with app.router.lifespan_context(app):
        new_task = asyncio.create_task(retried_confirmation())
        app.state.submission_tasks[7] = new_task
        await new_entered.wait()
        old_error = RuntimeError("old failed") if old_fails else None
        old_task = CompletedTask(old_error)

        error = _finalize_submission_task(
            app.state.submission_tasks,
            7,
            old_task,  # type: ignore[arg-type]
            old_reservation,  # type: ignore[arg-type]
        )

        assert error is old_error
        assert old_task.result_consumed is True
        assert old_reservation.release_calls == 1
        assert app.state.submission_tasks[7] is new_task
        with pytest.raises(AccountOperationConflict):
            coordinator.acquire(1)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as web:
            response = await web.post(
                "/api/submission-runs/7/confirm-canary",
                headers={"X-CSRF-Token": app.state.csrf_token},
                json=_confirmation_payload(),
            )
        assert response.status_code == 409
        assert spy.reservations == []

    assert new_task.cancelled()
    assert spy.stops == [7]
    replacement = coordinator.acquire(1)
    replacement.release()


def test_submission_is_disabled_by_default(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = create_app(AppSettings(data_dir=tmp_path))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/canary",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={
                "account_id": 1,
                "shop_id": 1,
                "review_batch_id": 1,
                "confirmed": True,
            },
        )

    assert response.status_code == 403
    assert response.json() == {"error": "formal repair and submission are disabled"}


def test_enabled_submission_routes_use_explicit_service(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    settings = AppSettings(data_dir=tmp_path, submission_enabled=True)
    app = create_app(settings, AppDependencies(submissions=spy))
    headers = {"X-CSRF-Token": app.state.csrf_token}

    with TestClient(app, raise_server_exceptions=False) as client:
        canary = client.post(
            "/api/submission-runs/canary",
            headers=headers,
            json={
                "account_id": 1,
                "shop_id": 9,
                "review_batch_id": 3,
                "confirmed": True,
            },
        )
        status = client.get("/api/submission-runs/7")
        confirmation = client.post(
            "/api/submission-runs/7/confirm-canary",
            headers=headers,
            json={"reviewer_name": "马允杰", "confirmed": True},
        )
        stop = client.post("/api/submission-runs/7/stop", headers=headers)

    assert canary.status_code == status.status_code == stop.status_code == 200
    assert confirmation.status_code == 202
    assert canary.json()["run"]["state"] == "awaiting_canary_confirmation"
    assert spy.canaries == [(ScanTarget(1, 9), 3)]
    assert spy.gets == [7]
    assert spy.confirmations == [(7, "马允杰")]
    assert spy.stops == [7]


def test_submission_mutations_require_csrf_and_confirmation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    app = create_app(
        AppSettings(data_dir=tmp_path, submission_enabled=True),
        AppDependencies(submissions=spy),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        missing_csrf = client.post(
            "/api/submission-runs/canary",
            json={
                "account_id": 1,
                "shop_id": 9,
                "review_batch_id": 3,
                "confirmed": True,
            },
        )
        unconfirmed = client.post(
            "/api/submission-runs/canary",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={
                "account_id": 1,
                "shop_id": 9,
                "review_batch_id": 3,
                "confirmed": False,
            },
        )

    assert missing_csrf.status_code == 403
    assert unconfirmed.status_code == 422
    assert spy.canaries == []


def test_database_only_and_submission_flags_are_mutually_exclusive(tmp_path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SystemExit):
        run(
            [
                "--data-dir",
                str(tmp_path),
                "--database-only",
                "--enable-submission",
            ]
        )


def test_diagnostic_cli_requires_submission_flag(tmp_path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SystemExit):
        run(
            [
                "--data-dir",
                str(tmp_path),
                "--real-contract-diagnostic",
            ]
        )


def test_diagnostic_mode_route_refuses_batch_confirmation(tmp_path) -> None:  # type: ignore[no-untyped-def]
    spy = SubmissionSpy()
    settings = AppSettings(
        data_dir=tmp_path,
        submission_enabled=True,
        real_contract_diagnostic=True,
    )
    app = create_app(settings, AppDependencies(submissions=spy))

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/7/confirm-canary",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json={"reviewer_name": "马允杰", "confirmed": True},
        )

    assert response.status_code == 409
    assert "never continues" in response.json()["error"]
    assert spy.confirmations == []


def test_diagnostic_mode_route_refuses_bounded_batch(tmp_path) -> None:  # type: ignore[no-untyped-def]
    coordinator = AccountOperationCoordinator()
    spy = BatchSubmissionSpy(coordinator)
    app = create_app(
        AppSettings(
            data_dir=tmp_path,
            submission_enabled=True,
            real_contract_diagnostic=True,
        ),
        AppDependencies(submissions=spy),
    )

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/submission-runs/batch",
            headers={"X-CSRF-Token": app.state.csrf_token},
            json=_batch_payload(),
        )

    assert response.status_code == 409
    assert "never starts" in response.json()["error"]
    assert spy.reservation is None
