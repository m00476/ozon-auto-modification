from html.parser import HTMLParser
from pathlib import Path

from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.main import create_app


class _ButtonParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.buttons: list[tuple[dict[str, str | None], str]] = []
        self._attributes: dict[str, str | None] | None = None
        self._text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "button":
            self._attributes = dict(attrs)
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._attributes is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._attributes is not None:
            self.buttons.append((self._attributes, "".join(self._text).strip()))
            self._attributes = None
            self._text = []


def test_dashboard_requires_explicit_account_and_shop_for_scan(tmp_path) -> None:
    response = TestClient(create_app(AppSettings(data_dir=tmp_path))).get("/")

    assert response.status_code == 200
    assert 'id="scan-account"' in response.text
    assert 'id="scan-shop"' in response.text
    assert 'data-control="scan"' in response.text
    assert "只读扫描" in response.text
    assert "送审" not in response.text


def test_dashboard_exposes_real_contract_diagnostic_runtime_flag(tmp_path) -> None:
    normal = TestClient(create_app(AppSettings(data_dir=tmp_path / "normal"))).get("/")
    diagnostic = TestClient(
        create_app(
            AppSettings(
                data_dir=tmp_path / "diagnostic",
                submission_enabled=True,
                real_contract_diagnostic=True,
            )
        )
    ).get("/")

    assert 'name="real-contract-diagnostic" content="false"' in normal.text
    assert 'name="real-contract-diagnostic" content="true"' in diagnostic.text


def test_dashboard_exposes_candidate_generation_and_read_only_preview(tmp_path) -> None:
    response = TestClient(create_app(AppSettings(data_dir=tmp_path))).get("/")

    assert response.status_code == 200
    assert 'data-control="candidates"' in response.text
    assert ">生成候选标题</button>" in response.text
    assert 'id="candidate-summary"' in response.text
    assert 'id="candidate-tasks"' in response.text
    assert "候选分组预览" in response.text
    assert "商品明细预览" in response.text
    assert "尚未批准提交" in response.text

    parser = _ButtonParser()
    parser.feed(response.text)
    controls = {attributes.get("data-control") for attributes, _ in parser.buttons}
    assert controls.isdisjoint({"formal", "repair", "submit"})
    candidate_controls = [
        text for attributes, text in parser.buttons if attributes.get("data-control")
    ]
    assert all("批准" not in text and "提交" not in text for text in candidate_controls)


def test_dashboard_exposes_separate_official_api_shadow_scan(tmp_path) -> None:
    response = TestClient(create_app(AppSettings(data_dir=tmp_path))).get("/")

    assert response.status_code == 200
    assert 'data-seller-api-shadow="scan"' in response.text
    assert "官方 API 影子扫描（只读，最多 100 个）" in response.text
    assert "不会修改或提交 Ozon" in response.text
    assert "不会生成候选标题" in response.text
    assert 'id="seller-api-shadow-status"' in response.text
    assert 'id="seller-api-shadow-summary"' in response.text
    assert 'id="seller-api-shadow-errors"' in response.text


def test_candidate_preview_script_uses_explicit_target_and_safe_dom_rendering() -> None:
    script = (
        Path(__file__).parents[2]
        / "src"
        / "ozon_repair"
        / "web"
        / "static"
        / "app.js"
    ).read_text(encoding="utf-8")

    assert "'/api/control/candidates'" in script
    assert "'/api/candidates?account_id='" in script
    assert "{mode:'candidate',account_id:accountId,shop_id:shopId}" in script
    assert "candidate-summary" in script
    assert "candidate-tasks" in script
    for field in (
        "chinese_category",
        "proposed_name",
        "task_count",
        "vocabulary_version",
        "task_id",
        "item_id",
        "current_name",
        "status",
    ):
        assert field in script
    assert "createElement" in script
    assert ".textContent" in script
    assert "replaceChildren" in script
    assert ".innerHTML" not in script
    assert "accountId<=0" in script
    assert "shopId<=0" in script
    assert "b.disabled=true" in script
    assert "finally" in script
    assert "b.disabled=false" in script


def test_dashboard_exposes_local_sample_review_without_ozon_actions(tmp_path) -> None:
    response = TestClient(create_app(AppSettings(data_dir=tmp_path))).get("/")

    assert response.status_code == 200
    assert 'data-review="prepare"' in response.text
    assert 'id="review-samples"' in response.text
    assert 'id="reviewer-name"' in response.text
    assert 'data-review="approve"' in response.text
    assert "不会提交 Ozon" in response.text

    parser = _ButtonParser()
    parser.feed(response.text)
    review_buttons = [
        text for attributes, text in parser.buttons if attributes.get("data-review")
    ]
    assert review_buttons == ["准备抽样审核", "批准整批进入待处理"]
    assert all("修复" not in text and "提交 Ozon" not in text for text in review_buttons)
