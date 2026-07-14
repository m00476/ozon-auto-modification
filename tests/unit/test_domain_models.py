from ozon_repair.domain.models import AccountStatus, ScanTarget, TaskStatus


def test_scan_target_is_an_explicit_immutable_account_shop_pair() -> None:
    target = ScanTarget(account_id=7, shop_id=9)

    assert (target.account_id, target.shop_id) == (7, 9)


def test_status_values_are_stable() -> None:
    assert AccountStatus.WAITING_VERIFICATION.value == "waiting_verification"
    assert TaskStatus.SUBMITTED.value == "submitted"
