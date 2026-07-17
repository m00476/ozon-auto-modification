import pytest

from ozon_repair.security.secrets import MemorySecretStore
from ozon_repair.seller_api.credentials import (
    SellerApiCredentialError,
    SellerApiCredentialResolver,
)


def test_resolver_reads_only_account_scoped_names() -> None:
    store = MemorySecretStore()
    store.set("ozon_seller_client_id_account_7", " company-7 ")
    store.set("ozon_seller_api_key_account_7", " secret-7 ")

    credentials = SellerApiCredentialResolver(store).resolve(7)

    assert credentials.client_id == "company-7"
    assert credentials.api_key == "secret-7"
    assert "company-7" not in repr(credentials)
    assert "secret-7" not in repr(credentials)


@pytest.mark.parametrize(
    ("values", "account_id"),
    [
        ({"ozon_seller_client_id_account_7": "company-7"}, 7),
        ({"ozon_seller_api_key_account_7": "secret-7"}, 7),
        ({}, 0),
    ],
)
def test_resolver_rejects_missing_values_or_invalid_account(
    values: dict[str, str], account_id: int
) -> None:
    store = MemorySecretStore(values)

    with pytest.raises(SellerApiCredentialError):
        SellerApiCredentialResolver(store).resolve(account_id)
