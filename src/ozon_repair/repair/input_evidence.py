"""Redacted evidence for controlled title input before a real submit click."""

import hashlib
from dataclasses import dataclass, field

from ozon_repair.repair.worker import PageChanged


class InputStabilityFailed(PageChanged):
    """The controlled title input did not stabilize before any submit click."""

    def __init__(self, message: str, *, evidence: dict[str, object]) -> None:
        super().__init__(message)
        self.evidence = evidence


@dataclass
class InputTrace:
    """Build bounded evidence without exposing observed title values."""

    original: str
    candidate: str
    samples: list[dict[str, object]] = field(default_factory=list)
    required_consecutive_matches: int = 5

    _STAGES = {"after_clear", "after_typing", "stability_sample"}

    def add(
        self,
        stage: str,
        value: str,
        *,
        sample_index: int,
        consecutive_matches: int,
    ) -> None:
        if stage not in self._STAGES:
            raise ValueError("unsupported input evidence stage")
        self.samples.append(
            {
                "stage": stage,
                "length": len(value),
                "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
                "equals_original": value == self.original,
                "equals_candidate": value == self.candidate,
                "is_empty": value == "",
                "sample_index": sample_index,
                "consecutive_matches": consecutive_matches,
            }
        )

    def evidence(
        self,
        *,
        item_id: str,
        offer_id: str,
        submit_clicked: bool,
        failure_reason: str | None,
    ) -> dict[str, object]:
        return {
            "item_id": item_id,
            "offer_id": offer_id,
            "required_consecutive_matches": self.required_consecutive_matches,
            "submit_clicked": submit_clicked,
            "failure_reason": failure_reason,
            "samples": list(self.samples),
        }
