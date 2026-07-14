import json
from pathlib import Path

import pytest

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def load_json_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def title_error() -> dict:
    return load_json_fixture("list_by_filter_title_and_image.json")["products"][0]["part_errors"][
        "errors"
    ][0]


@pytest.fixture
def image_error() -> dict:
    return load_json_fixture("list_by_filter_title_and_image.json")["products"][0]["part_errors"][
        "errors"
    ][1]


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self._visible_text: set[str] = set()

    def set_visible_text(self, text: str) -> None:
        self._visible_text.add(text)

    async def has_visible_text(self, text: str) -> bool:
        return text in self._visible_text


@pytest.fixture
def fake_page() -> FakePage:
    return FakePage()
