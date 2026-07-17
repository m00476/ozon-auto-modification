import hashlib

from ozon_repair.repair.input_evidence import InputStabilityFailed, InputTrace


def test_trace_summarizes_values_without_raw_titles() -> None:
    original = "Original long title"
    candidate = "Пеналы"
    trace = InputTrace(original=original, candidate=candidate)

    trace.add("after_clear", "", sample_index=0, consecutive_matches=0)
    trace.add("after_typing", candidate, sample_index=0, consecutive_matches=1)
    evidence = trace.evidence(
        item_id="5481494754",
        offer_id="CJB2731A3@#839",
        submit_clicked=False,
        failure_reason="edited title did not remain stable before submission",
    )

    assert evidence["samples"][0] == {
        "stage": "after_clear",
        "length": 0,
        "sha256": hashlib.sha256(b"").hexdigest(),
        "equals_original": False,
        "equals_candidate": False,
        "is_empty": True,
        "sample_index": 0,
        "consecutive_matches": 0,
    }
    assert evidence["samples"][1]["equals_candidate"] is True
    serialized = str(evidence)
    assert original not in serialized
    assert candidate not in serialized


def test_input_stability_failure_carries_only_redacted_evidence() -> None:
    evidence = {"submit_clicked": False, "samples": []}

    error = InputStabilityFailed("title unstable", evidence=evidence)

    assert str(error) == "title unstable"
    assert error.evidence == evidence


def test_trace_rejects_unknown_stage() -> None:
    trace = InputTrace(original="Old", candidate="New")

    try:
        trace.add("raw_value", "New", sample_index=0, consecutive_matches=0)
    except ValueError as error:
        assert str(error) == "unsupported input evidence stage"
    else:
        raise AssertionError("unknown evidence stage was accepted")
