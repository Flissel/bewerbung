"""Pure, deterministic validation for final processing outcomes."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Literal, Sequence

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from bewerbung.processing.contracts import FactV1
from bewerbung.processing.pipeline import ReflectionOutcome


class ValidatedEvidenceV1(BaseModel):
    """Exact source identity retained for one referenced fact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    fact_id: str = Field(min_length=1, max_length=100)
    claim: str = Field(min_length=1, max_length=1_000)
    source_ref: str = Field(min_length=1, max_length=500)
    source_version: str = Field(pattern=r"^sha256:[0-9a-f]{3,64}$")
    covered: StrictBool


class ValidationReport(BaseModel):
    """Frozen gate result with stable, machine-readable findings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    status: Literal["pruefbereit", "blockiert"]
    unsupported_fact_ids: tuple[str, ...] = Field(max_length=25_000)
    findings: tuple[str, ...] = Field(max_length=25_000)
    warnings: tuple[str, ...] = Field(max_length=100)
    cover_letter_word_count: StrictInt = Field(ge=0, le=20_000)
    outcome_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    evidence: tuple[ValidatedEvidenceV1, ...] = Field(max_length=25_000)

    @model_validator(mode="after")
    def require_status_to_match_blocking_state(self) -> "ValidationReport":
        if self.status == "pruefbereit" and (
            self.findings or self.unsupported_fact_ids
        ):
            raise ValueError(
                "pruefbereit forbids findings and unsupported fact ids"
            )
        if self.status == "blockiert" and not self.findings:
            raise ValueError("blockiert requires at least one finding")
        return self


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def outcome_sha256(outcome: ReflectionOutcome) -> str:
    """Return the deterministic fingerprint binding a report to its outcome."""

    digest = sha256(_canonical_json_bytes(outcome.model_dump(mode="json"))).hexdigest()
    return f"sha256:{digest}"


def _fact_catalog(facts: Sequence[FactV1]) -> dict[str, FactV1 | None]:
    grouped: dict[str, dict[tuple[str, str, str, bool], FactV1]] = {}
    for fact in facts:
        if not isinstance(fact, FactV1):
            raise TypeError("facts must contain only FactV1 values")
        identity = (
            fact.claim,
            fact.source_ref,
            fact.source_version,
            fact.confirmed,
        )
        grouped.setdefault(fact.claim_id, {}).setdefault(identity, fact)

    return {
        claim_id: next(iter(identities.values()))
        if len(identities) == 1
        else None
        for claim_id, identities in grouped.items()
    }


def validate_outcome(
    outcome: ReflectionOutcome,
    facts: Sequence[FactV1],
    max_cover_letter_words: int = 450,
) -> ValidationReport:
    """Validate fact identities and approval gates without changing inputs."""

    if not isinstance(outcome, ReflectionOutcome):
        raise TypeError("outcome must be a ReflectionOutcome")
    if (
        type(max_cover_letter_words) is not int
        or max_cover_letter_words <= 0
    ):
        raise ValueError("max_cover_letter_words must be a positive integer")

    catalog = _fact_catalog(facts)
    matrix_fact_ids = {
        fact_id for row in outcome.matrix.rows for fact_id in row.fact_ids
    }
    used_fact_ids = set(outcome.draft.used_fact_ids)
    referenced_fact_ids = matrix_fact_ids | used_fact_ids
    unsupported: list[str] = []
    for fact_id in referenced_fact_ids:
        fact = catalog.get(fact_id)
        if fact is None or not fact.confirmed:
            unsupported.append(fact_id)
    unsupported_fact_ids = tuple(sorted(unsupported))

    findings = {
        f"fact_not_allowed:{fact_id}" for fact_id in unsupported_fact_ids
    }
    supported_matrix_fact_ids: set[str] = set()
    for index, row in enumerate(outcome.matrix.rows):
        if row.coverage == "none":
            if row.fact_ids:
                findings.add(f"matrix_none_has_facts:{index:03d}")
            if row.allowed_wording.strip():
                findings.add(f"matrix_none_has_wording:{index:03d}")
            continue
        if not row.fact_ids:
            findings.add(f"matrix_covered_missing_facts:{index:03d}")
            continue
        row_facts = [catalog.get(fact_id) for fact_id in sorted(set(row.fact_ids))]
        if any(fact is None or not fact.confirmed for fact in row_facts):
            continue
        canonical_wording = "; ".join(
            fact.claim for fact in row_facts if fact is not None
        )
        if row.allowed_wording.strip() != canonical_wording:
            findings.add(f"matrix_wording_mismatch:{index:03d}")
            continue
        supported_matrix_fact_ids.update(row.fact_ids)

    for fact_id in sorted(used_fact_ids - supported_matrix_fact_ids):
        findings.add(f"draft_fact_not_supported:{fact_id}")

    if outcome.review.verdict != "approved":
        findings.add(f"review_not_approved:{outcome.review.verdict}")
    for claim in outcome.review.unsupported_claims:
        findings.add(f"review_unsupported_claim:{claim}")
    if outcome.status != "pruefbereit":
        findings.add(f"outcome_not_approved:{outcome.status}")

    word_count = len(outcome.draft.cover_letter.split())
    if word_count > max_cover_letter_words:
        findings.add(
            f"cover_letter_too_long:{word_count}>{max_cover_letter_words}"
        )

    evidence = tuple(
        ValidatedEvidenceV1(
            fact_id=fact_id,
            claim=fact.claim,
            source_ref=fact.source_ref,
            source_version=fact.source_version,
            covered=fact_id in used_fact_ids,
        )
        for fact_id in sorted(referenced_fact_ids)
        if (fact := catalog.get(fact_id)) is not None and fact.confirmed
    )
    sorted_findings = tuple(sorted(findings))
    return ValidationReport(
        status="blockiert" if sorted_findings else "pruefbereit",
        unsupported_fact_ids=unsupported_fact_ids,
        findings=sorted_findings,
        warnings=tuple(sorted(set(outcome.warnings))),
        cover_letter_word_count=word_count,
        outcome_sha256=outcome_sha256(outcome),
        evidence=evidence,
    )
