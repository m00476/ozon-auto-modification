import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ozon_repair.db import create_connection_factory, migrate
from ozon_repair.domain.models import ScanTarget
from ozon_repair.error_contract.evaluator import evaluate_contract, normalize_error_text
from ozon_repair.error_contract.models import ComparisonResult, DiscoverySample
from ozon_repair.repositories.error_contracts import (
    ErrorContractConflict,
    ErrorContractRepository,
)

NOW = datetime(2026, 7, 20, 3, 4, 5, tzinfo=UTC)


def _sample(
    order: int,
    *,
    interface_text: str = "  名称   错误  ",
    page_text: str | None = "名称 错误",
    comparison: ComparisonResult = ComparisonResult.MATCHED,
) -> DiscoverySample:
    return DiscoverySample(
        sample_order=order,
        item_id=f"item-{order}",
        offer_id=f"offer-{order}",
        response_method="post",
        response_path=f"/api/items/{1000 + order}/errors?trace=secret",
        response_field_path=f"$.items[{order - 1}].error.message",
        interface_error_text=interface_text,
        page_error_text=page_text,
        comparison_result=comparison,
        error_code="title_error",
        attribute_id="4180",
        error_field="name",
    )


def _samples(count: int = 30) -> tuple[DiscoverySample, ...]:
    return tuple(_sample(order) for order in range(1, count + 1))


@pytest.fixture
def repository(tmp_path):  # type: ignore[no-untyped-def]
    factory = create_connection_factory(tmp_path / "repair.sqlite3")
    with factory() as connection:
        migrate(connection)
        connection.execute(
            """INSERT INTO accounts
               (id, account_code, email_hint, user_data_dir, status, enabled, created_at)
               VALUES (1, 'account-1', 'masked', 'profiles/account-1',
                       'authenticated', 1, '2026-07-20T00:00:00+00:00'),
                      (2, 'account-2', 'masked', 'profiles/account-2',
                       'authenticated', 0, '2026-07-20T00:00:00+00:00')"""
        )
        connection.execute(
            """INSERT INTO shops(id, account_id, company_id, display_name, enabled)
               VALUES (1, 1, 'company-1', 'shop-1', 1),
                      (2, 1, 'company-2', 'shop-2', 1),
                      (3, 2, 'company-3', 'shop-3', 1),
                      (4, 1, 'company-4', 'shop-4', 0)"""
        )
    return factory, ErrorContractRepository(factory, clock=lambda: NOW)


def _advance_to_finalizing(
    repo: ErrorContractRepository,
    run_id: int,
    samples: tuple[DiscoverySample, ...],
    *,
    observed_response_count: int,
) -> None:
    evaluation = evaluate_contract(samples, 30)
    candidate_count = len(samples)
    repo.update_progress(
        run_id,
        "filtering",
        observed_response_count,
        candidate_count,
        0,
        0,
        0,
        0,
    )
    if samples:
        repo.update_progress(
            run_id,
            "page_comparison",
            observed_response_count,
            candidate_count,
            evaluation.valid_sample_count,
            evaluation.matched_count,
            evaluation.mismatch_count,
            evaluation.missing_count,
        )
    repo.update_progress(
        run_id,
        "finalizing",
        observed_response_count,
        candidate_count,
        evaluation.valid_sample_count,
        evaluation.matched_count,
        evaluation.mismatch_count,
        evaluation.missing_count,
    )


def _old_table_counts(factory) -> dict[str, int]:  # type: ignore[no-untyped-def]
    with factory() as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'error_contract_discovery_%'"
            )
        ]
        return {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }


