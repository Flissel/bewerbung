from __future__ import annotations

import logging
import re
import shutil
import smtplib
import sqlite3
from dataclasses import replace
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
from bewerbung.control.approvals import ensure_current_approval
from bewerbung.zentrale import durchsicht
from bewerbung.zentrale.benachrichtigung import BETREFF_MAXLAENGE, Benachrichtiger
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalError,
    approval_token_matches,
    consume_approval,
)
from bewerbung.zentrale.versandziel import EREIGNIS, EREIGNIS_BESTAETIGT
from bewerbung.zentrale.zustellung import (
    AUTONOM,
    FEHLGESCHLAGEN,
    UNTERLAGE_FEHLT,
    ZUGESTELLT,
    ZURUECKGEHALTEN,
    Freigabepaket,
    Zustellbilanz,
    autonom_vermerken,
    basis_url_pruefen,
    nachricht,
    nachzustellende_freigaben,
    pakete,
    zustellen_mit_bilanz,
)

BASIS = "https://zentrale.example.test:8444"


def _zustellen(repository, envelopes, benachrichtiger, *, basis_url: str, artifact_root: Path) -> int:
    """Anzahl versendeter Mails ueber zustellen_mit_bilanz ohne GO-Tor (Tests
    ohne Pruefadresse, bewusst `zurueckhalten=None`); `zustellung.zustellen`
    gibt es nicht mehr (M5)."""
    return zustellen_mit_bilanz(
        repository,
        envelopes,
        benachrichtiger,
        basis_url=basis_url,
        artifact_root=artifact_root,
        zurueckhalten=None,
    ).zugestellt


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
        _zustellen(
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


def test_freigabe_betreff_nennt_die_fassung(tmp_path: Path, monkeypatch) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    (paket,) = pakete(ergebnis.approvals)

    betreff, _text, _anhaenge = nachricht(
        repository, paket, basis_url=BASIS, artifact_root=tmp_path / "applications"
    )

    assert betreff == "Freigabe Unterlagen: Beispiel GmbH – Automation Engineer (m/w/d) (Fassung 1)"


def test_langer_rollentitel_schneidet_die_fassung_im_freigabe_betreff_nicht_ab(
    tmp_path: Path, monkeypatch
) -> None:
    """Rollen duerfen bis 300 Zeichen lang sein. Der Betreff haelt die Grenze
    von 200 selbst ein und kuerzt den Titel, nicht die Fassung; benachrichtigung
    schneidet danach nichts mehr ab."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET role = ? WHERE application_id = ?",
            ("R" * 300, application_id),
        )
    (paket,) = pakete(ergebnis.approvals)
    wurzel = tmp_path / "applications"

    betreff, _text, _anhaenge = nachricht(repository, paket, basis_url=BASIS, artifact_root=wurzel)

    assert betreff.startswith("Freigabe Unterlagen: Beispiel GmbH – RRR")
    assert betreff.endswith("… (Fassung 1)")
    assert len(betreff) <= BETREFF_MAXLAENGE
    assert _zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1
    ((mail, _von, _an),) = gesendete_nachrichten(smtp)
    assert mail["Subject"] == betreff


def test_gescheiterte_zustellung_wird_mit_neuen_tokens_nachgeholt(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: ein SMTP-Fehler zwischen Tick und Mail laesst die Tokens verfallen —
    die Bewerbung wartet dann fuer immer auf eine Freigabe, die niemand erreicht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")

    assert (
        _zustellen(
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
    assert _zustellen(repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1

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
        _zustellen(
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


# --- Hilfen fuer die Tests der Pruefrunde -------------------------------------------


def _ereignisse(repository: ZentraleRepository, application_id: str) -> list[str]:
    return [
        e.event_type
        for e in repository.list_events(application_id)
        if e.event_type.startswith("benachrichtigung.")
    ]


def _letzter_fehlschlag(repository: ZentraleRepository, application_id: str) -> datetime:
    return max(
        datetime.fromisoformat(e.created_at)
        for e in repository.list_events(application_id)
        if e.event_type == FEHLGESCHLAGEN
    )


def _zweite_bewerbung(
    repository: ZentraleRepository,
    tmp_path: Path,
    *,
    url: str = "https://jobs.example.test/stelle/2",
    firma: str = "Zweite AG",
):
    zweite = neue_bewerbung(repository, url=url, firma=firma)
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
    return zweite, zweites


def _geheimnisfrei(tokens: list[str], *texte: str) -> None:
    for token in tokens:
        for text in texte:
            assert token not in text


def test_anschreiben_ausserhalb_der_wurzel_wird_nicht_verschickt_und_nicht_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    """Ruling 1: Pfad strikt aufloesen und unter dem Artefaktverzeichnis
    verlangen — eine Kopie mit denselben Bytes ausserhalb zaehlt nicht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    draussen = tmp_path / "anderswo" / "Anschreiben.pdf"
    draussen.parent.mkdir()
    shutil.copyfile(pdf_pfad, draussen)
    with repository.connection:
        repository.connection.execute(
            "UPDATE artifacts SET path = ? WHERE application_id = ? AND kind = 'anschreiben-pdf'",
            (str(draussen), application_id),
        )

    assert (
        _zustellen(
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
    assert fehlt.payload["grund"] == "Anschreiben-PDF liegt ausserhalb des Artefaktverzeichnisses"
    assert set(fehlt.payload["approval_ids"]) == {e.approval_id for e in ergebnis.approvals}
    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()


@pytest.mark.parametrize(
    ("bruch", "grund"),
    [
        ("pdf-fehlt", "Anschreiben-PDF fehlt"),
        ("pdf-unlesbar", "Anschreiben-PDF ist nicht lesbar"),
        ("ergebnis-fehlt", "Verarbeitungsergebnis fehlt"),
        ("wurzel-fehlt", "Artefaktverzeichnis fehlt"),
    ],
)
def test_fehlende_oder_unlesbare_datei_gilt_als_voruebergehend_und_wird_nachgestellt(
    tmp_path: Path, monkeypatch, bruch: str, grund: str
) -> None:
    """(c): Eine fehlende oder unlesbare Datei (Volume nicht eingehaengt) ist
    kein Mangel der Unterlage — Fehlschlag, nach der Wartezeit neue Tokens.
    Nur Hash-Abweichung und Pfad ausserhalb bleiben endgueltig."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    if bruch == "pdf-fehlt":
        Path(pdf_pfad).unlink()
    elif bruch == "pdf-unlesbar":
        Path(pdf_pfad).unlink()
        Path(pdf_pfad).mkdir()
    elif bruch == "ergebnis-fehlt":
        (ergebnis_pfad,) = repository.connection.execute(
            "SELECT path FROM artifacts WHERE application_id = ? AND kind = 'processing-result'",
            (application_id,),
        ).fetchone()
        Path(ergebnis_pfad).unlink()
    else:
        wurzel = tmp_path / "nicht-eingehaengt"

    assert (
        _zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS, artifact_root=wurzel)
        == 0
    )

    assert smtp.instanzen == []
    assert _ereignisse(repository, application_id) == [FEHLGESCHLAGEN]
    (gescheitert,) = [
        e for e in repository.list_events(application_id) if e.event_type == FEHLGESCHLAGEN
    ]
    assert gescheitert.payload["grund"] == grund
    letzter = _letzter_fehlschlag(repository, application_id)
    assert nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=14)) == ()
    neu = nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=15))
    assert {e.decision for e in neu} == {"approve", "revise", "reject"}


def test_kaputte_unterlage_haelt_die_zustellung_anderer_bewerbungen_nicht_auf(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, erste, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    zweite, zweites = _zweite_bewerbung(repository, tmp_path)
    pdf_pfad, _hash = repository.document_artifact(erste, "anschreiben-pdf", 1)
    Path(pdf_pfad).write_bytes(b"%PDF-1.4 verfaelscht")

    assert (
        _zustellen(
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
    assert _ereignisse(repository, erste) == [UNTERLAGE_FEHLT]
    assert _ereignisse(repository, zweite) == [ZUGESTELLT]


def test_bilanz_zaehlt_jeden_ausgang_eines_aufrufs(tmp_path: Path, monkeypatch) -> None:
    """Die Tick-Ausgabe macht haengende Zustellungen sichtbar: je Paket genau
    ein Ausgang, alle drei in einem Aufruf."""
    smtp, repository, erste, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    zweite, zweites = _zweite_bewerbung(repository, tmp_path)
    dritte, drittes = _zweite_bewerbung(
        repository, tmp_path, url="https://jobs.example.test/stelle/3", firma="Dritte KG"
    )
    verfaelscht, _hash = repository.document_artifact(erste, "anschreiben-pdf", 1)
    Path(verfaelscht).write_bytes(b"%PDF-1.4 verfaelscht")
    fehlt, _hash = repository.document_artifact(zweite, "anschreiben-pdf", 1)
    Path(fehlt).unlink()

    bilanz = zustellen_mit_bilanz(
        repository,
        (*ergebnis.approvals, *zweites.approvals, *drittes.approvals),
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=None,
    )

    assert bilanz == Zustellbilanz(zugestellt=1, fehlgeschlagen=1, unterlage_fehlt=1)
    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    assert "Dritte KG" in gesendet["Subject"]
    assert _ereignisse(repository, erste) == [UNTERLAGE_FEHLT]
    assert _ereignisse(repository, zweite) == [FEHLGESCHLAGEN]
    assert _ereignisse(repository, dritte) == [ZUGESTELLT]


def test_bilanz_uebergeht_einen_unbekannten_ausgang(tmp_path: Path, monkeypatch) -> None:
    """Ein kuenftiger Ausgang ohne eigenen Zaehler bricht die Zustellung der
    uebrigen Pakete nicht mit KeyError ab."""
    smtp, repository, _erste, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    _zweite, zweites = _zweite_bewerbung(repository, tmp_path)
    from bewerbung.zentrale import zustellung

    echt = zustellung._paket_zustellen
    ausgaenge: list[str] = []

    def mal_unbekannt(repository_, paket, *werte, **optionen):
        if not ausgaenge:
            ausgaenge.append("benachrichtigung.kuenftig")
            return "benachrichtigung.kuenftig", {"grund": "neu"}
        ausgaenge.append(ZUGESTELLT)
        return echt(repository_, paket, *werte, **optionen)

    monkeypatch.setattr(zustellung, "_paket_zustellen", mal_unbekannt)

    bilanz = zustellen_mit_bilanz(
        repository,
        (*ergebnis.approvals, *zweites.approvals),
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=None,
    )

    assert ausgaenge == ["benachrichtigung.kuenftig", ZUGESTELLT]
    assert bilanz == Zustellbilanz(zugestellt=1, fehlgeschlagen=0, unterlage_fehlt=0)
    assert len(gesendete_nachrichten(smtp)) == 1


def test_absturz_zwischen_tick_und_mail_wird_erst_nach_der_schonfrist_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    """(d): Der Tick hat die Freigaben committet, der Prozess stirbt vor der
    Mail — kein Zustellereignis. Ein paralleler Tick koennte genau diese
    Freigaben noch zustellen; neu ausgestellt wird erst nach der Schonfrist."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    ausgestellt = min(datetime.fromisoformat(e.created_at) for e in ergebnis.approvals)

    assert nachzustellende_freigaben(repository, jetzt=ausgestellt + timedelta(minutes=14)) == ()
    neu = nachzustellende_freigaben(repository, jetzt=ausgestellt + timedelta(minutes=15))

    assert {e.decision for e in neu} == {"approve", "revise", "reject"}
    assert not {e.approval_id for e in neu} & {e.approval_id for e in ergebnis.approvals}
    alt = umschlag(ergebnis, "approve")
    with pytest.raises(ApprovalError):
        consume_approval(repository, alt.approval_id, alt.token, _bindung(alt), "approve")
    assert _zustellen(repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1
    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    frisch = next(e for e in neu if e.decision == "approve")
    text = gesendet.get_body(preferencelist=("plain",)).get_content()
    assert _links(text)["Freigeben"] == f"{BASIS}/freigabe/{frisch.approval_id}?t={frisch.token}"
    assert nachzustellende_freigaben(repository, jetzt=ausgestellt + timedelta(days=1)) == ()


def _zur_versandfreigabe(repository: ZentraleRepository, ergebnis) -> tuple:
    """Simuliert das Ende der Portal-Phase (nicht Teil dieser Task): Die
    Bewerbung wartet auf die Absendefreigabe derselben Fassung und Bindung."""
    vorlage = umschlag(ergebnis, "approve")
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET status = 'wartet_auf_absendefreigabe' WHERE application_id = ?",
            (vorlage.application_id,),
        )
    return tuple(
        ensure_current_approval(
            repository,
            ApprovalBinding(
                vorlage.application_id,
                vorlage.run_id,
                "send",
                vorlage.artifact_version,
                vorlage.binding_sha256,
                entscheidung,
            ),
        )
        for entscheidung in ("approve", "reject")
    )


def test_versandfreigabe_traegt_zwei_links_ohne_anhang_und_wird_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    # Nachgestellt wird die Versand-Freigabe nur beim E-Mail-Weg (Portal: siehe unten).
    _ziel_ereignis(
        repository, application_id, EREIGNIS, kanal="email", an="hr@firma.de", quelle="cli"
    )
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")
    # Ein Fehlschlag der Unterlagen-Stufe zaehlt nicht fuer die Versand-Stufe.
    assert _zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 0
    versand = _zur_versandfreigabe(repository, ergebnis)
    assert _zustellen(repository, versand, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 0
    smtp.fehler_beim_login = None

    neu = nachzustellende_freigaben(
        repository, jetzt=_letzter_fehlschlag(repository, application_id) + timedelta(minutes=15)
    )

    assert [(e.stage, e.decision) for e in neu] == [("send", "approve"), ("send", "reject")]
    assert _zustellen(repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1
    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    assert gesendet["Subject"].startswith("Freigabe Versand: Beispiel GmbH")
    text = gesendet.get_body(preferencelist=("plain",)).get_content()
    assert _links(text) == {
        "Freigeben": f"{BASIS}/freigabe/{neu[0].approval_id}?t={neu[0].token}",
        "Ablehnen": f"{BASIS}/freigabe/{neu[1].approval_id}?t={neu[1].token}",
    }
    assert list(gesendet.iter_attachments()) == []
    assert "Anhang:" not in text
    gruende = {
        z[0]
        for z in repository.connection.execute(
            "SELECT revocation_reason FROM approvals WHERE stage = 'send' AND revoked_at IS NOT NULL"
        )
    }
    assert gruende == {"neu_zugestellt"}


@pytest.mark.parametrize(
    "ziel",
    [None, {"kanal": "fax", "an": None, "quelle": "kaputt"}],
    ids=["portal_aus_der_aufnahme", "unlesbar"],
)
def test_versandfreigabe_einer_portal_bewerbung_wird_nie_nachgestellt(
    tmp_path: Path, monkeypatch, caplog, ziel
) -> None:
    """Portal-Weg: Die Versand-Freigabe geht nie per Mail an Felix, also stellt die
    Nachzustellung sie auch nicht neu aus — auch nicht bei unlesbarem Versandziel (fail
    closed; Ruling R11)."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    if ziel is not None:
        _ziel_ereignis(repository, application_id, EREIGNIS, **ziel)
    versand = _zur_versandfreigabe(repository, ergebnis)

    for spaeter in (timedelta(minutes=15), timedelta(days=30)):
        jetzt = max(datetime.fromisoformat(e.created_at) for e in versand) + spaeter
        assert nachzustellende_freigaben(repository, jetzt=jetzt) == ()

    lebend = repository.connection.execute(
        "SELECT approval_id FROM approvals WHERE stage = 'send' AND revoked_at IS NULL"
    ).fetchall()
    assert {z[0] for z in lebend} == {e.approval_id for e in versand}
    assert gesendete_nachrichten(smtp) == []
    assert ("unlesbar" in caplog.text) is (ziel is not None)


def _versand_zeilen(text: str) -> list[str]:
    return [zeile for zeile in text.splitlines() if zeile.startswith("Versand:")]


def _ziel_ereignis(repository: ZentraleRepository, application_id: str, art: str, **werte) -> None:
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    akteur = "sales-ui:felix" if art == EREIGNIS_BESTAETIGT else "test"
    repository.append_event(application_id, bewerbung.run_id, art, akteur, werte)


@pytest.mark.parametrize(
    ("ereignisse", "zeile"),
    [
        # Aufnahme ohne Adresse in der Anzeige: der Portal-Weg.
        ([], "Versand:    Portal – Handarbeit nötig"),
        (
            [(EREIGNIS, {"kanal": "email", "an": "hr@firma.de", "quelle": "cli"})],
            "Versand:    E-Mail an hr@firma.de",
        ),
        # Vor H4 angelegt: E-Mail ohne Adresse geht nicht raus.
        (
            [(EREIGNIS, {"kanal": "email", "an": None, "quelle": "aufnahme"})],
            "Versand:    Portal – Handarbeit nötig",
        ),
        (
            [(EREIGNIS, {"kanal": "fax", "an": None, "quelle": "kaputt"})],
            "Versand:    Versandziel nicht lesbar – Handarbeit nötig",
        ),
        (
            [
                (EREIGNIS, {"kanal": "email", "an": "hr@firma.de", "quelle": "pult"}),
                (EREIGNIS_BESTAETIGT, {"fassung": 1, "kanal": "email", "an": "hr@firma.de"}),
            ],
            "Versand:    E-Mail an hr@firma.de",
        ),
        # Nach der Bestaetigung geaendert: der Klick sendet an das aktuelle Ziel; die
        # bestaetigte Adresse steht daneben.
        (
            [
                (EREIGNIS, {"kanal": "email", "an": "hr@firma.de", "quelle": "pult"}),
                (EREIGNIS_BESTAETIGT, {"fassung": 1, "kanal": "email", "an": "hr@firma.de"}),
                (EREIGNIS, {"kanal": "email", "an": "jobs@andere.de", "quelle": "pult"}),
            ],
            "Versand:    E-Mail an jobs@andere.de (im Pult bestätigt: hr@firma.de)",
        ),
        # Die Bestaetigung einer anderen Fassung zaehlt nicht.
        (
            [
                (EREIGNIS, {"kanal": "email", "an": "jobs@andere.de", "quelle": "pult"}),
                (EREIGNIS_BESTAETIGT, {"fassung": 2, "kanal": "email", "an": "hr@firma.de"}),
            ],
            "Versand:    E-Mail an jobs@andere.de",
        ),
    ],
    ids=[
        "portal",
        "email",
        "email_ohne_adresse",
        "unlesbar",
        "bestaetigt",
        "bestaetigt_dann_geaendert",
        "andere_fassung",
    ],
)
def test_versandfreigabe_nennt_weg_und_empfaenger(tmp_path: Path, monkeypatch, ereignisse, zeile):
    """Die Versand-Freigabe-Mail nennt Weg und Empfaenger; die Unterlagen-Mail nicht."""
    smtp, repository, application_id, ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    for art, werte in ereignisse:
        _ziel_ereignis(repository, application_id, art, **werte)
    wurzel = tmp_path / "applications"
    (unterlagen,) = pakete(ergebnis.approvals)
    _betreff, text_unterlagen, _anhaenge = nachricht(
        repository, unterlagen, basis_url=BASIS, artifact_root=wurzel
    )
    (versand,) = pakete(_zur_versandfreigabe(repository, ergebnis))

    _betreff, text, _anhaenge = nachricht(repository, versand, basis_url=BASIS, artifact_root=wurzel)

    assert _versand_zeilen(text) == [zeile]
    assert _versand_zeilen(text_unterlagen) == []
    assert "Versandweg:" in text_unterlagen


def test_nachzustellung_verlangt_eine_kanonische_bindung(tmp_path: Path, monkeypatch) -> None:
    """Dieselbe Formpruefung wie im Tick: ohne `sha256:<64 hex>` keine neuen Freigaben."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    with repository.connection:
        repository.connection.execute(
            "UPDATE artifacts SET sha256 = 'documents-sha256' "
            "WHERE application_id = ? AND kind = 'approval-binding'",
            (application_id,),
        )

    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()


def test_wiederholte_fehlschlaege_verdoppeln_die_wartezeit_bis_16_stunden(
    tmp_path: Path, monkeypatch
) -> None:
    """(a): Nach dem n-ten Fehlschlag seit der letzten Zustellung wartet die
    Nachzustellung 15 min * 2**min(n-1, 6) — 15 min bis 16 h."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")
    umschlaege = ergebnis.approvals

    for fehlschlag, minuten in enumerate((15, 30, 60, 120, 240, 480, 960, 960), start=1):
        assert (
            _zustellen(
                repository,
                umschlaege,
                benachrichtiger,
                basis_url=BASIS,
                artifact_root=tmp_path / "applications",
            )
            == 0
        )
        letzter = _letzter_fehlschlag(repository, application_id)
        frueh = nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=minuten - 1))
        assert frueh == (), fehlschlag
        umschlaege = nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=minuten))
        assert len(umschlaege) == 3, fehlschlag


def test_firmenname_mit_einzelnem_surrogat_wird_ersetzt_und_verraet_kein_token(
    tmp_path: Path, monkeypatch, capsys, caplog
) -> None:
    """Ruling 2 / (b): Ein einzelnes Surrogat im Firmennamen liesse
    nachricht_bauen mit einem UnicodeEncodeError scheitern, dessen .object den
    ganzen Rumpf samt Freigabe-Links traegt. Die Zentrale ersetzt es durch
    U+FFFD; die Mail geht raus, der Token steht nur in ihr."""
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
    betreff, _text, _anhaenge = nachricht(
        repository, paket, basis_url=BASIS, artifact_root=tmp_path / "applications"
    )
    assert betreff.startswith("Freigabe Unterlagen: Beispiel \ufffd GmbH")

    gesendet = _zustellen(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
    )

    assert gesendet == 1
    ((mail, _von, _an),) = gesendete_nachrichten(smtp)
    assert "Beispiel \ufffd GmbH" in mail["Subject"]
    text = mail.get_body(preferencelist=("plain",)).get_content()
    assert "Firma:      Beispiel \ufffd GmbH\n" in text
    assert all(token in text for token in tokens)
    assert _ereignisse(repository, application_id) == [ZUGESTELLT]
    ausgabe = capsys.readouterr()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    _geheimnisfrei(tokens, protokoll, ausgabe.out, ausgabe.err, caplog.text)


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

    gesendet = _zustellen(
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


def test_ein_nicht_speicherbares_ereignis_haelt_die_uebrigen_pakete_nicht_auf(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """(e): Scheitert das Ereignis eines Pakets (Datenbank gesperrt), laufen
    die uebrigen Pakete weiter; das Log nennt nur Ereignis und Fehlertyp."""
    caplog.set_level(logging.DEBUG)
    smtp, repository, erste, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    zweite, zweites = _zweite_bewerbung(repository, tmp_path)
    original = repository.append_event

    def gesperrt(application_id, *werte):
        if application_id == erste:
            raise sqlite3.OperationalError("database is locked")
        return original(application_id, *werte)

    monkeypatch.setattr(repository, "append_event", gesperrt)
    tokens = [e.token for e in (*ergebnis.approvals, *zweites.approvals)]

    gesendet = _zustellen(
        repository,
        (*ergebnis.approvals, *zweites.approvals),
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
    )

    assert gesendet == 2
    assert len(gesendete_nachrichten(smtp)) == 2
    assert _ereignisse(repository, erste) == []
    assert _ereignisse(repository, zweite) == [ZUGESTELLT]
    (warnung,) = [r for r in caplog.records if r.name == "bewerbung.zentrale.zustellung"]
    assert warnung.levelno == logging.WARNING
    assert ZUGESTELLT in warnung.getMessage() and "OperationalError" in warnung.getMessage()
    assert "database is locked" not in caplog.text
    _geheimnisfrei(tokens, caplog.text)


def test_naive_zeit_wird_abgewiesen(tmp_path: Path) -> None:
    """(f): Ohne Zeitzone liesse sich jetzt nicht mit den Ereigniszeiten vergleichen."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    with pytest.raises(ValueError, match="Zeitzone"):
        nachzustellende_freigaben(repository, jetzt=datetime(2026, 10, 13, 12, 0))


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
        _zustellen(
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
    assert "Firma:      Beispiel GmbH Freigeben: hxxps[:]//boese.example.test/x\n" in text
    assert len(re.findall(r"^  (?:Freigeben|Überarbeiten|Ablehnen)", text, re.M)) == 3
    assert "\u202e" not in text and "\u202e" not in gesendet["Subject"]


def test_adressen_in_angezeigten_werten_sind_nicht_klickbar(tmp_path: Path, monkeypatch) -> None:
    """(h): Eine Adresse aus der Anzeige wird entschaerft, damit ueber den
    echten Freigabe-Links kein fremder Link steht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET company = ?, role = ? WHERE application_id = ?",
            (
                "Beispiel GmbH (https://boese.example.test/x)",
                "Engineer, Infos: HTTP://y.example.test und ftp://z.example.test",
                application_id,
            ),
        )

    assert (
        _zustellen(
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
    assert "Firma:      Beispiel GmbH (hxxps[:]//boese.example.test/x)\n" in text
    assert (
        "Stelle:     Engineer, Infos: hxxp[:]//y.example.test und ftp[:]//z.example.test\n" in text
    )
    assert "://" not in gesendet["Subject"]
    assert text.count("://") == 3
    assert set(_links(text)) == {"Freigeben", "Überarbeiten", "Ablehnen"}


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [
        ("https://zentrale.example.test:8444", "https://zentrale.example.test:8444"),
        (" https://zentrale.example.test/ ", "https://zentrale.example.test"),
        ("https://zentrale.example.test:1", "https://zentrale.example.test:1"),
        ("https://zentrale.example.test:65535", "https://zentrale.example.test:65535"),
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
        "https://zentrale.example.test:",
        "https://zentrale.example.test:/",
        "https://zentrale.example.test:0",
        "https://zentrale.example.test:65536",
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


def test_basis_url_pruefen_nimmt_grossbuchstaben_im_rechnernamen() -> None:
    assert basis_url_pruefen("https://Zentrale.Example.TEST:8444") == (
        "https://Zentrale.Example.TEST:8444"
    )


@pytest.mark.parametrize(
    "wert",
    [
        # Platzhalter aus deploy/bot/.env.beispiel: wer ihn uebernimmt, bekaeme
        # sonst Freigabe-Links ins Leere statt eines Abbruchs.
        "https://<rechner>.<tailnet>.ts.net:8444",
        "https://zentrale_1.example.test",
        "https://zentrale!.example.test",
    ],
)
def test_basis_url_pruefen_weist_rechnernamen_ausserhalb_rfc_1123_ab(wert: str) -> None:
    with pytest.raises(ValueError, match="BEWERBUNG_BASIS_URL") as fehler:
        basis_url_pruefen(wert)
    # Die Meldung nennt nur den Variablennamen, nie den Wert.
    assert wert not in str(fehler.value)
    assert "<" not in str(fehler.value) and "example" not in str(fehler.value)


# --- Zurueckhalten bis zum GO der Pruefadresse (M4 Teil 1, Task 5) ---------------------


def _zurueckgehalten(repository: ZentraleRepository, application_id: str) -> list:
    return [e for e in repository.list_events(application_id) if e.event_type == ZURUECKGEHALTEN]


def test_zurueckgehaltene_unterlagen_gehen_nicht_raus_und_stehen_im_protokoll(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    gefragt: list[tuple[str, int]] = []

    def zurueckhalten(bewerbung: str, fassung: int) -> bool:
        gefragt.append((bewerbung, fassung))
        return True

    bilanz = zustellen_mit_bilanz(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=zurueckhalten,
    )

    assert bilanz == Zustellbilanz(
        zugestellt=0, fehlgeschlagen=0, unterlage_fehlt=0, zurueckgehalten=1
    )
    assert gefragt == [(application_id, 1)]
    assert smtp.instanzen == []
    (ereignis,) = _zurueckgehalten(repository, application_id)
    assert ereignis.actor == "control-plane"
    assert (ereignis.payload["stage"], ereignis.payload["artifact_version"]) == ("documents", 1)
    assert set(ereignis.payload["approval_ids"]) == {e.approval_id for e in ergebnis.approvals}
    assert _ereignisse(repository, application_id) == [ZURUECKGEHALTEN]
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    _geheimnisfrei([e.token for e in ergebnis.approvals], protokoll)


def test_nein_beim_zurueckhalten_stellt_wie_bisher_zu(tmp_path: Path, monkeypatch) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)

    bilanz = zustellen_mit_bilanz(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=lambda _bewerbung, _fassung: False,
    )

    assert bilanz == Zustellbilanz(zugestellt=1, fehlgeschlagen=0, unterlage_fehlt=0)
    assert bilanz.zurueckgehalten == 0
    assert len(gesendete_nachrichten(smtp)) == 1
    assert _ereignisse(repository, application_id) == [ZUGESTELLT]


def test_zurueckhalten_gilt_nur_fuer_die_unterlagen_stufe(tmp_path: Path, monkeypatch) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    versand = _zur_versandfreigabe(repository, ergebnis)

    bilanz = zustellen_mit_bilanz(
        repository,
        versand,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=lambda _bewerbung, _fassung: True,
    )

    assert (bilanz.zugestellt, bilanz.zurueckgehalten) == (1, 0)
    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    assert gesendet["Subject"].startswith("Freigabe Versand:")


def test_fehler_beim_zurueckhalten_haelt_zurueck_und_nennt_nur_den_typ(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """Fail closed: Laesst sich das GO nicht pruefen, geht die Freigabe-Mail
    nicht raus; Log und Ereignis tragen keinen Ausnahmetext."""
    caplog.set_level(logging.DEBUG)
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)

    def kaputt(_bewerbung: str, _fassung: int) -> bool:
        raise sqlite3.OperationalError("database is locked: geheimer Text")

    bilanz = zustellen_mit_bilanz(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=kaputt,
    )

    assert (bilanz.zugestellt, bilanz.zurueckgehalten) == (0, 1)
    assert smtp.instanzen == []
    assert _ereignisse(repository, application_id) == [ZURUECKGEHALTEN]
    assert "OperationalError" in caplog.text
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    assert "geheimer Text" not in caplog.text + protokoll


def _halten_bis_zum_go(repository: ZentraleRepository):
    """Das Tor aus betrieb.tick_und_zustellen bei eingerichteter Pruefadresse."""

    def zurueckhalten(bewerbung: str, fassung: int) -> bool:
        return not durchsicht.go_liegt_vor(repository, bewerbung, fassung)

    return zurueckhalten


def _zurueckhalten_ohne_go(tmp_path: Path, monkeypatch):
    """Die Freigabe-Mail von Fassung 1 ist zurueckgehalten, ein GO fehlt noch."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    bilanz = zustellen_mit_bilanz(
        repository,
        ergebnis.approvals,
        benachrichtiger,
        basis_url=BASIS,
        artifact_root=tmp_path / "applications",
        zurueckhalten=_halten_bis_zum_go(repository),
    )
    assert bilanz.zurueckgehalten == 1
    return smtp, repository, application_id, ergebnis, benachrichtiger


def test_zurueckgehaltene_fassung_wird_nur_nach_dem_go_und_dann_ohne_wartezeit_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    """Zwei Fehlschlaege vor dem Einschalten der Durchsicht: die Wartezeit
    waere 30 Minuten. Zurueckgehalten gilt sie nicht mehr — ohne GO nie, mit
    GO sofort; die beim Zurueckhalten lebenden Tokens werden widerrufen."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    wurzel = tmp_path / "applications"
    tor = _halten_bis_zum_go(repository)
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")
    assert _zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 0
    erneut = nachzustellende_freigaben(
        repository, jetzt=_letzter_fehlschlag(repository, application_id) + timedelta(minutes=15)
    )
    assert _zustellen(repository, erneut, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 0
    smtp.fehler_beim_login = None
    letzter = _letzter_fehlschlag(repository, application_id)
    gehalten = nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=30))
    assert len(gehalten) == 3
    bilanz = zustellen_mit_bilanz(
        repository, gehalten, benachrichtiger, basis_url=BASIS, artifact_root=wurzel, zurueckhalten=tor
    )
    assert (bilanz.zugestellt, bilanz.zurueckgehalten) == (0, 1)
    assert gesendete_nachrichten(smtp) == []

    # Ohne GO nie faellig, auch nicht nach Wochen.
    assert nachzustellende_freigaben(repository, jetzt=letzter + timedelta(days=30)) == ()
    assert durchsicht.go_erfassen(repository, application_id, 1, quelle="operator")

    # Mit GO sofort, obwohl die Wartezeit nach dem zweiten Fehlschlag nicht um ist.
    neu = nachzustellende_freigaben(repository, jetzt=letzter + timedelta(minutes=1))

    assert {e.decision for e in neu} == {"approve", "revise", "reject"}
    assert all(e.token for e in neu)
    for alt in gehalten:
        assert not approval_token_matches(repository, alt.approval_id, alt.token)
    gruende = {
        z[0]
        for z in repository.connection.execute(
            "SELECT revocation_reason FROM approvals WHERE approval_id IN (?, ?, ?)",
            tuple(e.approval_id for e in gehalten),
        )
    }
    assert gruende == {"neu_zugestellt"}
    assert zustellen_mit_bilanz(
        repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel, zurueckhalten=tor
    ) == Zustellbilanz(zugestellt=1, fehlgeschlagen=0, unterlage_fehlt=0)
    ((gesendet, _von, _an),) = gesendete_nachrichten(smtp)
    frisch = next(e for e in neu if e.decision == "approve")
    text = gesendet.get_body(preferencelist=("plain",)).get_content()
    assert _links(text)["Freigeben"] == f"{BASIS}/freigabe/{frisch.approval_id}?t={frisch.token}"
    assert approval_token_matches(repository, frisch.approval_id, frisch.token)
    assert nachzustellende_freigaben(repository, jetzt=letzter + timedelta(days=1)) == ()


def test_ohne_go_stellt_die_nachzustellung_auch_ohne_tor_nichts_nach(
    tmp_path: Path, monkeypatch
) -> None:
    """Ruling (Fix-Runde 1): Nur das GO gibt eine zurueckgehaltene Fassung frei,
    nie ein fehlendes Tor (Durchsicht abgeschaltet). Danach gibt das GO sie frei,
    und die Mail geht auch ohne Tor raus."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _zurueckhalten_ohne_go(
        tmp_path, monkeypatch
    )
    wurzel = tmp_path / "applications"

    spaeter = datetime.now(timezone.utc) + timedelta(days=30)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()

    assert gesendete_nachrichten(smtp) == []
    for alt in ergebnis.approvals:
        assert approval_token_matches(repository, alt.approval_id, alt.token)
    assert _ereignisse(repository, application_id) == [ZURUECKGEHALTEN]

    assert durchsicht.go_erfassen(repository, application_id, 1, quelle="operator")
    neu = nachzustellende_freigaben(repository, jetzt=datetime.now(timezone.utc))
    assert {e.decision for e in neu} == {"approve", "revise", "reject"}
    assert _zustellen(repository, neu, benachrichtiger, basis_url=BASIS, artifact_root=wurzel) == 1


def test_fehler_beim_go_pruefen_stellt_nichts_nach(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    smtp, repository, application_id, ergebnis, benachrichtiger = _zurueckhalten_ohne_go(
        tmp_path, monkeypatch
    )
    assert durchsicht.go_erfassen(repository, application_id, 1, quelle="operator")

    def kaputt(*_werte: object) -> bool:
        raise sqlite3.OperationalError("database is locked: geheimer Text")

    monkeypatch.setattr(durchsicht, "go_liegt_vor", kaputt)

    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()
    for alt in ergebnis.approvals:
        assert approval_token_matches(repository, alt.approval_id, alt.token)
    assert "OperationalError" in caplog.text
    assert "geheimer Text" not in caplog.text


def test_jeder_oeffentliche_zustellweg_kennt_das_go_tor() -> None:
    """Final-Review M5: `zustellung._zustellen()` stellte ohne `zurueckhalten`
    zu — ein spaeterer Aufrufer haette das GO-Tor umgangen. Der einzige
    oeffentliche Weg zum Benachrichtiger ist zustellen_mit_bilanz."""
    import inspect

    from bewerbung.zentrale import zustellung

    wege = sorted(
        name
        for name, funktion in vars(zustellung).items()
        if inspect.isfunction(funktion)
        and not name.startswith("_")
        and funktion.__module__ == zustellung.__name__
        and "benachrichtiger" in inspect.signature(funktion).parameters
    )

    assert wege == ["zustellen_mit_bilanz"]
    assert "zurueckhalten" in inspect.signature(zustellung.zustellen_mit_bilanz).parameters
    assert not hasattr(zustellung, "zustellen")


def test_zurueckhalten_ist_pflicht_ohne_standardwert() -> None:
    """Vor Task 7, K3: Mit `zurueckhalten=None` als Standardwert umginge ein
    kuenftiger Aufrufer, der den Parameter vergisst, das GO-Tor still. Er ist
    ein Pflicht-Schluesselwortargument; `None` steht nur ausdruecklich dort, wo
    bewusst ohne Durchsicht zugestellt wird."""
    import inspect

    with pytest.raises(TypeError, match="zurueckhalten"):
        zustellen_mit_bilanz(  # type: ignore[call-arg]
            None, (), None, basis_url=BASIS, artifact_root=Path("unbenutzt")
        )

    parameter = inspect.signature(zustellen_mit_bilanz).parameters["zurueckhalten"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty


# --- A2 Task 6: Freigaben der Autonomie werden nie gemailt, auch nicht nachgestellt -------------


def _autonomes_paket(ergebnis) -> Freigabepaket:
    (paket,) = pakete(ergebnis.approvals)
    return paket


def test_autonom_vermerken_schreibt_ein_ereignis_ohne_token(tmp_path: Path, monkeypatch) -> None:
    _smtp, repository, application_id, ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    paket = _autonomes_paket(ergebnis)

    autonom_vermerken(repository, paket)

    assert AUTONOM == "benachrichtigung.autonom"
    (vermerk,) = [e for e in repository.list_events(application_id) if e.event_type == AUTONOM]
    assert vermerk.actor == "control-plane"
    assert vermerk.payload == {
        "stage": "documents",
        "artifact_version": 1,
        "approval_ids": [umschlag_.approval_id for umschlag_ in paket.envelopes],
    }
    alle = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    assert all(umschlag_.token not in alle for umschlag_ in paket.envelopes)
    assert repository.connection.in_transaction is False


@pytest.mark.parametrize("vermerkt", [False, True])
def test_vermerk_haelt_die_nachzustellung_an(tmp_path: Path, monkeypatch, vermerkt: bool) -> None:
    """Gegenprobe: Dieselbe nie zugestellte Freigabe wird ohne Vermerk nach der Schonfrist neu
    ausgestellt, mit Vermerk nie (auch nicht nach Monaten)."""
    _smtp, repository, _application_id, ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    if vermerkt:
        autonom_vermerken(repository, _autonomes_paket(ergebnis))
    jetzt = datetime.now(timezone.utc)

    neu = [
        nachzustellende_freigaben(repository, jetzt=jetzt + abstand)
        for abstand in (timedelta(minutes=16), timedelta(days=1), timedelta(days=60))
    ]

    if vermerkt:
        assert neu == [(), (), ()]
        assert repository.connection.execute(
            "SELECT COUNT(*) FROM approvals WHERE revoked_at IS NOT NULL"
        ).fetchone()[0] == 0
    else:
        assert {e.decision for e in neu[0]} == {"approve", "revise", "reject"}


def test_vermerk_gilt_nur_fuer_stufe_und_fassung(tmp_path: Path, monkeypatch) -> None:
    _smtp, repository, _application_id, ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    paket = _autonomes_paket(ergebnis)
    fremde_stufe = replace(paket, stage="send")
    andere_fassung = replace(paket, artifact_version=2)
    autonom_vermerken(repository, fremde_stufe)
    autonom_vermerken(repository, andere_fassung)

    neu = nachzustellende_freigaben(repository, jetzt=datetime.now(timezone.utc) + timedelta(hours=1))

    assert {e.decision for e in neu} == {"approve", "revise", "reject"}


def test_unlesbarer_vermerk_haelt_die_nachzustellung_an(tmp_path: Path, monkeypatch) -> None:
    """Fail closed: Ein Vermerk der Autonomie, den man nicht lesen kann, gilt als Vermerk."""
    _smtp, repository, application_id, _ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    with repository.connection:
        repository.connection.execute(
            "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
            "VALUES (?, ?, ?, 'control-plane', 'kein json', ?)",
            (application_id, bewerbung.run_id, AUTONOM, datetime.now(timezone.utc).isoformat()),
        )

    neu = nachzustellende_freigaben(repository, jetzt=datetime.now(timezone.utc) + timedelta(days=1))

    assert neu == ()


def test_vermerk_der_anderen_bewerbung_zaehlt_nicht(tmp_path: Path, monkeypatch) -> None:
    _smtp, repository, application_id, ergebnis, _benachrichtiger = _bereit(tmp_path, monkeypatch)
    andere = neue_bewerbung(repository, url="https://jobs.example.test/stelle/2", firma="Zwei GmbH")
    paket = _autonomes_paket(ergebnis)
    bewerbung = repository.get_application(andere)
    assert bewerbung is not None
    autonom_vermerken(repository, replace(paket, application_id=andere, run_id=bewerbung.run_id))

    neu = nachzustellende_freigaben(repository, jetzt=datetime.now(timezone.utc) + timedelta(hours=1))

    assert {e.application_id for e in neu} == {application_id}
