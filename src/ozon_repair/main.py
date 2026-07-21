"""Loopback-only scan client entrypoint and dependency-injected web app."""

import argparse
import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as ApiPath
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from playwright.async_api import async_playwright
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator

from ozon_repair.browser.company_observer import CompanyObservationFailed
from ozon_repair.browser.native_chrome import NativeChromeLauncher
from ozon_repair.browser.sessions import BrowserSessionManager
from ozon_repair.browser.shop_context import CompanyMismatch
from ozon_repair.candidates.service import (
    CandidateGenerationConflict,
    CandidateGenerationService,
)
from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.error_contract.service import (
    ErrorContractDiscoveryFailed,
    ErrorContractDiscoveryRejected,
    ErrorContractDiscoveryService,
)
from ozon_repair.orchestration.account_operations import (
    AccountOperationConflict,
    AccountOperationCoordinator,
)
from ozon_repair.orchestration.scheduler import RunConflict, RunScheduler
from ozon_repair.ozon.transport import RateLimited, ServerUnavailable
from ozon_repair.repositories.accounts import AccountRepository
from ozon_repair.repositories.candidates import CandidateRepository
from ozon_repair.repositories.error_contracts import (
    ErrorContractConflict,
    ErrorContractRepository,
)
from ozon_repair.repositories.reviews import CandidateReviewRepository
from ozon_repair.repositories.seller_api_shadow import (
    SellerApiShadowConflict,
    SellerApiShadowRepository,
)
from ozon_repair.repositories.submissions import SubmissionConflict, SubmissionRepository
from ozon_repair.repositories.translations import VocabularyConflict
from ozon_repair.reviews.service import (
    CandidateReviewConflict,
    CandidateReviewService,
)
from ozon_repair.security.redaction import RedactingFilter, Redactor
from ozon_repair.security.secrets import KeyringSecretStore
from ozon_repair.seller_api.client import SellerApiClient
from ozon_repair.seller_api.credentials import SellerApiCredentialResolver
from ozon_repair.seller_api.scanner import OfficialProductScanner
from ozon_repair.seller_api.service import (
    SellerApiShadowFailed,
    SellerApiShadowRejected,
    SellerApiShadowScanService,
)
from ozon_repair.submissions.models import SubmissionRunDetail
from ozon_repair.web.services import (
    AccountService,
    CandidateService,
    ContractProfileUnavailable,
    FormalModeDisabled,
    LocalAccountService,
    LocalLoginService,
    LocalQueryService,
    LocalScanControlService,
    LocalSubmissionService,
    LoginRequiredForScan,
    LoginService,
    QueryService,
    ReviewService,
    ScanControlService,
    ScanTargetRejected,
    SubmissionBatchReservation,
    SubmissionConfirmationReservation,
    SubmissionControlService,
    SubmissionDiagnosticReservation,
    SubmissionThreeItemPilotReservation,
)


def _finalize_submission_task(
    tasks: dict[int, asyncio.Task[SubmissionRunDetail]],
    run_id: int,
    done: asyncio.Task[SubmissionRunDetail],
    reservation: (
        SubmissionConfirmationReservation
        | SubmissionBatchReservation
        | SubmissionDiagnosticReservation
        | SubmissionThreeItemPilotReservation
    ),
) -> Exception | None:
    if tasks.get(run_id) is done:
        tasks.pop(run_id, None)
    reservation.release()
    try:
        done.result()
    except asyncio.CancelledError:
        return None
    except Exception as exc:
        return exc
    return None


class AccountCreate(BaseModel):
    account_code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    email_hint: str


class ShopCreate(BaseModel):
    account_id: int
    company_id: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)


class ControlRequest(BaseModel):
    mode: str = "scan"
    account_id: int | None = Field(default=None, ge=1)
    shop_id: int | None = Field(default=None, ge=1)


class CandidateRequest(BaseModel):
    mode: Literal["candidate"]
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)


