"""Frozen, versioned contracts at the processing-plane boundary.

These models deliberately describe data only.  They contain no providers,
tools, approval operations, filesystem access, or workflow state transitions.
"""

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)


Language = Literal["de", "en"]
Coverage = Literal["strong", "partial", "none"]
ReviewVerdict = Literal["approved", "revise", "blocked"]
ProcessingStatus = Literal["pruefbereit", "blockiert"]

Identifier = Annotated[str, Field(min_length=1, max_length=100)]
SourceRef = Annotated[str, Field(min_length=1, max_length=500)]
SourceVersion = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{3,64}$")]
ShortText = Annotated[str, Field(min_length=1, max_length=300)]
Text = Annotated[str, Field(min_length=1, max_length=1_000)]
OptionalWording = Annotated[str, Field(max_length=1_000)]
Warning = Annotated[str, Field(min_length=1, max_length=500)]


class ContractV1(BaseModel):
    """Shared strict configuration for every public processing contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"


class SourceDocumentV1(ContractV1):
    """A source passed to an analyst, explicitly marked by trust level."""

    source_ref: SourceRef
    source_version: SourceVersion
    title: ShortText
    content: str = Field(min_length=1, max_length=50_000)
    trust: Literal["untrusted", "verified"]


class FactV1(ContractV1):
    """A source-linked candidate claim that can be used by later stages."""

    claim_id: Identifier
    claim: Text
    source_ref: SourceRef
    source_version: SourceVersion
    confirmed: StrictBool


class ProcessingRequestV1(ContractV1):
    """The immutable, versioned input for one processing run."""

    application_id: Identifier
    run_id: Identifier
    artifact_version: StrictInt = Field(ge=1, le=1_000_000)
    language: Language
    job: SourceDocumentV1
    company_materials: tuple[SourceDocumentV1, ...] = Field(max_length=100)
    profile_query: Text


class JobAnalysisV1(ContractV1):
    """Structured extraction of a job advertisement's requirements and work."""

    requirements: tuple[Text, ...] = Field(max_length=100)
    tasks: tuple[Text, ...] = Field(max_length=100)
    language: Language


class CompanyClaimV1(ContractV1):
    """One company claim bound to the exact material version that supports it."""

    claim: Text
    source_ref: SourceRef
    source_version: SourceVersion


class CompanyAnalysisV1(ContractV1):
    """Structured, source-referenced company research."""

    company_name: ShortText
    industry: ShortText
    connection_points: tuple[CompanyClaimV1, ...] = Field(max_length=100)


class ProfileAnalysisV1(ContractV1):
    """The profile agent's bounded view of matching facts and open gaps."""

    matching_fact_ids: tuple[Identifier, ...] = Field(max_length=500)
    gaps: tuple[Text, ...] = Field(max_length=100)
    language: Language


class EvidenceRowV1(ContractV1):
    """One requirement-to-fact mapping with permitted wording."""

    requirement: Text
    fact_ids: tuple[Identifier, ...] = Field(max_length=100)
    coverage: Coverage
    allowed_wording: OptionalWording

    @model_validator(mode="after")
    def require_evidence_for_covered_rows(self) -> "EvidenceRowV1":
        wording = self.allowed_wording.strip()
        if self.coverage == "none":
            if self.fact_ids or wording:
                raise ValueError("none coverage forbids facts and wording")
        elif not self.fact_ids or not wording:
            raise ValueError("covered rows require facts and wording")
        return self


class EvidenceMatrixV1(ContractV1):
    """Deterministic set of evidence mappings for a draft."""

    rows: tuple[EvidenceRowV1, ...] = Field(max_length=200)


class DraftBundleV1(ContractV1):
    """Drafted application content, explicitly linked to used facts."""

    cover_letter: str = Field(min_length=1, max_length=20_000)
    cv_adjustments: tuple[Text, ...] = Field(max_length=100)
    used_fact_ids: tuple[Identifier, ...] = Field(max_length=500)


class ReviewResultV1(ContractV1):
    """The independent review of one draft."""

    verdict: ReviewVerdict
    issues: tuple[Text, ...] = Field(max_length=100)
    unsupported_claims: tuple[Text, ...] = Field(max_length=100)
    word_count: StrictInt = Field(ge=0, le=20_000)


class ProcessingResultV1(ContractV1):
    """Complete or partial data-only outcome of a processing run."""

    status: ProcessingStatus
    revision_count: StrictInt = Field(ge=0, le=2)
    job_analysis: JobAnalysisV1 | None = None
    company_analysis: CompanyAnalysisV1 | None = None
    profile_analysis: ProfileAnalysisV1 | None = None
    evidence_matrix: EvidenceMatrixV1 | None = None
    draft: DraftBundleV1 | None = None
    review: ReviewResultV1 | None = None
    warnings: tuple[Warning, ...] = Field(default=(), max_length=100)

    @model_validator(mode="after")
    def require_approved_clean_review_when_ready(self) -> "ProcessingResultV1":
        if self.status != "pruefbereit":
            return self
        if self.review is None or self.review.verdict != "approved":
            raise ValueError("pruefbereit requires an approved review")
        if self.review.unsupported_claims:
            raise ValueError("pruefbereit forbids unsupported claims")
        return self
