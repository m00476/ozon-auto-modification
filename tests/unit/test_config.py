from pathlib import Path

import pytest
from pydantic import ValidationError

from ozon_repair.config import AppSettings


def test_settings_reject_non_local_bind(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        AppSettings(data_dir=tmp_path, host="0.0.0.0")


def test_settings_accepts_localhost(tmp_path: Path) -> None:
    assert AppSettings(data_dir=tmp_path, host="localhost").host == "localhost"


def test_real_contract_diagnostic_requires_submission_enablement(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="requires submission_enabled"):
        AppSettings(data_dir=tmp_path, real_contract_diagnostic=True)


def test_real_contract_diagnostic_accepts_double_opt_in(tmp_path: Path) -> None:
    settings = AppSettings(
        data_dir=tmp_path,
        submission_enabled=True,
        real_contract_diagnostic=True,
    )

    assert settings.real_contract_diagnostic is True
