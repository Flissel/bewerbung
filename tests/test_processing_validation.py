import pytest
from pydantic import ValidationError

from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    EvidenceRowV1,
    FactV1,
    ReviewResultV1,
)
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.validation import ValidationReport, validate_outcome


def _fact(
    claim_id: str,
    *,
    confirmed: bool = True,
    source_ref: str | None = None,
    source_version: str = "sha256:abc",
) -> FactV1:
    return FactV1(
        claim_id=claim_id,
        claim=f"Belegte Aussage {claim_id}",
        source_ref=source_ref or f"profile:master.yaml#{claim_id}",
        source_version=source_version,
        confirmed=confirmed,
    )


def _outcome(
    *,
    matrix_fact_ids: tuple[str, ...] = ("fact-1",),
    used_fact_ids: tuple[str, ...] = ("fact-1",),
    coverage: str = "strong",
    wording: str | None = None,
    cover_letter: str = "Ich bringe belegte Python-Erfahrung mit.",
    verdict: str = "approved",
    unsupported_claims: tuple[str, ...] = (),
    status: str = "pruefbereit",
) -> ReflectionOutcome:
    if wording is None:
        wording = (
            "; ".join(
                f"Belegte Aussage {fact_id}"
                for fact_id in sorted(set(matrix_fact_ids))
            )
            if coverage != "none"
            else ""
        )
    return ReflectionOutcome(
        matrix=EvidenceMatrixV1(
            rows=(
                EvidenceRowV1(
                    requirement="Python",
                    fact_ids=matrix_fact_ids,
                    coverage=coverage,
                    allowed_wording=wording,
                ),
            )
        ),
        draft=DraftBundleV1(
            cover_letter=cover_letter,
            cv_adjustments=("Python zuerst nennen.",),
            used_fact_ids=used_fact_ids,
        ),
        review=ReviewResultV1(
            verdict=verdict,
            issues=() if verdict == "approved" else ("Überarbeiten",),
            unsupported_claims=unsupported_claims,
            word_count=len(cover_letter.split()),
        ),
        revision_count=0,
        status=status,
    )


def test_validation_blocks_unknown_and_unconfirmed_fact_ids_without_substring_matching() -> None:
    outcome = _outcome(
        matrix_fact_ids=("fact", "unconfirmed"),
        used_fact_ids=("unknown", "unconfirmed"),
    )
    facts = (_fact("fact-1"), _fact("unconfirmed", confirmed=False))
    snapshot = outcome.model_dump_json()

    report = validate_outcome(outcome, facts)

    assert report.status == "blockiert"
    assert report.unsupported_fact_ids == ("fact", "unconfirmed", "unknown")
    assert report.findings == tuple(sorted(report.findings))
    assert outcome.model_dump_json() == snapshot


def test_validation_blocks_ambiguous_fact_source_or_version() -> None:
    outcome = _outcome(matrix_fact_ids=("fact-1",), used_fact_ids=("fact-1",))
    facts = (
        _fact("fact-1", source_ref="profile:master.yaml#skills/0"),
        _fact(
            "fact-1",
            source_ref="second-brain:Python#chunk/1",
            source_version="sha256:def",
        ),
    )

    report = validate_outcome(outcome, facts)

    assert report.status == "blockiert"
    assert report.unsupported_fact_ids == ("fact-1",)
    assert report.evidence == ()


def test_validation_blocks_fabricated_wording_and_draft_ids_outside_matrix() -> None:
    outcome = _outcome(
        matrix_fact_ids=("fact-1",),
        used_fact_ids=("fact-2",),
        wording="Frei erfundene Behauptung",
    )

    report = validate_outcome(outcome, (_fact("fact-1"), _fact("fact-2")))

    assert report.status == "blockiert"
    assert "matrix_wording_mismatch:000" in report.findings
    assert "draft_fact_not_supported:fact-2" in report.findings


