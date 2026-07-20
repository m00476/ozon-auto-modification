"""Passive, redacted observation of Seller business JSON responses."""

import asyncio
import hashlib
import json
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ozon_repair.error_contract.extractor import (
    EvidenceExtractionError,
    TitleErrorEvidenceExtractor,
)
from ozon_repair.error_contract.models import ResponseCandidate

_EXCLUDED_PATH_PARTS = (
    "/chat",
    "/notification",
    "/analytics",
    "/metrics",
    "/poll",
    "/advert",
)
_STATIC_PATH_PARTS = ("/assets/", "/static/")
_STATIC_SUFFIXES = (
    ".css",
    ".gif",
    ".html",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".map",
    ".png",
    ".svg",
    ".webp",
    ".woff",
    ".woff2",
)
_SELLER_LIST_PATH = "/api/v1/products/list-by-filter"


class SellerResponseObservationError(RuntimeError):
    """Seller response evidence could not be observed within safe bounds."""


@dataclass
class ObservationBuffer:
    """Incrementally expose extracted candidates without retaining responses."""

    observed_response_count: int = 0
    drained_response_count: int = 0
    arrival_watermark: int = 0
    _settled: dict[int, tuple[ResponseCandidate, ...]] = field(
        default_factory=dict, init=False, repr=False
    )
    _arrived_sequences: set[int] = field(default_factory=set, init=False, repr=False)
    _settled_sequences: set[int] = field(default_factory=set, init=False, repr=False)
    _observed_sequences: set[int] = field(default_factory=set, init=False, repr=False)
    _drained_observed_sequences: set[int] = field(
        default_factory=set, init=False, repr=False
    )
    _drained_sequences: set[int] = field(default_factory=set, init=False, repr=False)
    _failure: SellerResponseObservationError | None = field(
        default=None, init=False, repr=False
    )
    _page_identities: dict[int, str | None] = field(
        default_factory=dict, init=False, repr=False
    )
    _page_identity_floor: int = field(default=0, init=False, repr=False)

    def drain_new_candidates(
        self, *, after_sequence: int = 0
    ) -> tuple[ResponseCandidate, ...]:
        """Return each newly settled candidate exactly once."""

        candidates: list[ResponseCandidate] = []
        for sequence in sorted(value for value in self._settled if value < after_sequence):
            self._settled.pop(sequence)
            self._drained_sequences.add(sequence)
            if sequence in self._observed_sequences:
                self._drained_observed_sequences.add(sequence)
                self.drained_response_count += 1
        for sequence in range(after_sequence, self.arrival_watermark):
            if sequence in self._drained_sequences:
                continue
            if sequence not in self._settled:
                break
            settled_candidates = self._settled.pop(sequence)
            candidates.extend(settled_candidates)
            self._drained_sequences.add(sequence)
            if (
                sequence in self._observed_sequences
                and sequence not in self._drained_observed_sequences
            ):
                self._drained_observed_sequences.add(sequence)
                self.drained_response_count += 1
        return tuple(candidates)

    def arrived_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._arrived_sequences)

    def settled_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._settled_sequences)

    def pending_response_count_after(self, sequence: int) -> int:
        return self.arrived_response_count_after(
            sequence
        ) - self.settled_response_count_after(sequence)

    def observed_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._observed_sequences)

    def drained_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._drained_observed_sequences)

    def _mark_arrived(self, sequence: int) -> None:
        self._arrived_sequences.add(sequence)
        self.arrival_watermark = max(self.arrival_watermark, sequence + 1)

    def _mark_observed(self, sequence: int) -> None:
        self._observed_sequences.add(sequence)
        self.observed_response_count += 1

    def _settle(
        self, sequence: int, candidates: tuple[ResponseCandidate, ...]
    ) -> None:
        self._settled[sequence] = candidates
        self._settled_sequences.add(sequence)

    def _mark_page_identity(self, sequence: int, identity: str | None) -> None:
        if sequence < self._page_identity_floor:
            return
        self._page_identities[sequence] = identity

    def consume_page_identity(self, *, after_sequence: int) -> str:
        self._page_identity_floor = max(
            self._page_identity_floor, after_sequence
        )
        for sequence in tuple(self._page_identities):
            if sequence < self._page_identity_floor:
                self._page_identities.pop(sequence)
        pending = sorted(self._page_identities.items())
        if not pending:
            raise RuntimeError("seller list stable identity is unavailable")
        for sequence, _ in pending:
            self._page_identities.pop(sequence)
        identities = {identity for _, identity in pending if identity is not None}
        if any(identity is None for _, identity in pending) or len(identities) != 1:
            raise RuntimeError("seller list stable identity is unavailable")
        return identities.pop()

    def _fail_safely(self) -> None:
        if self._failure is None:
            self._failure = SellerResponseObservationError(
                "seller response evidence extraction failed within safe limits"
            )

    def _fail_observation_safely(self) -> None:
        if self._failure is None:
            self._failure = SellerResponseObservationError(
                "seller response observation failed within safe limits"
            )


