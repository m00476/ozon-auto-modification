import base64
import json

import pytest

import ozon_repair.error_contract as error_contract
from ozon_repair.error_contract.extractor import (
    EvidenceExtractionError,
    TitleErrorEvidenceExtractor,
)


def test_extractor_is_part_of_the_public_error_contract_api() -> None:
    assert error_contract.EvidenceExtractionError is EvidenceExtractionError
    assert error_contract.TitleErrorEvidenceExtractor is TitleErrorEvidenceExtractor


def test_extracts_nested_title_error_with_exact_path_and_metadata() -> None:
    payload = {
        "items": [
            {
                "item_id": " 101 ",
                "offerId": " offer-101 ",
                "errors": [
                    {
                        "code": " TITLE_INVALID ",
                        "attributeId": 4180,
                        "field": " name ",
                        "description": "  商品\u3000名称\n不符合要求  ",
                        "debug_blob": {"irrelevant": "not copied"},
                    }
                ],
            }
        ]
    }

    result = TitleErrorEvidenceExtractor().extract(
        payload, method=" post ", path=" /api/seller/errors "
    )

    assert len(result) == 1
    candidate = result[0]
    assert candidate.item_id == "101"
    assert candidate.offer_id == "offer-101"
    assert candidate.error_text == "商品 名称 不符合要求"
    assert candidate.response_method == "POST"
    assert candidate.response_path == "/api/seller/errors"
    assert candidate.response_field_path == "$.items[0].errors[0].description"
    assert candidate.error_code == "TITLE_INVALID"
    assert candidate.attribute_id == "4180"
    assert candidate.error_field == "name"
    assert "debug_blob" not in repr(candidate)


@pytest.mark.parametrize(
    ("item_key", "offer_key"),
    [
        ("item_id", "offer_id"),
        ("itemId", "offerId"),
        ("product_id", "offer_id_display"),
        ("productId", "offer_id"),
    ],
)
def test_supports_only_allowed_identity_alias_combinations_in_ancestor_scope(
    item_key: str, offer_key: str
) -> None:
    payload = {
        item_key: 202,
        offer_key: "offer-202",
        "errors": [{"message": "商品标题不正确"}],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [(candidate.item_id, candidate.offer_id) for candidate in result] == [
        ("202", "offer-202")
    ]


def test_nearest_product_scope_overrides_outer_scope_without_crossing_products() -> None:
    payload = {
        "item_id": "outer",
        "offer_id": "outer-offer",
        "items": [
            {
                "productId": "inner-2",
                "offerId": "offer-2",
                "error": {"message": "商品名称错误 B"},
            },
            {
                "itemId": "inner-1",
                "offer_id_display": "offer-1",
                "error": {"message": "商品名称错误 A"},
            },
            {
                "itemId": "partial-boundary",
                "error": {"message": "商品名称错误 不得归入外层"},
            },
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [(candidate.item_id, candidate.offer_id) for candidate in result] == [
        ("inner-1", "offer-1"),
        ("inner-2", "offer-2"),
    ]


def test_only_explicit_error_scopes_produce_candidates_and_metadata() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "code": "PRODUCT_CODE",
        "field": "name",
        "name": "商品名称普通值",
        "category": "普通商品标题分类",
        "errors": [{"message": "商品标题错误"}],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert len(result) == 1
    assert result[0].error_text == "商品标题错误"
    assert result[0].error_code is None
    assert result[0].error_field is None


def test_plain_product_text_fields_without_error_structure_are_ignored() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "name": "商品名称普通值",
        "category": "普通商品标题分类",
        "description": "普通商品标题介绍",
    }

    assert TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors") == ()


def test_root_structured_error_object_extracts_issue_with_same_dict_code() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "code": "C",
        "issue": "商品名称错误",
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert len(result) == 1
    assert result[0].response_field_path == "$.issue"
    assert result[0].error_text == "商品名称错误"
    assert result[0].error_code == "C"


def test_root_structured_error_object_accepts_controlled_description_field() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "attributeId": 4180,
        "description": "商品标题错误",
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert len(result) == 1
    assert result[0].error_text == "商品标题错误"
    assert result[0].attribute_id == "4180"


def test_unknown_container_and_normal_sibling_do_not_enter_error_scope() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "details": {"message": "商品名称未知详情"},
        "validationIssues": [{"message": "商品名称校验失败"}],
        "ordinarySibling": {"message": "商品标题普通说明"},
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == ["商品名称校验失败"]


def test_metadata_title_words_without_full_error_text_produce_no_candidates() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {
                "code": "标题_INVALID",
                "attribute_id": "名称",
                "error_field": "商品标题",
            }
        ],
    }

    assert TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors") == ()


