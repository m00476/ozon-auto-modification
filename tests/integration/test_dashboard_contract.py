from fastapi.testclient import TestClient

from ozon_repair.config import AppSettings
from ozon_repair.main import create_app


def test_dashboard_requires_explicit_account_and_shop_for_scan(tmp_path) -> None:
    response = TestClient(create_app(AppSettings(data_dir=tmp_path))).get("/")

    assert response.status_code == 200
    assert 'id="scan-account"' in response.text
    assert 'id="scan-shop"' in response.text
    assert 'data-control="scan"' in response.text
    assert "只读扫描" in response.text
    assert "送审" not in response.text
