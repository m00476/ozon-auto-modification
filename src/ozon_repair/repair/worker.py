"""Safe, name-only product edits through the Seller browser UI."""

import inspect
import json
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from ozon_repair.repair.browser_requests import (
    BrowserRequestTransport,
    ResponseContractMismatch,
    UnexpectedWriteRequest,
)
from ozon_repair.repair.request_contracts import (
    ContractMismatch,
    validate_title_request,
)


class ConcurrentEdit(RuntimeError):
    """The title changed after the task was scanned and must be re-evaluated."""


class InvalidTitle(ValueError):
    """The proposed title violates the edit page's live constraints."""


class PageChanged(RuntimeError):
    """A required semantic edit control is not available on the page."""


class DraftSaveFailed(PageChanged):
    """Ozon did not persist the edited draft before final submission."""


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
        request_transport_factory: RequestTransportFactory = BrowserRequestTransport,
        on_draft_saved: ProgressCallback | None = None,
        on_submission_started: ProgressCallback | None = None,
    ) -> None:
        self._page = page
        self._verify_company = verify_company
        self._screenshots = screenshots
        self._diagnostics = diagnostics
        self._seller_base_url = seller_base_url.rstrip("/")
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
    ) -> SubmissionResult:
        transport = self._request_transport_factory(
            self._page,
            expected_origin=self._seller_base_url,
        )
        await self._verify_target_company(company_id)
        await self._page.goto(
            f"{self._seller_base_url}/app/products/{item_id}/edit/general-info",
            wait_until="domcontentloaded",
        )
        name_input = await self._name_input()
        current_name = await self._wait_for_expected_name(
            name_input, expected_old_name
        )

        await self._validate_static_candidate(name_input, new_name)
        draft_observations: list[str] = []
        collect_draft_observations = False

        def matches_candidate_draft(response: Any) -> bool:
            if (
                collect_draft_observations
                and self._is_draft_update_response(response)
                and len(draft_observations) < 4
            ):
                draft_observations.append(
                    self._draft_request_observation(response, new_name)
                )
            return self._is_candidate_draft_response(response, new_name)

        try:
            async with transport.capture_templates(item_id=item_id) as draft_templates:
                async with self._page.expect_response(
                    matches_candidate_draft,
                    timeout=45_000,
                ) as draft_event:
                    collect_draft_observations = True
                    if not await self._replace_name(name_input, new_name):
                        masked = await self._replace_masked_name(
                            name_input, new_name
                        )
                        if not masked and not await self._replace_controlled_name(
                            name_input, new_name
                        ):
                            await self._replace_name(name_input, current_name)
                            raise InvalidTitle(
                                "title input did not retain the exact candidate"
                            )
                    if not await name_input.evaluate(
                        "(element) => element.validity.valid"
                    ):
                        await self._replace_name(name_input, current_name)
                        raise InvalidTitle("title is invalid on the live edit page")
                draft_response = await draft_event.value
        except InvalidTitle:
            raise
        except Exception as error:
            try:
                restored = await self._replace_name(name_input, current_name)
            except Exception:
                restored = False
            suffix = "" if restored else "; original title could not be restored"
            observed = (
                f"; observed_drafts=[{' | '.join(draft_observations)}]"
                if draft_observations
                else "; observed_drafts=[]"
            )
            raise DraftSaveFailed(
                f"candidate draft update was not observed{observed}{suffix}"
            ) from error
        if not draft_response.ok:
            await self._replace_name(name_input, current_name)
            raise DraftSaveFailed(await self._draft_failure_message(draft_response))
        if await name_input.input_value() != new_name:
            await self._replace_name(name_input, current_name)
            raise InvalidTitle("title changed after Ozon draft save")
        try:
            draft_request = draft_templates.one(BrowserRequestTransport.DRAFT_PATH)
            draft_paths = validate_title_request(
                draft_request.payload, expected=new_name
            )
            draft_replay = await transport.replay_draft(
                draft_request, company_id=company_id
            )
        except (ContractMismatch, UnexpectedWriteRequest, ResponseContractMismatch) as error:
            raise DraftSaveFailed("verified draft replay failed") from error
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

        await self._page.goto(
            f"{self._seller_base_url}/app/products/{item_id}/edit/general-info",
            wait_until="domcontentloaded",
        )
        name_input = await self._name_input()
        await self._wait_for_expected_name(name_input, new_name)
        submit_button = await self._submit_button()

        async with transport.capture_templates(item_id=item_id) as final_templates:
            async with self._page.expect_response(
                self._is_update_response
            ) as update_event:
                async with self._page.expect_response(
                    self._is_draft_response
                ) as draft_event:
                    await submit_button.click()
        update_response = await update_event.value
        draft_response = await draft_event.value

        if not update_response.ok or not self._contains_item_id(
            await update_response.json(), item_id
        ):
            return SubmissionResult.FAILED_UPDATE_ACK
        if not draft_response.ok or await draft_response.json() != {}:
            return SubmissionResult.FAILED_DRAFT_ACK
        update_request = final_templates.one(BrowserRequestTransport.UPDATE_PATH)
        complete_request = final_templates.one(BrowserRequestTransport.COMPLETE_PATH)
        update_paths = validate_title_request(
            update_request.payload, expected=new_name
        )
        if not self._contains_item_id(update_request.payload, item_id):
            raise PageChanged("captured item update does not match target")
        await self._notify(
            self._on_submission_started,
            {
                "endpoint": BrowserRequestTransport.UPDATE_PATH,
                "complete_endpoint": BrowserRequestTransport.COMPLETE_PATH,
                "item_id": item_id,
                "company_id": company_id,
                "changed_paths": list(update_paths),
            },
        )
        await transport.replay_final(
            update_request,
            complete_request,
            item_id=item_id,
            company_id=company_id,
        )
        await self._page.goto(
            f"{self._seller_base_url}/app/products/{item_id}/edit/general-info",
            wait_until="domcontentloaded",
        )
        name_input = await self._name_input()
        await self._wait_for_expected_name(name_input, new_name)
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
            raise PageChanged("product name input is unavailable") from error

    async def _submit_button(self) -> Any:
        try:
            locator = self._page.get_by_role(
                "button", name=re.compile("发送进行审核")
            )
            await locator.wait_for(state="visible")
            return locator
        except Exception as error:
            await self._capture_page_diagnostic("submit_action_missing")
            raise PageChanged("review submission action is unavailable") from error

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

    async def _replace_name(self, name_input: Any, value: str) -> bool:
        await name_input.click()
        await name_input.press("Control+A")
        await name_input.press("Backspace")
        await name_input.press_sequentially(value, delay=1)
        if not await self._input_value_is_stable(name_input, value):
            return False
        await name_input.press("Tab")

        return await self._input_value_is_stable(name_input, value)

    async def _replace_controlled_name(
        self, name_input: Any, value: str
    ) -> bool:
        await name_input.evaluate(
            """(element, value) => {
                const descriptor = Object.getOwnPropertyDescriptor(
                    HTMLInputElement.prototype, 'value'
                );
                if (!descriptor || !descriptor.set) {
                    throw new Error('native input value setter is unavailable');
                }
                element.focus();
                descriptor.set.call(element, value);
                element.dispatchEvent(new Event('input', { bubbles: true }));
                element.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            value,
        )
        if not await self._input_value_is_stable(name_input, value):
            return False
        await name_input.press("Tab")
        return await self._input_value_is_stable(name_input, value)

    async def _replace_masked_name(
        self, name_input: Any, value: str
    ) -> bool:
        updated = await name_input.evaluate(
            """(element, value) => {
                const component = element.__vue__;
                const mask = component && component.maskRef;
                if (
                    !mask
                    || typeof mask.value !== 'string'
                    || typeof component._onAccept !== 'function'
                ) {
                    return false;
                }
                element.focus();
                mask.value = value;
                component._onAccept();
                return mask.value === value && element.value === value;
            }""",
            value,
        )
        if updated is not True:
            return False
        if not await self._input_value_is_stable(name_input, value):
            return False
        await name_input.press("Tab")
        return await self._input_value_is_stable(name_input, value)

    async def _input_value_is_stable(
        self, name_input: Any, value: str
    ) -> bool:
        stable_matches = 0
        for _ in range(20):
            if await name_input.input_value() == value:
                stable_matches += 1
                if stable_matches == 5:
                    return True
            else:
                stable_matches = 0
            await self._page.wait_for_timeout(100)
        return False

    async def _capture_page_diagnostic(self, reason: str) -> None:
        if self._screenshots is not None:
            await self._screenshots.capture(self._page, reason)
        if self._diagnostics is not None:
            await self._diagnostics.record(self._page, reason)

    @classmethod
    async def _draft_failure_message(cls, response: Any) -> str:
        details = [f"status={getattr(response, 'status', 'unknown')}"]
        try:
            payload = await response.json()
        except Exception:
            payload = None
        details.extend(cls._safe_error_fields(payload))
        return f"Ozon draft update was not accepted ({'; '.join(details)})"

    @classmethod
    def _safe_error_fields(cls, payload: object) -> list[str]:
        allowed = {"code", "message", "error", "reason"}
        results: list[str] = []

        def visit(value: object) -> None:
            if len(results) >= 4:
                return
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(item, (dict, list)):
                        visit(item)
                    elif str(key).lower() in allowed and item is not None:
                        cleaned = re.sub(r"\s+", " ", str(item)).strip()[:240]
                        if cleaned:
                            results.append(f"{str(key).lower()}={cleaned}")
            elif isinstance(value, list):
                for item in value:
                    visit(item)

        visit(payload)
        return results

    @staticmethod
    def _is_update_response(response: Any) -> bool:
        return "/api/v1/item/update" in response.url

    @staticmethod
    def _is_draft_update_response(response: Any) -> bool:
        status = getattr(response, "status", 200)
        return (
            "/api/draft_storage/update" in response.url
            and not 300 <= status < 400
        )

    @classmethod
    def _is_candidate_draft_response(cls, response: Any, candidate: str) -> bool:
        if not cls._is_draft_update_response(response):
            return False
        try:
            payload = response.request.post_data_json
        except Exception:
            return False
        return cls._contains_exact_value(payload, candidate)

    @classmethod
    def _draft_request_observation(cls, response: Any, candidate: str) -> str:
        status = getattr(response, "status", "unknown")
        try:
            payload = response.request.post_data_json
        except Exception:
            return f"status={status};payload=unavailable"

        leaves: list[str] = []
        seen: set[str] = set()

        def add(value: str) -> None:
            if value not in seen and len(leaves) < 24:
                seen.add(value)
                leaves.append(value)

        def visit(value: object, path: str, depth: int) -> None:
            if len(leaves) >= 24:
                return
            if depth > 6:
                add(f"{path}:truncated")
            elif isinstance(value, dict):
                if not value:
                    add(f"{path or '$'}:object(empty)")
                for key, item in value.items():
                    safe_key = re.sub(r"[^A-Za-z0-9_-]", "?", str(key))[:32] or "?"
                    child = f"{path}.{safe_key}" if path else safe_key
                    visit(item, child, depth + 1)
            elif isinstance(value, list):
                if not value:
                    add(f"{path or '$'}:list(empty)")
                for item in value:
                    visit(item, f"{path}[]" if path else "$[]", depth + 1)
            elif isinstance(value, str):
                add(
                    f"{path or '$'}:str(len={len(value)},"
                    f"exact={int(value == candidate)},"
                    f"contains={int(candidate in value)})"
                )
            else:
                add(f"{path or '$'}:{type(value).__name__}")

        visit(payload, "", 0)
        shape = ",".join(leaves) if leaves else "payload=unavailable"
        return f"status={status};{shape}"

    @classmethod
    def _contains_exact_value(cls, payload: object, expected: str) -> bool:
        if isinstance(payload, dict):
            return any(
                cls._contains_exact_value(value, expected)
                for value in payload.values()
            )
        if isinstance(payload, list):
            return any(cls._contains_exact_value(value, expected) for value in payload)
        if payload == expected:
            return True
        if isinstance(payload, str) and payload.startswith(("{", "[")):
            try:
                decoded = json.loads(payload)
            except json.JSONDecodeError:
                return False
            return cls._contains_exact_value(decoded, expected)
        return False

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
