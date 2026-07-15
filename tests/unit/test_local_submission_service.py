from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from ozon_repair.repositories.submissions import SubmissionConflict
from ozon_repair.submissions.models import (
    SubmissionRun,
    SubmissionRunDetail,
    SubmissionState,
)
from ozon_repair.web.services import LocalSubmissionService


@dataclass
class StoppedRepository:
    def get(self, run_id: int) -> SubmissionRunDetail:
        now = datetime(2026, 7, 15, tzinfo=UTC)
        return SubmissionRunDetail(
            SubmissionRun(
                id=run_id,
                review_batch_id=1,
                account_id=1,
                shop_id=1,
                candidate_digest="digest",
                state=SubmissionState.STOPPED,
                total_count=1,
                canary_task_id=1,
                stop_requested=True,
                confirmed_by=None,
                created_at=now,
                updated_at=now,
                canary_confirmed_at=None,
                completed_at=now,
                last_error_type=None,
                last_error_message=None,
            ),
            (),
        )


class ForbiddenAccounts:
    def get_account(self, account_id: int) -> None:
        raise AssertionError("invalid run must stop before account access")

    def get_shop(self, shop_id: int) -> None:
        raise AssertionError("invalid run must stop before shop access")


@pytest.mark.asyncio
async def test_invalid_confirmation_stops_before_browser_or_account_access() -> None:
    service = LocalSubmissionService(
        repository=StoppedRepository(),  # type: ignore[arg-type]
        accounts=ForbiddenAccounts(),  # type: ignore[arg-type]
    )

    with pytest.raises(SubmissionConflict, match="not awaiting"):
        await service.confirm_and_continue(7, "Reviewer")
