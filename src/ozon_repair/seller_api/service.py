"""Fail-closed orchestration for official Seller API shadow scans."""

from collections.abc import Callable
from typing import Protocol

from ozon_repair.domain.models import Account, ScanTarget, Shop
from ozon_repair.security.redaction import Redactor
from ozon_repair.seller_api.credentials import (
    SellerApiCredentialError,
    SellerApiCredentialResolver,
)
from ozon_repair.seller_api.models import OfficialScanBatch, SellerApiCredentials
from ozon_repair.seller_api.snapshot import sanitize_snapshot


class SellerApiShadowRejected(RuntimeError):
    """Target or credential preflight rejected the scan before networking."""


class SellerApiShadowFailed(RuntimeError):
    """A started shadow run failed and was closed without partial children."""


class AccountReader(Protocol):
    def get_account(self, account_id: int) -> Account: ...

    def get_shop(self, shop_id: int) -> Shop: ...


class ShadowRepository(Protocol):
    def start(self, target: ScanTarget, limit: int) -> int: ...

    def complete(
        self,
        run_id: int,
        batch: OfficialScanBatch,
        snapshot_json: str,
        snapshot_sha256: str,
    ) -> None: ...

    def fail(self, run_id: int, error_type: str, error_message: str) -> None: ...

    def get(self, run_id: int) -> dict[str, object]: ...


class ShadowScanner(Protocol):
    async def scan(self, *, limit: int) -> OfficialScanBatch: ...


class SellerApiShadowScanService:
    def __init__(
        self,
        *,
        accounts: AccountReader,
        repository: ShadowRepository,
        credentials: SellerApiCredentialResolver,
        client_factory: Callable[[SellerApiCredentials], object],
        scanner_factory: Callable[[object], ShadowScanner],
    ) -> None:
        self._accounts = accounts
        self._repository = repository
        self._credentials = credentials
        self._client_factory = client_factory
        self._scanner_factory = scanner_factory

    async def scan(
        self, target: ScanTarget, *, limit: int
    ) -> dict[str, object]:
        try:
            account = self._accounts.get_account(target.account_id)
            shop = self._accounts.get_shop(target.shop_id)
        except KeyError as error:
            raise SellerApiShadowRejected(
                "Seller API shadow target was not found"
            ) from error
        if (
            not account.enabled
            or not shop.enabled
            or shop.account_id != target.account_id
        ):
            raise SellerApiShadowRejected(
                "Seller API shadow target is not enabled for this account"
            )
        try:
            credentials = self._credentials.resolve(target.account_id)
        except SellerApiCredentialError as error:
            raise SellerApiShadowRejected(str(error)) from error
        if credentials.client_id != shop.company_id:
            raise SellerApiShadowRejected(
                "Seller API Client-Id does not match the selected shop"
            )

        run_id = self._repository.start(target, limit)
        redactor = Redactor((credentials.api_key,))
        try:
            client = self._client_factory(credentials)
            scanner = self._scanner_factory(client)
            batch = await scanner.scan(limit=limit)
            _, snapshot_json, digest = sanitize_snapshot(
                batch.raw_responses,
                known_secrets=(credentials.api_key,),
            )
            self._repository.complete(run_id, batch, snapshot_json, digest)
        except Exception as error:
            safe_message = str(redactor.redact(str(error)))
            try:
                self._repository.fail(run_id, type(error).__name__, safe_message)
            except Exception as record_error:
                raise SellerApiShadowFailed(
                    "Seller API shadow scan failed and could not record failure"
                ) from record_error
            raise SellerApiShadowFailed(safe_message) from error
        return self._repository.get(run_id)

    def get(self, run_id: int) -> dict[str, object]:
        return self._repository.get(run_id)