def test_start_complete_and_get_persist_only_normalized_isolated_evidence(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    before = _old_table_counts(factory)
    samples = _samples()
    evaluation = evaluate_contract(samples, 30)

    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=31)
    repo.complete(
        run_id,
        samples,
        evaluation,
        observed_response_count=31,
        candidate_count=30,
    )
    detail = repo.get(run_id)

    assert _old_table_counts(factory) == before
    assert detail["run"] == {
        "id": run_id,
        "account_id": 1,
        "shop_id": 1,
        "state": "validated",
        "stage": "finished",
        "requested_samples": 30,
        "observed_response_count": 31,
        "candidate_count": 30,
        "valid_sample_count": 30,
        "matched_count": 30,
        "mismatch_count": 0,
        "missing_count": 0,
        "contract_method": "POST",
        "contract_path": "/api/items/{id}/errors",
        "response_field_path": "$.items[*].error.message",
        "contract_fingerprint_sha256": evaluation.fingerprint_sha256,
        "started_at": NOW.isoformat(),
        "completed_at": NOW.isoformat(),
        "error_type": None,
        "error_message": None,
        "blocked_request_method": None,
        "blocked_request_path": None,
    }
    assert [row["sample_order"] for row in detail["samples"]] == list(range(1, 31))
    first = detail["samples"][0]
    normalized = normalize_error_text(samples[0].interface_error_text)
    assert first["interface_text_sha256"] == hashlib.sha256(normalized.encode()).hexdigest()
    assert first["page_text_sha256"] == first["interface_text_sha256"]
    assert first["contains_title_keyword"] is True
    assert first["comparison_result"] == "matched"
    assert first["observed_at"] == NOW.isoformat()
    assert first["comparison_at"] == NOW.isoformat()
    assert first["response_path"] == "/api/items/1001/errors"
    assert not any("raw" in key or "cookie" in key or "token" in key for key in first)
    assert first["interface_error_text"] == normalized
    assert first["page_error_text"] == normalized
    assert "raw_response" not in first
    assert "headers" not in first
    with factory() as connection:
        stored_path = connection.execute(
            "SELECT response_path FROM error_contract_discovery_samples "
            "WHERE run_id=? AND sample_order=1",
            (run_id,),
        ).fetchone()[0]
        stored_samples = connection.execute(
            """SELECT sample_order, item_id, offer_id, response_method,
                      response_path, response_field_path, interface_error_text,
                      page_error_text, comparison_result, error_code,
                      attribute_id, error_field
               FROM error_contract_discovery_samples
               WHERE run_id=? ORDER BY sample_order""",
            (run_id,),
        ).fetchall()
    assert stored_path == "/api/items/1001/errors"
    assert "secret" not in stored_path
    reconstructed = tuple(
        DiscoverySample(
            sample_order=row["sample_order"],
            item_id=row["item_id"],
            offer_id=row["offer_id"],
            response_method=row["response_method"],
            response_path=row["response_path"],
            response_field_path=row["response_field_path"],
            interface_error_text=row["interface_error_text"],
            page_error_text=row["page_error_text"],
            comparison_result=ComparisonResult(row["comparison_result"]),
            error_code=row["error_code"],
            attribute_id=row["attribute_id"],
            error_field=row["error_field"],
        )
        for row in stored_samples
    )
    rebuilt_evaluation = evaluate_contract(reconstructed, 30)
    assert rebuilt_evaluation.state == "validated"
    assert rebuilt_evaluation.fingerprint_sha256 == detail["run"][
        "contract_fingerprint_sha256"
    ]


@pytest.mark.parametrize(
    "target",
    [ScanTarget(404, 1), ScanTarget(1, 404), ScanTarget(2, 3), ScanTarget(1, 3), ScanTarget(1, 4)],
)
def test_start_rejects_missing_disabled_or_cross_account_target(repository, target) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    with pytest.raises(ErrorContractConflict, match="^Error contract target is unavailable$"):
        repo.start(target, 30)


def test_start_requires_exactly_thirty_and_one_running_run_per_account(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    with pytest.raises(ErrorContractConflict, match="^Error contract requires exactly 30 samples$"):
        repo.start(ScanTarget(1, 1), 29)
    repo.start(ScanTarget(1, 1), 30)
    with pytest.raises(ErrorContractConflict, match="^An error contract run is already active$"):
        repo.start(ScanTarget(1, 2), 30)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda evaluation: replace(evaluation, matched_count=29),
        lambda evaluation: replace(evaluation, state="rejected"),
        lambda evaluation: replace(evaluation, fingerprint_sha256="0" * 64),
    ],
)
def test_complete_recomputes_and_rejects_tampered_evaluation(repository, mutation) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    samples = _samples()
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=30)

    with pytest.raises(
        ErrorContractConflict,
        match="^Error contract evaluation does not match evidence$",
    ):
        repo.complete(
            run_id,
            samples,
            mutation(evaluate_contract(samples, 30)),
            observed_response_count=30,
            candidate_count=30,
        )

    assert repo.get(run_id)["run"]["state"] == "running"
    assert repo.get(run_id)["samples"] == []
    with factory() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples"
        ).fetchone()[0]
        assert count == 0


