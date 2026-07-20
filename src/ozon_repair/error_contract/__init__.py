"""Public pure-model API for Seller error contract discovery."""

from ozon_repair.error_contract.evaluator import (
    contains_title_keyword,
    evaluate_contract,
    normalize_error_text,
    template_json_path,
    template_response_path,
)
from ozon_repair.error_contract.extractor import (
    EvidenceExtractionError,
    TitleErrorEvidenceExtractor,
)
from ozon_repair.error_contract.models import (
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
    PageErrorEvidence,
    ResponseCandidate,
)

__all__ = [
    "ComparisonResult",
    "ContractEvaluation",
    "DiscoverySample",
    "EvidenceExtractionError",
    "PageErrorEvidence",
    "ResponseCandidate",
    "TitleErrorEvidenceExtractor",
    "contains_title_keyword",
    "evaluate_contract",
    "normalize_error_text",
    "template_json_path",
    "template_response_path",
]
