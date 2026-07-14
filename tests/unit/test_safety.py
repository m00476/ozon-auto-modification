import random

from ozon_repair.orchestration.safety import Action, SafetyPolicy


def test_unauthorized_waits_for_employee_without_retry() -> None:
    assert SafetyPolicy().for_http_status(401) is Action.WAIT_FOR_LOGIN
    assert SafetyPolicy().for_http_status(403) is Action.WAIT_FOR_LOGIN


def test_rate_limit_uses_exponential_backoff_with_jitter() -> None:
    policy = SafetyPolicy(random_source=random.Random(7).random)

    first = policy.retry_delay_seconds(429, attempt=1)
    second = policy.retry_delay_seconds(429, attempt=2)

    assert 1.0 <= first < 2.0
    assert 2.0 <= second < 3.0


def test_server_and_timeout_retries_are_bounded() -> None:
    policy = SafetyPolicy(max_retries=2)

    assert policy.for_http_status(500, attempt=1) is Action.RETRY
    assert policy.for_timeout(attempt=2) is Action.NO_RETRY


def test_selector_rule_and_translation_failures_are_not_blindly_retried() -> None:
    policy = SafetyPolicy()

    for failure_class in ("selector_missing", "rule_conflict", "translation_failed"):
        assert policy.for_failure(failure_class, attempt=1) is Action.NO_RETRY


def test_repeated_selector_failures_open_circuit_and_persist_reason() -> None:
    reasons: list[str] = []
    policy = SafetyPolicy(
        max_consecutive_same_failures=3,
        persist_circuit_reason=reasons.append,
    )

    policy.record_failure("selector_missing")
    policy.record_failure("selector_missing")
    policy.record_failure("selector_missing")

    assert policy.circuit_open is True
    assert policy.circuit_reason == "selector_missing"
    assert reasons == ["selector_missing"]
