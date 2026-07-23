import copy

import pytest

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    UnexpectedWriteRequest,
)
from ozon_repair.repair.worker import (
    ConcurrentEdit,
    InvalidTitle,
    PageChanged,
    PreclickPageChanged,
    RepairWorker,
    SubmissionResult,
)
from ozon_repair.submissions.errors import (
    SafePreflightTemporaryError,
    SubmissionContractChanged,
)

CANDIDATE = "Новый заголовок"


@pytest.mark.asyncio
async def test_worker_refuses_changed_title(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.current_name = "Employee changed this"

    with pytest.raises(ConcurrentEdit):
        await RepairWorker(**worker_deps).submit(
            item_id="item-1",
            expected_old_name="Original",
            new_name=CANDIDATE,
            company_id="company-1",
        )

    assert worker_deps.verified_company_ids == ["company-1"]
    assert worker_deps.page.name_fills == []
    assert worker_deps.page.submit_clicks == 0


@pytest.mark.asyncio
async def test_worker_waits_for_expected_title_to_stabilize(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.name_read_values = [
        "",
        "Loading title",
        "Original",
        "Original",
        "Original",
        "Original",
        "Original",
    ]

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_rejects_title_that_exceeds_live_maxlength(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.maxlength = "5"

    with pytest.raises(InvalidTitle):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.name_fills == []


@pytest.mark.asyncio
async def test_missing_name_field_captures_screenshot_and_dom(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.missing_name = True

    with pytest.raises(PreclickPageChanged):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.screenshots.captures == ["name_input_missing"]
    assert worker_deps.diagnostics.entries == [
        ("name_input_missing", "<main>diagnostic-only</main>")
    ]


@pytest.mark.asyncio
async def test_worker_clicks_submit_without_editing_or_tabbing(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1
    assert worker_deps.page.name_clicks == 0
    assert worker_deps.page.name_fills == []
    assert worker_deps.page.name_key_presses == []
    assert worker_deps.page.current_name == CANDIDATE


@pytest.mark.asyncio
async def test_worker_uses_injected_transport_without_post_replay_refresh(
    worker_deps,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    transport = worker_deps["request_transport_factory"](
        worker_deps.page,
        expected_origin="https://seller.ozon.ru",
    )
    monkeypatch.setattr(type(transport), "__bool__", lambda self: False, raising=False)

    result = await RepairWorker(
        page=worker_deps.page,
        verify_company=worker_deps.verify_company,
        request_transport=transport,
        request_transport_factory=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("explicit transport must be reused")
        ),
    ).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.visited_paths == [
        "https://seller.ozon.ru/app/products/item-1/edit/general-info"
    ]


@pytest.mark.asyncio
async def test_worker_patches_only_one_name_after_all_templates_validate(worker_deps) -> None:  # type: ignore[no-untyped-def]
    original_update = copy.deepcopy(worker_deps.page.update_request_payload)
    original_untouched = copy.deepcopy(worker_deps.page.untouched_fields)

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    expected_update = {**original_update, "name": CANDIDATE}
    assert worker_deps.page.replayed_payloads == [
        {"name": CANDIDATE},
        expected_update,
        {"guid": "draft-1"},
    ]
    assert worker_deps.page.update_request_payload == original_update
    for field in ("price", "dimensions", "images", "attributes"):
        assert worker_deps.page.replayed_payloads[1][field] == original_untouched[field]
    assert worker_deps.page.transport_events == [
        f"validate:{BrowserRequestTransport.DRAFT_PATH}",
        f"validate:{BrowserRequestTransport.UPDATE_PATH}",
        f"validate:{BrowserRequestTransport.COMPLETE_PATH}",
        f"replay:{BrowserRequestTransport.DRAFT_PATH}",
        f"replay:{BrowserRequestTransport.UPDATE_PATH}",
        f"replay:{BrowserRequestTransport.COMPLETE_PATH}",
    ]


@pytest.mark.asyncio
async def test_worker_replays_optional_draft_before_submission(worker_deps) -> None:  # type: ignore[no-untyped-def]
    events: list[tuple[str, dict[str, object]]] = []

    result = await RepairWorker(
        **worker_deps,
        on_draft_saved=lambda evidence: events.append(("draft", evidence)),
        on_submission_started=lambda evidence: events.append(
            ("submission", evidence)
        ),
    ).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert [event[0] for event in events] == ["draft", "submission"]
    assert events[0][1] == {
        "endpoint": BrowserRequestTransport.DRAFT_PATH,
        "status": 200,
        "item_id": "item-1",
        "company_id": "company-1",
        "changed_paths": ["name"],
    }
    assert events[1][1] == {
        "endpoint": BrowserRequestTransport.UPDATE_PATH,
        "complete_endpoint": BrowserRequestTransport.COMPLETE_PATH,
        "item_id": "item-1",
        "company_id": "company-1",
        "changed_paths": ["name"],
    }
    assert worker_deps.page.replayed_paths == [
        BrowserRequestTransport.DRAFT_PATH,
        BrowserRequestTransport.UPDATE_PATH,
        BrowserRequestTransport.COMPLETE_PATH,
    ]


@pytest.mark.asyncio
async def test_worker_submits_without_fabricating_draft_checkpoint(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.emit_draft_on_submit = False
    events: list[str] = []

    result = await RepairWorker(
        **worker_deps,
        on_draft_saved=lambda evidence: events.append("draft"),
        on_submission_started=lambda evidence: events.append("submission"),
    ).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert events == ["submission"]
    assert worker_deps.page.replayed_paths == [
        BrowserRequestTransport.UPDATE_PATH,
        BrowserRequestTransport.COMPLETE_PATH,
    ]


@pytest.mark.asyncio
async def test_worker_rejects_template_with_wrong_original_before_replay(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_request_payload["name"] = "Different original"

    with pytest.raises(
        SubmissionContractChanged, match="captured submission template is invalid"
    ) as caught:
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert caught.value.evidence["reason_code"] == "title_structure_mismatch"
    assert caught.value.evidence["expected_count"] == 1
    assert caught.value.evidence["observed_count"] == 0
    assert "Different original" not in str(caught.value.evidence)
    assert worker_deps.page.replayed_paths == []
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_rejects_invalid_local_update_ack_before_replay(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_response = [{"item_id": "different-item"}]

    with pytest.raises(PageChanged, match="local item update acknowledgement is invalid"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.waiters_ready_before_click is True
    assert worker_deps.page.replayed_paths == []
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_classifies_missing_capture_response_as_retry_safe(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.emit_update_on_submit = False

    with pytest.raises(SafePreflightTemporaryError, match="preflight"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 1
    assert worker_deps.page.replayed_paths == []
    assert worker_deps.page.replayed_payloads == []
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_never_replays_or_checkpoints_after_tail_write(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.capture_exit_error = UnexpectedWriteRequest(
        "unapproved seller write request: POST https://seller.test/api/unknown/tail",
        reason_code="unexpected_write",
        evidence={"method": "POST", "path": "/api/unknown/tail"},
    )
    checkpoints: list[str] = []

    with pytest.raises(
        SubmissionContractChanged, match="template is invalid"
    ) as caught:
        await RepairWorker(
            **worker_deps,
            on_draft_saved=lambda evidence: checkpoints.append("draft"),
            on_submission_started=lambda evidence: checkpoints.append("submission"),
        ).submit_validated_fixture()

    assert caught.value.evidence == {
        "reason_code": "unexpected_write",
        "method": "POST",
        "path": "/api/unknown/tail",
    }
    assert checkpoints == []
    assert worker_deps.page.replayed_paths == []
    assert worker_deps.page.replayed_payloads == []
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_template_contract_mismatch_raises_fatal_error(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_request_payload["duplicate"] = {"name": "Original"}

    with pytest.raises(SubmissionContractChanged) as caught:
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert caught.value.evidence["reason_code"] == "title_structure_mismatch"
    assert caught.value.evidence["expected_count"] == 1
    assert caught.value.evidence["observed_count"] == 2
    assert worker_deps.page.replayed_paths == []


@pytest.mark.asyncio
async def test_navigation_timeout_before_replay_is_retry_safe(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.goto_error = TimeoutError("temporary navigation failure")

    with pytest.raises(SafePreflightTemporaryError, match="preflight"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.replayed_paths == []
