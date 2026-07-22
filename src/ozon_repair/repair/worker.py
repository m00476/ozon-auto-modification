"""Safe, name-only product edits through the Seller browser UI."""

import inspect
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    UnexpectedWriteRequest,
)
from ozon_repair.repair.request_contracts import (
    ContractMismatch,
    patch_title_request,
)
from ozon_repair.submissions.errors import (
    SafePreflightTemporaryError,
    SubmissionContractChanged,
)


class ConcurrentEdit(RuntimeError):
    """The title changed after the task was scanned and must be re-evaluated."""


class InvalidTitle(ValueError):
    """The proposed title violates the edit page's live constraints."""


class PageChanged(RuntimeError):
    """A required semantic edit control is not available on the page."""


class PreclickPageChanged(PageChanged):
    """A required edit control was unavailable before any submit click."""


class SubmissionResult(StrEnum):
    """Submission acknowledgement, deliberately distinct from review success."""

    ACCEPTED = "accepted"
    FAILED_UPDATE_ACK = "failed_update_ack"
    FAILED_DRAFT_ACK = "failed_draft_ack"


CompanyVerifier = Callable[[str], None | Awaitable[None]]
RequestTransportFactory = Callable[..., BrowserRequestTransport]
ProgressCallback = Callable[[dict[str, object]], None | Awaitable[None]]


