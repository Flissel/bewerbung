from __future__ import annotations

from typing import Protocol

import pytest
from pydantic import ValidationError

from bewerbung.control.contracts import (
    CheckpointV1,
    ControlRequestV1,
    ExecutionReceiptV1,
    PortalBindingV1,
    PortalExecutionPort,
    SendExecutionPort,
)


SHA256 = "sha256:" + "a" * 64


def _control_request(**changes: object) -> ControlRequestV1:
    data: dict[str, object] = {
        "application_id": "app-1",
        "run_id": "run-1",
        "command_id": "command-1",
        "command_type": "documents.approve",
        "artifact_version": 1,
        "payload_sha256": SHA256,
    }
    data.update(changes)
    return ControlRequestV1(**data)


def _checkpoint(**changes: object) -> CheckpointV1:
    data: dict[str, object] = {
        "application_id": "app-1",
        "run_id": "run-1",
        "checkpoint": "processing_published",
        "artifact_version": 1,
        "payload_sha256": SHA256,
    }
    data.update(changes)
    return CheckpointV1(**data)


def _portal_binding(**changes: object) -> PortalBindingV1:
    data: dict[str, object] = {
        "application_id": "app-1",
        "run_id": "run-1",
        "artifact_version": 1,
        "portal_url": "https://careers.example.com/apply/42",
        "portal_host": "careers.example.com",
        "screenshot_version": 1,
        "field_fingerprint": SHA256,
        "open_required_fields": ("first_name", "last_name"),
    }
    data.update(changes)
    return PortalBindingV1(**data)


def _receipt(**changes: object) -> ExecutionReceiptV1:
    data: dict[str, object] = {"outcome": "prepared", "receipt_ref": "receipt-1"}
    data.update(changes)
    return ExecutionReceiptV1(**data)


@pytest.mark.parametrize(
    ("factory", "field", "replacement"),
    [
        (_control_request, "command_id", "changed"),
        (_checkpoint, "checkpoint", "completed"),
        (_portal_binding, "portal_host", "other.example.com"),
        (_receipt, "outcome", "sent"),
    ],
)
def test_every_public_model_is_frozen_and_forbids_extra_fields(
    factory: object, field: str, replacement: object
) -> None:
    model = factory()  # type: ignore[operator]
    with pytest.raises(ValidationError):
        setattr(model, field, replacement)
    with pytest.raises(ValidationError):
        type(model).model_validate({**model.model_dump(), "unexpected": "value"})


@pytest.mark.parametrize(
    ("factory", "field", "invalid"),
    [
        (_control_request, "artifact_version", "1"),
        (_control_request, "artifact_version", True),
        (_checkpoint, "artifact_version", "1"),
        (_checkpoint, "artifact_version", True),
        (_portal_binding, "artifact_version", "1"),
        (_portal_binding, "artifact_version", True),
        (_portal_binding, "screenshot_version", "1"),
        (_portal_binding, "screenshot_version", True),
    ],
)
def test_versions_reject_cross_scalar_coercion(
    factory: object, field: str, invalid: object
) -> None:
    with pytest.raises(ValidationError):
        factory(**{field: invalid})  # type: ignore[operator]


@pytest.mark.parametrize(
    ("factory", "field", "invalid"),
    [
        (_control_request, "schema_version", "2.0"),
        (_control_request, "command_type", "send.now"),
        (_checkpoint, "checkpoint", "waiting_for_magic"),
        (_receipt, "outcome", "completed"),
    ],
)
def test_closed_literals_reject_unknown_values(
    factory: object, field: str, invalid: str
) -> None:
    with pytest.raises(ValidationError):
        factory(**{field: invalid})  # type: ignore[operator]


def test_exact_control_request_and_checkpoint_examples_are_accepted() -> None:
    request = _control_request(command_type="send.approve", artifact_version=0)
    checkpoint = _checkpoint(checkpoint="awaiting_send_approval", artifact_version=0)

    assert request.command_type == "send.approve"
    assert request.artifact_version == 0
    assert checkpoint.checkpoint == "awaiting_send_approval"
    assert checkpoint.payload_sha256 == SHA256