def test_complete_rejects_tampered_sample_enum_without_leaking_text(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = (
        _sample(1),
        _sample(2, comparison=ComparisonResult.MISMATCH),
    )
    evaluation = evaluate_contract(samples, 30)
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=2)

    with pytest.raises(ErrorContractConflict) as caught:
        repo.complete(
            run_id,
            samples,
            evaluation,
            observed_response_count=2,
            candidate_count=2,
        )

    assert str(caught.value) == "Error contract sample comparison does not match evidence"
    assert samples[1].interface_error_text not in str(caught.value)
    detail = repo.get(run_id)
    assert detail["run"]["stage"] == "finalizing"
    assert detail["samples"] == []


@pytest.mark.parametrize(
    ("observed", "candidates", "message"),
    [
        (-1, 30, "observation counts are invalid"),
        (30, -1, "observation counts are invalid"),
        (30, 29, "does not match finalizing progress"),
    ],
)
def test_complete_rejects_invalid_observation_counts(
    repository, observed, candidates, message
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = _samples()
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=30)
    with pytest.raises(
        ErrorContractConflict,
        match=message,
    ):
        repo.complete(
            run_id,
            samples,
            evaluate_contract(samples, 30),
            observed_response_count=observed,
            candidate_count=candidates,
        )


def test_complete_is_atomic_when_database_unique_constraint_rejects_sample(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    duplicate = replace(_sample(2), item_id="item-1")
    samples = (_sample(1), duplicate)
    evaluation = evaluate_contract(samples, 30)
    assert evaluation.state == "rejected"
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=2)

    with pytest.raises(ErrorContractConflict):
        repo.complete(
            run_id,
            samples,
            evaluation,
            observed_response_count=2,
            candidate_count=2,
        )

    with factory() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples"
        ).fetchone()[0]
        assert count == 0
        assert connection.execute(
            "SELECT state FROM error_contract_discovery_runs WHERE id=?", (run_id,)
        ).fetchone()[0] == "running"


def test_complete_persists_evaluator_terminal_states_and_counts(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = (
        _sample(1),
        _sample(
            2,
            interface_text="标题接口",
            page_text="标题页面",
            comparison=ComparisonResult.MISMATCH,
        ),
        _sample(3, page_text=None, comparison=ComparisonResult.PAGE_MISSING),
    )
    evaluation = evaluate_contract(samples, 30)
    assert evaluation.state == "rejected"
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=3)
    repo.complete(
        run_id,
        samples,
        evaluation,
        observed_response_count=3,
        candidate_count=3,
    )

    run = repo.get(run_id)["run"]
    assert (run["state"], run["matched_count"], run["mismatch_count"], run["missing_count"]) == (
        "rejected",
        1,
        1,
        1,
    )


def test_complete_persists_missing_response_as_rejected_evidence(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = (
        _sample(
            1,
            interface_text=" \t ",
            page_text="名称 页面错误",
            comparison=ComparisonResult.RESPONSE_MISSING,
        ),
    )
    evaluation = evaluate_contract(samples, 30)
    assert evaluation.state == "rejected"
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=1)

    repo.complete(
        run_id,
        samples,
        evaluation,
        observed_response_count=1,
        candidate_count=1,
    )
    detail = repo.get(run_id)

    assert detail["run"]["state"] == "rejected"
    assert detail["run"]["missing_count"] == 1
    assert detail["run"]["completed_at"] == NOW.isoformat()
    assert detail["samples"] == [
        {
            "sample_order": 1,
            "item_id": "item-1",
            "offer_id": "offer-1",
                "response_method": "post",
                "response_path": "/api/items/1001/errors",
                "response_field_path": "$.items[0].error.message",
                "interface_error_text": "",
                "page_error_text": "名称 页面错误",
                "interface_text_sha256": hashlib.sha256(b"").hexdigest(),
            "page_text_sha256": hashlib.sha256("名称 页面错误".encode()).hexdigest(),
            "comparison_result": "response_missing",
            "contains_title_keyword": False,
            "error_code": "title_error",
            "attribute_id": "4180",
            "error_field": "name",
            "observed_at": NOW.isoformat(),
            "comparison_at": NOW.isoformat(),
        }
    ]


