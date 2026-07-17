import hashlib
import json

from ozon_repair.seller_api.snapshot import sanitize_snapshot


def test_snapshot_sanitizer_preserves_json_types_and_hashes_canonical_text() -> None:
    source = {
        "count": 2,
        "ok": True,
        "empty": None,
        "nested": [{"Api-Key": "secret", "name": "safe"}],
        "email": "operator@example.test",
        "message": "Authorization: Bearer token-value",
        "tuple": (1, "two"),
    }

    safe, canonical_json, digest = sanitize_snapshot(
        source, known_secrets=("secret",)
    )

    assert safe["count"] == 2
    assert safe["ok"] is True
    assert safe["empty"] is None
    assert "Api-Key" not in safe["nested"][0]
    assert "email" not in safe
    assert safe["tuple"] == [1, "two"]
    assert "operator" not in canonical_json
    assert "token-value" not in canonical_json
    assert "secret" not in canonical_json
    assert json.loads(canonical_json) == safe
    assert hashlib.sha256(canonical_json.encode("utf-8")).hexdigest() == digest


def test_snapshot_sanitizer_removes_sensitive_keys_case_insensitively() -> None:
    source = {
        "authorization": "value",
        "COOKIE_DATA": "value",
        "refresh-token": "value",
        "passwordHint": "value",
        "client_secret": "value",
        "public": {"value": "kept"},
    }

    safe, _, _ = sanitize_snapshot(source)

    assert safe == {"public": {"value": "kept"}}


def test_snapshot_sanitizer_converts_unknown_values_to_redacted_strings() -> None:
    class Unknown:
        def __str__(self) -> str:
            return "vault-value operator@example.test"

    safe, canonical_json, _ = sanitize_snapshot(
        {"value": Unknown()}, known_secrets=("vault-value",)
    )

    assert safe == {"value": "[REDACTED] [REDACTED]@example.test"}
    assert "vault-value" not in canonical_json
    assert "operator" not in canonical_json
