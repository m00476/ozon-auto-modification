"""Resolve account-scoped Seller API credentials without plaintext fallback."""

from ozon_repair.security.secrets import SecretStore
from ozon_repair.seller_api.models import SellerApiCredentials


class SellerApiCredentialError(RuntimeError):
    """Required Seller API credentials are missing or invalid."""


class SellerApiCredentialResolver:
    def __init__(self, store: SecretStore) -> None:
        self._store = store

    def resolve(self, account_id: int) -> SellerApiCredentials:
        if account_id < 1:
            raise SellerApiCredentialError("Seller API account is invalid")
        client_id = self._store.get(f"ozon_seller_client_id_account_{account_id}")
        api_key = self._store.get(f"ozon_seller_api_key_account_{account_id}")
        if not client_id or not api_key:
            raise SellerApiCredentialError(
                "Ozon Seller API credentials are not configured"
            )
        client_id = client_id.strip()
        api_key = api_key.strip()
        if not client_id or not api_key:
            raise SellerApiCredentialError(
                "Ozon Seller API credentials are not configured"
            )
        return SellerApiCredentials(client_id=client_id, api_key=api_key)