def test_fail_terminalizes_details_and_releases_active_account(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    before = _old_table_counts(factory)
    run_id = repo.start(ScanTarget(1, 1), 30)

    repo.fail(run_id, "   ", "x" * 1200)
    run = repo.get(run_id)["run"]
    assert run["state"] == "failed"
    assert run["completed_at"] == NOW.isoformat()
    assert run["error_type"] == "Error"
    assert run["error_message"] == "x" * 1000
    assert len(run["error_type"]) <= 128
    assert len(run["error_message"]) <= 1000
    next_run_id = repo.start(ScanTarget(1, 2), 30)
    assert next_run_id != run_id
    with pytest.raises(ErrorContractConflict, match="^Error contract run is not running$"):
        repo.fail(run_id, "Again", "safe")
    with pytest.raises(ErrorContractConflict, match="^Error contract run is not running$"):
        repo.complete(
            run_id,
            (),
            evaluate_contract((), 30),
            observed_response_count=0,
            candidate_count=0,
        )
    assert _old_table_counts(factory) == before


def test_fail_strips_and_truncates_long_error_type(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)

    repo.fail(run_id, f"  {'T' * 200}  ", "safe")

    run = repo.get(run_id)["run"]
    assert run["state"] == "failed"
    assert run["error_type"] == "T" * 128


def test_fail_persists_safe_blocked_request_diagnostic(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)

    repo.fail(
        run_id,
        "write_request_blocked",
        "seller write request was blocked",
        blocked_request_method="post",
        blocked_request_path="/api/example",
    )

    run = repo.get(run_id)["run"]
    assert run["blocked_request_method"] == "POST"
    assert run["blocked_request_path"] == "/api/example"
    assert run["error_message"] == "seller write request was blocked"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/example"),
        ("POST", "api/example"),
        ("POST", "//seller.ozon.ru/api/example"),
        ("POST", "/api/example?token=secret"),
        ("POST", "/api/example#fragment"),
        ("POST", "/api\\example"),
        ("POST", "/https://seller.ozon.ru/api/example"),
        ("POST", "/api/%3Ftoken"),
        ("POST", "/user@example/api"),
        ("POST", "/api/example\x00secret"),
        (None, "/api/example"),
        ("POST", None),
    ],
)
def test_fail_discards_unsafe_blocked_request_diagnostic(
    repository, method: object, path: object
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)

    repo.fail(
        run_id,
        "write_request_blocked",
        "seller write request was blocked",
        blocked_request_method=method,
        blocked_request_path=path,
    )

    run = repo.get(run_id)["run"]
    assert run["state"] == "failed"
    assert run["blocked_request_method"] is None
    assert run["blocked_request_path"] is None
    assert run["error_message"] == "seller write request was blocked"


def test_complete_rejects_validated_full_url_contract_and_rolls_back(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    samples = tuple(
        replace(
            _sample(order),
            response_path=(
                f"https://user@seller.ozon.ru/api/items/{1000 + order}/errors"
                "?trace=secret#private"
            ),
        )
        for order in range(1, 31)
    )
    evaluation = evaluate_contract(samples, 30)
    assert evaluation.state == "validated"
    assert evaluation.fingerprint_sha256 is not None
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=30)

    with pytest.raises(
        ErrorContractConflict,
        match="^Error contract response path is invalid$",
    ):
        repo.complete(
            run_id,
            samples,
            evaluation,
            observed_response_count=30,
            candidate_count=30,
        )

    detail = repo.get(run_id)
    assert detail["run"]["state"] == "running"
    assert detail["run"]["contract_path"] is None
    assert detail["run"]["contract_fingerprint_sha256"] is None
    assert detail["samples"] == []
    with factory() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples WHERE run_id=?",
            (run_id,),
        ).fetchone()[0] == 0


