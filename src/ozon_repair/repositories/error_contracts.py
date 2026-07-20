"""Atomic isolated persistence for Seller page error-contract evidence."""

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ozon_repair.domain.models import ScanTarget
from ozon_repair.error_contract.evaluator import (
    contains_title_keyword,
    evaluate_contract,
    normalize_error_text,
)
from ozon_repair.error_contract.models import (
    ComparisonResult,
    ContractEvaluation,
    DiscoverySample,
)


class ErrorContractConflict(RuntimeError):
    """The selected target, evidence, or persistent run state is not safe."""


class ErrorContractRepository:
    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._clock = clock or (lambda: datetime.now(UTC))

    def start(self, target: ScanTarget, requested_samples: int) -> int:
        if requested_samples != 30:
            raise ErrorContractConflict("Error contract requires exactly 30 samples")
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                target_row = connection.execute(
                    """SELECT accounts.enabled, shops.enabled, shops.account_id
                       FROM accounts CROSS JOIN shops
                       WHERE accounts.id=? AND shops.id=?""",
                    (target.account_id, target.shop_id),
                ).fetchone()
                if (
                    target_row is None
                    or not bool(target_row[0])
                    or not bool(target_row[1])
                    or int(target_row[2]) != target.account_id
                ):
                    raise ErrorContractConflict("Error contract target is unavailable")
                try:
                    cursor = connection.execute(
                        """INSERT INTO error_contract_discovery_runs
                           (account_id, shop_id, state, requested_samples, started_at)
                           VALUES (?, ?, 'running', ?, ?)""",
                        (
                            target.account_id,
                            target.shop_id,
                            requested_samples,
                            self._clock().isoformat(),
                        ),
                    )
                except sqlite3.IntegrityError as error:
                    raise ErrorContractConflict(
                        "An error contract run is already active"
                    ) from error
                connection.commit()
                return int(cursor.lastrowid)
            except Exception:
                connection.rollback()
                raise

    def complete(
        self,
        run_id: int,
        samples: tuple[DiscoverySample, ...],
        evaluation: ContractEvaluation,
        *,
        observed_response_count: int,
        candidate_count: int,
    ) -> None:
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                run = connection.execute(
                    """SELECT state, requested_samples
                       FROM error_contract_discovery_runs WHERE id=?""",
                    (run_id,),
                ).fetchone()
                if run is None or run[0] != "running":
                    raise ErrorContractConflict("Error contract run is not running")
                if (
                    observed_response_count < 0
                    or candidate_count < 0
                    or candidate_count < len(samples)
                ):
                    raise ErrorContractConflict(
                        "Error contract observation counts are invalid"
                    )
                if tuple(sample.sample_order for sample in samples) != tuple(
                    range(1, len(samples) + 1)
                ):
                    raise ErrorContractConflict("Error contract sample order is invalid")

                recomputed = evaluate_contract(samples, int(run[1]))
                if evaluation != recomputed:
                    raise ErrorContractConflict(
                        "Error contract evaluation does not match evidence"
                    )
                if evaluation.state not in {
                    "validated",
                    "rejected",
                    "insufficient_samples",
                }:
                    raise ErrorContractConflict("Error contract evaluation state is invalid")
                if evaluation.state == "validated" and (
                    len(samples) != 30 or evaluation.fingerprint_sha256 is None
                ):
                    raise ErrorContractConflict(
                        "Error contract evaluation does not match evidence"
                    )

                now = self._clock().isoformat()
                contract_path = (
                    None
                    if recomputed.path is None
                    else self._clean_response_path(recomputed.path)
                )
                for sample in samples:
                    comparison, interface_text, page_text = self._normalized_sample(sample)
                    if sample.comparison_result != comparison:
                        raise ErrorContractConflict(
                            "Error contract sample comparison does not match evidence"
                        )
                    connection.execute(
                        """INSERT INTO error_contract_discovery_samples
                           (run_id, sample_order, item_id, offer_id, response_method,
                            response_path, response_field_path, interface_error_text,
                            page_error_text, interface_text_sha256, page_text_sha256,
                            comparison_result, contains_title_keyword, error_code,
                            attribute_id, error_field, observed_at, comparison_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            run_id,
                            sample.sample_order,
                            sample.item_id.strip(),
                            sample.offer_id.strip(),
                            sample.response_method.strip(),
                            self._clean_response_path(sample.response_path),
                            sample.response_field_path.strip(),
                            interface_text,
                            None if sample.page_error_text is None else page_text,
                            self._sha256(interface_text),
                            (
                                None
                                if sample.page_error_text is None
                                else self._sha256(page_text)
                            ),
                            comparison.value,
                            int(contains_title_keyword(interface_text)),
                            sample.error_code,
                            sample.attribute_id,
                            sample.error_field,
                            now,
                            now,
                        ),
                    )

                cursor = connection.execute(
                    """UPDATE error_contract_discovery_runs
                       SET state=?, observed_response_count=?, candidate_count=?,
                           valid_sample_count=?, matched_count=?, mismatch_count=?,
                           missing_count=?, contract_method=?, contract_path=?,
                           response_field_path=?, contract_fingerprint_sha256=?,
                           completed_at=?
                       WHERE id=? AND state='running'""",
                    (
                        evaluation.state,
                        observed_response_count,
                        candidate_count,
                        recomputed.valid_sample_count,
                        recomputed.matched_count,
                        recomputed.mismatch_count,
                        recomputed.missing_count,
                        recomputed.method,
                        contract_path,
                        recomputed.field_path,
                        recomputed.fingerprint_sha256,
                        now,
                        run_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ErrorContractConflict("Error contract run is not running")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def fail(self, run_id: int, error_type: str, error_message: str) -> None:
        safe_error_type = str(error_type or "").strip() or "Error"
        safe_error_type = safe_error_type[:128]
        safe_error_message = str(error_message or "")[:1000]
        with closing(self._connection_factory()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """UPDATE error_contract_discovery_runs
                       SET state='failed', completed_at=?, error_type=?, error_message=?
                       WHERE id=? AND state='running'""",
                    (
                        self._clock().isoformat(),
                        safe_error_type,
                        safe_error_message,
                        run_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise ErrorContractConflict("Error contract run is not running")
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def get(self, run_id: int) -> dict[str, object]:
        with closing(self._connection_factory()) as connection:
            run = connection.execute(
                """SELECT id, account_id, shop_id, state, requested_samples,
                          observed_response_count, candidate_count, valid_sample_count,
                          matched_count, mismatch_count, missing_count, contract_method,
                          contract_path, response_field_path,
                          contract_fingerprint_sha256, started_at, completed_at,
                          error_type, error_message
                   FROM error_contract_discovery_runs WHERE id=?""",
                (run_id,),
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            samples = connection.execute(
                """SELECT sample_order, item_id, offer_id, response_method,
                          response_path, response_field_path, interface_text_sha256,
                          page_text_sha256, comparison_result, contains_title_keyword,
                          error_code, attribute_id, error_field, observed_at, comparison_at
                   FROM error_contract_discovery_samples
                   WHERE run_id=? ORDER BY sample_order""",
                (run_id,),
            ).fetchall()
        return {
            "run": dict(run),
            "samples": [self._sample_dict(sample) for sample in samples],
        }

    @staticmethod
    def _normalized_sample(
        sample: DiscoverySample,
    ) -> tuple[ComparisonResult, str, str]:
        interface_text = normalize_error_text(sample.interface_error_text)
        page_text = normalize_error_text(sample.page_error_text or "")
        if not interface_text:
            comparison = ComparisonResult.RESPONSE_MISSING
        elif not page_text:
            comparison = ComparisonResult.PAGE_MISSING
        elif interface_text == page_text:
            comparison = ComparisonResult.MATCHED
        else:
            comparison = ComparisonResult.MISMATCH
        return comparison, interface_text, page_text

    @staticmethod
    def _sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _clean_response_path(value: str) -> str:
        try:
            parsed = urlsplit(value.strip())
        except ValueError as error:
            raise ErrorContractConflict(
                "Error contract response path is invalid"
            ) from error
        if parsed.scheme or parsed.netloc:
            raise ErrorContractConflict("Error contract response path is invalid")
        path = parsed.path
        if not path or not path.startswith("/"):
            raise ErrorContractConflict("Error contract response path is invalid")
        return path

    @staticmethod
    def _sample_dict(row: sqlite3.Row) -> dict[str, object]:
        result = dict(row)
        result["contains_title_keyword"] = bool(result["contains_title_keyword"])
        return result
