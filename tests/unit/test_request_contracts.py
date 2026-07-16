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
    with pytest.raises(ContractMismatch, match="found 2"):
        validate_title_request(
            {"name": "Пеналы", "nested": {"name": "Пеналы"}},
            expected="Пеналы",
        )
