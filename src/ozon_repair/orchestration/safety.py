"""Batch safety decisions for local Ozon repair orchestration."""

from collections.abc import Callable
from enum import StrEnum


class Action(StrEnum):
    """The only permitted response to a classified operational failure."""

    WAIT_FOR_LOGIN = "wait_for_login"
    RETRY = "retry"
    NO_RETRY = "no_retry"


class SafetyPolicy:
    """Classify retries conservatively and open a circuit on repeated failures."""

    def __init__(
        self,
        *,
        max_retries: int = 3,
        max_consecutive_same_failures: int = 3,
        random_source: Callable[[], float] | None = None,
        persist_circuit_reason: Callable[[str], None] | None = None,
    ) -> None:
        if max_retries < 1:
            raise ValueError("max_retries must be at least one")
        if max_consecutive_same_failures < 1:
            raise ValueError("max_consecutive_same_failures must be at least one")
        self._max_retries = max_retries
        self._max_consecutive_same_failures = max_consecutive_same_failures
        self._random_source = random_source or __import__("random").random
        self._persist_circuit_reason = persist_circuit_reason
        self._last_failure_class: str | None = None
        self._consecutive_same_failures = 0
        self._circuit_reason: str | None = None

    @property
    def circuit_open(self) -> bool:
        return self._circuit_reason is not None

    @property
    def circuit_reason(self) -> str | None:
        return self._circuit_reason

    def for_http_status(self, status_code: int, *, attempt: int = 1) -> Action:
        if status_code in {401, 403}:
            return Action.WAIT_FOR_LOGIN
        if status_code == 429 or 500 <= status_code <= 599:
            return Action.RETRY if self._can_retry(attempt) else Action.NO_RETRY
        return Action.NO_RETRY

    def for_timeout(self, *, attempt: int = 1) -> Action:
        return Action.RETRY if self._can_retry(attempt) else Action.NO_RETRY

    def for_failure(self, failure_class: str, *, attempt: int = 1) -> Action:
        if failure_class in {"selector_missing", "rule_conflict", "translation_failed"}:
            return Action.NO_RETRY
        return Action.NO_RETRY

    def retry_delay_seconds(self, status_code: int, *, attempt: int) -> float:
        if status_code != 429 and not 500 <= status_code <= 599:
            raise ValueError("backoff is only valid for rate-limit and server failures")
        if attempt < 1:
            raise ValueError("attempt must be positive")
        return float(2 ** (attempt - 1)) + self._random_source()

    def record_failure(self, failure_class: str) -> None:
        if self.circuit_open:
            return
        if failure_class == self._last_failure_class:
            self._consecutive_same_failures += 1
        else:
            self._last_failure_class = failure_class
            self._consecutive_same_failures = 1
        if self._consecutive_same_failures >= self._max_consecutive_same_failures:
            self._circuit_reason = failure_class
            if self._persist_circuit_reason is not None:
                self._persist_circuit_reason(failure_class)

    def _can_retry(self, attempt: int) -> bool:
        return 0 < attempt < self._max_retries
