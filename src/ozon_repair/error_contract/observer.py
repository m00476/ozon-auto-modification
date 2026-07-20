"""Passive, redacted observation of Seller business JSON responses."""

import asyncio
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
    _observed_sequences: set[int] = field(default_factory=set, init=False, repr=False)
    _drained_observed_sequences: set[int] = field(
        default_factory=set, init=False, repr=False
    )
    _next_to_drain: int = field(default=0, init=False, repr=False)
    _failure: SellerResponseObservationError | None = field(
        default=None, init=False, repr=False
    )

    def drain_new_candidates(
        self, *, after_sequence: int = 0
    ) -> tuple[ResponseCandidate, ...]:
        """Return each newly settled candidate exactly once."""

        candidates: list[ResponseCandidate] = []
        while self._next_to_drain in self._settled:
            sequence = self._next_to_drain
            settled_candidates = self._settled.pop(sequence)
            if sequence >= after_sequence:
                candidates.extend(settled_candidates)
            if (
                sequence in self._observed_sequences
                and sequence not in self._drained_observed_sequences
            ):
                self._drained_observed_sequences.add(sequence)
                self.drained_response_count += 1
            self._next_to_drain += 1
        return tuple(candidates)

    def observed_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._observed_sequences)

    def drained_response_count_after(self, sequence: int) -> int:
        return sum(value >= sequence for value in self._drained_observed_sequences)

    def _mark_arrived(self, sequence: int) -> None:
        self.arrival_watermark = max(self.arrival_watermark, sequence + 1)

    def _mark_observed(self, sequence: int) -> None:
        self._observed_sequences.add(sequence)
        self.observed_response_count += 1

    def _settle(
        self, sequence: int, candidates: tuple[ResponseCandidate, ...]
    ) -> None:
        self._settled[sequence] = candidates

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

    @asynccontextmanager
    async def capture(self, page: object) -> AsyncIterator[ObservationBuffer]:
        """Attach before navigation, detach on exit, then drain response tasks."""

        observed = ObservationBuffer()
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
        page_api.on("response", on_response)  # type: ignore[attr-defined]
        body_error: BaseException | None = None
        detach_error: BaseException | None = None
        try:
            try:
                yield observed
            except BaseException as error:
                body_error = error
        finally:
            accepting_responses = False
            try:
                page_api.remove_listener(  # type: ignore[attr-defined]
                    "response", on_response
                )
            except BaseException as error:
                detach_error = error
            finally:
                await self._drain_pending(pending, observed)

        if observed._failure is not None:
            cause = detach_error or body_error
            if cause is not None:
                raise observed._failure from cause
            raise observed._failure
        if detach_error is not None:
            if body_error is not None:
                raise detach_error from body_error
            raise detach_error
        if body_error is not None:
            raise body_error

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
                method = str(request.method)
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
