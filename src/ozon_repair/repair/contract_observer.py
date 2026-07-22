"""Passive, redacted observation of live Ozon mutating browser traffic."""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from ozon_repair.repair.contract_evidence import (
    is_sensitive_key,
    summarize_payload_structure,
)

_ITEM_KEYS = {"itemid", "itemids"}


@dataclass(frozen=True)
class ContractEvent:
    sequence: int
    kind: Literal["request", "response", "request_failed"]
    method: str | None
    path: str
    status: int | None
    safe_headers: Mapping[str, str]
    payload_kind: str | None
    payload_keys: tuple[str, ...]
    title_paths: tuple[str, ...]
    item_ids: tuple[str, ...]

    def to_evidence(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "kind": self.kind,
            "method": self.method,
            "path": self.path,
            "status": self.status,
            "safe_headers": dict(self.safe_headers),
            "payload_kind": self.payload_kind,
            "payload_keys": list(self.payload_keys),
            "title_paths": list(self.title_paths),
            "item_ids": list(self.item_ids),
        }


@dataclass
class ContractSample:
    events: list[ContractEvent] = field(default_factory=list)
    observation_complete: bool = False
    _observation_deadline: float | None = field(default=None, init=False, repr=False)
    _frozen: bool = field(default=False, init=False, repr=False)

    def set_deadline(self, deadline: float) -> None:
        if not self._frozen:
            self._observation_deadline = deadline

    def append_event(self, event: ContractEvent) -> None:
        if not self._frozen:
            self.events.append(event)

    def remaining_drain_seconds(self, *, default_seconds: float) -> float:
        if self._observation_deadline is None:
            return default_seconds
        return max(0.0, self._observation_deadline - time.monotonic())

    def freeze(self, *, observation_complete: bool) -> None:
        self.observation_complete = observation_complete
        self._frozen = True

    def to_evidence(self) -> dict[str, object]:
        return {"events": [event.to_evidence() for event in self.events]}


@dataclass(frozen=True)
class _PayloadSummary:
    kind: str
    keys: tuple[str, ...]
    title_paths: tuple[str, ...]
    item_ids: tuple[str, ...]


