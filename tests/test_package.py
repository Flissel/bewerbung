from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

from bewerbung.package import build_eml


def make_pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n%fake\n")
    return path


def parse(path: Path):
    return BytesParser(policy=policy.default).parsebytes(path.read_bytes())


def test_headers_and_body_are_written(tmp_path):
    eml = build_eml(
        to="jobs@acme.example",
        subject="Bewerbung als AI Engineer",
        body="Sehr geehrte Damen und Herren,\n\nanbei meine Unterlagen.",
        attachments=[],
        eml_path=tmp_path / "bewerbung.eml",
        sender="felix@example.invalid",
    )
    message = parse(eml)
    assert message["To"] == "jobs@acme.example"
    assert message["From"] == "felix@example.invalid"
    assert message["Subject"] == "Bewerbung als AI Engineer"
    assert "anbei meine Unterlagen" in message.get_body(preferencelist=("plain",)).get_content()


def test_every_attachment_is_present_with_its_filename(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf"), make_pdf(tmp_path / "Lebenslauf.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    names = [part.get_filename() for part in parse(eml).iter_attachments()]
    assert names == ["Anschreiben.pdf", "Lebenslauf.pdf"]


def test_attachments_keep_the_pdf_mime_type(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    part = next(iter(parse(eml).iter_attachments()))
    assert part.get_content_type() == "application/pdf"


def test_attachment_bytes_survive_the_round_trip(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    part = next(iter(parse(eml).iter_attachments()))
    assert part.get_payload(decode=True) == b"%PDF-1.4\n%fake\n"


def test_a_missing_attachment_raises_instead_of_producing_a_partial_mail(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_eml("a@b.example", "B", "T", [tmp_path / "fehlt.pdf"], tmp_path / "b.eml", "f@x.invalid")


def test_umlauts_in_subject_and_body_survive(tmp_path):
    eml = build_eml("a@b.example", "Bewerbung für München", "Grüße", [], tmp_path / "b.eml", "f@x.invalid")
    message = parse(eml)
    assert message["Subject"] == "Bewerbung für München"
    assert "Grüße" in message.get_body(preferencelist=("plain",)).get_content()
