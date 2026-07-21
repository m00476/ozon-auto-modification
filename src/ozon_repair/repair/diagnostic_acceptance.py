"""Fail-closed interpretation of redacted Ozon submission events."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ozon_repair.repair.contract_observer import ContractEvent

UPDATE_PATH = "/api/v1/item/update"
COMPLETE_PATH = "/api/draft_storage/complete"


@dataclass(frozen=True)
class ContractAcknowledgements:
    update_ack: bool
    complete_ack: bool

    @property
    def accepted(self) -> bool:
        return self.update_ack and self.complete_ack


EventValue = ContractEvent | Mapping[str, object]


def _value(event: EventValue, name: str) -> object:
    return event.get(name) if isinstance(event, Mapping) else getattr(event, name)


def _matches(event: EventValue, *, kind: str, path: str) -> bool:
    return (
        _value(event, "kind") == kind
        and _value(event, "method") == "POST"
        and _value(event, "path") == path
    )


def _events(
    values: tuple[EventValue, ...], *, kind: str, path: str
) -> list[EventValue]:
    return [value for value in values if _matches(value, kind=kind, path=path)]


def _sequence(event: EventValue) -> int:
    value = _value(event, "sequence")
    return value if isinstance(value, int) else -1


def _strings(event: EventValue, name: str) -> set[str]:
    value = _value(event, name)
    if not isinstance(value, (list, tuple)):
        return set()
    return {str(item) for item in value}


def _successful_status(event: EventValue) -> bool:
    status = _value(event, "status")
    return isinstance(status, int) and 200 <= status < 300


def _redirected_update_ack(
    requests: list[EventValue],
    responses: list[EventValue],
    *,
    item_id: str,
) -> bool:
    if len(requests) != 2 or len(responses) != 2:
        return False
    first, second = sorted(requests, key=_sequence)
    redirect, success = sorted(responses, key=_sequence)
    if _value(redirect, "status") not in {307, 308}:
        return False
    return (
        _successful_status(success)
        and _sequence(first)
        < _sequence(second)
        < _sequence(redirect)
        < _sequence(success)
        and all(item_id in _strings(value, "item_ids") for value in requests)
        and all("name" in _strings(value, "title_paths") for value in requests)
        and item_id in _strings(success, "item_ids")
    )


def contract_acknowledgements(
    events: Iterable[EventValue], *, item_id: str
) -> ContractAcknowledgements:
    values = tuple(events)
    update_requests = _events(values, kind="request", path=UPDATE_PATH)
    update_responses = _events(values, kind="response", path=UPDATE_PATH)
    update_failed = _events(values, kind="request_failed", path=UPDATE_PATH)
    complete_requests = _events(values, kind="request", path=COMPLETE_PATH)
    complete_responses = _events(values, kind="response", path=COMPLETE_PATH)
    complete_failed = _events(values, kind="request_failed", path=COMPLETE_PATH)

    update_ack = False
    if len(update_requests) == len(update_responses) == 1 and not update_failed:
        request, response = update_requests[0], update_responses[0]
        update_ack = (
            _sequence(request) < _sequence(response)
            and item_id in _strings(request, "item_ids")
            and "name" in _strings(request, "title_paths")
            and _successful_status(response)
            and item_id in _strings(response, "item_ids")
        )
    elif not update_failed:
        update_ack = _redirected_update_ack(
            update_requests,
            update_responses,
            item_id=item_id,
        )

    complete_ack = False
    if len(complete_requests) == len(complete_responses) == 1 and not complete_failed:
        request, response = complete_requests[0], complete_responses[0]
        complete_ack = (
            _sequence(request) < _sequence(response)
            and _successful_status(response)
            and _value(response, "payload_kind") == "object"
            and not _strings(response, "payload_keys")
        )

    return ContractAcknowledgements(update_ack, complete_ack)
