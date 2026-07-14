import pytest

from ozon_repair.browser.login import LoginState, detect_login_state


@pytest.mark.asyncio
async def test_verification_url_requires_employee_action(fake_page) -> None:
    fake_page.url = "https://id.ozon.ru/verification"

    assert await detect_login_state(fake_page) is LoginState.VERIFICATION_REQUIRED


@pytest.mark.asyncio
async def test_seller_page_is_authenticated(fake_page) -> None:
    fake_page.url = "https://seller.ozon.ru/app/products"
    fake_page.set_visible_text("商品列表")

    assert await detect_login_state(fake_page) is LoginState.AUTHENTICATED


@pytest.mark.asyncio
async def test_seller_url_without_visible_authenticated_evidence_stops_safely(fake_page) -> None:
    fake_page.url = "https://seller.ozon.ru/app/products"

    assert await detect_login_state(fake_page) is LoginState.UNKNOWN
