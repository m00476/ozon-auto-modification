"""Secret-store interfaces backed by Windows Credential Manager in production."""

from dataclasses import dataclass, field
from typing import Protocol

import keyring


class SecretStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


@dataclass
class KeyringSecretStore:
    service_name: str = "ozon-title-repair"

    def get(self, name: str) -> str | None:
        return keyring.get_password(self.service_name, name)

    def set(self, name: str, value: str) -> None:
        keyring.set_password(self.service_name, name, value)

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(self.service_name, name)
        except keyring.errors.PasswordDeleteError:
            return


@dataclass
class MemorySecretStore:
    _values: dict[str, str] = field(default_factory=dict, repr=False)

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> None:
        self._values[name] = value

    def delete(self, name: str) -> None:
        self._values.pop(name, None)
