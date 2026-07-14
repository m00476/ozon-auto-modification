import pytest

from ozon_repair.domain.models import TaskStatus
from ozon_repair.repair.state_machine import InvalidTransition, transition


def test_submitted_task_cannot_return_to_processing() -> None:
    with pytest.raises(InvalidTransition):
        transition(TaskStatus.SUBMITTED, TaskStatus.PROCESSING)


def test_discovered_task_can_wait_for_translation() -> None:
    assert (
        transition(TaskStatus.DISCOVERED, TaskStatus.AWAITING_TRANSLATION)
        is TaskStatus.AWAITING_TRANSLATION
    )