@pytest.mark.parametrize("response_path", ["", "relative/path", "https://seller.ozon.ru"])
def test_complete_rejects_response_path_without_absolute_path(repository, response_path) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = (replace(_sample(1), response_path=response_path),)
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=1)

    with pytest.raises(
        ErrorContractConflict,
        match="^Error contract response path is invalid$",
    ):
        repo.complete(
            run_id,
            samples,
            evaluate_contract(samples, 30),
            observed_response_count=1,
            candidate_count=1,
        )

    assert repo.get(run_id)["run"]["state"] == "running"


def test_sample_rows_cascade_and_get_missing_raises_key_error(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    samples = (_sample(1),)
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=1)
    repo.complete(
        run_id,
        samples,
        evaluate_contract(samples, 30),
        observed_response_count=1,
        candidate_count=1,
    )
    with factory() as connection:
        connection.execute("DELETE FROM error_contract_discovery_runs WHERE id=?", (run_id,))
        count = connection.execute(
            "SELECT COUNT(*) FROM error_contract_discovery_samples"
        ).fetchone()[0]
        assert count == 0
    with pytest.raises(KeyError) as caught:
        repo.get(run_id)
    assert caught.value.args == (run_id,)


def test_progress_is_atomic_monotonic_and_visible(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 2, 4, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 3, 30, 2, 1, 1, 0)

    run = repo.get(run_id)["run"]
    assert run["stage"] == "page_comparison"
    assert run["observed_response_count"] == 3
    assert run["candidate_count"] == 30
    assert run["valid_sample_count"] == 2
    assert run["matched_count"] == 1
    assert run["mismatch_count"] == 1


@pytest.mark.parametrize(
    ("stage", "counts"),
    [
        ("unknown", (0, 0, 0, 0, 0, 0)),
        ("finished", (0, 0, 0, 0, 0, 0)),
        ("filtering", (-1, 0, 0, 0, 0, 0)),
        ("listening", (1, 1, 0, 0, 0, 0)),
        ("listening", (1, 0, 0, 0, 0, 1)),
        ("filtering", (0, 0, 1, 1, 0, 0)),
        ("filtering", (1, 1, 0, 0, 0, 1)),
        ("page_comparison", (1, 1, 2, 2, 0, 0)),
        ("page_comparison", (1, 1, 1, 1, 1, 0)),
        ("page_comparison", (1, 30, 30, 30, 0, 1)),
        ("page_comparison", (1, 2, 1, 1, 0, 2)),
        ("page_comparison", (0, 0, 0, 0, 0, 0)),
        ("finalizing", (1, 30, 29, 29, 0, 0)),
        ("finalizing", (0, 0, 0, 0, 0, 0)),
    ],
)
def test_progress_rejects_invalid_stage_or_count_relationships(
    repository, stage: str, counts: tuple[int, int, int, int, int, int]
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)

    with pytest.raises(ErrorContractConflict):
        repo.update_progress(run_id, stage, *counts)

    assert repo.get(run_id)["run"]["stage"] == "listening"


def test_progress_accepts_complete_thirty_sample_boundary(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 30, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 1, 30, 30, 29, 1, 0)
    repo.update_progress(run_id, "finalizing", 1, 30, 30, 29, 1, 0)

    run = repo.get(run_id)["run"]
    assert run["stage"] == "finalizing"
    assert run["valid_sample_count"] == run["requested_samples"] == 30


def test_progress_accepts_exhausted_filtering_with_no_candidates(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 0, 0, 0, 0, 0)
    repo.update_progress(run_id, "finalizing", 1, 0, 0, 0, 0, 0)

    assert repo.get(run_id)["run"]["stage"] == "finalizing"


