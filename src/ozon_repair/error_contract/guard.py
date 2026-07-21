"""Temporary fail-closed guard for read-only Seller contract discovery."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from ozon_repair.error_contract.models import blocked_request_diagnostic

_ROUTE_PATTERN = "**/*"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READ_ONLY_POST_PATHS = frozenset(
    {
        "/api/v1/products/list-by-filter",
        "/api/v1/get-item-attribute-model",
    }
)


class WriteRequestBlocked(RuntimeError):
    """An unapproved Seller request was blocked before network send."""

    def __init__(self, *, method: object = None, path: object = None) -> None:
        self.diagnostic = blocked_request_diagnostic(method, path)
        super().__init__("seller request was blocked")


class ReadOnlyDiscoveryGuard:
    """Allow Seller reads and only explicitly proven read-only Seller POSTs."""

    @asynccontextmanager
    async def protect(self, page: object) -> AsyncIterator[None]:
        violation: WriteRequestBlocked | None = None

        async def handler(route: object, request: object) -> None:
            nonlocal violation
            try:
                if violation is not None:
                    await route.abort("blockedbyclient")  # type: ignore[attr-defined]
                    return
                method = str(request.method).upper()  # type: ignore[attr-defined]
                parsed = urlsplit(str(request.url))  # type: ignore[attr-defined]
                path = parsed.path
                if method in _MUTATING_METHODS and self._is_seller_origin(parsed):
                    normalized_path = self._normalize_path(path)
                    if normalized_path is None:
                        violation = WriteRequestBlocked()
                    elif not self._is_allowed_mutation(
                        method=method,
                        normalized_path=normalized_path,
                    ):
                        violation = WriteRequestBlocked(
                            method=method,
                            path=normalized_path,
                        )
                    if violation is not None:
                        await route.abort(  # type: ignore[attr-defined]
                            "blockedbyclient"
                        )
                        return
                    else:
                        response = await route.fetch(  # type: ignore[attr-defined]
                            max_redirects=0
                        )
                        status = int(response.status)  # type: ignore[attr-defined]
                        if 300 <= status < 400:
                            violation = WriteRequestBlocked()
                            await route.abort(  # type: ignore[attr-defined]
                                "blockedbyclient"
                            )
                            return
                        await route.fulfill(  # type: ignore[attr-defined]
                            response=response
                        )
                        return
                await route.continue_()  # type: ignore[attr-defined]
            except Exception:
                if violation is None:
                    violation = WriteRequestBlocked()
                try:
                    await route.abort("blockedbyclient")  # type: ignore[attr-defined]
                except Exception:
                    pass

        body_error: BaseException | None = None
        cleanup_error: BaseException | None = None
        cdp_session: object | None = None
        route_installed = False
        try:
            context = page.context  # type: ignore[attr-defined]
            cdp_session = await context.new_cdp_session(page)
            await cdp_session.send("Network.enable")  # type: ignore[attr-defined]
            await cdp_session.send(  # type: ignore[attr-defined]
                "Network.setBypassServiceWorker", {"bypass": True}
            )
            await page.route(_ROUTE_PATTERN, handler)  # type: ignore[attr-defined]
            route_installed = True
        except BaseException as error:
            cleanup_error = await self._cleanup(
                page=page,
                handler=handler,
                cdp_session=cdp_session,
                route_installed=route_installed,
            )
            if cleanup_error is not None:
                error.add_note(f"guard setup cleanup failed: {cleanup_error!r}")
            if isinstance(error, asyncio.CancelledError):
                raise
            raise WriteRequestBlocked() from error
        try:
            try:
                yield
            except BaseException as error:
                body_error = error
        finally:
            cleanup_error = await self._cleanup(
                page=page,
                handler=handler,
                cdp_session=cdp_session,
                route_installed=route_installed,
            )

        if violation is not None:
            cause = body_error or cleanup_error
            if cause is not None:
                raise violation from cause
            raise violation
        if isinstance(body_error, asyncio.CancelledError):
            if cleanup_error is not None:
                body_error.add_note(
                    f"guard cleanup failed: {cleanup_error!r}"
                )
            raise body_error
        if cleanup_error is not None:
            if body_error is not None:
                raise cleanup_error from body_error
            raise cleanup_error
        if body_error is not None:
            raise body_error

    @staticmethod
    def _is_seller_origin(parsed: object) -> bool:
        return (
            parsed.scheme.casefold() == "https"  # type: ignore[attr-defined]
            and (parsed.hostname or "").casefold()  # type: ignore[attr-defined]
            == "seller.ozon.ru"
            and parsed.port in (None, 443)  # type: ignore[attr-defined]
        )

    @staticmethod
    def _is_allowed_mutation(
        *, method: str, normalized_path: str
    ) -> bool:
        return (
            method == "POST"
            and normalized_path in _READ_ONLY_POST_PATHS
        )

    @staticmethod
    def _normalize_path(path: str) -> str | None:
        if not path.startswith("/") or ReadOnlyDiscoveryGuard._has_unsafe_text(path):
            return None

        if "%" in path or "//" in path:
            return None

        segments: list[str] = []
        for segment in path.split("/"):
            if not segment or segment == ".":
                continue
            if segment == "..":
                if not segments:
                    return None
                segments.pop()
                continue
            segments.append(segment)
        normalized = "/" + "/".join(segments)
        if path.endswith("/") and normalized != "/":
            normalized += "/"
        return normalized

    @staticmethod
    def _has_unsafe_text(value: str) -> bool:
        return "\\" in value or any(
            ord(character) < 32 or ord(character) == 127 for character in value
        )

    @staticmethod
    async def _cleanup(
        *,
        page: object,
        handler: object,
        cdp_session: object | None,
        route_installed: bool,
    ) -> BaseException | None:
        first_error: BaseException | None = None
        if route_installed:
            try:
                await page.unroute(_ROUTE_PATTERN, handler)  # type: ignore[attr-defined]
            except BaseException as error:
                first_error = error
        if cdp_session is not None:
            try:
                await cdp_session.send(  # type: ignore[attr-defined]
                    "Network.setBypassServiceWorker", {"bypass": False}
                )
            except BaseException as error:
                if first_error is None:
                    first_error = error
            try:
                await cdp_session.detach()  # type: ignore[attr-defined]
            except BaseException as error:
                if first_error is None:
                    first_error = error
        return first_error
