import logging

from ozon_repair.security.redaction import RedactingFilter, Redactor, redact


def test_redacts_authentication_email_and_known_secrets() -> None:
    value = (
        "Cookie: sid=abc; __Secure-access-token=token123; refresh-token=refresh456 "
        "Authorization: Bearer bearer789 api_key=key999 operator@example.test secret-value"
    )

    cleaned = redact(value, known_secrets=["secret-value"])

    for secret in (
        "abc",
        "token123",
        "refresh456",
        "bearer789",
        "key999",
        "operator",
        "secret-value",
    ):
        assert secret not in cleaned
    assert "[REDACTED]" in cleaned


def test_log_filter_redacts_known_secret(caplog) -> None:  # type: ignore[no-untyped-def]
    logger = logging.getLogger("test.redaction")
    logger.addFilter(RedactingFilter(Redactor(["fake-secret"])))

    with caplog.at_level(logging.ERROR, logger="test.redaction"):
        logger.error(
            "Cookie: sid=abc Authorization: Bearer token operator@example.test fake-secret"
        )

    assert "abc" not in caplog.text
    assert "token" not in caplog.text
    assert "operator" not in caplog.text
    assert "fake-secret" not in caplog.text