def test_progress_rejects_finalizing_before_all_candidates_are_compared(
    repository,
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 3, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 1, 3, 2, 1, 1, 0)
    before = repo.get(run_id)["run"]

    with pytest.raises(ErrorContractConflict):
        repo.update_progress(run_id, "finalizing", 1, 3, 2, 1, 1, 0)

    assert repo.get(run_id)["run"] == before


def test_progress_rejects_regression_and_terminal_update(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 2, 5, 0, 0, 0, 0)

    with pytest.raises(ErrorContractConflict):
        repo.update_progress(run_id, "listening", 2, 5, 0, 0, 0, 0)
    with pytest.raises(ErrorContractConflict):
        repo.update_progress(run_id, "filtering", 1, 5, 0, 0, 0, 0)

    repo.fail(run_id, "Safe", "safe")
    assert repo.get(run_id)["run"]["stage"] == "finished"
    with pytest.raises(ErrorContractConflict):
        repo.update_progress(run_id, "finalizing", 2, 5, 0, 0, 0, 0)


def test_progress_rollback_preserves_previous_row(repository) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 2, 0, 0, 0, 0)
    before = repo.get(run_id)["run"]
    with factory() as connection:
        connection.execute(
            "CREATE TRIGGER reject_discovery_progress BEFORE UPDATE ON "
            "error_contract_discovery_runs BEGIN SELECT RAISE(ABORT, 'blocked'); END"
        )

    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        repo.update_progress(run_id, "page_comparison", 2, 3, 1, 1, 0, 0)

    assert repo.get(run_id)["run"] == before


def test_complete_cannot_regress_persisted_progress(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = _samples(3)
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 2, 3, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 2, 3, 3, 3, 0, 0)
    repo.update_progress(run_id, "finalizing", 2, 3, 3, 3, 0, 0)

    with pytest.raises(ErrorContractConflict, match="observation counts are invalid"):
        repo.complete(
            run_id,
            samples,
            evaluate_contract(samples, 30),
            observed_response_count=1,
            candidate_count=3,
        )

    assert repo.get(run_id)["run"]["stage"] == "finalizing"


