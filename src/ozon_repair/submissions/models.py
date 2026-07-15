"""Immutable records for controlled Ozon submission runs."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class SubmissionState(StrEnum):
    CANARY_RUNNING = "canary_running"
    AWAITING_CANARY_CONFIRMATION = "awaiting_canary_confirmation"
    RUNNING = "running"
    STOP_REQUESTED = "stop_requested"
    COMPLETED = "completed"
    STOPPED = "stopped"
    STOPPED_UNCERTAIN = "stopped_uncertain"


class SubmissionItemState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUBMITTED = "submitted"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class SubmissionRun:
    id: int
    review_batch_id: int
    account_id: int
    shop_id: int
    candidate_digest: str
    state: SubmissionState
    total_count: int
    canary_task_id: int | None
    stop_requested: bool
    confirmed_by: str | None
    created_at: datetime
    updated_at: datetime
    canary_confirmed_at: datetime | None
    completed_at: datetime | None
    last_error_type: str | None
    last_error_message: str | None


@dataclass(frozen=True)
class SubmissionItem:
    run_id: int
    task_id: int
    position: int
    item_id: str
    offer_id: str
    original_name: str
    proposed_name: str
    state: SubmissionItemState
    update_ack: bool | None
    draft_ack: bool | None
    started_at: datetime | None
    finished_at: datetime | None
    error_type: str | None
    error_message: str | None


@dataclass(frozen=True)
class SubmissionRunDetail:
    run: SubmissionRun
    items: tuple[SubmissionItem, ...]
