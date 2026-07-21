from pathlib import Path


def test_review_script_has_target_race_xss_and_confirmation_guards() -> None:
    script = (
        Path(__file__).parents[2]
        / "src"
        / "ozon_repair"
        / "web"
        / "static"
        / "app.js"
    ).read_text(encoding="utf-8")

    assert "candidate-reviews/prepare" in script
    assert "candidate-reviews/current" in script
    assert "confirmed_sample_ids" in script
    assert "reviewer_name" in script
    assert "confirmed:true" in script
    assert "window.confirm" in script
    assert "localStorage" in script
    assert "ozon-reviewer-name-v1" in script
    assert "不会提交 Ozon" in script
    assert "reviewGeneration" in script
    assert "reviewTargetIsCurrent" in script
    assert "createElement" in script
    assert ".textContent" in script
    assert ".innerHTML" not in script
