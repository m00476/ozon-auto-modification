"""Stable state values and immutable local-domain records."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AccountStatus(StrEnum):
    UNINITIALIZED = "uninitialized"
    AUTHENTICATED = "authenticated"
    WAITING_VERIFICATION = "waiting_verification"
    RUNNING = "running"
    ERROR = "error"
    DISABLED = "disabled"


class TaskStatus(StrEnum):
    DISCOVERED = "discovered"
    AWAITING_TRANSLATION = "awaiting_translation"
    READY = "ready"
    PROCESSING = "processing"
    SUBMITTED = "submitted"
    UNDER_REVIEW = "under_review"
    SUCCEEDED = "succeeded"
    MANUAL = "manual"
    TRANSLATION_ERROR = "translation_error"
    PAGE_CHANGED = "page_changed"
    SUBMISSION_FAILED = "submission_failed"
    REVIEW_FAILED = "review_failed"
    RETRY_EXHAUSTED = "retry_exhausted"


@dataclass(frozen=True)
class Account:
    id: int
    account_code: str
    email_hint: str
    user_data_dir: str
    status: AccountStatus
    enabled: bool
    created_at: datetime


@dataclass(frozen=True)
class Shop:
    id: int
    account_id: int
    company_id: str
    display_name: str
    enabled: bool


@dataclass(frozen=True)
class ScanTarget:
    """One explicitly selected local account and shop for a supervised scan."""

    account_id: int
    shop_id: int


@dataclass(frozen=True)
class ProductError:
    shop_id: int
    item_id: str
    offer_id: str
    current_name: str
    chinese_category: str
    error_code: str
    attribute_id: str | None
    attribute_name: str | None
    description: str
    discovered_at: datetime


@dataclass(frozen=True)
class RepairTask:
    id: int
    shop_id: int
    item_id: str
    rule_version: str
    status: TaskStatus
    created_at: datetime


@dataclass(frozen=True)
class TranslationRecord:
    id: int
    normalized_chinese: str
    russian_text: str
    source: str
    approval_state: str
    created_at: datetime


@dataclass(frozen=True)
class RunRecord:
    id: int
    mode: str
    started_at: datetime
    ended_at: datetime | None
