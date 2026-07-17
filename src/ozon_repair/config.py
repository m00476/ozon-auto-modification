"""Validated, non-secret configuration for the localhost application."""

from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator


class AppSettings(BaseModel):
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    schedule_time: str = "08:00"
    max_parallel_accounts: int = Field(default=1, ge=1)
    max_submissions_per_account: int = Field(default=50, ge=1)
    max_daily_submissions: int = Field(default=200, ge=1)
    new_translation_sample_rate: float = Field(default=0.05, ge=0, le=1)
    log_retention_days: int = Field(default=30, ge=1)
    submission_enabled: bool = False
    real_contract_diagnostic: bool = False

    @field_validator("host")
    @classmethod
    def local_host_only(cls, value: str) -> str:
        if value not in {"127.0.0.1", "localhost"}:
            raise ValueError("host must be 127.0.0.1 or localhost")
        return value

    @model_validator(mode="after")
    def diagnostic_requires_submission(self) -> "AppSettings":
        if self.real_contract_diagnostic and not self.submission_enabled:
            raise ValueError("real contract diagnostic requires submission_enabled")
        return self