def test_ignores_non_title_text_and_rejects_bool_metadata_values() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {"message": "价格不正确"},
            {
                "code": True,
                "attribute_id": False,
                "field": True,
                "message": "商品名称不正确",
            },
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert len(result) == 1
    assert result[0].error_code is None
    assert result[0].attribute_id is None
    assert result[0].error_field is None


def test_collapses_unicode_whitespace_duplicates_but_keeps_distinct_title_texts() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {"code": "FIRST", "message": " 商品\u3000名称\n错误Ａ "},
            {"code": "SECOND", "message": "商品 名称 错误A"},
            {"code": "THIRD", "message": "商品标题错误B"},
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [(candidate.error_text, candidate.error_code) for candidate in result] == [
        ("商品 名称 错误A", "FIRST"),
        ("商品标题错误B", "THIRD"),
    ]


def test_special_keys_use_json_quoted_paths_and_results_sort_deterministically() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": {
            'strange"key': {"message": "商品标题错误 C"},
            "normal": {"message": "商品标题错误 B"},
            "a.b": {"message": "商品标题错误 A"},
        },
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.response_field_path for candidate in result] == [
        "$.errors.normal.message",
        '$.errors["a.b"].message',
        '$.errors["strange\\"key"].message',
    ]


def test_depth_limit_raises_safe_error_without_payload_content() -> None:
    payload = {"item_id": "SECRET_ITEM", "offer_id": "SECRET_OFFER", "nested": [[[{}]]]}

    with pytest.raises(EvidenceExtractionError) as caught:
        TitleErrorEvidenceExtractor(max_depth=2).extract(
            payload, method="GET", path="/errors"
        )

    assert "SECRET_ITEM" not in str(caught.value)
    assert "SECRET_OFFER" not in repr(caught.value)


def test_node_limit_raises_safe_error_without_payload_content() -> None:
    payload = ["SECRET_TITLE 名称", 1, 2]

    with pytest.raises(EvidenceExtractionError) as caught:
        TitleErrorEvidenceExtractor(max_nodes=3).extract(
            payload, method="GET", path="/errors"
        )

    assert "SECRET_TITLE" not in str(caught.value)
    assert "SECRET_TITLE" not in repr(caught.value)


def test_sensitive_subtrees_are_not_traversed_or_leaked() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "Access-Token": {"message": "ULTRA_PRIVATE 名称错误"},
        "authorization": "BEARER_PRIVATE 标题错误",
        "errors": [{"message": "商品名称错误"}],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == ["商品名称错误"]
    assert "ULTRA_PRIVATE" not in repr(result)
    assert "BEARER_PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "sensitive_key",
    [
        "client_secret",
        "password",
        "passwd",
        "id-token",
        "sessionToken",
        "email",
        "phone",
    ],
)
def test_extended_sensitive_key_subtrees_are_not_traversed_or_leaked(
    sensitive_key: str,
) -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {
                sensitive_key: {"message": "PRIVATE 标题 TOKEN"},
                "message": "商品名称错误",
            }
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == ["商品名称错误"]
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "sensitive_key",
    [
        "password_hash",
        "user_password",
        "access_token_info",
        "email_address",
        "phone_number",
    ],
)
def test_tokenized_composite_sensitive_keys_are_not_traversed(
    sensitive_key: str,
) -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {
                sensitive_key: {"message": "PRIVATE 标题 TOKEN"},
                "message": "商品名称错误",
            }
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == ["商品名称错误"]
    assert "PRIVATE" not in repr(result)


