from pathlib import Path

RUNBOOK = (
    Path(__file__).parents[2]
    / "docs"
    / "model-collaboration"
    / "conversations"
    / "2026-07-15-candidate-generation-runbook.md"
)


def test_runbook_rejects_live_contract_environment_before_each_full_pytest() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")
    guard = "Assert-NoOzonTestEnvironment"
    pytest_command = "& $Python -m pytest -q -p no:cacheprovider"
    sections = text.split(pytest_command)

    assert len(sections) == 3
    assert sections[0].rstrip().endswith(guard)
    assert sections[1].rstrip().endswith(guard)
    for variable in (
        "OZON_TEST_ACCOUNT_ID",
        "OZON_TEST_COMPANY_ID",
        "OZON_TEST_DATA_DIR",
    ):
        assert variable in text
    assert "零外部调用门槛" in text
