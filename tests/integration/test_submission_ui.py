import json
import subprocess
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
    assert (
        "const targetLabel='账号 '+String(target.accountId)+'，店铺 '+String(target.shopId)"
        in script
    )
    assert "item.state==='submitted'" in script
    assert "item.state==='failed'" in script
    assert "item.state==='uncertain'" in script
    assert "item.state==='pending'" in script


def test_formal_batch_confirmation_names_the_currently_selected_target() -> None:
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    start_handler = script.split("submissionBatchStartButton.onclick=async()=>{", 1)[1].split(
        "submissionCanary.onclick=async()=>{", 1
    )[0]

    assert "target.accountId" in start_handler
    assert "target.shopId" in start_handler
    assert "Ozon-839" not in start_handler
    assert "account_id:target.accountId" in start_handler
    assert "shop_id:target.shopId" in start_handler


def test_formal_batch_start_confirms_and_submits_the_selected_target() -> None:
    app_js = ROOT / "static" / "app.js"
    harness = r"""
const fs = require('fs');
const script = fs.readFileSync(process.argv[1], 'utf8');
const marker = 'submissionBatchStartButton.onclick=';
const start = script.indexOf(marker) + marker.length;
const end = script.indexOf('submissionCanary.onclick=', start);
const handlerSource = script.slice(start, end).replace(/;\s*$/, '');
const FunctionConstructor = Object.getPrototypeOf(function () {}).constructor;
let confirmation = null;
let request = null;
const handler = new FunctionConstructor(
  'selectedTarget', 'submissionBatchPreview', 'reviewerName', 'submissionRun',
  'window', 'submissionBatchStartButton', 'api', 'submissionStatus',
  'startSubmissionPolling', 'updateSubmissionControls',
  `return (${handlerSource});`,
)(
  () => ({accountId: 27, shopId: 42}),
  {review_batch_id: 91, selection_digest: 'digest-91'},
  {value: 'Reviewer'},
  null,
  {confirm: (message) => { confirmation = message; return true; }},
  {disabled: false},
  async (...args) => { request = args; return {run_id: 8, state: 'scheduled'}; },
  {textContent: ''},
  () => {},
  () => {},
);
handler().then(() => process.stdout.write(JSON.stringify({confirmation, request})));
"""
    completed = subprocess.run(
        ["node", "-e", harness, str(app_js)],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    result = json.loads(completed.stdout)

    assert result["confirmation"] == (
        "开始 账号 27，店铺 42 十商品真实提交：将连续真实提交这 10 个标题；"
        "单品失败会按规则继续。确认开始？"
    )
    assert result["request"] == [
        "/api/submission-runs/batch",
        "POST",
        {
            "account_id": 27,
            "shop_id": 42,
            "review_batch_id": 91,
            "limit": 10,
            "reviewer_name": "Reviewer",
            "selection_digest": "digest-91",
            "confirmed": True,
        },
    ]


def test_submission_script_displays_partial_completion_with_stable_chinese_label() -> None:
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert "function submissionStateText(state)" in script
    assert "completed_with_failures:'处理完成，部分失败'" in script
    assert "submissionStateText(run.state)" in script


def test_dashboard_exposes_dedicated_three_item_pilot_actions() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")

    assert 'meta name="real-contract-diagnostic"' in html
    assert 'data-submission="preview-three-item-pilot" disabled' in html
    assert 'data-submission="start-three-item-pilot" disabled' in html
    assert "预览固定 3 个诊断提交商品" in html
    assert "开始固定 3 个诊断提交" in html


def test_submission_script_fail_closes_three_item_pilot_controls() -> None:
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")

    assert "realContractDiagnostic" in script
    assert "/api/submission-runs/three-item-pilot-preview" in script
    assert "/api/submission-runs/three-item-pilot" in script
    assert "limit:3" in script
    assert "threeItemPilotPreview" in script
    assert "invalidateThreeItemPilotPreview" in script
    assert "固定 3 个标题" in script
    assert "submissionBatchPreviewButton.disabled=!submissionEnabled" in script
    assert "||realContractDiagnostic" in script
