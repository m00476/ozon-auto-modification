from pathlib import Path

ROOT = Path(__file__).parents[2] / "src" / "ozon_repair" / "web"


def test_dashboard_exposes_explicit_controlled_submission_actions() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")

    assert 'data-submission="canary"' in html
    assert 'data-submission="confirm"' in html
    assert 'data-submission="stop"' in html
    assert 'id="submission-status"' in html
    assert 'id="submission-progress"' in html
    assert 'id="submission-items"' in html
    assert 'meta name="submission-enabled"' in html
    assert "会真实修改 Ozon" in html
    assert "货号" in html
    assert 'data-submission="confirm" disabled' in html
    assert 'data-submission="preview-batch"' in html
    assert 'data-submission="start-batch"' in html
    assert "预览 10 个真实提交商品" in html
    assert "开始 10 个真实提交" in html


def test_submission_script_has_pause_polling_and_xss_guards() -> None:
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert "/api/submission-runs/canary" in script
    assert "/confirm-canary" in script
    assert "/stop" in script
    assert "awaiting_canary_confirmation" in script
    assert "window.confirm" in script
    assert "submissionPollTimer" in script
    assert "submissionEnabled" in script
    assert "setTimeout" in script
    assert "会真实修改 Ozon" in script
    assert ".textContent" in script
    assert ".innerHTML" not in script
    assert "/api/submission-runs/batch-preview" in script
    assert "/api/submission-runs/batch" in script
    assert "selection_digest" in script
    assert "开始 Ozon-839 十商品真实提交" in script
    assert "item.state==='submitted'" in script
    assert "item.state==='failed'" in script
    assert "item.state==='uncertain'" in script
    assert "item.state==='pending'" in script
