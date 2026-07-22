"""Immutable records for controlled Ozon submission runs."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class SubmissionState(StrEnum):
    CANARY_RUNNING = "canary_running"
    AWAITING_CANARY_CONFIRMATION = "awaiting_canary_confirmation"
    RUNNING = "running"
    STOP_REQUESTED = "stop_requested"
    COMPLETED = "completed"
    COMPLETED_WITH_FAILURES = "completed_with_failures"
    STOPPED = "stopped"
    STOPPED_UNCERTAIN = "stopped_uncertain"


class SubmissionItemState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUBMITTED = "submitted"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


class SubmissionPhase(StrEnum):
    PENDING = "pending"
    PREFLIGHT = "preflight"
    DRAFT_SAVED = "draft_saved"
    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    FAILED_SAFE = "failed_safe"
    DRAFT_SAVED_NOT_SUBMITTED = "draft_saved_not_submitted"
    MANUAL_REVIEW_REQUIRED = "manual_review_required"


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
    phase: SubmissionPhase = SubmissionPhase.PENDING
    draft_saved_at: datetime | None = None
    submission_started_at: datetime | None = None
    evidence: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SubmissionCandidate:
    position: int
    task_id: int
    item_id: str
    offer_id: str
    original_name: str
    proposed_name: str


@dataclass(frozen=True)
class SubmissionBatchPreview:
    account_id: int
    shop_id: int
    review_batch_id: int
    limit: int
    approved_digest: str
    selection_digest: str
    items: Sequence[SubmissionCandidate]


@dataclass(frozen=True)
class SubmissionDiagnosticPreview:
    account_id: int
    shop_id: int
    review_batch_id: int
    approved_digest: str
    selection_digest: str
    candidate: SubmissionCandidate


@dataclass(frozen=True)
class SubmissionRunDetail:
    run: SubmissionRun
    items: tuple[SubmissionItem, ...]
