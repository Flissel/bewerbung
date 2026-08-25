"""Immutable, data-only contracts at the control and execution boundaries."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Annotated, Literal, Protocol, runtime_checkable
from unicodedata import category
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)


_OPAQUE_ID = Annotated[
    StrictStr,
    Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$"),
]
_SHA256_REF = Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
_ARTIFACT_VERSION = Annotated[StrictInt, Field(ge=0, le=1_000_000)]
_SCREENSHOT_VERSION = Annotated[StrictInt, Field(ge=0, le=1_000_000)]
_PORTAL_URL = Annotated[StrictStr, Field(min_length=9, max_length=500)]
_PORTAL_HOST = Annotated[StrictStr, Field(min_length=1, max_length=253)]
_REQUIRED_FIELD = Annotated[StrictStr, Field(min_length=1, max_length=200)]
_OPAQUE_PATTERN = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$")
_SHA256_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")

_COMMAND_TYPE = Literal[
    "processing.start",
    "documents.approve",
    "documents.revise",
    "application.archive",
    "send.approve",
]
_CHECKPOINT = Literal[
    "processing_reserved",
    "processing_published",
    "awaiting_documents_approval",
    "portal_prepared",
    "awaiting_send_approval",
    "send_reserved",
    "completed",
    "effect_uncertain",
]
_OUTCOME = Literal[
    "prepared",
    "sent",
    "blocked_before_effect",
    "effect_uncertain",
]


class _ControlContractV1(BaseModel):
    """Shared immutable configuration for public control contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"


@dataclass(frozen=True, slots=True)
class ProcessingPublicationPermit:
    """One local, task-bound authority to commit a processing publication."""

    permit_id: str = field(repr=False)
    command_id: str
    application_id: str
    run_id: str
    artifact_version: int
    input_sha256: str

    def __post_init__(self) -> None:
        for value in (
            self.permit_id,
            self.command_id,
            self.application_id,
            self.run_id,
        ):
            if not isinstance(value, str) or _OPAQUE_PATTERN.fullmatch(value) is None:
                raise ValueError("permit identifiers must be opaque")
        if (
            isinstance(self.artifact_version, bool)
            or not isinstance(self.artifact_version, int)
            or not 0 <= self.artifact_version <= 1_000_000
        ):
            raise ValueError("artifact_version must be a strict bounded integer")
        if (
            not isinstance(self.input_sha256, str)
            or _SHA256_PATTERN.fullmatch(self.input_sha256) is None
        ):
            raise ValueError("input_sha256 must be a SHA-256 reference")


class ControlRequestV1(_ControlContractV1):
    """One claimed, version-bound command represented without its payload body."""

    application_id: _OPAQUE_ID
    run_id: _OPAQUE_ID
    command_id: _OPAQUE_ID
    command_type: _COMMAND_TYPE
    artifact_version: _ARTIFACT_VERSION
    payload_sha256: _SHA256_REF


class CheckpointV1(_ControlContractV1):
    """A resumable control checkpoint bound to one exact payload version."""

    application_id: _OPAQUE_ID
    run_id: _OPAQUE_ID
    checkpoint: _CHECKPOINT
    artifact_version: _ARTIFACT_VERSION
    payload_sha256: _SHA256_REF


class PortalBindingV1(_ControlContractV1):
    """Immutable evidence binding for a portal preparation or send attempt."""

    application_id: _OPAQUE_ID
    run_id: _OPAQUE_ID
    artifact_version: _ARTIFACT_VERSION
    portal_url: _PORTAL_URL
    portal_host: _PORTAL_HOST
    screenshot_version: _SCREENSHOT_VERSION
    field_fingerprint: _SHA256_REF
    open_required_fields: tuple[_REQUIRED_FIELD, ...] = Field(max_length=100)

    @field_validator("portal_host")
    @classmethod
    def require_normalized_idna_host(cls, value: str) -> str:
        try:
            value.encode("ascii")
        except UnicodeEncodeError as error:
            raise ValueError("portal_host must be lower-case ASCII IDNA") from error
        if value != value.lower() or not _is_normalized_hostname(value):
            raise ValueError("portal_host must be lower-case ASCII IDNA")
        return value

    @model_validator(mode="after")
    def require_exact_safe_portal_binding(self) -> "PortalBindingV1":
        try:
            parsed = urlsplit(self.portal_url)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as error:
            raise ValueError(
                "portal_url must contain a valid HTTPS authority"
            ) from error
        if (
            _has_unsafe_raw_url_character(self.portal_url)
            or urlunsplit(parsed) != self.portal_url
            or parsed.scheme != "https"
            or hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.query
            or port is not None
            and port <= 0
            or hostname != self.portal_host
            or parsed.netloc
            != (self.portal_host if port is None else f"{self.portal_host}:{port}")
        ):
            raise ValueError("portal_url must be an exact safe HTTPS host binding")
        if len(set(self.open_required_fields)) != len(self.open_required_fields):
            raise ValueError("open_required_fields must not contain duplicates")
        return self


class ExecutionReceiptV1(_ControlContractV1):
    """A local evidence reference for an attempted execution outcome."""

    outcome: _OUTCOME
    receipt_ref: _OPAQUE_ID | None = None

    @model_validator(mode="after")
    def require_outcome_reference_consistency(self) -> "ExecutionReceiptV1":
        if self.outcome == "blocked_before_effect":
            if self.receipt_ref is not None:
                raise ValueError("blocked_before_effect must not have a receipt_ref")
        elif self.receipt_ref is None:
            raise ValueError("outcome requires a receipt_ref")
        return self


@runtime_checkable
class PortalExecutionPort(Protocol):
    """Injected synchronous boundary for portal preparation; no implementation."""

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1: ...


@runtime_checkable
class SendExecutionPort(Protocol):
    """Injected synchronous boundary for a single send attempt; no implementation."""

    def send_once(
        self, binding: PortalBindingV1, effect_key: _OPAQUE_ID
    ) -> ExecutionReceiptV1: ...


def _is_normalized_hostname(value: str) -> bool:
    if len(value) > 253 or value.endswith("."):
        return False
    labels = value.split(".")
    for label in labels:
        if (
            not label
            or len(label) > 63
            or not label[0].isalnum()
            or not label[-1].isalnum()
            or not all(
                character.islower() or character.isdigit() or character == "-"
                for character in label
            )
            or label[2:4] == "--"
            and not label.startswith("xn--")
        ):
            return False
        try:
            unicode_label = label.encode("ascii").decode("idna")
            if unicode_label.encode("idna").decode("ascii") != label:
                return False
        except UnicodeError:
            return False
    return True


def _has_unsafe_raw_url_character(value: str) -> bool:
    return any(
        character == "\\" or category(character).startswith(("C", "Z"))
        for character in value
    )
