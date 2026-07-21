import json

import pytest

from ozon_repair.repair.request_contracts import (
    ContractMismatch,
    patch_title_request,
    validate_title_request,
)


def test_patches_only_name_inside_serialized_values() -> None:
    payload = {
        "guid": "draft-1",
        "data": {
            "values": json.dumps(
                {"name": "Old", "price": "100", "images": ["one"]},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        },
    }

    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")

    assert json.loads(patched.payload["data"]["values"]) == {
        "name": "Пеналы",
        "price": "100",
        "images": ["one"],
    }
    assert patched.changed_paths == ("data.values.$json.name",)
    assert json.loads(payload["data"]["values"])["name"] == "Old"


def test_patches_only_top_level_item_name() -> None:
    payload = {"item_id": "5481494754", "name": "Old", "price": "100"}

    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")

    assert patched.payload == {
        "item_id": "5481494754",
        "name": "Пеналы",
        "price": "100",
    }
    assert patched.changed_paths == ("name",)
    assert payload["name"] == "Old"


def test_patches_name_inside_serialized_array() -> None:
    payload = {
        "data": {
            "values": json.dumps(
                {"sections": [{"name": "Old", "price": "100"}]},
                ensure_ascii=False,
            )
        }
    }

    patched = patch_title_request(payload, expected="Old", proposed="Пеналы")

    assert json.loads(patched.payload["data"]["values"]) == {
        "sections": [{"name": "Пеналы", "price": "100"}]
    }
    assert patched.changed_paths == ("data.values.$json.sections[0].name",)


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Different"},
        {"name": "Old", "nested": {"name": "Old"}},
        {"data": {"values": "not-json"}},
        {"data": {"values": 42}},
        ["Old"],
    ],
)
def test_rejects_missing_duplicate_or_invalid_title(payload: object) -> None:
    with pytest.raises(ContractMismatch):
        patch_title_request(payload, expected="Old", proposed="Пеналы")


def test_rejects_blank_candidate() -> None:
    with pytest.raises(ContractMismatch, match="blank"):
        patch_title_request({"name": "Old"}, expected="Old", proposed="  ")


def test_validates_unique_candidate_inside_serialized_values() -> None:
    payload = {
        "data": {
            "values": json.dumps(
                {"name": "Пеналы", "price": "100"},
                ensure_ascii=False,
            )
        }
    }

    paths = validate_title_request(payload, expected="Пеналы")

    assert paths == ("data.values.$json.name",)


def test_validation_rejects_duplicate_candidate_names() -> None:
    with pytest.raises(ContractMismatch, match="found 2") as caught:
        validate_title_request(
            {"name": "Пеналы", "nested": {"name": "Пеналы"}},
            expected="Пеналы",
        )

    assert caught.value.reason_code == "title_structure_mismatch"
    assert caught.value.evidence["expected_count"] == 1
    assert caught.value.evidence["observed_count"] == 2
    assert caught.value.evidence["title_paths"] == ["name", "nested.name"]
    assert "Пеналы" not in json.dumps(caught.value.evidence, ensure_ascii=False)


def test_wrong_original_records_structure_without_title_values() -> None:
    payload = {"name": "Different original", "price": "100"}

    with pytest.raises(ContractMismatch) as caught:
        patch_title_request(payload, expected="Old", proposed="Пеналы")

    assert caught.value.reason_code == "title_structure_mismatch"
    assert caught.value.evidence["expected_count"] == 1
    assert caught.value.evidence["observed_count"] == 0
    assert caught.value.evidence["title_paths"] == ["name"]
    assert len(caught.value.evidence["structure_sha256"]) == 64
    rendered = json.dumps(caught.value.evidence, ensure_ascii=False)
    assert "Different original" not in rendered
    assert "Old" not in rendered
    assert "Пеналы" not in rendered
