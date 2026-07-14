"""Safe selection and verification of the active Ozon seller company."""

import inspect
from collections.abc import Awaitable, Callable
from typing import Any


class CompanyMismatch(RuntimeError):
    """Raised when the active browser company cannot be proven to be the target."""


BootstrapCompanyReader = Callable[[Any], str | None | Awaitable[str | None]]


def verify_company(*, expected: str, observed: str | None) -> str:
    """Return a proven company ID, otherwise stop before scanning or editing."""
    if not expected or observed != expected:
        raise CompanyMismatch("Ozon active company could not be verified")
    return observed


async def select_and_verify_company(
    *,
    context: Any,
    page: Any,
    company_id: str,
    read_bootstrap_company_id: BootstrapCompanyReader,
) -> str:
    """Select a company only in Playwright, then require a verified bootstrap ID.

    The bootstrap reader is supplied by the browser integration after its selector
    has been verified against the live Seller page. This core guard deliberately
    does not guess an undocumented Ozon bootstrap object path.
    """
    if not company_id:
        raise CompanyMismatch("Ozon target company could not be verified")

    await context.add_cookies(
        [
            {
                "name": "sc_company_id",
                "value": company_id,
                "domain": "seller.ozon.ru",
                "path": "/",
                "secure": True,
            }
        ]
    )
    await page.reload(wait_until="domcontentloaded")
    observed = read_bootstrap_company_id(page)
    if inspect.isawaitable(observed):
        observed = await observed
    return verify_company(expected=company_id, observed=observed)
