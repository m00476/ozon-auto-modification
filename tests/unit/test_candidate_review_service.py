from ozon_repair.domain.models import ScanTarget
from ozon_repair.reviews.service import (
    ApprovedReview,
    CandidateReviewService,
    PreparedReview,
)


class ReviewStoreSpy:
    def __init__(self, prepared: PreparedReview) -> None:
        self.prepared = prepared
        self.prepare_targets: list[ScanTarget] = []
        self.get_calls: list[tuple[ScanTarget, int]] = []
        self.approve_calls: list[tuple[ScanTarget, int, str, tuple[int, ...], bool]] = []

    def prepare(self, target: ScanTarget) -> PreparedReview:
        self.prepare_targets.append(target)
        return self.prepared

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview:
        self.get_calls.append((target, batch_id))
        return self.prepared

    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview:
        self.approve_calls.append(
            (target, batch_id, reviewer_name, confirmed_sample_ids, confirmed)
        )
        return ApprovedReview(
            batch_id=batch_id,
            status="approved",
            approved_tasks=64,
            reviewer_name=reviewer_name,
            approved_at="2026-07-15T12:00:00+00:00",
            samples=(),
        )


def test_service_forwards_prepare_and_get() -> None:
    expected = PreparedReview(
        batch_id=8,
        status="pending",
        task_count=64,
        vocabulary_version="manual-v1",
        sample_policy_version="category-spread-v1",
        candidate_digest="abc",
        reviewer_name=None,
        approved_at=None,
        samples=(),
    )
    store = ReviewStoreSpy(expected)
    service = CandidateReviewService(store)
    target = ScanTarget(account_id=1, shop_id=10)

    assert service.prepare(target) == expected
    assert service.get(target, 8) == expected
    assert store.prepare_targets == [target]
    assert store.get_calls == [(target, 8)]


def test_service_forwards_approval() -> None:
    prepared = PreparedReview(
        batch_id=8,
        status="pending",
        task_count=64,
        vocabulary_version="manual-v1",
        sample_policy_version="category-spread-v1",
        candidate_digest="abc",
        reviewer_name=None,
        approved_at=None,
        samples=(),
    )
    store = ReviewStoreSpy(prepared)
    service = CandidateReviewService(store)
    target = ScanTarget(1, 10)

    result = service.approve(target, 8, "员工-17", (1, 2), True)

    assert result.status == "approved"
    assert store.approve_calls == [(target, 8, "员工-17", (1, 2), True)]
