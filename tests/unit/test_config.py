from pathlib import Path

import pytest
from pydantic import ValidationError

from ozon_repair.config import AppSettings


def test_settings_reject_non_local_bind(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        AppSettings(data_dir=tmp_path, host="0.0.0.0")


def test_settings_accepts_localhost(tmp_path: Path) -> None:
    assert AppSettings(data_dir=tmp_path, host="localhost").host == "localhost"
