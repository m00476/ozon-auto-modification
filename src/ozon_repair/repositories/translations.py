"""Translation vocabulary persistence boundary."""

import sqlite3
from collections.abc import Callable


class TranslationRepository:
    def __init__(self, connection_factory: Callable[[], sqlite3.Connection]) -> None:
        self._connection_factory = connection_factory
