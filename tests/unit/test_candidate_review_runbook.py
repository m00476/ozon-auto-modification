from pathlib import Path

RUNBOOK = (
    Path(__file__).parents[2]
    / "docs"
    / "model-collaboration"
    / "conversations"
    / "2026-07-15-candidate-review-runbook.md"
)


def test_candidate_review_runbook_is_prepare_only_before_user_confirmation() -> None:
    text = RUNBOOK.read_text(encoding="utf-8")

    assert r"D:\ozon_zidongxiugai\.worktrees\candidate-batch-review" in text
    assert r"data\live-pilot-2026-07-15-03\repair.sqlite3" in text
    assert "repair.before-review-" in text
    assert "Assert-NoOzonTestEnvironment" in text
    assert "repair.sqlite3-wal" in text
    assert "SHA256" in text
    assert "POST /api/candidate-reviews/prepare" in text
    assert "GET /api/candidate-reviews/{batch_id}" in text
    assert "11" in text
    assert "用户明确批准" in text
    assert "禁止调用批准接口" in text
    assert "finally" in text
    assert "item/update" in text
    assert "draft_storage/complete" in text
    assert "exactly one" in text