class RepairWorker:
    """Replace only a verified product name and wait for both UI acknowledgements."""

    def __init__(
        self,
        *,
        page: Any,
        verify_company: CompanyVerifier,
        screenshots: Any | None = None,
        diagnostics: Any | None = None,
        seller_base_url: str = "https://seller.ozon.ru",
        request_transport: BrowserRequestTransport | None = None,
        request_transport_factory: RequestTransportFactory = BrowserRequestTransport,
        on_draft_saved: ProgressCallback | None = None,
        on_submission_started: ProgressCallback | None = None,
    ) -> None:
        self._page = page
        self._verify_company = verify_company
        self._screenshots = screenshots
        self._diagnostics = diagnostics
        self._seller_base_url = seller_base_url.rstrip("/")
        self._request_transport = request_transport
        self._request_transport_factory = request_transport_factory
        self._on_draft_saved = on_draft_saved
        self._on_submission_started = on_submission_started

    async def submit_validated_fixture(self) -> SubmissionResult:
        """Submit the deterministic redacted fixture used by worker tests."""
        return await self.submit(
            item_id="item-1",
            expected_old_name="Original",
            new_name="Новый заголовок",
            company_id="company-1",
        )

    async def submit(
        self,
        *,
        item_id: str,
        expected_old_name: str,
        new_name: str,
        company_id: str,
        offer_id: str | None = None,
    ) -> SubmissionResult:
        transport = self._request_transport
        if transport is None:
            transport = self._request_transport_factory(
                self._page,
                expected_origin=self._seller_base_url,
            )
        await self._verify_target_company(company_id)
        edit_url = (
            f"{self._seller_base_url}/app/products/{item_id}/edit/general-info"
        )
        try:
            await self._page.goto(edit_url, wait_until="domcontentloaded")
        except TimeoutError as error:
            raise SafePreflightTemporaryError(
                "submission preflight temporarily failed"
            ) from error
        name_input = await self._name_input()
        await self._wait_for_expected_name(name_input, expected_old_name)
        await self._validate_static_candidate(name_input, new_name)
        submit_button = await self._submit_button()

        try:
            async with transport.capture_templates(item_id=item_id) as templates:
                async with self._page.expect_response(
                    self._is_update_response
                ) as update_event:
                    async with self._page.expect_response(
                        self._is_draft_response
                    ) as complete_event:
                        await submit_button.click()
            capture_update = await update_event.value
            capture_complete = await complete_event.value
            if not capture_update.ok or not self._contains_item_id(
                await capture_update.json(), item_id
            ):
                raise PageChanged(
                    "local item update acknowledgement is invalid"
                )
            if not capture_complete.ok or await capture_complete.json() != {}:
                raise PageChanged(
                    "local draft completion acknowledgement is invalid"
                )

            draft_request = templates.optional(BrowserRequestTransport.DRAFT_PATH)
            update_request = templates.one(BrowserRequestTransport.UPDATE_PATH)
            complete_request = templates.one(BrowserRequestTransport.COMPLETE_PATH)

            patched_draft_request = None
            draft_paths: tuple[str, ...] = ()
            if draft_request is not None:
                patched_draft = patch_title_request(
                    draft_request.payload,
                    expected=expected_old_name,
                    proposed=new_name,
                )
                patched_draft_request = draft_request.with_payload(
                    patched_draft.payload
                )
                draft_paths = patched_draft.changed_paths

            patched_update = patch_title_request(
                update_request.payload,
                expected=expected_old_name,
                proposed=new_name,
            )
            patched_update_request = update_request.with_payload(
                patched_update.payload
            )
            if not self._contains_item_id(
                patched_update_request.payload, item_id
            ):
                raise PageChanged("captured item update does not match target")

            replay_requests = (
                *((patched_draft_request,) if patched_draft_request else ()),
                patched_update_request,
                complete_request,
            )
            transport.validate_for_replay(
                *replay_requests,
                company_id=company_id,
            )
        except PageChanged:
            raise
        except (ContractMismatch, UnexpectedWriteRequest) as error:
            raise SubmissionContractChanged(
                "captured submission template is invalid",
                evidence=error.evidence,
            ) from error
        except TimeoutError as error:
            raise SafePreflightTemporaryError(
                "submission preflight temporarily failed"
            ) from error
        except Exception as error:
            raise PageChanged(
                "submission template capture failed"
            ) from error

        if patched_draft_request is not None:
            draft_replay = await transport.replay_draft(
                patched_draft_request,
                company_id=company_id,
            )
            await self._notify(
                self._on_draft_saved,
                {
                    "endpoint": BrowserRequestTransport.DRAFT_PATH,
                    "status": draft_replay.status,
                    "item_id": item_id,
                    "company_id": company_id,
                    "changed_paths": list(draft_paths),
                },
            )

        await self._notify(
            self._on_submission_started,
            {
                "endpoint": BrowserRequestTransport.UPDATE_PATH,
                "complete_endpoint": BrowserRequestTransport.COMPLETE_PATH,
                "item_id": item_id,
                "company_id": company_id,
                "changed_paths": list(patched_update.changed_paths),
            },
        )
        await transport.replay_final(
            patched_update_request,
            complete_request,
            item_id=item_id,
            company_id=company_id,
        )
        return SubmissionResult.ACCEPTED

    async def _verify_target_company(self, company_id: str) -> None:
        result = self._verify_company(company_id)
        if inspect.isawaitable(result):
            await result

    @staticmethod
    async def _notify(
        callback: ProgressCallback | None,
        evidence: dict[str, object],
    ) -> None:
        if callback is None:
            return
        result = callback(evidence)
        if inspect.isawaitable(result):
            await result

    async def _name_input(self) -> Any:
        try:
            locator = self._page.get_by_label("名称", exact=True)
            await locator.wait_for(state="visible")
            return locator
        except Exception as error:
            await self._capture_page_diagnostic("name_input_missing")
            raise PreclickPageChanged("product name input is unavailable") from error

    async def _submit_button(self) -> Any:
        try:
            locator = self._page.get_by_role(
                "button", name=re.compile("发送进行审核")
            )
            await locator.wait_for(state="visible")
            return locator
        except Exception as error:
            await self._capture_page_diagnostic("submit_action_missing")
            raise PreclickPageChanged(
                "review submission action is unavailable"
            ) from error

    async def _validate_static_candidate(self, name_input: Any, new_name: str) -> None:
        maxlength = await name_input.get_attribute("maxlength")
        if not new_name.strip():
            raise InvalidTitle("title is empty")
        if maxlength is not None and len(new_name) > int(maxlength):
            raise InvalidTitle("title exceeds page maxlength")

    async def _wait_for_expected_name(
        self, name_input: Any, expected_name: str
    ) -> str:
        stable_matches = 0
        for _ in range(100):
            if await name_input.input_value() == expected_name:
                stable_matches += 1
                if stable_matches == 5:
                    return expected_name
            else:
                stable_matches = 0
            await self._page.wait_for_timeout(100)
        raise ConcurrentEdit("product name changed before browser submission")

    async def _capture_page_diagnostic(self, reason: str) -> None:
        if self._screenshots is not None:
            await self._screenshots.capture(self._page, reason)
        if self._diagnostics is not None:
            await self._diagnostics.record(self._page, reason)

    @staticmethod
    def _is_update_response(response: Any) -> bool:
        return "/api/v1/item/update" in response.url

    @staticmethod
    def _is_draft_response(response: Any) -> bool:
        return "/api/draft_storage/complete" in response.url

    @classmethod
    def _contains_item_id(cls, payload: object, item_id: str) -> bool:
        if isinstance(payload, dict):
            return payload.get("item_id") == item_id or any(
                cls._contains_item_id(value, item_id) for value in payload.values()
            )
        if isinstance(payload, list):
            return any(cls._contains_item_id(value, item_id) for value in payload)
        return False
