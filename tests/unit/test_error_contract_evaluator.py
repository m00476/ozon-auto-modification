from dataclasses import FrozenInstanceError, replace

import pytest

from ozon_repair.error_contract.evaluator import (
    contains_title_keyword,
    evaluate_contract,
    normalize_error_text,
    template_json_path,
    template_response_path,
)
from ozon_repair.error_contract.models import (
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
    PageErrorEvidence,
    ResponseCandidate,
)


def make_sample(
    sample_order: int,
    *,
    interface_error_text: str = "商品名称包含禁止内容",
    page_error_text: str | None = "商品名称包含禁止内容",
    response_path: str | None = None,
    response_field_path: str | None = None,
    comparison_result: ComparisonResult = ComparisonResult.MATCHED,
) -> DiscoverySample:
    return DiscoverySample(
        sample_order=sample_order,
        item_id=str(1_000_000 + sample_order),
        offer_id=f"offer-{sample_order}",
        response_method="post",
        response_path=response_path or f"/api/v2/products/{1_000_000 + sample_order}/errors",
        response_field_path=response_field_path
        or f"result.items[{sample_order - 1}].errors[0].message",
        interface_error_text=interface_error_text,
        page_error_text=page_error_text,
        comparison_result=comparison_result,
        error_code="TITLE_INVALID",
        attribute_id="4180",
        error_field="name",
    )


def test_public_evidence_models_are_immutable() -> None:
    candidate = ResponseCandidate(
        item_id="1",
        offer_id="offer-1",
        error_text="名称错误",
        response_method="POST",
        response_path="/api/items/1",
        response_field_path="items[0].message",
    )
    page = PageErrorEvidence(item_id="1", offer_id="offer-1", visible_error_texts=("名称错误",))
    evaluation = ContractEvaluation(
        state="insufficient_samples",
        valid_sample_count=0,
        matched_count=0,
        mismatch_count=0,
        missing_count=0,
    )

    with pytest.raises(FrozenInstanceError):
        candidate.item_id = "2"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        page.offer_id = "offer-2"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        evaluation.state = "rejected"  # type: ignore[misc]


def test_normalization_keywords_and_path_templates() -> None:
    assert normalize_error_text("  商品\u3000名称\n 包含ＡＢＣ  ") == "商品 名称 包含ABC"
    assert contains_title_keyword("  商品\u3000标题  异常 ") is True
    assert contains_title_keyword("商品名异常") is False
    assert template_response_path("/api/items/123/errors/sku-456/789?ignored=yes") == (
        "/api/items/{id}/errors/sku-456/{id}"
    )
    assert template_json_path("result.items[12].errors[0].message") == (
        "result.items[*].errors[*].message"
    )


def test_json_path_template_preserves_indexes_inside_quoted_properties() -> None:
    assert template_json_path("$['items[0]'].errors[12].message") == (
        "$['items[0]'].errors[*].message"
    )
    assert template_json_path('$["quoted\\"[0]"][3].message') == (
        '$["quoted\\"[0]"][*].message'
    )


def test_json_path_template_preserves_unterminated_quoted_input() -> None:
    malformed = "$['items[0].errors[12]"

    assert template_json_path(malformed) == malformed


def test_exactly_thirty_matching_title_samples_validate() -> None:
    result = evaluate_contract([make_sample(order) for order in range(1, 31)], 30)

    assert result.state == "validated"
    assert result.valid_sample_count == 30
    assert result.matched_count == 30
    assert result.mismatch_count == 0
    assert result.missing_count == 0
    assert result.method == "POST"
    assert result.path == "/api/v2/products/{id}/errors"
    assert result.field_path == "result.items[*].errors[*].message"
    assert result.fingerprint_sha256 is not None
    assert len(result.fingerprint_sha256) == 64


def test_twenty_nine_clean_samples_are_insufficient() -> None:
    result = evaluate_contract([make_sample(order) for order in range(1, 30)], 30)

    assert result.state == "insufficient_samples"
    assert result.valid_sample_count == 29
    assert result.matched_count == 29
    assert result.fingerprint_sha256 is None


def test_requested_sample_count_other_than_thirty_is_rejected() -> None:
    result = evaluate_contract([make_sample(order) for order in range(1, 30)], 29)

    assert result.state == "rejected"


def test_thirtieth_text_mismatch_rejects_even_when_enum_claims_matched() -> None:
    samples = [make_sample(order) for order in range(1, 30)]
    samples.append(
        make_sample(
            30,
            page_error_text="商品标题与接口文字不同",
            comparison_result=ComparisonResult.MATCHED,
        )
    )

    result = evaluate_contract(samples, 30)

    assert result.state == "rejected"
    assert result.valid_sample_count == 30
    assert result.matched_count == 29
    assert result.mismatch_count == 1
    assert result.missing_count == 0


