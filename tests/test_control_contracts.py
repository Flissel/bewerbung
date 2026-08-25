from __future__ import annotations

from dataclasses import FrozenInstanceError
from inspect import signature
from typing import get_type_hints

import pytest
from pydantic import ValidationError

from bewerbung.control.contracts import (
    CheckpointV1,
    ControlRequestV1,
    ExecutionReceiptV1,
    PortalBindingV1,
    PortalExecutionPort,
    ProcessingPublicationPermit,
    SendExecutionPort,
    _OPAQUE_ID,
)


SHA256 = "sha256:" + "a" * 64


def test_processing_publication_permit_is_frozen_and_repr_safe() -> None:
    """Break caught: a permit leaks its secret ID or can be mutated after issue."""

    permit = ProcessingPublicationPermit(
        permit_id="permit-1",
        command_id="cmd-1",
        application_id="app-1",
        run_id="run-1",
        artifact_version=1,
        input_sha256=SHA256,
    )

    assert "permit-1" not in repr(permit)
    with pytest.raises(FrozenInstanceError):
        permit.command_id = "cmd-2"


def test_processing_publication_permit_rejects_nonopaque_identity() -> None:
    """Break caught: a permit accepts a path-like identifier."""

    with pytest.raises(ValueError):
        ProcessingPublicationPermit(
            permit_id="../permit",
            command_id="cmd-1",
            application_id="app-1",
            run_id="run-1",
            artifact_version=1,
            input_sha256=SHA256,
        )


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
    "command_type",
    [
        "processing.start",
        "documents.approve",
        "documents.revise",
        "send.approve",
        "application.archive",
    ],
)
def test_control_request_accepts_every_exact_task_six_command(
    command_type: str,
) -> None:
    request = _control_request(command_type=command_type)

    assert request.command_type == command_type


@pytest.mark.parametrize("command_type", ["processing", "send.now", "unknown", ""])
def test_control_request_rejects_unknown_commands(command_type: str) -> None:
    with pytest.raises(ValidationError):
        _control_request(command_type=command_type)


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


@pytest.mark.parametrize("portal_host", ["xn--a.example", "ab--cd.example"])
def test_portal_binding_rejects_malformed_or_reserved_idna_labels(
    portal_host: str,
) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(
            portal_url=f"https://{portal_host}/apply",
            portal_host=portal_host,
        )


def test_portal_binding_accepts_normal_lowercase_ascii_host() -> None:
    binding = _portal_binding(
        portal_url="https://careers.example.com/apply",
        portal_host="careers.example.com",
    )

    assert binding.portal_host == "careers.example.com"


@pytest.mark.parametrize(
    "portal_url",
    [
        "https://careers.example.com/apply?",
        "https://careers.example.com/apply#",
        "https://careers.example.com/apply\nnext",
        "https://careers.example.com/apply\rnext",
        "https://careers.example.com/apply\tnext",
        "https://careers.example.com/apply path",
        "https://careers.example.com/apply\x7fnext",
        "https://careers.example.com:0/apply",
        "https://careers.example.com:65536/apply",
    ],
)
def test_portal_binding_rejects_unsafe_or_noncanonical_raw_url(portal_url: str) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(portal_url=portal_url)


@pytest.mark.parametrize(
    "portal_url",
    [
        "https://careers.example.com/apply\u00a0next",
        "https://careers.example.com/apply\u0085next",
        "https://careers.example.com/apply\u2028next",
        "https://careers.example.com/apply\u2029next",
        "https://careers.example.com/apply\u200bnext",
        "https://careers.example.com/apply\\next",
    ],
)
def test_portal_binding_rejects_unicode_or_backslash_url_bypasses(
    portal_url: str,
) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(portal_url=portal_url)


@pytest.mark.parametrize(
    "portal_url",
    [
        "https://careers.example.com:/apply",
        "https://Careers.example.com/apply",
        "https://careers.example.com:0443/apply",
    ],
)
def test_portal_binding_rejects_noncanonical_raw_authority(portal_url: str) -> None:
    with pytest.raises(ValidationError):
        _portal_binding(portal_url=portal_url)


def test_portal_binding_accepts_exact_lowercase_authority_with_in_range_port() -> None:
    binding = _portal_binding(
        portal_url="https://careers.example.com:443/apply",
        portal_host="careers.example.com",
    )

    assert binding.portal_url == "https://careers.example.com:443/apply"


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
def test_opaque_identifiers_and_receipt_refs_enforce_the_exact_boundaries(
    value: str,
) -> None:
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
    fields: tuple[str, ...],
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


def test_execution_ports_declare_concrete_sync_signatures_and_opaque_effect_key() -> (
    None
):
    portal_signature = signature(PortalExecutionPort.prepare)
    send_signature = signature(SendExecutionPort.send_once)
    portal_hints = get_type_hints(PortalExecutionPort.prepare, include_extras=True)
    send_hints = get_type_hints(SendExecutionPort.send_once, include_extras=True)

    assert list(portal_signature.parameters) == ["self", "binding"]
    assert list(send_signature.parameters) == ["self", "binding", "effect_key"]
    assert portal_hints == {
        "binding": PortalBindingV1,
        "return": ExecutionReceiptV1,
    }
    assert send_hints == {
        "binding": PortalBindingV1,
        "effect_key": _OPAQUE_ID,
        "return": ExecutionReceiptV1,
    }


def test_execution_ports_accept_correctly_shaped_typed_fakes() -> None:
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

    portal: PortalExecutionPort = FakePortal()
    sender: SendExecutionPort = FakeSend()
    binding = _portal_binding()

    assert isinstance(portal, PortalExecutionPort)
    assert isinstance(sender, SendExecutionPort)
    assert portal.prepare(binding).outcome == "prepared"
    assert sender.send_once(binding, "effect-1").outcome == "sent"


def test_runtime_protocol_check_only_confirms_member_presence_not_call_arity() -> None:
    class WrongAritySend:
        def send_once(self) -> ExecutionReceiptV1:
            return _receipt(outcome="sent")

    # runtime_checkable Protocols deliberately do not enforce the declared signature.
    assert isinstance(WrongAritySend(), SendExecutionPort)
