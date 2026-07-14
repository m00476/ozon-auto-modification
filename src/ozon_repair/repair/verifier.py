"""Conservative reconciliation of submitted title-repair reviews."""

from dataclasses import dataclass

from ozon_repair.domain.models import TaskStatus


@dataclass(frozen=True)
class ReviewOutcome:
    """A review status and the newest failure reason, when one is available."""

    status: TaskStatus
    error_description: str | None = None


def classify_review_outcome(*, target_error_present: bool, moderation: str) -> TaskStatus:
    """Classify a rescan without ever treating submission as repair success."""
    if moderation == "pending":
        return TaskStatus.UNDER_REVIEW
    if moderation == "approved" and not target_error_present:
        return TaskStatus.SUCCEEDED
    return TaskStatus.REVIEW_FAILED


def reconcile_review_outcome(
    *, target_error_present: bool, moderation: str, error_description: str | None
) -> ReviewOutcome:
    """Retain the latest Ozon reason only for a review failure requiring employee review."""
    status = classify_review_outcome(
        target_error_present=target_error_present,
        moderation=moderation,
    )
    return ReviewOutcome(
        status=status,
        error_description=error_description if status is TaskStatus.REVIEW_FAILED else None,
    )
