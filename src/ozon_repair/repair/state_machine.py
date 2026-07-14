"""Explicit, non-repeatable repair-task state transitions."""

from ozon_repair.domain.models import TaskStatus


class InvalidTransition(ValueError):
    """Raised when a task would leave an allowed state path."""


_ALLOWED: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.DISCOVERED: {TaskStatus.AWAITING_TRANSLATION, TaskStatus.MANUAL},
    TaskStatus.AWAITING_TRANSLATION: {
        TaskStatus.READY,
        TaskStatus.TRANSLATION_ERROR,
        TaskStatus.MANUAL,
    },
    TaskStatus.READY: {TaskStatus.PROCESSING, TaskStatus.MANUAL},
    TaskStatus.PROCESSING: {
        TaskStatus.SUBMITTED,
        TaskStatus.PAGE_CHANGED,
        TaskStatus.SUBMISSION_FAILED,
    },
    TaskStatus.SUBMITTED: {TaskStatus.UNDER_REVIEW, TaskStatus.REVIEW_FAILED},
    TaskStatus.UNDER_REVIEW: {TaskStatus.SUCCEEDED, TaskStatus.REVIEW_FAILED},
}


def transition(current: TaskStatus, target: TaskStatus) -> TaskStatus:
    if target not in _ALLOWED.get(current, set()):
        raise InvalidTransition(f"{current} cannot transition to {target}")
    return target
