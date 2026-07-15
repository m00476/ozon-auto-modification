from dataclasses import dataclass

from ozon_repair.candidates.manual_vocabulary import VERSION, entries
from ozon_repair.candidates.service import CandidateGenerationResult, CandidateGenerationService
from ozon_repair.domain.models import ScanTarget


@dataclass
class RecordingRepository:
    generated: tuple | None = None
    previewed: ScanTarget | None = None

    def generate(self, target, vocabulary, *, vocabulary_version):
        self.generated = (target, vocabulary, vocabulary_version)
        return CandidateGenerationResult(1, 2, 2, 0)

    def preview(self, target):
        self.previewed = target
        return {
            "notice": "尚未批准提交",
            "vocabulary_version": "old-version",
            "summary": [],
            "tasks": [],
        }


def test_service_uses_manual_vocabulary_and_version() -> None:
    repository = RecordingRepository()
    target = ScanTarget(1, 10)

    result = CandidateGenerationService(repository).generate(target)

    assert result == CandidateGenerationResult(categories=1, tasks=2, created=2, reused=0)
    assert repository.generated == (target, entries(), VERSION)


def test_service_preview_preserves_repository_vocabulary_version() -> None:
    repository = RecordingRepository()
    target = ScanTarget(1, 10)

    result = CandidateGenerationService(repository).preview(target)

    assert repository.previewed == target
    assert result["vocabulary_version"] == "old-version"
