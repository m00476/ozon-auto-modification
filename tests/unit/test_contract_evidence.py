import json

from ozon_repair.repair.contract_evidence import (
    ContractEvidenceError,
    summarize_payload_structure,
)


def test_payload_structure_evidence_contains_shape_without_values() -> None:
    payload = {
        "data": {
            "values": json.dumps(
                {
                    "name": "Secret title",
                    "item_id": "5481494754",
                    "sections": [{"title": "Nested secret", "price": 19.86}],
                }
            )
        },
        "access_token": "secret-token",
        "cookie_backup": {"value": "secret-cookie"},
    }

    evidence = summarize_payload_structure(payload).to_evidence()

    assert evidence["payload_kind"] == "object"
    assert evidence["payload_keys"] == [
        "data",
        "item_id",
        "name",
        "price",
        "sections",
        "title",
        "values",
    ]
    assert evidence["title_paths"] == [
        "data.values.$json.name",
        "data.values.$json.sections[0].title",
    ]
    assert len(evidence["structure_sha256"]) == 64
    assert set(evidence["structure_sha256"]) <= set("0123456789abcdef")
    rendered = json.dumps(evidence, ensure_ascii=False).casefold()
    for forbidden in (
        "secret title",
        "nested secret",
        "5481494754",
        "19.86",
        "secret-token",
        "secret-cookie",
        "access_token",
        "cookie_backup",
    ):
        assert forbidden not in rendered


def test_structure_hash_ignores_scalar_values_but_changes_with_shape() -> None:
    first = summarize_payload_structure(
        {"name": "First", "nested": {"price": 1}}
    )
    second = summarize_payload_structure(
        {"name": "Second", "nested": {"price": 999}}
    )
    changed = summarize_payload_structure(
        {"name": "Second", "nested": {"price": "999"}}
    )

    assert first.structure_sha256 == second.structure_sha256
    assert first.structure_sha256 != changed.structure_sha256


def test_fixed_reason_code_cannot_be_overridden_by_evidence() -> None:
    error = ContractEvidenceError(
        "safe message",
        reason_code="unexpected_write",
        evidence={"reason_code": "untrusted", "method": "POST"},
    )

    assert error.reason_code == "unexpected_write"
    assert error.evidence == {
        "reason_code": "unexpected_write",
        "method": "POST",
    }