class ReviewTargetRequest(BaseModel):
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)


class ReviewApprovalRequest(ReviewTargetRequest):
    reviewer_name: str = Field(min_length=1, max_length=128)
    confirmed_sample_ids: list[PositiveInt]
    confirmed: bool


class SubmissionCanaryRequest(BaseModel):
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)
    review_batch_id: int = Field(ge=1)
    confirmed: Literal[True]


class SubmissionConfirmationRequest(BaseModel):
    reviewer_name: str = Field(min_length=1, max_length=128)
    confirmed: Literal[True]


class SubmissionBatchPreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    account_id: Literal[1]
    shop_id: Literal[1]
    review_batch_id: Literal[1]
    limit: Literal[10]
    confirmed: Literal[True]


class SubmissionBatchStartRequest(SubmissionBatchPreviewRequest):
    reviewer_name: str = Field(min_length=1, max_length=128)
    selection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SubmissionThreeItemPilotPreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    account_id: Literal[1]
    shop_id: Literal[1]
    review_batch_id: Literal[1]
    limit: Literal[3]
    confirmed: Literal[True]


class SubmissionThreeItemPilotStartRequest(
    SubmissionThreeItemPilotPreviewRequest
):
    reviewer_name: str = Field(min_length=1, max_length=128)
    selection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SubmissionDiagnosticPreviewRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    account_id: Literal[1]
    shop_id: Literal[1]
    review_batch_id: Literal[1]
    confirmed: Literal[True]


class SubmissionDiagnosticStartRequest(SubmissionDiagnosticPreviewRequest):
    task_id: PositiveInt
    item_id: str = Field(pattern=r"^[0-9]+$")
    selection_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SellerApiShadowRequest(BaseModel):
    account_id: int = Field(ge=1)
    shop_id: int = Field(ge=1)
    limit: int = Field(ge=1, le=100)
    confirmed: Literal[True]


