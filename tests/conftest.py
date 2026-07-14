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


class FakeTransport:
    """Deterministic, redacted transport used by scanner tests."""

    def __init__(self) -> None:
        self._responses: list[dict] = []
        self._repeated_cursor: str | None = None
        self.requests: list[dict] = []

    def queue_fixture(self, name: str) -> None:
        self._responses.append(load_json_fixture(name))

    def queue_response(self, response: dict) -> None:
        self._responses.append(response)

    def repeat_cursor(self, cursor: str) -> None:
        self._repeated_cursor = cursor

    async def post_list_by_filter(self, body: dict, *, company_id: str) -> dict:
        self.requests.append(body)
        if self._repeated_cursor is not None:
            return {
                "total_items": 1,
                "cursor": self._repeated_cursor,
                "products": [
                    {
                        "company_id": company_id,
                        "item_id": "item-loop",
                        "part_errors": {"errors": []},
                    }
                ],
            }
        return self._responses.pop(0)


@pytest.fixture
def fake_transport() -> FakeTransport:
    return FakeTransport()