def test_missing_page_or_response_text_is_recomputed_and_rejected() -> None:
    samples = [make_sample(order) for order in range(1, 29)]
    samples.extend(
        (
            make_sample(29, page_error_text=None),
            make_sample(30, interface_error_text="", page_error_text="商品名称异常"),
        )
    )

    result = evaluate_contract(samples, 30)

    assert result.state == "rejected"
    assert result.valid_sample_count == 28
    assert result.missing_count == 2
    assert result.matched_count == 28


def test_array_indexes_do_not_cause_contract_drift() -> None:
    samples = [
        make_sample(order, response_field_path=f"payload.items[{order + 40}].message")
        for order in range(1, 31)
    ]

    result = evaluate_contract(samples, 30)

    assert result.state == "validated"
    assert result.field_path == "payload.items[*].message"


def test_field_name_change_causes_contract_drift_and_rejection() -> None:
    samples = [make_sample(order) for order in range(1, 31)]
    samples[-1] = replace(samples[-1], response_field_path="result.items[29].errors[0].text")

    result = evaluate_contract(samples, 30)

    assert result.state == "rejected"
    assert result.fingerprint_sha256 is None


def test_keyword_must_come_from_complete_error_text() -> None:
    samples = [
        replace(
            make_sample(
                order,
                interface_error_text="内容不符合要求",
                page_error_text="内容不符合要求",
            ),
            error_field="商品名称",
        )
        for order in range(1, 31)
    ]

    assert evaluate_contract(samples, 30).state == "rejected"


def test_fingerprint_is_independent_of_input_order() -> None:
    samples = [make_sample(order) for order in range(1, 31)]

    forward = evaluate_contract(samples, 30)
    reverse = evaluate_contract(list(reversed(samples)), 30)

    assert forward.state == reverse.state == "validated"
    assert forward.fingerprint_sha256 == reverse.fingerprint_sha256


def test_fingerprint_ignores_sample_order_after_evidence_is_renumbered() -> None:
    samples = [make_sample(order) for order in range(1, 31)]
    reversed_and_renumbered = [
        replace(sample, sample_order=new_order)
        for new_order, sample in enumerate(reversed(samples), start=1)
    ]

    forward = evaluate_contract(samples, 30)
    renumbered = evaluate_contract(reversed_and_renumbered, 30)

    assert forward.state == renumbered.state == "validated"
    assert forward.fingerprint_sha256 == renumbered.fingerprint_sha256


def test_no_collected_samples_are_insufficient_without_inventing_a_contract() -> None:
    result = evaluate_contract([], 30)

    assert result.state == "insufficient_samples"
    assert result.valid_sample_count == 0
    assert result.method is result.path is result.field_path is None


def test_same_item_with_distinct_normalized_errors_can_validate() -> None:
    samples = [
        replace(
            make_sample(order),
            item_id="shared-item",
            offer_id="shared-offer",
            interface_error_text=f"商品名称错误 {order}",
            page_error_text=f"商品名称错误 {order}",
        )
        for order in range(1, 31)
    ]

    assert evaluate_contract(samples, 30).state == "validated"


def test_same_item_and_same_normalized_error_is_duplicate() -> None:
    samples = [make_sample(order) for order in range(1, 31)]
    samples[-1] = replace(
        samples[-1],
        item_id=samples[0].item_id,
        interface_error_text="  商品名称包含禁止内容\n",
        page_error_text="商品名称包含禁止内容",
    )

    assert evaluate_contract(samples, 30).state == "rejected"


@pytest.mark.parametrize(
    "field_name",
    ["item_id", "offer_id", "response_method", "response_path", "response_field_path"],
)
def test_blank_required_identity_or_contract_field_rejects(field_name: str) -> None:
    samples = [make_sample(order) for order in range(1, 31)]
    samples[-1] = replace(samples[-1], **{field_name: " \t\n "})

    assert evaluate_contract(samples, 30).state == "rejected"


def test_contract_fields_are_stripped_before_templating() -> None:
    samples = [
        replace(
            make_sample(order),
            response_method=" post ",
            response_path=f" /api/v2/products/{1_000_000 + order}/errors ",
            response_field_path=f" result.items[{order - 1}].errors[0].message ",
        )
        for order in range(1, 31)
    ]

    result = evaluate_contract(samples, 30)

    assert result.state == "validated"
    assert result.method == "POST"
    assert result.path == "/api/v2/products/{id}/errors"
    assert result.field_path == "result.items[*].errors[*].message"


@pytest.mark.parametrize(
    "samples, requested_samples",
    [
        ([make_sample(order) for order in range(1, 31)] + [make_sample(30)], 30),
        ([make_sample(order) for order in range(1, 31)], 29),
        ([make_sample(order) for order in range(1, 32)], 31),
        ([make_sample(1), make_sample(1)], 30),
    ],
)
def test_duplicate_excess_or_noncompliant_sample_counts_fail_closed(
    samples: list[DiscoverySample], requested_samples: int
) -> None:
    assert evaluate_contract(samples, requested_samples).state == "rejected"
