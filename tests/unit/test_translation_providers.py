import json

import httpx
import pytest

from ozon_repair.security.secrets import MemorySecretStore
from ozon_repair.translation.providers import DeepLTranslationProvider, GoogleTranslationProvider


def make_client_factory(handler):  # type: ignore[no-untyped-def]
    def factory(*, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)

    return factory


@pytest.mark.asyncio
async def test_deepl_posts_russian_translation_with_secret_store_key() -> None:
    seen: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"translations": [{"text": "Оборудование"}]})

    secrets = MemorySecretStore()
    secrets.set("deepl_api_key", "secret-key")
    provider = DeepLTranslationProvider(secrets, client_factory=make_client_factory(handler))

    assert await provider.translate("粉末喷涂设备", "ZH", "RU") == "Оборудование"
    assert seen == {
        "url": "https://api.deepl.com/v2/translate",
        "authorization": "DeepL-Auth-Key secret-key",
        "body": {"text": ["粉末喷涂设备"], "source_lang": "ZH", "target_lang": "RU"},
    }


@pytest.mark.asyncio
async def test_google_posts_chinese_to_russian_with_secret_store_key() -> None:
    seen: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"data": {"translations": [{"translatedText": "Название"}]}},
        )

    secrets = MemorySecretStore()
    secrets.set("google_translate_api_key", "google-secret")
    provider = GoogleTranslationProvider(secrets, client_factory=make_client_factory(handler))

    assert await provider.translate("粉末喷涂设备", "zh-CN", "ru") == "Название"
    assert seen == {
        "url": "https://translation.googleapis.com/language/translate/v2?key=google-secret",
        "body": {"q": "粉末喷涂设备", "source": "zh-CN", "target": "ru", "format": "text"},
    }
