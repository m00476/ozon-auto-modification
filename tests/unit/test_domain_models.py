import pytest

from ozon_repair.domain.models import AccountStatus, ScanTarget, TaskStatus
from ozon_repair.error_contract.models import blocked_request_diagnostic


def test_scan_target_is_an_explicit_immutable_account_shop_pair() -> None:
    target = ScanTarget(account_id=7, shop_id=9)

    assert (target.account_id, target.shop_id) == (7, 9)


def test_status_values_are_stable() -> None:
    assert AccountStatus.WAITING_VERIFICATION.value == "waiting_verification"
    assert TaskStatus.SUBMITTED.value == "submitted"


def test_blocked_request_diagnostic_accepts_safe_normalized_metadata() -> None:
    diagnostic = blocked_request_diagnostic("post", "/api/example")

    assert diagnostic is not None
    assert (diagnostic.method, diagnostic.path) == ("POST", "/api/example")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/example"),
        ("POST", "api/example"),
        ("POST", "//seller.ozon.ru/api/example"),
        ("POST", "/api/example?token=secret"),
        ("POST", "/api/example#fragment"),
        ("POST", "/api\\example"),
        ("POST", "/https://seller.ozon.ru/api/example"),
        ("POST", "/api/%3Ftoken"),
        ("POST", "/user@example/api"),
        ("POST", "/api/example\nsecret"),
        ("POST", "/api/example\x00secret"),
        ("POST", "/" + "x" * 512),
        (None, "/api/example"),
        ("POST", None),
    ],
)
def test_blocked_request_diagnostic_rejects_unsafe_metadata(
    method: object, path: object
) -> None:
    assert blocked_request_diagnostic(method, path) is None
