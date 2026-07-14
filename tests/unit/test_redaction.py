from ozon_repair.security.redaction import redact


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