class ErrorContractDiscoveryRequest(BaseModel):
    model_config = ConfigDict(strict=True)

    account_id: Literal[1]
    shop_id: Literal[1]
    requested_samples: Literal[30]
    confirmed: Literal[True]

    @field_validator("account_id", "shop_id", "requested_samples", mode="before")
    @classmethod
    def require_integer_json_values(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("fixed discovery integer fields must be JSON integers")
        return value

    @field_validator("confirmed", mode="before")
    @classmethod
    def require_boolean_confirmation(cls, value: object) -> object:
        if type(value) is not bool:
            raise ValueError("discovery confirmation must be a JSON boolean")
        return value


@dataclass(frozen=True)
class AppDependencies:
    accounts: AccountService | None = None
    login: LoginService | None = None
    control: ScanControlService | object | None = None
    query: QueryService | None = None
    known_secrets: tuple[str, ...] = ()
    candidates: CandidateService | None = None
    reviews: ReviewService | None = None
    submissions: SubmissionControlService | None = None
    seller_api_shadow: SellerApiShadowScanService | object | None = None
    error_contract_discovery: ErrorContractDiscoveryService | object | None = None


def build_production_dependencies(settings: AppSettings) -> AppDependencies:
    factory = create_connection_factory(settings.data_dir / "repair.sqlite3")
    with closing(factory()) as connection, connection:
        migrate(connection)
    account_repository = AccountRepository(factory)
    coordinator = AccountOperationCoordinator()
    accounts = LocalAccountService(account_repository)
    seller_api_shadow = SellerApiShadowScanService(
        accounts=account_repository,
        repository=SellerApiShadowRepository(factory),
        credentials=SellerApiCredentialResolver(KeyringSecretStore()),
        client_factory=SellerApiClient,
        scanner_factory=OfficialProductScanner,
    )
    error_contract_discovery = ErrorContractDiscoveryService(
        accounts=account_repository,
        repository=ErrorContractRepository(factory),
        coordinator=coordinator,
    )
    return AppDependencies(
        accounts=accounts,
        login=LocalLoginService(account_repository, coordinator=coordinator),
        control=LocalScanControlService(
            repository=account_repository,
            factory=factory,
            coordinator=coordinator,
        ),
        query=LocalQueryService(factory, settings.schedule_time),
        candidates=CandidateGenerationService(CandidateRepository(factory)),
        reviews=CandidateReviewService(CandidateReviewRepository(factory)),
        seller_api_shadow=seller_api_shadow,
        error_contract_discovery=error_contract_discovery,
        submissions=(
            LocalSubmissionService(
                repository=SubmissionRepository(factory),
                accounts=account_repository,
                coordinator=coordinator,
                real_contract_diagnostic=settings.real_contract_diagnostic,
            )
            if settings.submission_enabled
            else None
        ),
    )


def create_app(settings: AppSettings, dependencies: AppDependencies | None = None) -> FastAPI:
    if settings.host != "127.0.0.1":
        raise ValueError("web console must bind to 127.0.0.1")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    production = build_production_dependencies(settings)
    if dependencies is None:
        dependencies = production
    else:
        dependencies = AppDependencies(
            accounts=dependencies.accounts or production.accounts,
            login=dependencies.login or production.login,
            control=dependencies.control or production.control,
            query=dependencies.query or production.query,
            known_secrets=dependencies.known_secrets,
            candidates=dependencies.candidates or production.candidates,
            reviews=dependencies.reviews or production.reviews,
            submissions=dependencies.submissions or production.submissions,
            seller_api_shadow=(
                dependencies.seller_api_shadow or production.seller_api_shadow
            ),
            error_contract_discovery=(
                dependencies.error_contract_discovery
                or production.error_contract_discovery
            ),
        )
    redactor = Redactor(dependencies.known_secrets)
    logger = logging.getLogger("ozon_repair.web")
    logger.addFilter(RedactingFilter(redactor))
    if isinstance(dependencies.submissions, LocalSubmissionService):
        dependencies.submissions.redact = lambda value: str(redactor.redact(value))

    async def scheduled_run(mode: str, target: ScanTarget | None) -> object:
        run_id = (
            dependencies.query.begin_run(mode)
            if isinstance(dependencies.query, LocalQueryService)
            else None
        )
        try:
            if callable(dependencies.control):
                result = await dependencies.control("scan")
            else:
                if target is None:
                    raise ContractProfileUnavailable(
                        "account and shop selection is required"
                    )
                result = await dependencies.control.scan(target)  # type: ignore[union-attr]
        except ContractProfileUnavailable as exc:
            if isinstance(dependencies.query, LocalQueryService):
                dependencies.query.finish_run(run_id, "failed", str(redactor.redact(str(exc))))  # type: ignore[arg-type]
            raise
        except asyncio.CancelledError:
            if isinstance(dependencies.query, LocalQueryService):
                dependencies.query.finish_run(run_id, "stopped")  # type: ignore[arg-type]
            raise
        except Exception as exc:
            if isinstance(dependencies.query, LocalQueryService):
                dependencies.query.finish_run(run_id, "failed", str(redactor.redact(str(exc))))  # type: ignore[arg-type]
            raise
        else:
            if isinstance(dependencies.query, LocalQueryService):
                dependencies.query.finish_run(run_id, "succeeded")  # type: ignore[arg-type]
            return result

    scheduler = RunScheduler(runner=scheduled_run, timezone="Asia/Shanghai")
    scheduler.schedule_daily(settings.schedule_time)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        playwright = None
        sessions = None
        if dependencies is production and isinstance(
            dependencies.error_contract_discovery,
            ErrorContractDiscoveryService,
        ):
            dependencies.error_contract_discovery.recover_interrupted()
        if dependencies is production:
            coordinator = production.login.coordinator  # type: ignore[union-attr]
            playwright = await async_playwright().start()
            sessions = BrowserSessionManager(
                chromium=playwright.chromium,
                profiles_dir=settings.data_dir / "profiles",
                launcher=NativeChromeLauncher(),
            )
            if isinstance(dependencies.login, LocalLoginService):
                dependencies.login.sessions = sessions
                dependencies.login.coordinator = coordinator
            if isinstance(dependencies.control, LocalScanControlService):
                dependencies.control.sessions = sessions
                dependencies.control.coordinator = coordinator
            if isinstance(dependencies.submissions, LocalSubmissionService):
                dependencies.submissions.sessions = sessions
                dependencies.submissions.coordinator = coordinator
                dependencies.submissions.recover_interrupted()
            if isinstance(
                dependencies.error_contract_discovery,
                ErrorContractDiscoveryService,
            ):
                dependencies.error_contract_discovery.sessions = sessions
                dependencies.error_contract_discovery.coordinator = coordinator
        scheduler.start()
        app.state.scheduler = scheduler
        app.state.submission_tasks = {}
        try:
            yield
        finally:
            submission_tasks: dict[int, asyncio.Task[SubmissionRunDetail]] = (
                app.state.submission_tasks
            )
            tasks_to_wait = tuple(submission_tasks.items())
            for run_id, task in tasks_to_wait:
                if not task.done() and dependencies.submissions is not None:
                    try:
                        dependencies.submissions.request_stop(run_id)
                    except Exception as exc:
                        logger.error(
                            "submission stop request failed: %s",
                            redactor.redact(str(exc)),
                        )
                    task.cancel()
            if tasks_to_wait:
                await asyncio.gather(
                    *(task for _, task in tasks_to_wait), return_exceptions=True
                )
            scheduler.shutdown()
            discovery_close = getattr(
                dependencies.error_contract_discovery, "close", None
            )
            if callable(discovery_close):
                await discovery_close()
            if sessions is not None:
                await sessions.close_all()
            if playwright is not None:
                await playwright.stop()

    app = FastAPI(lifespan=lifespan)
    app.state.csrf_token = secrets.token_urlsafe(32)
    root = Path(__file__).parent / "web"
    templates = Jinja2Templates(directory=str(root / "templates"))
    app.mount("/static", StaticFiles(directory=str(root / "static")), name="static")

    @app.middleware("http")
    async def csrf_protection(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method not in {"GET", "HEAD"}:
            if request.headers.get("X-CSRF-Token") != app.state.csrf_token:
                return JSONResponse({"error": "csrf validation failed"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(HTTPException)
    async def safe_http_error(_: Request, exc: HTTPException):
        return JSONResponse(
            {"error": redactor.redact(str(exc.detail))}, status_code=exc.status_code
        )

    @app.exception_handler(KeyError)
    async def missing_record(_: Request, exc: KeyError):
        return JSONResponse(
            {"error": redactor.redact(f"record not found: {exc.args[0]}")}, status_code=404
        )

    @app.exception_handler(ContractProfileUnavailable)
    @app.exception_handler(FormalModeDisabled)
    @app.exception_handler(ScanTargetRejected)
    @app.exception_handler(LoginRequiredForScan)
    @app.exception_handler(CompanyObservationFailed)
    @app.exception_handler(CompanyMismatch)
    @app.exception_handler(CandidateGenerationConflict)
    @app.exception_handler(CandidateReviewConflict)
    @app.exception_handler(SubmissionConflict)
    @app.exception_handler(VocabularyConflict)
    @app.exception_handler(SellerApiShadowRejected)
    @app.exception_handler(SellerApiShadowConflict)
    @app.exception_handler(ErrorContractDiscoveryRejected)
    @app.exception_handler(AccountOperationConflict)
    @app.exception_handler(RunConflict)
    @app.exception_handler(ErrorContractConflict)
    async def safe_runtime_error(_: Request, exc: Exception):
        logger.error("runtime error: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=409)

    @app.exception_handler(SellerApiShadowFailed)
    async def safe_seller_api_error(_: Request, exc: SellerApiShadowFailed):
        logger.error("Seller API shadow scan failed: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=502)

    @app.exception_handler(ErrorContractDiscoveryFailed)
    async def safe_error_contract_discovery_error(
        _: Request, exc: ErrorContractDiscoveryFailed
    ):
        logger.error("error contract discovery failed: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=502)

    @app.exception_handler(RateLimited)
    async def safe_rate_limit_error(_: Request, exc: RateLimited):
        logger.error("runtime error: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=429)

    @app.exception_handler(ServerUnavailable)
    async def safe_server_error(_: Request, exc: ServerUnavailable):
        logger.error("runtime error: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=503)

    @app.exception_handler(TimeoutError)
    async def safe_timeout_error(_: Request, exc: TimeoutError):
        logger.error("runtime error: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=504)

    @app.exception_handler(Exception)
    async def safe_unexpected_error(_: Request, exc: Exception):
        logger.error("unexpected runtime error: %s", exc)
        return JSONResponse({"error": redactor.redact(str(exc))}, status_code=500)

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        return templates.TemplateResponse(
            request,
            "index.html",
            {
                "csrf_token": app.state.csrf_token,
                "submission_enabled": settings.submission_enabled,
                "real_contract_diagnostic": settings.real_contract_diagnostic,
            },
        )

    @app.get("/api/accounts")
    async def accounts():
        return dependencies.accounts.list_accounts()  # type: ignore[union-attr]

    @app.post("/api/accounts", status_code=201)
    async def create_account(payload: AccountCreate, x_csrf_token: str = Header(default="")):
        return dependencies.accounts.create_account(payload.account_code, payload.email_hint)  # type: ignore[union-attr]

    @app.get("/api/accounts/{account_id}/shops")
    async def shops(account_id: int):
        return dependencies.accounts.list_shops(account_id)  # type: ignore[union-attr]

    @app.post("/api/shops", status_code=201)
    async def create_shop(payload: ShopCreate, x_csrf_token: str = Header(default="")):
        return dependencies.accounts.create_shop(  # type: ignore[union-attr]
            payload.account_id, payload.company_id, payload.display_name
        )

    @app.post("/api/accounts/{account_id}/login/{action}")
    async def login(account_id: int, action: str, x_csrf_token: str = Header(default="")):
        if action == "initialize":
            return await dependencies.login.initialize(account_id)  # type: ignore[union-attr]
        if action == "reverify":
            return await dependencies.login.reverify(account_id)  # type: ignore[union-attr]
        raise HTTPException(404, "unknown login action")

    @app.post("/api/seller-api-shadow-scans")
    async def seller_api_shadow_scan(payload: SellerApiShadowRequest):
        return await dependencies.seller_api_shadow.scan(  # type: ignore[union-attr]
            ScanTarget(payload.account_id, payload.shop_id), limit=payload.limit
        )

    @app.get("/api/seller-api-shadow-scans/{run_id}")
    async def seller_api_shadow_detail(run_id: int = ApiPath(ge=1)):
        return dependencies.seller_api_shadow.get(run_id)  # type: ignore[union-attr]

    @app.post("/api/error-contract-discoveries", status_code=202)
    async def discover_error_contract(payload: ErrorContractDiscoveryRequest):
        result = await dependencies.error_contract_discovery.start(  # type: ignore[union-attr]
            ScanTarget(1, 1)
        )
        return result

    @app.get("/api/error-contract-discoveries/{run_id}")
    async def error_contract_discovery_detail(run_id: int = ApiPath(ge=1)):
        result = dependencies.error_contract_discovery.get(run_id)  # type: ignore[union-attr]
        return result

    @app.post("/api/control/candidates")
    async def generate_candidates(
        payload: CandidateRequest, x_csrf_token: str = Header(default="")
    ):
        query = dependencies.query
        run_id = (
            query.begin_run("candidate_generation")
            if isinstance(query, LocalQueryService)
            else None
        )
        try:
            result = dependencies.candidates.generate(  # type: ignore[union-attr]
                ScanTarget(payload.account_id, payload.shop_id)
            )
        except Exception as exc:
            if isinstance(query, LocalQueryService):
                query.finish_run(
                    run_id,  # type: ignore[arg-type]
                    "failed",
                    str(redactor.redact(str(exc))),
                )
            raise
        else:
            if isinstance(query, LocalQueryService):
                query.finish_run(run_id, "succeeded")  # type: ignore[arg-type]
            return asdict(result)

    @app.post("/api/candidate-reviews/prepare")
    async def prepare_candidate_review(
        payload: ReviewTargetRequest,
        x_csrf_token: str = Header(default=""),
    ):
        result = dependencies.reviews.prepare(  # type: ignore[union-attr]
            ScanTarget(payload.account_id, payload.shop_id)
        )
        return asdict(result)

    @app.get("/api/candidate-reviews/current")
    async def get_current_candidate_review(
        account_id: int = Query(ge=1),
        shop_id: int = Query(ge=1),
    ):
        result = dependencies.reviews.current(  # type: ignore[union-attr]
            ScanTarget(account_id, shop_id)
        )
        return asdict(result) if result is not None else None

    @app.get("/api/candidate-reviews/{batch_id}")
    async def get_candidate_review(
        batch_id: int = ApiPath(ge=1),
        account_id: int = Query(ge=1),
        shop_id: int = Query(ge=1),
    ):
        result = dependencies.reviews.get(  # type: ignore[union-attr]
            ScanTarget(account_id, shop_id), batch_id
        )
        return asdict(result)

    @app.post("/api/candidate-reviews/{batch_id}/approve")
    async def approve_candidate_review(
        payload: ReviewApprovalRequest,
        batch_id: int = ApiPath(ge=1),
        x_csrf_token: str = Header(default=""),
    ):
        query = dependencies.query
        run_id = (
            query.begin_run("candidate_review_approval")
            if isinstance(query, LocalQueryService)
            else None
        )
        try:
            result = dependencies.reviews.approve(  # type: ignore[union-attr]
                ScanTarget(payload.account_id, payload.shop_id),
                batch_id,
                payload.reviewer_name,
                tuple(payload.confirmed_sample_ids),
                payload.confirmed,
            )
        except Exception as exc:
            if isinstance(query, LocalQueryService):
                query.finish_run(
                    run_id,  # type: ignore[arg-type]
                    "failed",
                    str(redactor.redact(str(exc))),
                )
            raise
        else:
            if isinstance(query, LocalQueryService):
                query.finish_run(run_id, "succeeded")  # type: ignore[arg-type]
            return asdict(result)

    def require_submission() -> SubmissionControlService:
        if not settings.submission_enabled or dependencies.submissions is None:
            raise HTTPException(403, "formal repair and submission are disabled")
        return dependencies.submissions

    @app.post("/api/submission-runs/canary")
    async def submit_canary(
        payload: SubmissionCanaryRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_submission()
        result = await service.submit_canary(
            ScanTarget(payload.account_id, payload.shop_id), payload.review_batch_id
        )
        return asdict(result)

    def require_real_contract_diagnostic() -> SubmissionControlService:
        service = require_submission()
        if not settings.real_contract_diagnostic:
            raise HTTPException(
                409,
                "single-item submission requires real contract diagnostic mode",
            )
        return service

    def schedule_submission_reservation(
        reservation: (
            SubmissionBatchReservation
            | SubmissionDiagnosticReservation
            | SubmissionThreeItemPilotReservation
        ),
    ) -> dict[str, int | str]:
        run_id = reservation.run_id
        try:
            task = asyncio.create_task(reservation.execute())
        except BaseException:
            reservation.release()
            raise
        tasks: dict[int, asyncio.Task[SubmissionRunDetail]] = app.state.submission_tasks
        tasks[run_id] = task

        def finalize(done: asyncio.Task[SubmissionRunDetail]) -> None:
            exc = _finalize_submission_task(tasks, run_id, done, reservation)
            if exc is not None:
                logger.error("submission run failed: %s", redactor.redact(str(exc)))

        task.add_done_callback(finalize)
        return {"run_id": run_id, "state": "scheduled"}

    @app.post("/api/submission-runs/single-diagnostic-preview")
    async def preview_single_diagnostic(
        payload: SubmissionDiagnosticPreviewRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_real_contract_diagnostic()
        return asdict(
            service.preview_single_diagnostic(
                ScanTarget(payload.account_id, payload.shop_id),
                payload.review_batch_id,
            )
        )

    @app.post("/api/submission-runs/single-diagnostic", status_code=202)
    async def start_single_diagnostic(
        payload: SubmissionDiagnosticStartRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_real_contract_diagnostic()
        reservation = service.reserve_single_diagnostic(
            ScanTarget(payload.account_id, payload.shop_id),
            payload.review_batch_id,
            expected_task_id=payload.task_id,
            expected_item_id=payload.item_id,
            expected_selection_digest=payload.selection_digest,
        )
        return schedule_submission_reservation(reservation)

    @app.post("/api/submission-runs/three-item-pilot-preview")
    async def preview_three_item_pilot(
        payload: SubmissionThreeItemPilotPreviewRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_real_contract_diagnostic()
        return asdict(
            service.preview_three_item_pilot(
                ScanTarget(payload.account_id, payload.shop_id),
                payload.review_batch_id,
            )
        )

    @app.post("/api/submission-runs/three-item-pilot", status_code=202)
    async def start_three_item_pilot(
        payload: SubmissionThreeItemPilotStartRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_real_contract_diagnostic()
        reservation = service.reserve_three_item_pilot(
            ScanTarget(payload.account_id, payload.shop_id),
            payload.review_batch_id,
            reviewer_name=payload.reviewer_name,
            expected_selection_digest=payload.selection_digest,
        )
        return schedule_submission_reservation(reservation)

    @app.post("/api/submission-runs/batch-preview")
    async def preview_submission_batch(
        payload: SubmissionBatchPreviewRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_submission()
        return asdict(
            service.preview_batch(
                ScanTarget(payload.account_id, payload.shop_id),
                payload.review_batch_id,
                limit=payload.limit,
            )
        )

    @app.post("/api/submission-runs/batch", status_code=202)
    async def start_submission_batch(
        payload: SubmissionBatchStartRequest,
        x_csrf_token: str = Header(default=""),
    ):
        service = require_submission()
        if settings.real_contract_diagnostic:
            raise HTTPException(
                409,
                "real contract diagnostic mode never starts a bounded batch",
            )
        reservation = service.reserve_batch(
            ScanTarget(payload.account_id, payload.shop_id),
            payload.review_batch_id,
            limit=payload.limit,
            reviewer_name=payload.reviewer_name,
            expected_selection_digest=payload.selection_digest,
        )
        return schedule_submission_reservation(reservation)

    @app.get("/api/submission-runs/{run_id}")
    async def submission_status(run_id: int = ApiPath(ge=1)):
        return asdict(require_submission().get(run_id))

    @app.post("/api/submission-runs/{run_id}/confirm-canary", status_code=202)
    async def confirm_submission_canary(
        payload: SubmissionConfirmationRequest,
        run_id: int = ApiPath(ge=1),
        x_csrf_token: str = Header(default=""),
    ):
        service = require_submission()
        if settings.real_contract_diagnostic:
            raise HTTPException(
                409,
                "real contract diagnostic mode never continues beyond one canary",
            )
        tasks: dict[int, asyncio.Task[SubmissionRunDetail]] = app.state.submission_tasks
        existing = tasks.get(run_id)
        if existing is not None and not existing.done():
            raise HTTPException(409, "submission run is already active")
        reservation = service.reserve_confirmation(run_id)
        try:
            task = asyncio.create_task(reservation.execute(payload.reviewer_name))
        except BaseException:
            reservation.release()
            raise
        tasks[run_id] = task

        def finalize(done: asyncio.Task[SubmissionRunDetail]) -> None:
            exc = _finalize_submission_task(tasks, run_id, done, reservation)
            if exc is not None:
                logger.error("submission run failed: %s", redactor.redact(str(exc)))

        task.add_done_callback(finalize)
        return {"run_id": run_id, "state": "scheduled"}

    @app.post("/api/submission-runs/{run_id}/stop")
    async def stop_submission(
        run_id: int = ApiPath(ge=1), x_csrf_token: str = Header(default="")
    ):
        return asdict(require_submission().request_stop(run_id))

    @app.post("/api/control/{action}")
    async def control(action: str, payload: ControlRequest, x_csrf_token: str = Header(default="")):
        if payload.mode == "formal" or action in {"start", "formal", "repair", "submit"}:
            raise HTTPException(403, "formal repair and submission are disabled")
        if callable(dependencies.control):  # legacy test fake only; production has explicit service
            await dependencies.control(action)
            return {"state": action}
        methods = {  # type: ignore[union-attr]
            "scan": dependencies.control.scan,
            "simulate": dependencies.control.simulate,
            "pause": dependencies.control.pause,
            "resume": dependencies.control.resume,
            "stop": dependencies.control.stop,
        }
        if action not in methods:
            raise HTTPException(404, "unknown control action")
        if action == "scan":
            if payload.account_id is None or payload.shop_id is None:
                raise HTTPException(422, "account_id and shop_id are required")
            target = ScanTarget(payload.account_id, payload.shop_id)
            return await scheduler.run_manual(target)  # type: ignore[arg-type]
        result = await methods[action]()
        if action == "stop" and isinstance(dependencies.query, LocalQueryService):
            await scheduler.cancel_active()
            dependencies.query.stop_active_run()
        return result

    @app.get("/api/candidates")
    async def candidate_preview(
        account_id: int = Query(ge=1), shop_id: int = Query(ge=1)
    ):
        return dependencies.candidates.preview(  # type: ignore[union-attr]
            ScanTarget(account_id, shop_id)
        )

    @app.get("/api/stats")
    async def stats():
        return dependencies.query.stats()  # type: ignore[union-attr]

    @app.get("/api/makeup")
    async def makeup():
        return dependencies.query.makeup()  # type: ignore[union-attr]

    @app.get("/api/history")
    async def history():
        return [redactor.redact(row) for row in dependencies.query.history()]  # type: ignore[union-attr]

    @app.get("/api/tasks/history")
    async def task_history():
        return [redactor.redact(row) for row in dependencies.query.task_history()]  # type: ignore[union-attr]

    return app


def run(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument(
        "--database-only",
        action="store_true",
        help="start local database APIs without initializing Playwright or Chrome",
    )
    parser.add_argument(
        "--enable-submission",
        action="store_true",
        help="explicitly enable real Ozon title submission",
    )
    parser.add_argument(
        "--real-contract-diagnostic",
        action="store_true",
        help="allow one direct-UI canary for redacted contract discovery",
    )
    args = parser.parse_args(argv)
    if args.database_only and args.enable_submission:
        parser.error("--database-only cannot be combined with --enable-submission")
    if args.real_contract_diagnostic and not args.enable_submission:
        parser.error("--real-contract-diagnostic requires --enable-submission")
    settings = AppSettings(
        data_dir=args.data_dir,
        submission_enabled=args.enable_submission,
        real_contract_diagnostic=args.real_contract_diagnostic,
    )
    dependencies = build_production_dependencies(settings) if args.database_only else None
    uvicorn.run(
        create_app(settings, dependencies),
        host="127.0.0.1",
        port=8765,
    )


if __name__ == "__main__":
    run()
