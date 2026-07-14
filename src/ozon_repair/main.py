"""Loopback-only scan-client application factory."""

import argparse
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ozon_repair.config import AppSettings
from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.repositories.accounts import AccountRepository


class AccountCreate(BaseModel):
    account_code: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    email_hint: str


class ControlRequest(BaseModel):
    mode: str = "scan"


ControlService = Callable[[str], Awaitable[None]]


class ContractProfileUnavailable(RuntimeError):
    """A real scan cannot run without an explicitly configured contract profile."""


async def _unavailable_control(_: str) -> None:
    raise ContractProfileUnavailable("Ozon contract profile not configured")


@dataclass(frozen=True)
class AppDependencies:
    control: ControlService = _unavailable_control


def create_app(settings: AppSettings, dependencies: AppDependencies | None = None) -> FastAPI:
    if settings.host != "127.0.0.1":
        raise ValueError("scan client must bind to 127.0.0.1")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    connection_factory = create_connection_factory(settings.data_dir / "repair.sqlite3")
    with connection_factory() as connection:
        migrate(connection)
    repository = AccountRepository(connection_factory)
    dependencies = dependencies or AppDependencies()
    app = FastAPI()
    app.state.csrf_token = secrets.token_urlsafe(32)
    app.state.control_state = "idle"

    def require_csrf(token: str | None) -> None:
        if not token or not secrets.compare_digest(token, app.state.csrf_token):
            raise HTTPException(status_code=403, detail="invalid local CSRF token")

    @app.middleware("http")
    async def csrf_before_body_validation(request, call_next):  # type: ignore[no-untyped-def]
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith(
            "/api/"
        ):
            if not secrets.compare_digest(
                request.headers.get("X-CSRF-Token", ""), app.state.csrf_token
            ):
                return HTMLResponse(status_code=403, content="invalid local CSRF token")
        return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> str:
        return """<!doctype html><title>Ozon Scan Client</title>
        <main><p>127.0.0.1 scan-only console</p><p>等待验证码 / 扫描 / 模拟</p></main>"""

    @app.post("/api/accounts", status_code=201)
    async def create_account(
        payload: AccountCreate, x_csrf_token: str | None = Header(None)
    ) -> dict[str, Any]:
        require_csrf(x_csrf_token)
        account = repository.create_account(
            account_code=payload.account_code,
            email_hint=payload.email_hint,
            user_data_dir=str(Path("profiles") / payload.account_code),
        )
        return {"id": account.id, "account_code": account.account_code, "status": account.status}

    @app.post("/api/control/{action}")
    async def control(
        action: str, payload: ControlRequest, x_csrf_token: str | None = Header(None)
    ) -> dict[str, str]:
        require_csrf(x_csrf_token)
        if payload.mode == "formal":
            raise HTTPException(
                status_code=403, detail="formal submission is disabled in scan-only phase"
            )
        if action not in {
            "scan",
            "simulate",
            "pause",
            "resume",
            "stop",
            "start",
            "reverify",
            "initialize-login",
        }:
            raise HTTPException(status_code=404, detail="unknown local control")
        try:
            await dependencies.control(action)
        except ContractProfileUnavailable as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        app.state.control_state = action
        return {"state": action, "mode": payload.mode}

    return app


def run(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Ozon scan-only local client")
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    uvicorn.run(create_app(AppSettings(data_dir=args.data_dir)), host="127.0.0.1", port=8765)


if __name__ == "__main__":
    run()
