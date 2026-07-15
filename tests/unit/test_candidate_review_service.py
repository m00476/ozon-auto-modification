from ozon_repair.domain.models import ScanTarget
from ozon_repair.reviews.service import CandidateReviewService, PreparedReview


class ReviewStoreSpy:
    def __init__(self, prepared: PreparedReview) -> None:
        self.prepared = prepared
        self.prepare_targets: list[ScanTarget] = []
        self.get_calls: list[tuple[ScanTarget, int]] = []

    def prepare(self, target: ScanTarget) -> PreparedReview:
        self.prepare_targets.append(target)
        return self.prepared

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview:
        self.get_calls.append((target, batch_id))
        return self.prepared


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