@pytest.mark.parametrize(
    ("portal_url", "portal_host"),
    [
        ("https://careers.example.com/apply", "other.example.com"),
        ("http://careers.example.com/apply", "careers.example.com"),
        ("https://user:password@careers.example.com/apply", "careers.example.com"),
        ("https://careers.example.com/apply#step", "careers.example.com"),
        ("https://careers.example.com/apply?next=1", "careers.example.com"),
        ("https://bücher.example/apply", "xn--bcher-kva.example"),
        ("https://careers.example.com/apply", "Careers.example.com"),
        ("https://careers.example.com/apply", "careers.example.com."),
        ("https://careers.example.com/apply", "careers.example.com:443"),
    ],
)
def test_portal_binding_rejects_unbound_or_noncanonical_url_and_host_pairs(
    portal_url: str, portal_host: str
) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(portal_url=portal_url, portal_host=portal_host)


def test_portal_binding_accepts_exact_https_idna_ascii_hostname() -> None:
    binding = _portal_binding(
        portal_url="https://xn--bcher-kva.example/apply",
        portal_host="xn--bcher-kva.example",
    )

    assert binding.portal_host == "xn--bcher-kva.example"
    assert binding.portal_url == "https://xn--bcher-kva.example/apply"


@pytest.mark.parametrize(
    "value",
    [
        "",
        ".leading",
        ":leading",
        "a" * 129,
        "with space",
    ],
)
def test_opaque_identifiers_and_receipt_refs_enforce_the_exact_boundaries(value: str) -> None:
    with pytest.raises(ValidationError):
        _control_request(application_id=value)
    with pytest.raises(ValidationError):
        _receipt(receipt_ref=value)


def test_opaque_identifier_boundary_is_accepted() -> None:
    identifier = "a" + "b" * 127
    request = _control_request(application_id=identifier, command_id=identifier)

    assert request.application_id == identifier
    assert request.command_id == identifier


@pytest.mark.parametrize(
    "value",
    [
        "sha256:" + "a" * 63,
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 65,
        "a" * 64,
    ],
)
def test_hash_references_require_exact_lowercase_sha256(value: str) -> None:
    with pytest.raises(ValidationError):
        _control_request(payload_sha256=value)
    with pytest.raises(ValidationError):
        _portal_binding(field_fingerprint=value)


@pytest.mark.parametrize(
    "fields",
    [
        ("",),
        ("field" * 51,),
        ("first_name", "first_name"),
    ],
)
def test_open_required_fields_are_bounded_nonempty_and_exactly_unique(
    fields: tuple[str, ...]
) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(open_required_fields=fields)


def test_open_required_fields_are_an_immutable_tuple() -> None:
    binding = _portal_binding(open_required_fields=["first_name", "last_name"])

    assert binding.open_required_fields == ("first_name", "last_name")
    assert isinstance(binding.open_required_fields, tuple)


@pytest.mark.parametrize("outcome", ["prepared", "sent", "effect_uncertain"])
def test_receipts_for_prepared_or_effectful_outcomes_require_a_local_reference(
    outcome: str,
) -> None:
    with pytest.raises(ValidationError):
        _receipt(outcome=outcome, receipt_ref=None)


def test_blocked_before_effect_receipt_forbids_a_reference() -> None:
    blocked = _receipt(outcome="blocked_before_effect", receipt_ref=None)
    assert blocked.receipt_ref is None

    with pytest.raises(ValidationError):
        _receipt(outcome="blocked_before_effect", receipt_ref="receipt-1")


def test_execution_ports_are_runtime_checkable_structural_protocols() -> None:
    class FakePortal:
        def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
            assert binding.portal_host == "careers.example.com"
            return _receipt(outcome="prepared")

    class FakeSend:
        def send_once(
            self, binding: PortalBindingV1, effect_key: str
        ) -> ExecutionReceiptV1:
            assert binding.application_id == "app-1"
            assert effect_key == "effect-1"
            return _receipt(outcome="sent")

    portal: Protocol = FakePortal()
    sender: Protocol = FakeSend()
    binding = _portal_binding()

    assert isinstance(portal, PortalExecutionPort)
    assert isinstance(sender, SendExecutionPort)
    assert portal.prepare(binding).outcome == "prepared"  # type: ignore[attr-defined]
    assert sender.send_once(binding, "effect-1").outcome == "sent"  # type: ignore[attr-defined]
