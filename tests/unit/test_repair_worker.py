import json

import pytest

from ozon_repair.repair.worker import (
    ConcurrentEdit,
    DraftSaveFailed,
    InvalidTitle,
    PageChanged,
    RepairWorker,
    SubmissionResult,
)


@pytest.mark.asyncio
async def test_worker_refuses_changed_title(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.current_name = "Employee changed this"

    with pytest.raises(ConcurrentEdit):
        await RepairWorker(**worker_deps).submit(
            item_id="item-1",
            expected_old_name="Original",
            new_name="Новый заголовок",
            company_id="company-1",
        )

    assert worker_deps.verified_company_ids == ["company-1"]
    assert worker_deps.page.name_fills == []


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
async def test_worker_requires_item_id_in_update_response(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.update_response = [{"item_id": "different-item"}]

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.FAILED_UPDATE_ACK
    assert worker_deps.page.waiters_ready_before_click is True
    assert worker_deps.page.untouched_fields == {
        "price": "100",
        "dimensions": "10x20x30",
        "images": "image-1,image-2",
        "attributes": "colour=blue",
    }


@pytest.mark.asyncio
async def test_worker_replaces_controlled_title_with_keyboard(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.current_name == "Новый заголовок"
    assert worker_deps.page.name_clicks == 1
    assert worker_deps.page.name_key_presses == ["Control+A", "Backspace", "Tab"]


@pytest.mark.asyncio
async def test_worker_replays_verified_requests_after_blocked_ui_templates(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.replayed_paths == [
        "/api/draft_storage/update",
        "/api/v1/item/update",
        "/api/draft_storage/complete",
    ]
    assert worker_deps.page.ui_remote_write_calls == []


@pytest.mark.asyncio
async def test_worker_checkpoints_draft_before_final_submission(worker_deps) -> None:  # type: ignore[no-untyped-def]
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
    assert events[0][1]["endpoint"] == "/api/draft_storage/update"
    assert events[1][1]["item_id"] == "item-1"


@pytest.mark.asyncio
async def test_worker_stabilizes_keyboard_value_before_blur(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.event_order.index("candidate_read") < (
        worker_deps.page.event_order.index("draft_ack")
    )


@pytest.mark.asyncio
async def test_worker_uses_controlled_input_fallback_after_keyboard_rewrite(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.rewrite_after_blur_once = "Original"
    worker_deps.page.draft_update_request_payload = {"name": "Original"}

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.controlled_set_values == ["Новый заголовок"]
    assert "element.blur()" not in worker_deps.page.controlled_evaluation_expressions[0]
    assert worker_deps.page.current_name == "Новый заголовок"
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_updates_imask_component_before_native_fallback(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.rewrite_after_blur_once = "Original"
    worker_deps.page.masked_input_available = True
    worker_deps.page.draft_update_request_payload = {"name": "Original"}

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.masked_set_values == ["Новый заголовок"]
    assert "component._onAccept()" in (
        worker_deps.page.masked_evaluation_expressions[0]
    )
    assert worker_deps.page.controlled_set_values == []
    assert worker_deps.page.current_name == "Новый заголовок"
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_stops_when_controlled_input_fallback_is_rewritten(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.rewrite_after_blur_once = "Original"
    worker_deps.page.controlled_input_fallback_succeeds = False
    worker_deps.page.draft_update_request_payload = {"name": "Original"}

    with pytest.raises(InvalidTitle, match="exact candidate"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.controlled_set_values == ["Новый заголовок"]
    assert worker_deps.page.current_name == "Original"
    assert worker_deps.page.submit_clicks == 0


@pytest.mark.asyncio
async def test_worker_waits_for_draft_save_before_submit(worker_deps) -> None:  # type: ignore[no-untyped-def]
    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    major_events = [
        event
        for event in worker_deps.page.event_order
        if event != "candidate_read"
    ]
    assert major_events == [
        "draft_listener",
        "title_input",
        "draft_ack",
        "final_listeners",
        "submit",
    ]


@pytest.mark.asyncio
async def test_worker_ignores_redirect_before_successful_draft_save(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.draft_update_redirect_status = 307

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_ignores_unrelated_draft_response(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.draft_update_prior_request_payloads = [{"name": "Original"}]
    worker_deps.page.draft_update_request_payload = {
        "draft": {"fields": [{"name": "Новый заголовок"}]}
    }

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_matches_candidate_inside_serialized_draft_values(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.draft_update_request_payload = {
        "data": {
            "values": json.dumps(
                {"name": "Новый заголовок"}, ensure_ascii=False
            )
        }
    }

    result = await RepairWorker(**worker_deps).submit_validated_fixture()

    assert result is SubmissionResult.ACCEPTED
    assert worker_deps.page.submit_clicks == 1


@pytest.mark.asyncio
async def test_worker_requires_candidate_in_draft_request(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.draft_update_request_payload = {
        "draft": {
            "fields": [
                {
                    "name": "Original",
                    "wrapped": "before Новый заголовок after",
                    "secret": "do-not-record-this",
                }
            ]
        }
    }

    with pytest.raises(DraftSaveFailed) as caught:
        await RepairWorker(**worker_deps).submit_validated_fixture()

    message = str(caught.value)
    assert "candidate draft update was not observed" in message
    assert "observed_drafts=" in message
    assert "draft.fields[].name:str(len=8,exact=0,contains=0)" in message
    assert "draft.fields[].wrapped:str(len=28,exact=0,contains=1)" in message
    assert "draft.fields[].secret:str(len=18,exact=0,contains=0)" in message
    assert "Original" not in message
    assert "do-not-record-this" not in message
    assert "Новый заголовок" not in message
    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_refuses_failed_draft_save(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.draft_update_ok = False
    worker_deps.page.draft_update_status = 400
    worker_deps.page.draft_update_redirect_status = 307
    worker_deps.page.draft_update_payload = {
        "code": "invalid_title",
        "message": "title violates category rule",
        "secret": "do-not-leak",
    }

    with pytest.raises(DraftSaveFailed) as caught:
        await RepairWorker(**worker_deps).submit_validated_fixture()

    message = str(caught.value)
    assert message == (
        "Ozon draft update was not accepted "
        "(status=400; code=invalid_title; message=title violates category rule)"
    )
    assert "do-not-leak" not in message
    assert worker_deps.page.submit_clicks == 0


@pytest.mark.asyncio
async def test_worker_refuses_title_rewritten_after_draft_save(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.rewrite_after_draft_ack_once = "Old title suffix"

    with pytest.raises(InvalidTitle, match="after Ozon draft save"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_refuses_value_rewritten_by_both_input_methods(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.rewrite_after_blur_once = "Old title suffix"
    worker_deps.page.controlled_input_fallback_succeeds = False

    with pytest.raises(InvalidTitle, match="exact candidate"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.current_name == "Original"


@pytest.mark.asyncio
async def test_worker_rejects_title_that_exceeds_live_maxlength(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.maxlength = "5"

    with pytest.raises(InvalidTitle):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.name_fills == []


@pytest.mark.asyncio
async def test_worker_checks_validity_after_filling_and_restores_old_title(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.invalid_values.add("Новый заголовок")

    with pytest.raises(InvalidTitle, match="live edit page"):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.page.submit_clicks == 0
    assert worker_deps.page.current_name == "Original"
    assert worker_deps.page.name_fills == ["Новый заголовок", "Original"]


@pytest.mark.asyncio
async def test_missing_name_field_captures_screenshot_and_dom(worker_deps) -> None:  # type: ignore[no-untyped-def]
    worker_deps.page.missing_name = True

    with pytest.raises(PageChanged):
        await RepairWorker(**worker_deps).submit_validated_fixture()

    assert worker_deps.screenshots.captures == ["name_input_missing"]
    assert worker_deps.diagnostics.entries == [
        ("name_input_missing", "<main>diagnostic-only</main>")
    ]
