from pathlib import Path


def test_package_exposes_version() -> None:
    import ozon_repair

    assert ozon_repair.__version__ == "0.1.0"


def test_three_item_pilot_runbook_has_live_gates() -> None:
    text = Path("docs/runbooks/ozon-839-three-item-live-pilot.md").read_text(
        encoding="utf-8"
    )

    for required in (
        "account_id=1",
        "shop_id=1",
        "company_id=3510821",
        "limit=3",
        "selection_digest",
        "--enable-submission",
        "--real-contract-diagnostic",
        "PRAGMA quick_check",
        "SHA-256",
        "明确授权",
        "只读核对",
    ):
        assert required in text
