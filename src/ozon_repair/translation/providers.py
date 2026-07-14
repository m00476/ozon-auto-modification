"""HTTP adapters for configured translation providers."""

from collections.abc import Callable
from typing import Protocol

import httpx

from ozon_repair.security.secrets import SecretStore


class TranslationProvider(Protocol):
    name: str

    async def translate(self, text: str, source_lang: str, target_lang: str) -> str: ...


class TranslationProviderError(RuntimeError):
    """A provider could not return a usable translation."""


ClientFactory = Callable[..., httpx.AsyncClient]
_TIMEOUT = httpx.Timeout(timeout=15.0, connect=5.0, read=10.0)


class DeepLTranslationProvider:
    name = "deepl"

    def __init__(
        self, secrets: SecretStore, *, client_factory: ClientFactory = httpx.AsyncClient
    ) -> None:
        self._secrets = secrets
        self._client_factory = client_factory

    async def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        api_key = self._secrets.get("deepl_api_key")
        if not api_key:
            raise TranslationProviderError("DeepL API key is not configured")
        try:
            async with self._client_factory(timeout=_TIMEOUT) as client:
                response = await client.post(
                    "https://api.deepl.com/v2/translate",
                    headers={"Authorization": f"DeepL-Auth-Key {api_key}"},
                    json={"text": [text], "source_lang": source_lang, "target_lang": target_lang},
                )
                response.raise_for_status()
                translated = response.json()["translations"][0]["text"]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            raise TranslationProviderError("DeepL translation failed") from error
        if not isinstance(translated, str):
            raise TranslationProviderError("DeepL returned a non-text translation")
        return translated


class GoogleTranslationProvider:
    name = "google"

    def __init__(
        self, secrets: SecretStore, *, client_factory: ClientFactory = httpx.AsyncClient
    ) -> None:
        self._secrets = secrets
        self._client_factory = client_factory

    async def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        api_key = self._secrets.get("google_translate_api_key")
        if not api_key:
            raise TranslationProviderError("Google Translation API key is not configured")
        try:
            async with self._client_factory(timeout=_TIMEOUT) as client:
                response = await client.post(
                    "https://translation.googleapis.com/language/translate/v2",
                    params={"key": api_key},
                    json={
                        "q": text,
                        "source": source_lang,
                        "target": target_lang,
                        "format": "text",
                    },
                )
                response.raise_for_status()
                translated = response.json()["data"]["translations"][0]["translatedText"]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            raise TranslationProviderError("Google translation failed") from error
        if not isinstance(translated, str):
            raise TranslationProviderError("Google returned a non-text translation")
        return translated
