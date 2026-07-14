from ozon_repair.domain.models import AccountStatus, TaskStatus


def test_status_values_are_stable() -> None:
    assert AccountStatus.WAITING_VERIFICATION.value == "waiting_verification"
    assert TaskStatus.SUBMITTED.value == "submitted"