def test_validation_accumulates_matrix_review_status_and_length_findings() -> None:
    valid = _outcome(
        coverage="none",
        matrix_fact_ids=(),
        used_fact_ids=(),
        cover_letter=" ".join(f"wort-{index}" for index in range(451)),
        verdict="revise",
        unsupported_claims=("Nicht belegt",),
        status="blockiert",
    )
    invalid_row = EvidenceRowV1.model_construct(
        schema_version="1.0",
        requirement="Python",
        fact_ids=(),
        coverage="none",
        allowed_wording="Trotzdem behauptete Formulierung.",
    )
    invalid_matrix = EvidenceMatrixV1.model_construct(
        schema_version="1.0",
        rows=(invalid_row,),
    )
    outcome = valid.model_copy(update={"matrix": invalid_matrix})

    report = validate_outcome(outcome, (_fact("fact-1"),))

    assert report.status == "blockiert"
    assert report.cover_letter_word_count == 451
    assert report.findings == tuple(sorted(report.findings))
    assert any("matrix_none_has_wording" in finding for finding in report.findings)
    assert any("cover_letter_too_long" in finding for finding in report.findings)
    assert any("review_not_approved" in finding for finding in report.findings)
    assert any("unsupported_claim" in finding for finding in report.findings)
    assert any("outcome_not_approved" in finding for finding in report.findings)


def test_validation_uses_actual_cover_letter_words_not_reviewer_count() -> None:
    outcome = _outcome(cover_letter="eins zwei drei")
    outcome = outcome.model_copy(
        update={"review": outcome.review.model_copy(update={"word_count": 9_999})}
    )

    report = validate_outcome(outcome, (_fact("fact-1"),), max_cover_letter_words=3)

    assert report.status == "pruefbereit"
    assert report.cover_letter_word_count == 3


def test_validation_preserves_exact_fact_provenance_for_publication() -> None:
    facts = (
        _fact(
            "fact-2",
            source_ref="second-brain:Projekt#chunk/2",
            source_version="sha256:def",
        ),
        _fact(
            "fact-1",
            source_ref="profile:master.yaml#skills/0",
            source_version="sha256:abc",
        ),
    )
    outcome = _outcome(
        matrix_fact_ids=("fact-2", "fact-1"),
        used_fact_ids=("fact-1",),
    )

    report = validate_outcome(outcome, facts)

    assert report.status == "pruefbereit"
    assert report.unsupported_fact_ids == ()
    assert [entry.fact_id for entry in report.evidence] == ["fact-1", "fact-2"]
    assert report.evidence[0].model_dump() == {
        "schema_version": "1.0",
        "fact_id": "fact-1",
        "claim": "Belegte Aussage fact-1",
        "source_ref": "profile:master.yaml#skills/0",
        "source_version": "sha256:abc",
        "covered": True,
    }
    assert report.evidence[1].covered is False
    assert report.outcome_sha256.startswith("sha256:")


def test_validation_rejects_invalid_word_limit() -> None:
    outcome = _outcome()

    for invalid in (True, 0, -1):
        try:
            validate_outcome(outcome, (_fact("fact-1"),), invalid)
        except ValueError as exc:
            assert str(exc) == "max_cover_letter_words must be a positive integer"
        else:
            raise AssertionError(f"invalid limit accepted: {invalid!r}")


@pytest.mark.parametrize(
    "changes",
    [
        {"findings": ("hidden_finding",)},
        {"unsupported_fact_ids": ("hidden-fact",)},
    ],
)
def test_ready_validation_report_rejects_hidden_blocking_state(
    changes: dict[str, tuple[str, ...]],
) -> None:
    honest = validate_outcome(_outcome(), (_fact("fact-1"),))

    with pytest.raises(ValidationError, match="pruefbereit"):
        ValidationReport.model_validate({**honest.model_dump(), **changes})


def test_blocked_validation_report_requires_a_blocking_finding() -> None:
    honest = validate_outcome(_outcome(), (_fact("fact-1"),))

    with pytest.raises(ValidationError, match="blockiert"):
        ValidationReport.model_validate(
            {**honest.model_dump(), "status": "blockiert"}
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cover_letter_word_count", "5"),
        ("evidence.0.covered", "true"),
    ],
)
def test_validation_reports_reject_coerced_scalars(field: str, value: object) -> None:
    honest = validate_outcome(_outcome(), (_fact("fact-1"),))
    payload = honest.model_dump(mode="json")
    if field == "cover_letter_word_count":
        payload[field] = value
    else:
        payload["evidence"][0]["covered"] = value

    with pytest.raises(ValidationError):
        ValidationReport.model_validate(payload)
