from ozon_repair.security.secrets import MemorySecretStore


def test_secret_store_round_trip_without_plaintext_config() -> None:
    store = MemorySecretStore()
    store.set("deepl_api_key", "secret")
    assert store.get("deepl_api_key") == "secret"
    assert "secret" not in repr(store)


def test_secret_store_delete_removes_value() -> None:
    store = MemorySecretStore()
    store.set("deepl_api_key", "secret")
    store.delete("deepl_api_key")
    assert store.get("deepl_api_key") is None
