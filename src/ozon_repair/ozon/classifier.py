"""Conservative title-error classification without free-text guessing."""

from dataclasses import dataclass

from ozon_repair.domain.rules import (
    ALLOWED_ERROR_CODES,
    APPROVED_TITLE_PATTERNS,
    EXCLUDED_ATTRIBUTE_NAMES,
    EXCLUDED_TERMS,
    TITLE_RULE_VERSION,
)


@dataclass(frozen=True)
class ClassificationDecision:
    supported: bool
    reason: str
    rule_version: str | None = None


class TitleErrorClassifier:
    def classify(self, error: dict) -> ClassificationDecision:
        attribute_name = str(error.get("attribute_name", ""))
        description = str(error.get("description", "")).casefold()
        is_excluded = attribute_name in EXCLUDED_ATTRIBUTE_NAMES or any(
            term in description for term in EXCLUDED_TERMS
        )
        if is_excluded:
            return ClassificationDecision(False, "excluded_non_title_attribute")
        if error.get("code") not in ALLOWED_ERROR_CODES:
            return ClassificationDecision(False, "unsupported_error_code")
        strong_match = error.get("attribute_id") == 4180 or attribute_name == "名称"
        whitelisted_message = any(pattern in description for pattern in APPROVED_TITLE_PATTERNS)
        if strong_match or whitelisted_message:
            return ClassificationDecision(True, "approved_title_error", TITLE_RULE_VERSION)
        return ClassificationDecision(False, "insufficient_title_evidence")
