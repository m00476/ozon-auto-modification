from copy import deepcopy

import pytest

from ozon_repair.repair.diagnostic_acceptance import contract_acknowledgements

ITEM_ID = "5481494754"


def event(
    sequence: int,
    kind: str,
    path: str,
    *,
    status: int | None = None,
    item_ids: list[str] | None = None,
    title_paths: list[str] | None = None,
    payload_kind: str | None = "object",
    payload_keys: list[str] | None = None,
) -> dict[str, object]:
    return {
        "sequence": sequence,
        "kind": kind,
        "method": "POST",
        "path": path,
        "status": status,
        "safe_headers": {},
        "payload_kind": payload_kind,
        "payload_keys": payload_keys or [],
        "title_paths": title_paths or [],
        "item_ids": item_ids or [],
    }


def accepted_events() -> list[dict[str, object]]:
    return [
        event(
            1,
            "request",
            "/api/v1/item/update",
            item_ids=[ITEM_ID],
            title_paths=["name"],
        ),
        event(2, "request", "/api/draft_storage/complete"),
        event(3, "response", "/api/v1/item/update", status=200, item_ids=[ITEM_ID]),
        event(4, "response", "/api/draft_storage/complete", status=200),
    ]


def test_run16_contract_has_both_acknowledgements() -> None:
    result = contract_acknowledgements(accepted_events(), item_id=ITEM_ID)
    assert result.update_ack is True
    assert result.complete_ack is True
    assert result.accepted is True


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        (lambda events: events.pop(2), (False, True)),
        (lambda events: events[2].update(status=500), (False, True)),
        (lambda events: events[2].update(item_ids=["other"]), (False, True)),
        (lambda events: events[0].update(title_paths=[]), (False, True)),
        (lambda events: events[3].update(payload_keys=["unexpected"]), (True, False)),
        (lambda events: events[3].update(status=500), (True, False)),
    ],
)
def test_missing_or_invalid_proof_fails_closed(mutation, expected) -> None:  # type: ignore[no-untyped-def]
    events = deepcopy(accepted_events())
    mutation(events)
    result = contract_acknowledgements(events, item_id=ITEM_ID)
    assert (result.update_ack, result.complete_ack) == expected
    assert result.accepted is False


def test_duplicate_or_failed_request_is_not_an_acknowledgement() -> None:
    duplicate = accepted_events()
    duplicate.insert(1, deepcopy(duplicate[0]))
    duplicate[1]["sequence"] = 2
    assert contract_acknowledgements(duplicate, item_id=ITEM_ID).update_ack is False

    failed = accepted_events()
    failed.append(event(5, "request_failed", "/api/draft_storage/complete"))
    assert contract_acknowledgements(failed, item_id=ITEM_ID).complete_ack is False


def test_response_before_request_is_not_an_acknowledgement() -> None:
    events = accepted_events()
    events[0]["sequence"], events[2]["sequence"] = 3, 1
    assert contract_acknowledgements(events, item_id=ITEM_ID).update_ack is False
