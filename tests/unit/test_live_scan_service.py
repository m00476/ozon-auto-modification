import pytest

from ozon_repair.domain.models import ScanTarget
from ozon_repair.web.services import LocalScanControlService, ScanTargetRejected


@pytest.mark.asyncio
async def test_live_scan_rejects_unconfigured_browser_before_network() -> None:
    service = LocalScanControlService()

    with pytest.raises(ScanTargetRejected, match="not configured"):
        await service.scan(ScanTarget(account_id=1, shop_id=1))
