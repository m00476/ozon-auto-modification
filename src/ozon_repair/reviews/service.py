"""Review result types and local orchestration facade."""

from dataclasses import dataclass
from typing import Protocol

from ozon_repair.domain.models import ScanTarget

SAMPLE_POLICY_VERSION = "category-spread-v1"


class CandidateReviewConflict(ValueError):
    """Raised when a review batch is missing, stale, or internally inconsistent."""


@dataclass(frozen=True)
class ReviewSample:
    task_id: int
    item_id: str
    current_name: str
    chinese_category: str
    proposed_name: str
    sample_order: int
    confirmed_at: str | None


@dataclass(frozen=True)
class PreparedReview:
    batch_id: int
    status: str
    task_count: int
    vocabulary_version: str
    sample_policy_version: str
    candidate_digest: str
    reviewer_name: str | None
    approved_at: str | None
    samples: tuple[ReviewSample, ...]


@dataclass(frozen=True)
class ApprovedReview:
    batch_id: int
    status: str
    approved_tasks: int
    reviewer_name: str
    approved_at: str
    samples: tuple[ReviewSample, ...]


class CandidateReviewStore(Protocol):
    def prepare(self, target: ScanTarget) -> PreparedReview: ...

    def current(self, target: ScanTarget) -> PreparedReview | None: ...

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview: ...

    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview: ...


class CandidateReviewService:
    def __init__(self, repository: CandidateReviewStore) -> None:
        self._repository = repository

    def prepare(self, target: ScanTarget) -> PreparedReview:
        return self._repository.prepare(target)

    def current(self, target: ScanTarget) -> PreparedReview | None:
        return self._repository.current(target)

    def get(self, target: ScanTarget, batch_id: int) -> PreparedReview:
        return self._repository.get(target, batch_id)

    def approve(
        self,
        target: ScanTarget,
        batch_id: int,
        reviewer_name: str,
        confirmed_sample_ids: tuple[int, ...],
        confirmed: bool,
    ) -> ApprovedReview:
        return self._repository.approve(
            target,
            batch_id,
            reviewer_name,
            confirmed_sample_ids,
            confirmed,
        )
