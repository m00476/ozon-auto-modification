from ozon_repair.domain.models import TaskStatus
from ozon_repair.repair.verifier import classify_review_outcome, reconcile_review_outcome


def test_target_error_disappeared_is_success() -> None:
    assert (
        classify_review_outcome(target_error_present=False, moderation="approved")
        is TaskStatus.SUCCEEDED
    )


def test_submitted_is_not_success_while_under_review() -> None:
    assert (
        classify_review_outcome(target_error_present=False, moderation="pending")
        is TaskStatus.UNDER_REVIEW
    )


def test_new_title_error_is_review_failure() -> None:
    assert (
        classify_review_outcome(target_error_present=True, moderation="declined")
        is TaskStatus.REVIEW_FAILED
    )


def test_approved_review_with_target_error_remaining_is_not_success() -> None:
    assert (
        classify_review_outcome(target_error_present=True, moderation="approved")
        is TaskStatus.REVIEW_FAILED
    )


def test_review_failure_preserves_the_latest_ozon_error_reason() -> None:
    outcome = reconcile_review_outcome(
        target_error_present=True,
        moderation="declined",
        error_description="Название не соответствует категории",
    )

    assert outcome.status is TaskStatus.REVIEW_FAILED
    assert outcome.error_description == "Название не соответствует категории"


def test_under_review_does_not_store_a_failure_reason() -> None:
    outcome = reconcile_review_outcome(
        target_error_present=True,
        moderation="pending",
        error_description="Название не соответствует категории",
    )

    assert outcome.status is TaskStatus.UNDER_REVIEW
    assert outcome.error_description is None
