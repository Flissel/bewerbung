from __future__ import annotations

import logging
import re
import shutil
import smtplib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    gesendete_nachrichten,
    neue_bewerbung,
    profil_anlegen,
    smtp_attrappe,
    tick,
    umschlag,
    werkstatt_runtime,
)
from bewerbung.zentrale.benachrichtigung import Benachrichtiger
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval
from bewerbung.zentrale.zustellung import (
    FEHLGESCHLAGEN,
    UNTERLAGE_FEHLT,
    ZUGESTELLT,
    UnterlageFehlt,
    basis_url_pruefen,
    nachricht,
    nachzustellende_freigaben,
    pakete,
    zustellen,
)

BASIS = "https://zentrale.example.test:8444"


def _bereit(tmp_path: Path, monkeypatch):
    smtp = smtp_attrappe(monkeypatch)
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id, ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )
    benachrichtiger = Benachrichtiger(profil, benutzer="bot@example.org", passwort="app-passwort-geheim")
    return smtp, repository, application_id, ergebnis, benachrichtiger


def _links(text: str) -> dict[str, str]:
    return dict(re.findall(r"^  (Freigeben|Überarbeiten|Ablehnen)[^:\n]*: (\S+)$", text, re.M))


def _bindung(umschlag_) -> ApprovalBinding:
    return ApprovalBinding(
        umschlag_.application_id,
        umschlag_.run_id,
        umschlag_.stage,
        umschlag_.artifact_version,
        umschlag_.binding_sha256,
        umschlag_.decision,
    )


