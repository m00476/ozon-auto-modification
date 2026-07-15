"""Local-only candidate generation orchestration."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from ozon_repair.candidates.manual_vocabulary import VERSION, entries
from ozon_repair.domain.models import ScanTarget


@dataclass(frozen=True)
class CandidateGenerationResult:
    categories: int
    tasks: int
    created: int
    reused: int


class CandidateGenerationConflict(ValueError):
    """Raised when local candidate inputs are incomplete or inconsistent."""


class CandidateStore(Protocol):
    def generate(
        self,
        target: ScanTarget,
        vocabulary: Mapping[str, str],
        *,
        vocabulary_version: str,
    ) -> CandidateGenerationResult: ...

    def preview(self, target: ScanTarget) -> dict[str, object]: ...


class CandidateGenerationService:
    def __init__(self, repository: CandidateStore) -> None:
        self._repository = repository

    def generate(self, target: ScanTarget) -> CandidateGenerationResult:
        return self._repository.generate(
            target,
            entries(),
            vocabulary_version=VERSION,
        )

    def preview(self, target: ScanTarget) -> dict[str, object]:
        result = self._repository.preview(target)
        result["vocabulary_version"] = VERSION
        return result