class RealContractObserver:
    """Observe same-origin writes without routing or modifying browser traffic."""

    SAFE_HEADERS = {
        "content-type",
        "x-o3-company-id",
        "x-o3-language",
        "x-o3-app-name",
    }
    MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
    DEFAULT_DRAIN_SECONDS = 1.0

    def __init__(
        self,
        page: Any,
        *,
        expected_origin: str = "https://seller.ozon.ru",
    ) -> None:
        self._page = page
        self._expected_origin = expected_origin.rstrip("/")
        self._sequence = 0

    @asynccontextmanager
    async def observe(self) -> AsyncIterator[ContractSample]:
        sample = ContractSample()
        pending_responses: set[asyncio.Task[None]] = set()
        self._sequence = 0

        def on_request(request: Any) -> None:
            self._append_request(sample, request)

        def on_response(response: Any) -> None:
            pending_responses.add(
                asyncio.create_task(self._append_response(sample, response))
            )

        def on_request_failed(request: Any) -> None:
            self._append_request_failed(sample, request)

        listeners = {
            "request": on_request,
            "response": on_response,
            "requestfailed": on_request_failed,
        }
        for event, callback in listeners.items():
            self._page.on(event, callback)
        try:
            yield sample
        finally:
            for event, callback in listeners.items():
                self._page.remove_listener(event, callback)
            drain_complete = True
            if pending_responses:
                remaining_seconds = sample.remaining_drain_seconds(
                    default_seconds=self.DEFAULT_DRAIN_SECONDS
                )
                try:
                    done, pending = await asyncio.wait(
                        pending_responses,
                        timeout=remaining_seconds,
                    )
                except asyncio.CancelledError:
                    for task in pending_responses:
                        if task.done():
                            self._consume_task_result(task)
                            continue
                        task.cancel()
                        task.add_done_callback(self._consume_task_result)
                    sample.freeze(observation_complete=False)
                    raise
                for task in done:
                    if not self._task_succeeded(task):
                        drain_complete = False
                if pending:
                    drain_complete = False
                    for task in pending:
                        task.cancel()
                        task.add_done_callback(self._consume_task_result)
            sample.freeze(observation_complete=drain_complete)

    def _append_request(self, sample: ContractSample, request: Any) -> None:
        method = str(request.method).upper()
        path = self._observed_path(str(request.url), method)
        if path is None:
            return
        try:
            payload = request.post_data_json
        except Exception:
            payload = None
        summary = self._summarize(payload)
        sample.append_event(
            self._event(
                kind="request",
                method=method,
                path=path,
                status=None,
                headers=dict(request.headers),
                summary=summary,
            )
        )

    async def _append_response(self, sample: ContractSample, response: Any) -> None:
        request = response.request
        method = str(request.method).upper()
        path = self._observed_path(str(response.url), method)
        if path is None:
            return
        try:
            payload = await response.json()
        except Exception:
            payload = None
        sample.append_event(
            self._event(
                kind="response",
                method=method,
                path=path,
                status=int(response.status),
                headers={},
                summary=self._summarize(payload),
            )
        )

    def _append_request_failed(self, sample: ContractSample, request: Any) -> None:
        method = str(request.method).upper()
        path = self._observed_path(str(request.url), method)
        if path is None:
            return
        sample.append_event(
            self._event(
                kind="request_failed",
                method=method,
                path=path,
                status=None,
                headers={},
                summary=None,
            )
        )

    def _event(
        self,
        *,
        kind: Literal["request", "response", "request_failed"],
        method: str,
        path: str,
        status: int | None,
        headers: dict[str, str],
        summary: _PayloadSummary | None,
    ) -> ContractEvent:
        self._sequence += 1
        return ContractEvent(
            sequence=self._sequence,
            kind=kind,
            method=method,
            path=path,
            status=status,
            safe_headers=self._safe_headers(headers),
            payload_kind=summary.kind if summary else None,
            payload_keys=summary.keys if summary else (),
            title_paths=summary.title_paths if summary else (),
            item_ids=summary.item_ids if summary else (),
        )

    def _observed_path(self, url: str, method: str) -> str | None:
        parsed = urlsplit(url)
        port = f":{parsed.port}" if parsed.port is not None else ""
        origin = f"{parsed.scheme}://{parsed.hostname or ''}{port}"
        if origin != self._expected_origin or method not in self.MUTATING_METHODS:
            return None
        return parsed.path

    @classmethod
    def _safe_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        return {
            str(key).lower(): str(value)
            for key, value in headers.items()
            if str(key).lower() in cls.SAFE_HEADERS
        }

    @classmethod
    def _summarize(cls, payload: object) -> _PayloadSummary:
        structure = summarize_payload_structure(payload)
        item_ids: set[str] = set()

        def visit(value: object, path: str) -> None:
            if isinstance(value, dict):
                for raw_key, item in value.items():
                    key = str(raw_key)
                    normalized = key.casefold()
                    if is_sensitive_key(key):
                        continue
                    child = f"{path}.{key}" if path else key
                    if child == "data.values" and isinstance(item, str):
                        try:
                            decoded = json.loads(item)
                        except json.JSONDecodeError:
                            continue
                        visit(decoded, "data.values.$json")
                    else:
                        compact_key = "".join(
                            character for character in normalized if character.isalnum()
                        )
                        if compact_key in _ITEM_KEYS:
                            cls._collect_ids(item, item_ids)
                        visit(item, child)
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    visit(item, f"{path}[{index}]")

        visit(payload, "")
        return _PayloadSummary(
            structure.kind,
            structure.keys,
            structure.title_paths,
            tuple(sorted(item_ids)),
        )

    @staticmethod
    def _collect_ids(value: object, target: set[str]) -> None:
        if isinstance(value, (str, int)):
            target.add(str(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, (str, int)):
                    target.add(str(item))

    @staticmethod
    def _task_succeeded(task: asyncio.Task[None]) -> bool:
        if task.cancelled():
            return False
        try:
            return task.exception() is None
        except BaseException:
            return False

    @staticmethod
    def _consume_task_result(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        try:
            task.exception()
        except BaseException:
            return