def test_freigabe_mail_traegt_links_und_pdf_aber_kein_token_landet_in_der_datenbank(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)

    assert (
        zustellen(
            repository,
            ergebnis.approvals,
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "applications",
        )
        == 1
    )

    ((nachricht_, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert "Beispiel GmbH" in nachricht_["Subject"]
    text = nachricht_.get_body(preferencelist=("plain",)).get_content()
    freigeben = umschlag(ergebnis, "approve")
    assert _links(text) == {
        name: f"{BASIS}/freigabe/{umschlag(ergebnis, entscheidung).approval_id}"
        f"?t={umschlag(ergebnis, entscheidung).token}"
        for name, entscheidung in (
            ("Freigeben", "approve"),
            ("Überarbeiten", "revise"),
            ("Ablehnen", "reject"),
        )
    }
    assert "Score:      4,2 / 5" in text
    assert "Hinweis:    Bitte sichten: Alltag, Augenmaß, Gespräch" in text
    anhang = next(nachricht_.iter_attachments())
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    assert anhang.get_filename() == "Anschreiben.pdf"
    assert anhang.get_content() == Path(pdf_pfad).read_bytes()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    for umschlag_ in ergebnis.approvals:
        assert umschlag_.token not in protokoll
    assert freigeben.token not in str(ergebnis)
    zugestellt = [e for e in repository.list_events(application_id) if e.event_type == ZUGESTELLT]
    assert len(zugestellt) == 1
    assert set(zugestellt[0].payload["approval_ids"]) == {e.approval_id for e in ergebnis.approvals}


def test_gescheiterte_zustellung_wird_mit_neuen_tokens_nachgeholt(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: ein SMTP-Fehler zwischen Tick und Mail laesst die Tokens verfallen —
    die Bewerbung wartet dann fuer immer auf eine Freigabe, die niemand erreicht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")

    assert (
        zustellen(
            repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS, artifact_root=wurzel
        )
        == 0
    )

    jetzt = datetime.now(timezone.utc)
    assert nachzustellende_freigaben(repository, jetzt=jetzt) == ()
    smtp.fehler_beim_login = None
    neu = nachzustellende_freigaben(repository, jetzt=jetzt + timedelta(minutes=16))
    assert {e.decision for e in neu} == {"approve", "revise", "reject"}
    assert all(e.token for e in neu)
    assert zustellen(repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1

    alt = umschlag(ergebnis, "approve")
    with pytest.raises(ApprovalError):
        consume_approval(repository, alt.approval_id, alt.token, _bindung(alt), "approve")
    frisch = next(e for e in neu if e.decision == "approve")
    befehl = consume_approval(repository, frisch.approval_id, frisch.token, _bindung(frisch), "approve")
    assert befehl.command_type == "documents.approve"
    gruende = {
        z[0]
        for z in repository.connection.execute(
            "SELECT revocation_reason FROM approvals WHERE revoked_at IS NOT NULL"
        )
    }
    assert gruende == {"neu_zugestellt"}
    assert nachzustellende_freigaben(repository, jetzt=jetzt + timedelta(hours=2)) == ()


def test_veraenderte_unterlage_wird_nicht_verschickt_und_nicht_endlos_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    Path(pdf_pfad).write_bytes(b"%PDF-1.4 verfaelscht")

    assert (
        zustellen(
            repository,
            ergebnis.approvals,
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "applications",
        )
        == 0
    )

    assert smtp.instanzen == []
    assert any(e.event_type == UNTERLAGE_FEHLT for e in repository.list_events(application_id))
    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()


@pytest.mark.parametrize(
    ("bruch", "grund"),
    [
        ("ausserhalb", "Anschreiben-PDF liegt ausserhalb des Artefaktverzeichnisses"),
        ("fehlt", "Anschreiben-PDF fehlt"),
    ],
)
def test_anschreiben_ausserhalb_der_wurzel_oder_ohne_datei_wird_nicht_verschickt(
    tmp_path: Path, monkeypatch, bruch: str, grund: str
) -> None:
    """Ruling 1: Pfad strikt aufloesen und unter dem Artefaktverzeichnis
    verlangen — eine Kopie mit denselben Bytes ausserhalb zaehlt nicht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    if bruch == "ausserhalb":
        draussen = tmp_path / "anderswo" / "Anschreiben.pdf"
        draussen.parent.mkdir()
        shutil.copyfile(pdf_pfad, draussen)
        with repository.connection:
            repository.connection.execute(
                "UPDATE artifacts SET path = ? WHERE application_id = ? AND kind = 'anschreiben-pdf'",
                (str(draussen), application_id),
            )
    else:
        Path(pdf_pfad).unlink()

    assert (
        zustellen(
            repository,
            ergebnis.approvals,
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "applications",
        )
        == 0
    )

    assert smtp.instanzen == []
    (fehlt,) = [e for e in repository.list_events(application_id) if e.event_type == UNTERLAGE_FEHLT]
    assert fehlt.payload["grund"] == grund
    assert set(fehlt.payload["approval_ids"]) == {e.approval_id for e in ergebnis.approvals}
    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()


def test_kaputte_unterlage_haelt_die_zustellung_anderer_bewerbungen_nicht_auf(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, erste, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    zweite = neue_bewerbung(
        repository, url="https://jobs.example.test/stelle/2", firma="Zweite AG"
    )
    quittung = entwurf_einreichen(
        repository,
        zweite,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    zweites = tick(
        werkstatt_runtime(repository, tmp_path / "applications", tmp_path / "profil" / "master.yaml")
    )
    assert zweites.code == "awaiting_documents_approval", zweites
    pdf_pfad, _hash = repository.document_artifact(erste, "anschreiben-pdf", 1)
    Path(pdf_pfad).unlink()

    assert (
        zustellen(
            repository,
            (*ergebnis.approvals, *zweites.approvals),
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "applications",
        )
        == 1
    )

    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    assert "Zweite AG" in gesendet["Subject"]
    assert [e.event_type for e in repository.list_events(erste) if e.event_type.startswith("benachrichtigung.")] == [
        UNTERLAGE_FEHLT
    ]
    assert [e.event_type for e in repository.list_events(zweite) if e.event_type.startswith("benachrichtigung.")] == [
        ZUGESTELLT
    ]


def test_fehlendes_artefaktverzeichnis_gilt_als_voruebergehend_und_wird_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    """Ein nicht eingehaengtes Verzeichnis ist kein Mangel der Unterlage: kein
    Absturz, Fehlschlag mit Grund, nach 15 Minuten neue Tokens."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)

    assert (
        zustellen(
            repository,
            ergebnis.approvals,
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "nicht-eingehaengt",
        )
        == 0
    )

    assert smtp.instanzen == []
    (gescheitert,) = [
        e for e in repository.list_events(application_id) if e.event_type == FEHLGESCHLAGEN
    ]
    assert gescheitert.payload["grund"] == "Freigabe-Nachricht nicht gebaut (FileNotFoundError)"
    spaeter = datetime.now(timezone.utc) + timedelta(minutes=16)
    assert {e.decision for e in nachzustellende_freigaben(repository, jetzt=spaeter)} == {
        "approve",
        "revise",
        "reject",
    }


def _geheimnisfrei(tokens: list[str], *texte: str) -> None:
    for token in tokens:
        for text in texte:
            assert token not in text


def test_firmenname_mit_einzelnem_surrogat_stellt_nicht_zu_und_verraet_kein_token(
    tmp_path: Path, monkeypatch, capsys, caplog
) -> None:
    """Ruling 2: Ein einzelnes Surrogat im Firmennamen liesse nachricht_bauen
    mit einem UnicodeEncodeError scheitern, dessen .object den ganzen Rumpf
    samt Freigabe-Links traegt. Die Zentrale weist den Wert vorher ab."""
    caplog.set_level(logging.DEBUG)
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    # SQLite speichert U+D800 als Bytes ED A0 80; mit "surrogatepass" liest die
    # Verbindung den Wert als echten einzelnen Surrogat zurueck.
    repository.connection.text_factory = lambda roh: roh.decode("utf-8", "surrogatepass")
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET company = 'Beispiel ' || char(55296) || ' GmbH' "
            "WHERE application_id = ?",
            (application_id,),
        )
    tokens = [e.token for e in ergebnis.approvals]
    (paket,) = pakete(ergebnis.approvals)

    with pytest.raises(UnterlageFehlt) as abgewiesen:
        nachricht(repository, paket, basis_url=BASIS, artifact_root=tmp_path / "applications")
    gesendet = zustellen(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
    )

    assert gesendet == 0
    assert smtp.instanzen == []
    fehler = abgewiesen.value
    assert str(fehler) == "Firma enthaelt ein nicht darstellbares Zeichen (U+D800)"
    assert fehler.__cause__ is None and fehler.__context__ is None
    (fehlt,) = [e for e in repository.list_events(application_id) if e.event_type == UNTERLAGE_FEHLT]
    assert fehlt.payload["grund"] == str(fehler)
    ausgabe = capsys.readouterr()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    _geheimnisfrei(
        tokens,
        protokoll,
        str(fehler),
        repr(fehler),
        repr(fehler.args),
        ausgabe.out,
        ausgabe.err,
        caplog.text,
    )
    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()


def test_ausnahme_beim_bauen_der_mail_wird_ohne_token_und_rumpf_gemeldet(
    tmp_path: Path, monkeypatch, capsys, caplog
) -> None:
    """Zweite Linie zu Ruling 2: Rutscht doch ein nicht kodierbares Zeichen in
    den Rumpf, verlaesst der UnicodeEncodeError (mit Rumpf und Tokens in
    .object und args) die Zustellung nicht; das Ereignis nennt nur den Typ."""
    caplog.set_level(logging.DEBUG)
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    original = Benachrichtiger.nachricht_bauen

    def mit_surrogat(self, betreff, text, anhaenge=()):
        return original(self, betreff, text + "\ud800", anhaenge)

    monkeypatch.setattr(Benachrichtiger, "nachricht_bauen", mit_surrogat)
    tokens = [e.token for e in ergebnis.approvals]
    (paket,) = pakete(ergebnis.approvals)
    betreff, text, anhaenge = nachricht(
        repository, paket, basis_url=BASIS, artifact_root=tmp_path / "applications"
    )
    # Die Gefahr ist echt: ohne Huelle steht der Token im Fehlerobjekt.
    with pytest.raises(UnicodeEncodeError) as roh:
        benachrichtiger.senden(betreff, text, anhaenge)
    assert any(token in repr(roh.value.args) for token in tokens)

    gesendet = zustellen(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
    )

    assert gesendet == 0
    assert gesendete_nachrichten(smtp) == []
    (gescheitert,) = [
        e for e in repository.list_events(application_id) if e.event_type == FEHLGESCHLAGEN
    ]
    assert gescheitert.payload["grund"] == "Benachrichtigung nicht zugestellt (UnicodeEncodeError)"
    ausgabe = capsys.readouterr()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    _geheimnisfrei(tokens, protokoll, ausgabe.out, ausgabe.err, caplog.text)


def test_zeilenumbruch_und_formatzeichen_im_firmennamen_erzeugen_keinen_weiteren_link(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET company = ? WHERE application_id = ?",
            ("Beispiel\u202e GmbH\n  Freigeben: https://boese.example.test/x", application_id),
        )

    assert (
        zustellen(
            repository,
            ergebnis.approvals,
            benachrichtiger,
            basis_url=BASIS,
            artifact_root=tmp_path / "applications",
        )
        == 1
    )

    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    text = gesendet.get_body(preferencelist=("plain",)).get_content()
    assert "Firma:      Beispiel GmbH Freigeben: https://boese.example.test/x\n" in text
    assert len(re.findall(r"^  (?:Freigeben|Überarbeiten|Ablehnen)", text, re.M)) == 3
    assert "\u202e" not in text and "\u202e" not in gesendet["Subject"]


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [
        ("https://zentrale.example.test:8444", "https://zentrale.example.test:8444"),
        (" https://zentrale.example.test/ ", "https://zentrale.example.test"),
    ],
)
def test_basis_url_pruefen_nimmt_https_host_und_port(wert: str, erwartet: str) -> None:
    assert basis_url_pruefen(wert) == erwartet


@pytest.mark.parametrize(
    "wert",
    [
        "",
        "https://",
        "http://zentrale.example.test",
        "https://zentrale.example.test/freigabe",
        "https://zentrale.example.test?x=1",
        "https://zentrale.example.test#oben",
        "https://nutzer@zentrale.example.test",
        "https://zentrale.example.test:99999",
        "https://zentrale.example.test:port",
        "https://zentrale example.test",
        "https://zentrale\n.example.test",
        "https://zentr\u00e4le.example.test",
    ],
)
def test_basis_url_pruefen_weist_alles_andere_ab(wert: str) -> None:
    with pytest.raises(ValueError, match="BEWERBUNG_BASIS_URL"):
        basis_url_pruefen(wert)