@pytest.mark.parametrize(
    "container_key",
    [
        "password_error",
        "cookieErrors",
        "password_issue",
        "cookieIssues",
        "password_violation",
        "cookieViolations",
        "password_mismatch",
        "cookieMismatches",
        "password_validation",
        "passwordValidations",
        "email_errors",
    ],
)
def test_sensitive_named_error_containers_are_not_skipped(container_key: str) -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        container_key: [{"message": "商品名称错误"}],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == ["商品名称错误"]


def test_credential_shaped_identity_and_metadata_scalars_remain_valid() -> None:
    payload = {
        "item_id": "sk-1234567890",
        "offer_id": "offer-1",
        "code": "sk-0987654321",
        "issue": "商品名称错误",
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert len(result) == 1
    assert result[0].item_id == "sk-1234567890"
    assert result[0].error_code == "sk-0987654321"


def test_obvious_credential_values_are_rejected_without_filtering_plain_token_word() -> None:
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {"message": "Bearer abcdef 名称错误"},
            {
                "message": (
                    "商品标题错误 "
                    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature_value"
                )
            },
            {"message": "sk-1234567890 商品名称错误"},
            {"message": "api_key=PRIVATE 商品标题错误"},
            {"message": "商品名称中允许出现 token 普通单词"},
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == [
        "商品名称中允许出现 token 普通单词"
    ]
    assert "abcdef" not in repr(result)
    assert "eyJhbGci" not in repr(result)
    assert "1234567890" not in repr(result)
    assert "PRIVATE" not in repr(result)


def test_jwt_detection_requires_decodable_json_objects_and_alg_header() -> None:
    def encode_json(value: dict[str, str]) -> str:
        encoded = base64.urlsafe_b64encode(
            json.dumps(value, separators=(",", ":")).encode("utf-8")
        )
        return encoded.rstrip(b"=").decode("ascii")

    jwt = ".".join(
        (
            encode_json({"alg": "HS256", "typ": "JWT"}),
            encode_json({"sub": "seller-item"}),
            "signature_value",
        )
    )
    payload = {
        "item_id": "1",
        "offer_id": "offer-1",
        "errors": [
            {"message": f"商品标题错误 {jwt}"},
            {"message": "商品名称版本 1.2.3 不支持"},
            {"message": "商品标题随机标记 abc.def.ghi"},
        ],
    }

    result = TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors")

    assert [candidate.error_text for candidate in result] == [
        "商品名称版本 1.2.3 不支持",
        "商品标题随机标记 abc.def.ghi",
    ]
    assert "seller-item" not in repr(result)


@pytest.mark.parametrize(
    "payload",
    [
        {"item_id": True, "offer_id": "offer-1", "message": "商品名称错误"},
        {"item_id": "1", "offer_id": False, "message": "商品名称错误"},
        {"unknown_item_id": "1", "offer_id": "offer-1", "message": "商品名称错误"},
    ],
)
def test_rejects_bool_or_unknown_identity_aliases(payload: object) -> None:
    assert TitleErrorEvidenceExtractor().extract(payload, method="GET", path="/errors") == ()


@pytest.mark.parametrize(
    ("method", "path"),
    [("", "/errors"), (" \t ", "/errors"), ("GET", ""), ("GET", "\n ")],
)
def test_rejects_blank_method_or_path(method: str, path: str) -> None:
    with pytest.raises(EvidenceExtractionError) as caught:
        TitleErrorEvidenceExtractor().extract({}, method=method, path=path)

    assert repr({"secret": "名称"}) not in repr(caught.value)