def test_complete_rejects_jump_from_listening_with_forged_candidate_count(
    repository,
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    before = repo.get(run_id)

    with pytest.raises(ErrorContractConflict):
        repo.complete(
            run_id,
            (),
            evaluate_contract((), 30),
            observed_response_count=1,
            candidate_count=30,
        )

    assert repo.get(run_id) == before


def test_complete_rejects_count_drift_from_finalizing_snapshot(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    sample = _sample(1)
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 1, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 1, 1, 1, 1, 0, 0)
    repo.update_progress(run_id, "finalizing", 1, 1, 1, 1, 0, 0)
    before = repo.get(run_id)

    with pytest.raises(ErrorContractConflict):
        repo.complete(
            run_id,
            (sample,),
            evaluate_contract((sample,), 30),
            observed_response_count=2,
            candidate_count=2,
        )

    assert repo.get(run_id) == before


def test_complete_rejects_duplicate_sample_identity_before_insert(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = (_sample(1), replace(_sample(2), item_id="item-1"))
    evaluation = evaluate_contract(samples, 30)
    assert evaluation.state == "rejected"
    run_id = repo.start(ScanTarget(1, 1), 30)
    repo.update_progress(run_id, "filtering", 1, 2, 0, 0, 0, 0)
    repo.update_progress(run_id, "page_comparison", 1, 2, 2, 2, 0, 0)
    repo.update_progress(run_id, "finalizing", 1, 2, 2, 2, 0, 0)
    before = repo.get(run_id)

    with pytest.raises(ErrorContractConflict):
        repo.complete(
            run_id,
            samples,
            evaluation,
            observed_response_count=1,
            candidate_count=2,
        )

    assert repo.get(run_id) == before


@pytest.mark.parametrize("count", [0, 2, 30])
def test_complete_accepts_finalizing_snapshot_boundaries(
    repository, count: int
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    samples = _samples(count)
    evaluation = evaluate_contract(samples, 30)
    run_id = repo.start(ScanTarget(1, 1), 30)
    observed = int(count > 0)
    repo.update_progress(run_id, "filtering", observed, count, 0, 0, 0, 0)
    if count:
        repo.update_progress(run_id, "page_comparison", observed, count, count, count, 0, 0)
    repo.update_progress(run_id, "finalizing", observed, count, count, count, 0, 0)

    repo.complete(
        run_id,
        samples,
        evaluation,
        observed_response_count=observed + 1,
        candidate_count=count,
    )

    run = repo.get(run_id)["run"]
    assert run["state"] == ("validated" if count == 30 else "insufficient_samples")
    assert run["stage"] == "finished"


def test_concurrent_progress_updates_never_commit_a_regression(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)

    def update(count: int) -> str:
        try:
            repo.update_progress(run_id, "filtering", count, count, 0, 0, 0, 0)
        except ErrorContractConflict:
            return "rejected"
        return "committed"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = tuple(executor.map(update, (1, 2)))

    assert "committed" in outcomes
    run = repo.get(run_id)["run"]
    assert run["observed_response_count"] == 2
    assert run["candidate_count"] == 2


def test_recover_interrupted_is_atomic_idempotent_and_releases_account(
    repository,
) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    terminal_samples = (_sample(1),)
    terminal_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(
        repo, terminal_id, terminal_samples, observed_response_count=1
    )
    repo.complete(
        terminal_id,
        terminal_samples,
        evaluate_contract(terminal_samples, 30),
        observed_response_count=1,
        candidate_count=1,
    )
    terminal_before = repo.get(terminal_id)
    interrupted_id = repo.start(ScanTarget(1, 2), 30)

    assert repo.recover_interrupted() == 1

    interrupted = repo.get(interrupted_id)
    assert interrupted["run"]["state"] == "failed"
    assert interrupted["run"]["stage"] == "finished"
    assert interrupted["run"]["completed_at"] == NOW.isoformat()
    assert interrupted["run"]["error_type"] == "interrupted_by_restart"
    assert interrupted["run"]["error_message"] == "interrupted_by_restart"
    assert interrupted["samples"] == []
    assert repo.get(terminal_id) == terminal_before
    assert repo.recover_interrupted() == 0
    assert repo.start(ScanTarget(1, 1), 30) > interrupted_id


def test_recover_interrupted_handles_v7_running_row_after_v8_upgrade(
    repository,
) -> None:  # type: ignore[no-untyped-def]
    factory, repo = repository
    run_id = repo.start(ScanTarget(1, 1), 30)
    with factory() as connection:
        connection.execute(
            "ALTER TABLE error_contract_discovery_runs "
            "DROP COLUMN blocked_request_method"
        )
        connection.execute(
            "ALTER TABLE error_contract_discovery_runs "
            "DROP COLUMN blocked_request_path"
        )
        connection.execute("ALTER TABLE error_contract_discovery_runs DROP COLUMN stage")
        connection.execute("PRAGMA user_version=7")

    with factory() as connection:
        migrate(connection)

    assert repo.recover_interrupted() == 1
    run = repo.get(run_id)["run"]
    assert run["state"] == "failed"
    assert run["stage"] == "finished"
    assert run["error_type"] == "interrupted_by_restart"


def test_get_projects_normalized_evidence_markup_as_plain_data(repository) -> None:  # type: ignore[no-untyped-def]
    _, repo = repository
    markup = '<img src=x onerror="window.repoInjected=true">'
    sample = _sample(
        1,
        interface_text=f"  名称   {markup}  ",
        page_text=f"名称 {markup}",
    )
    samples = (sample,)
    run_id = repo.start(ScanTarget(1, 1), 30)
    _advance_to_finalizing(repo, run_id, samples, observed_response_count=1)
    repo.complete(
        run_id,
        samples,
        evaluate_contract(samples, 30),
        observed_response_count=1,
        candidate_count=1,
    )

    projected = repo.get(run_id)["samples"][0]
    assert projected["interface_error_text"] == f"名称 {markup}"
    assert projected["page_error_text"] == f"名称 {markup}"
    assert "raw_response" not in projected
    assert "headers" not in projected
