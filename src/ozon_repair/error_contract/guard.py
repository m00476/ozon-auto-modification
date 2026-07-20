"""Temporary fail-closed guard for read-only Seller contract discovery."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit

_ROUTE_PATTERN = "**/*"
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_MAX_PERCENT_DECODE_ROUNDS = 2
_MALFORMED_PERCENT_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_EXACT_WRITE_PATHS = frozenset(
    {
        "/api/v1/item/update",
        "/api/draft_storage/update",
        "/api/draft_storage/complete",
    }
)
_WRITE_PATH_FAMILIES = re.compile(
    r"(?:/(?:import|attribute-update)(?:/|$)"
    r"|/attribute/update(?:/|$)"
    r"|/items/update(?:/|$)"
    r"|/products?/update(?:/|$))",
    re.IGNORECASE,
)


class WriteRequestBlocked(RuntimeError):
    """A known Seller write was blocked before it reached the network."""


class ReadOnlyDiscoveryGuard:
    """Allow Seller reads while blocking controlled product-write families."""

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
                        violation = WriteRequestBlocked(
                            "write_request_blocked: ambiguous_path"
                        )
                    elif self._is_write_path(normalized_path):
                        violation = WriteRequestBlocked(
                            f"write_request_blocked: {normalized_path}"
                        )
                    if violation is not None:
                        await route.abort(  # type: ignore[attr-defined]
                            "blockedbyclient"
                        )
                        return
                await route.continue_()  # type: ignore[attr-defined]
            except Exception:
                if violation is None:
                    violation = WriteRequestBlocked("write_request_guard_failed")
                try:
                    await route.abort("blockedbyclient")  # type: ignore[attr-defined]
                except Exception:
                    pass

        body_error: BaseException | None = None
        cleanup_error: BaseException | None = None
        await page.route(_ROUTE_PATTERN, handler)  # type: ignore[attr-defined]
        try:
            try:
                yield
            except BaseException as error:
                body_error = error
        finally:
            try:
                await page.unroute(  # type: ignore[attr-defined]
                    _ROUTE_PATTERN, handler
                )
            except BaseException as error:
                cleanup_error = error

        if violation is not None:
            cause = body_error or cleanup_error
            if cause is not None:
                raise violation from cause
            raise violation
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
    def _is_write_path(path: str) -> bool:
        normalized_path = path.casefold()
        is_exact_path_or_descendant = any(
            normalized_path == write_path
            or normalized_path.startswith(f"{write_path}/")
            for write_path in _EXACT_WRITE_PATHS
        )
        return is_exact_path_or_descendant or bool(
            _WRITE_PATH_FAMILIES.search(normalized_path)
        )

    @staticmethod
    def _normalize_path(path: str) -> str | None:
        if not path.startswith("/") or ReadOnlyDiscoveryGuard._has_unsafe_text(path):
            return None

        decoded = path
        for _ in range(_MAX_PERCENT_DECODE_ROUNDS):
            if _MALFORMED_PERCENT_ESCAPE.search(decoded):
                return None
            if "%" not in decoded:
                break
            try:
                next_decoded = unquote(decoded, errors="strict")
            except (UnicodeDecodeError, ValueError):
                return None
            if ReadOnlyDiscoveryGuard._has_unsafe_text(next_decoded):
                return None
            decoded = next_decoded
        if "%" in decoded:
            return None

        segments: list[str] = []
        for segment in decoded.split("/"):
            if not segment or segment == ".":
                continue
            if segment == "..":
                if not segments:
                    return None
                segments.pop()
                continue
            segments.append(segment.casefold())
        return "/" + "/".join(segments)

    @staticmethod
    def _has_unsafe_text(value: str) -> bool:
        return "\\" in value or any(
            ord(character) < 32 or ord(character) == 127 for character in value
        )
