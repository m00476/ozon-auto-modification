import pytest

from ozon_repair.browser.shop_context import (
    CompanyMismatch,
    select_and_verify_company,
    verify_company,
)


def test_company_mismatch_stops_repair() -> None:
    with pytest.raises(CompanyMismatch):
        verify_company(expected="company-b", observed="company-a")


def test_missing_company_stops_repair() -> None:
    with pytest.raises(CompanyMismatch):
        verify_company(expected="company-a", observed=None)


class _FakeContext:
    def __init__(self) -> None:
        self.cookies: list[dict[str, str | bool]] = []

    async def add_cookies(self, cookies: list[dict[str, str | bool]]) -> None:
        self.cookies.extend(cookies)


class _FakePage:
    def __init__(self) -> None:
        self.reloads = 0

    async def reload(self, *, wait_until: str) -> None:
        assert wait_until == "domcontentloaded"
        self.reloads += 1


@pytest.mark.asyncio
async def test_selects_company_then_verifies_bootstrap_company_id() -> None:
    context = _FakeContext()
    page = _FakePage()

    observed = await select_and_verify_company(
        context=context,
        page=page,
        company_id="company-1",
        read_bootstrap_company_id=lambda _: "company-1",
    )

    assert observed == "company-1"
    assert page.reloads == 1
    assert context.cookies == [
        {
            "name": "sc_company_id",
            "value": "company-1",
            "domain": "seller.ozon.ru",
            "path": "/",
            "secure": True,
        }
    ]


@pytest.mark.asyncio
async def test_select_stops_when_bootstrap_company_id_is_missing() -> None:
    with pytest.raises(CompanyMismatch):
        await select_and_verify_company(
            context=_FakeContext(),
            page=_FakePage(),
            company_id="company-1",
            read_bootstrap_company_id=lambda _: None,
        )
