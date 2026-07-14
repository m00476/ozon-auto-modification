"""Conservative login-state detection from the active browser page."""

from enum import StrEnum
from typing import Any
from urllib.parse import urlparse


class LoginState(StrEnum):
    AUTHENTICATED = "authenticated"
    VERIFICATION_REQUIRED = "verification_required"
    LOGIN_REQUIRED = "login_required"
    UNKNOWN = "unknown"


AUTHENTICATED_PAGE_MARKERS = ("商品列表", "Товары", "Products")


async def _has_visible_text(page: Any, text: str) -> bool:
    checker = getattr(page, "has_visible_text", None)
    if checker is not None:
        return bool(await checker(text))

    locator = page.get_by_text(text, exact=True)
    return bool(await locator.is_visible())


async def detect_login_state(page: Any) -> LoginState:
    """Classify a loaded page without reading browser storage or cookies."""
    parsed = urlparse(page.url)
    hostname = parsed.hostname or ""
    path = parsed.path.lower()

    if hostname == "id.ozon.ru" and "verification" in path:
        return LoginState.VERIFICATION_REQUIRED
    if hostname == "id.ozon.ru" and ("login" in path or "signin" in path or path == "/"):
        return LoginState.LOGIN_REQUIRED
    if hostname != "seller.ozon.ru":
        return LoginState.UNKNOWN

    for marker in AUTHENTICATED_PAGE_MARKERS:
        if await _has_visible_text(page, marker):
            return LoginState.AUTHENTICATED
    return LoginState.UNKNOWN
