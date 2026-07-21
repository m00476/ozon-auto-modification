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
from ozon_repair.error_contract.guard import ReadOnlyDiscoveryGuard, WriteRequestBlocked
from ozon_repair.error_contract.models import (
    BlockedRequestDiagnostic,
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
    PageErrorEvidence,
    ResponseCandidate,
    blocked_request_diagnostic,
)
from ozon_repair.error_contract.observer import (
    ObservationBuffer,
    SellerErrorNetworkObserver,
    SellerResponseObservationError,
)
from ozon_repair.error_contract.page_reader import (
    PageEvidenceError,
    SellerPageEvidenceReader,
)
from ozon_repair.error_contract.service import (
    ErrorContractDiscoveryFailed,
    ErrorContractDiscoveryRejected,
    ErrorContractDiscoveryService,
    SellerErrorListNavigator,
)

__all__ = [
    "BlockedRequestDiagnostic",
    "ComparisonResult",
    "ContractEvaluation",
    "DiscoverySample",
    "EvidenceExtractionError",
    "ErrorContractDiscoveryFailed",
    "ErrorContractDiscoveryRejected",
    "ErrorContractDiscoveryService",
    "PageErrorEvidence",
    "ObservationBuffer",
    "PageEvidenceError",
    "ReadOnlyDiscoveryGuard",
    "ResponseCandidate",
    "SellerErrorNetworkObserver",
    "SellerErrorListNavigator",
    "SellerPageEvidenceReader",
    "SellerResponseObservationError",
    "TitleErrorEvidenceExtractor",
    "WriteRequestBlocked",
    "blocked_request_diagnostic",
    "contains_title_keyword",
    "evaluate_contract",
    "normalize_error_text",
    "template_json_path",
    "template_response_path",
]