class SellerErrorNetworkObserver:
    """Observe same-origin Seller JSON responses and retain only safe evidence."""

    def __init__(
        self,
        extractor: TitleErrorEvidenceExtractor,
        *,
        expected_origin: str = "https://seller.ozon.ru",
        response_timeout_seconds: float = 5.0,
        max_response_events: int = 5_000,
    ) -> None:
        if (
            isinstance(response_timeout_seconds, bool)
            or not isinstance(response_timeout_seconds, (int, float))
            or not math.isfinite(response_timeout_seconds)
            or response_timeout_seconds <= 0
        ):
            raise ValueError("response timeout must be a positive number")
        if (
            isinstance(max_response_events, bool)
            or not isinstance(max_response_events, int)
            or max_response_events <= 0
        ):
            raise ValueError("maximum response events must be a positive integer")
        self._extractor = extractor
        parsed_origin = urlsplit(expected_origin)
        self._expected_scheme = parsed_origin.scheme.casefold()
        self._expected_hostname = (parsed_origin.hostname or "").casefold()
        self._expected_port = parsed_origin.port
        self._response_timeout_seconds = float(response_timeout_seconds)
        self._max_response_events = max_response_events
        self._active_buffer: ObservationBuffer | None = None

    async def read(self, page: object, *, after_sequence: int) -> str:
        """Return one identity proven inside the currently active capture."""

        del page
        if self._active_buffer is None:
            raise RuntimeError("seller list stable identity is unavailable")
        return self._active_buffer.consume_page_identity(
            after_sequence=after_sequence
        )

    @asynccontextmanager
    async def capture(self, page: object) -> AsyncIterator[ObservationBuffer]:
        """Attach before navigation, detach on exit, then drain response tasks."""

        observed = ObservationBuffer()
        if self._active_buffer is not None:
            raise SellerResponseObservationError(
                "seller response observation failed within safe limits"
            )
        self._active_buffer = observed
        pending: set[asyncio.Task[None]] = set()
        next_sequence = 0
        accepting_responses = True

        def on_response(response: object) -> None:
            nonlocal next_sequence
            if not accepting_responses:
                return
            if next_sequence >= self._max_response_events:
                observed._fail_observation_safely()
                return
            sequence = next_sequence
            next_sequence += 1
            observed._mark_arrived(sequence)
            task = asyncio.create_task(
                self._observe_response(response, observed, sequence)
            )
            pending.add(task)
            task.add_done_callback(on_response_done)

        def on_response_done(task: asyncio.Task[None]) -> None:
            pending.discard(task)
            if task.cancelled():
                return
            try:
                task.result()
            except Exception:
                observed._fail_observation_safely()

        page_api = page  # Keep dynamic browser API access local to this capture.
        listener_installation_attempted = False
        body_error: BaseException | None = None
        cleanup_error: BaseException | None = None
        try:
            try:
                listener_installation_attempted = True
                page_api.on("response", on_response)  # type: ignore[attr-defined]
            except BaseException as error:
                body_error = error
            if body_error is None:
                try:
                    yield observed
                except BaseException as error:
                    body_error = error
        finally:
            accepting_responses = False
            if listener_installation_attempted:
                try:
                    page_api.remove_listener(  # type: ignore[attr-defined]
                        "response", on_response
                    )
                except BaseException as error:
                    cleanup_error = error
            try:
                await self._drain_pending(pending, observed)
            except BaseException as error:
                if cleanup_error is None:
                    cleanup_error = error
                else:
                    _add_cleanup_note(cleanup_error, error)
            finally:
                self._active_buffer = None

        if isinstance(body_error, asyncio.CancelledError):
            if observed._failure is not None:
                _add_cleanup_note(body_error, observed._failure)
            if cleanup_error is not None:
                _add_cleanup_note(body_error, cleanup_error)
            raise body_error
        if isinstance(cleanup_error, asyncio.CancelledError):
            if body_error is not None:
                _add_cleanup_note(cleanup_error, body_error)
            if observed._failure is not None:
                _add_cleanup_note(cleanup_error, observed._failure)
            raise cleanup_error
        if body_error is not None:
            if observed._failure is not None:
                _add_cleanup_note(body_error, observed._failure)
            if cleanup_error is not None:
                _add_cleanup_note(body_error, cleanup_error)
            raise body_error
        if observed._failure is not None:
            if cleanup_error is not None:
                _add_cleanup_note(observed._failure, cleanup_error)
            raise observed._failure
        if cleanup_error is not None:
            raise cleanup_error

    async def _drain_pending(
        self,
        pending: set[asyncio.Task[None]],
        observed: ObservationBuffer,
    ) -> None:
        tasks = tuple(pending)
        if not tasks:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=self._response_timeout_seconds,
            )
        except TimeoutError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            observed._fail_observation_safely()

    async def _observe_response(
        self,
        response: object,
        observed: ObservationBuffer,
        sequence: int,
    ) -> None:
        candidates: tuple[ResponseCandidate, ...] = ()
        try:
            path = self._business_json_path(response)
            if path is None:
                return
            try:
                payload = await response.json()  # type: ignore[attr-defined]
            except Exception:
                return
            observed._mark_observed(sequence)
            try:
                request = response.request  # type: ignore[attr-defined]
                method = str(request.method).strip().upper()
                if path == _SELLER_LIST_PATH and method == "POST":
                    observed._mark_page_identity(
                        sequence, _list_page_identity(payload)
                    )
                candidates = self._extractor.extract(
                    payload,
                    method=method,
                    path=path,
                )
            except EvidenceExtractionError:
                observed._fail_safely()
            except Exception:
                observed._fail_safely()
        finally:
            observed._settle(sequence, candidates)

    def _business_json_path(self, response: object) -> str | None:
        try:
            parsed = urlsplit(str(response.url))  # type: ignore[attr-defined]
            status = response.status  # type: ignore[attr-defined]
            headers = response.headers  # type: ignore[attr-defined]
        except Exception:
            return None
        if not self._is_expected_origin(parsed):
            return None
        if isinstance(status, bool) or not isinstance(status, int):
            return None
        if not 200 <= status < 300 or not isinstance(headers, dict):
            return None
        content_type = next(
            (
                str(value)
                for key, value in headers.items()
                if str(key).casefold() == "content-type"
            ),
            "",
        )
        media_type = content_type.split(";", 1)[0].strip().casefold()
        if media_type != "application/json" and not media_type.endswith("+json"):
            return None
        path = parsed.path
        path_key = path.casefold()
        if any(part in path_key for part in _EXCLUDED_PATH_PARTS):
            return None
        if any(part in path_key for part in _STATIC_PATH_PARTS):
            return None
        if path_key.endswith(_STATIC_SUFFIXES):
            return None
        return path

    def _is_expected_origin(self, parsed: Any) -> bool:
        if parsed.scheme.casefold() != self._expected_scheme:
            return False
        if (parsed.hostname or "").casefold() != self._expected_hostname:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        expected_port = self._expected_port
        if expected_port is None and self._expected_scheme == "https":
            return port in (None, 443)
        return port == expected_port


def _list_page_identity(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    products = payload.get("products")
    if not isinstance(products, list) or not products:
        return None
    identities: set[tuple[str, str]] = set()
    items: dict[str, str] = {}
    offers: dict[str, str] = {}
    for product in products:
        if not isinstance(product, dict):
            return None
        item_id = _safe_identity(product.get("item_id"))
        part_item = product.get("part_item")
        if not isinstance(part_item, dict):
            return None
        offer_id = _safe_identity(part_item.get("offer_id"))
        if item_id is None or offer_id is None:
            return None
        if item_id in items and items[item_id] != offer_id:
            return None
        if offer_id in offers and offers[offer_id] != item_id:
            return None
        items[item_id] = offer_id
        offers[offer_id] = item_id
        identities.add((item_id, offer_id))
    canonical = json.dumps(sorted(identities), ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"seller-list-products-sha256:{digest}"


def _safe_identity(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    normalized = str(value).strip()
    return normalized or None


def _add_cleanup_note(primary: BaseException, secondary: BaseException) -> None:
    primary.add_note(
        f"secondary seller response cleanup failure: {type(secondary).__name__}"
    )
