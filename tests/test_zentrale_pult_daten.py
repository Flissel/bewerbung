"""Pult-Daten (H1, Task 2): Karten, Verlauf und Feedback fuer die Freigabeseite.

Die Bewerbungen kommen wie im Betrieb zustande: Aufnahme, Entwurf, Werkstatt-Tick
bis `wartet_auf_unterlagenfreigabe` (tests/bot_hilfen.py). Alle Personendaten sind
erfunden.
"""

import json
import logging
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from autonomie_hilfen import artefakte_wurzel, hermes_fassung_anlegen
from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    neue_bewerbung,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_runtime,
)

from test_zentrale_portal_weg import (  # noqa: F401  (Fixture `portal`)
    JETZT as PORTAL_JETZT,
    ZEILEN as PORTAL_ZEILEN,
    portal,
)

from bewerbung import cli
from bewerbung.control.runtime import TickResult
from bewerbung.zentrale import (
    aenderungen,
    anzeige_pruefung,
    autonomie,
    durchsicht,
    entwuerfe,
    laeufe,
    pruefnotiz,
    pult_daten,
    ueberarbeitung,
    zustellung,
)
from bewerbung.zentrale.bedienung import archivieren
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    AKTEUR_ANZEIGE,
    PultAblehnung,
    anzeige_offline_ablehnen,
    approval_binding_by_id,
    consume_approval,
    entscheiden_ohne_token,
    ueberarbeitung_ausloesen,
)
from bewerbung.zentrale.pult_daten import (
    PultKarte,
    PultVerlauf,
    PultVersendet,
    entschiedene_bewerbungen,
    feedback_erfassen,
    lauf_darstellung,
    lauf_uebersicht_darstellung,
    offene_anzeigen,
    offene_bewerbungen,
    offenes_feedback,
    portal_karten,
    versendete_bewerbungen,
)
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.versandziel import (
    FREEMAIL_WARNUNG,
    versandziel_lesen,
    versandziel_setzen,
)


@dataclass
class _Pult:
    repository: ZentraleRepository
    datenbank: Path
    application_id: str
    ergebnis: TickResult
    artefakte: Path
    profil: Path


def _vorlegen(
    repository: ZentraleRepository, artefakte: Path, profil: Path, **stelle: object
) -> tuple[str, TickResult]:
    """Eine Bewerbung bis zur Unterlagenfreigabe (Fassung 1), wie der Betrieb."""
    application_id = neue_bewerbung(repository, **stelle)
    quittung = entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    ergebnis = tick(werkstatt_runtime(repository, artefakte, profil))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    return application_id, ergebnis


@pytest.fixture
def pult(tmp_path: Path) -> Iterator[_Pult]:
    """Fassung 1 einer Bewerbung wartet auf die Unterlagenfreigabe."""
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    artefakte = tmp_path / "applications"
    try:
        application_id, ergebnis = _vorlegen(
            repository, artefakte, profil, groesste_luecke="Kubernetes im Produktivbetrieb"
        )
        yield _Pult(repository, datenbank, application_id, ergebnis, artefakte, profil)
    finally:
        repository.connection.close()


def _karten(pult: _Pult, **optionen: object) -> list[PultKarte]:
    return offene_bewerbungen(pult.repository, artifact_root=pult.artefakte, **optionen)  # type: ignore[arg-type]


def _karte(pult: _Pult, **optionen: object) -> PultKarte:
    (karte,) = _karten(pult, **optionen)
    return karte


def _bindung(pult: _Pult) -> str:
    return umschlag(pult.ergebnis, "approve").binding_sha256


def _entscheiden(pult: _Pult, entscheidung: str = "approve", **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": _bindung(pult),
        "actor": "sales-ui:felix",
        **werte,
    }
    return entscheiden_ohne_token(
        pult.repository, pult.application_id, entscheidung=entscheidung, **angaben  # type: ignore[arg-type]
    )


def _zweite_fassung(pult: _Pult) -> TickResult:
    """Wie im Betrieb: neuer Entwurf, "Ueberarbeiten", Tick -> Fassung 2 wartet."""
    quittung = entwurf_einreichen(
        pult.repository,
        pult.application_id,
        TEXT_ZWEI,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    ueberarbeitung_ausloesen(pult.repository, pult.application_id)
    ergebnis = tick(werkstatt_runtime(pult.repository, pult.artefakte, pult.profil))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    assert pult.repository.get_application(pult.application_id).artifact_version == 2
    return ergebnis


def _ereignisse(pult: _Pult, typ: str):
    return [e for e in pult.repository.list_events(pult.application_id) if e.event_type == typ]


# --- Karten -----------------------------------------------------------------------------


def test_offene_bewerbung_mit_allen_feldern(pult: _Pult) -> None:
    karte = _karte(pult)

    assert (karte.application_id, karte.fassung, karte.bindung.startswith("sha256:")) == (
        pult.application_id,
        1,
        True,
    )
    assert karte.bindung == _bindung(pult)
    assert karte.was_neu is None and karte.anschreiben and karte.wartet_auf_durchsicht is False
    assert (karte.firma, karte.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert karte.score == 4.2
    assert karte.luecke == "Kubernetes im Produktivbetrieb"
    assert karte.anzeige_url == "https://jobs.example.test/stelle/1"
    assert (karte.ort, karte.kanal) == ("München", "email")
    # Aus dem Verarbeitungsergebnis der Fassung (review.issues).
    assert karte.pruefhinweise == ("Bitte sichten: Alltag, Augenmaß, Gespräch",)
    # "Vorlage" = Zeitpunkt, zu dem die Fassung zur Freigabe vorlag.
    assert karte.seit == pult.repository.connection.execute(
        "SELECT created_at FROM artifacts WHERE application_id = ? "
        "AND kind = 'approval-binding' AND version = 1",
        (pult.application_id,),
    ).fetchone()["created_at"]
    # Der volle Brief der Fassung, so wie er gebunden ist (Empfaenger bis Gruss).
    assert karte.anschreiben == entwuerfe.brieftext(TEXT_GUT, BRIEF)
    assert "Sehr geehrte Damen und Herren," in karte.anschreiben
    assert "Mit freundlichen Grüßen" in karte.anschreiben


def test_ranking_felder_ohne_luecke_und_mit_berichtspfad(pult: _Pult) -> None:
    def setze(grund: str) -> None:
        pult.repository.connection.execute("UPDATE rankings SET reason = ?", (grund,))
        pult.repository.connection.commit()

    setze("Score 4,2/5 · Bericht reports/001-beispiel.md")
    assert _karte(pult).luecke is None
    setze("Score 4,2/5 · Bericht reports/001.md · größte Lücke:   ")
    assert _karte(pult).luecke is None
    # Kein lokaler Pfad geht ueber das Pult hinaus.
    setze("Score 4,2/5 · Bericht a.md · größte Lücke: Bericht C:\\Users\\felix\\geheim\\b.md fehlt")
    luecke = _karte(pult).luecke
    assert luecke is not None and "C:\\" not in luecke and "felix" not in luecke
    pult.repository.connection.execute("DELETE FROM rankings")
    pult.repository.connection.commit()
    karte = _karte(pult)
    assert (karte.score, karte.luecke) == (None, None)


def test_score_ist_fit_durch_20_mit_einer_nachkommastelle(pult: _Pult) -> None:
    for fit, erwartet in [(84, 4.2), (90, 4.5), (83, 4.2), (100, 5.0), (0, 0.0)]:
        pult.repository.connection.execute("UPDATE rankings SET fit = ?", (fit,))
        pult.repository.connection.commit()
        assert _karte(pult).score == erwartet, fit


def test_anzeige_url_ist_nur_ein_http_link(pult: _Pult) -> None:
    def setze(url: str) -> None:
        pult.repository.connection.execute("UPDATE jobs SET url = ?", (url,))
        pult.repository.connection.commit()

    for gefaehrlich in ("javascript:alert(1)", "data:text/html,<b>", "ftp://x.example/a", "  ", ""):
        setze(gefaehrlich)
        assert _karte(pult).anzeige_url is None, gefaehrlich
    setze("http://jobs.example.test/a?b=1")
    assert _karte(pult).anzeige_url == "http://jobs.example.test/a?b=1"


def test_texte_sind_bereinigt_aber_nicht_maskiert(pult: _Pult) -> None:
    """Steuer- und Formatzeichen fallen weg, Zeilen werden Leerraum. Maskieren
    ist Sache der Anzeige (sales-ui), nicht der Daten."""
    pult.repository.connection.execute(
        "UPDATE applications SET company = ?, role = ?",
        ("<script>x</script>\u202e\x00 Corp", '"><img onerror=1>\r\nSenior'),
    )
    pult.repository.connection.commit()

    karte = _karte(pult)

    assert karte.firma == "<script>x</script> Corp"
    assert karte.rolle == '"><img onerror=1> Senior'


def test_aelteste_zuerst_und_nur_wartende(pult: _Pult) -> None:
    zweite, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/2",
        firma="Zweite AG",
    )
    dritte, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/3",
        firma="Dritte KG",
    )
    assert [k.application_id for k in _karten(pult)] == [pult.application_id, zweite, dritte]

    archivieren(pult.repository, zweite, "Stelle passt nicht")
    assert [k.application_id for k in _karten(pult)] == [pult.application_id, dritte]


def test_bewerbung_ohne_lebendige_freigabe_ist_nicht_offen(pult: _Pult) -> None:
    pult.repository.connection.execute(
        "UPDATE approvals SET revoked_at = '2026-10-20T10:00:00+00:00', "
        "revocation_reason = 'test'"
    )
    pult.repository.connection.commit()

    assert _karten(pult) == []


def test_entschiedene_erscheint_nicht_mehr_offen_aber_im_verlauf(pult: _Pult) -> None:
    _entscheiden(pult)

    assert _karten(pult) == []
    (eintrag,) = entschiedene_bewerbungen(pult.repository)
    assert eintrag.von == "felix"
    assert (eintrag.application_id, eintrag.firma, eintrag.rolle) == (
        pult.application_id,
        "Beispiel GmbH",
        "Automation Engineer (m/w/d)",
    )
    assert (eintrag.fassung, eintrag.entscheidung) == (1, "approve")
    assert eintrag.am == _ereignisse(pult, "approval.consumed")[-1].created_at
    # Das Kommando ist eingereiht, verarbeitet ist es noch nicht.
    assert eintrag.status == "wartet_auf_unterlagenfreigabe"


def test_status_im_verlauf_folgt_der_bewerbung(pult: _Pult) -> None:
    _entscheiden(pult, "reject")
    assert tick(werkstatt_runtime(pult.repository, pult.artefakte, pult.profil)).code == "completed"

    (eintrag,) = entschiedene_bewerbungen(pult.repository)
    assert (eintrag.entscheidung, eintrag.status) == ("reject", "archiviert")
    assert eintrag.ausgang == "abgelehnt"


def test_verlauf_traegt_den_anzeige_link(pult: _Pult) -> None:
    """Nach der Freigabe reicht Felix (Versand gesperrt bis H4) von Hand ein und
    braucht dafuer die Anzeige: dieselbe http(s)-Regel wie auf der Karte."""
    _entscheiden(pult)

    (eintrag,) = entschiedene_bewerbungen(pult.repository)
    assert eintrag.anzeige_url == "https://jobs.example.test/stelle/1"

    def setze(url: str) -> None:
        pult.repository.connection.execute("UPDATE jobs SET url = ?", (url,))
        pult.repository.connection.commit()

    for gefaehrlich in ("javascript:alert(1)", "data:text/html,<b>", "ftp://x.example/a", "  "):
        setze(gefaehrlich)
        assert entschiedene_bewerbungen(pult.repository)[0].anzeige_url is None, gefaehrlich
    setze("http://jobs.example.test/a?b=1")
    assert entschiedene_bewerbungen(pult.repository)[0].anzeige_url == "http://jobs.example.test/a?b=1"
    # Ohne Stelle (job_id ohne Zeile in jobs) gibt es keinen Link, der Eintrag bleibt.
    pult.repository.connection.execute("UPDATE applications SET job_id = 'gibt-es-nicht'")
    pult.repository.connection.commit()
    (eintrag,) = entschiedene_bewerbungen(pult.repository)
    assert eintrag.anzeige_url is None


def test_entscheidung_per_mail_link_ist_weder_offen_noch_im_verlauf(pult: _Pult) -> None:
    """Felix hat in der Mail entschieden; das Kommando wartet auf den Tick. Die
    Karte boete Freigeben an und bekaeme `schon_entschieden`: sie fehlt."""
    geklickt = umschlag(pult.ergebnis, "reject")
    consume_approval(
        pult.repository,
        geklickt.approval_id,
        geklickt.token,
        approval_binding_by_id(pult.repository, geklickt.approval_id),
        "reject",
    )

    assert _karten(pult) == []
    assert entschiedene_bewerbungen(pult.repository) == []


def test_verlauf_neueste_zuerst_nur_pult_und_mit_grenze(pult: _Pult) -> None:
    ids = {"a": pult.application_id}
    for name in ("b", "c", "d"):
        ids[name], _ = _vorlegen(
            pult.repository,
            pult.artefakte,
            pult.profil,
            url=f"https://jobs.example.test/{name}",
            firma=f"Firma {name.upper()}",
        )
    # a und c im Pult mit sales-ui-Akteur (von verschieden), b ohne Token mit einem
    # Akteur ausserhalb des Pults ("operator"), d bleibt offen. Nur a und c gehoeren
    # in den Verlauf (den Weg per Mail-Link deckt
    # test_entscheidung_per_mail_link_ist_weder_offen_noch_im_verlauf ab).
    entscheiden_ohne_token(
        pult.repository,
        ids["a"],
        entscheidung="approve",
        artifact_version=1,
        binding_sha256=_bindung(pult),
        actor="sales-ui:felix",
    )
    reject_b = pult.repository.connection.execute(
        "SELECT approval_id FROM approvals WHERE application_id = ? AND approved_decision = 'reject'",
        (ids["b"],),
    ).fetchone()["approval_id"]
    bindung_b = approval_binding_by_id(pult.repository, reject_b).binding_sha256
    entscheiden_ohne_token(
        pult.repository,
        ids["b"],
        entscheidung="reject",
        artifact_version=1,
        binding_sha256=bindung_b,
        actor="operator",
    )
    bindung_c = approval_binding_by_id(
        pult.repository,
        pult.repository.connection.execute(
            "SELECT approval_id FROM approvals WHERE application_id = ? AND approved_decision = 'approve'",
            (ids["c"],),
        ).fetchone()["approval_id"],
    ).binding_sha256
    entscheiden_ohne_token(
        pult.repository,
        ids["c"],
        entscheidung="reject",
        artifact_version=1,
        binding_sha256=bindung_c,
        actor="sales-ui:mira.k@example.org",
    )

    verlauf = entschiedene_bewerbungen(pult.repository)

    assert [(v.application_id, v.von, v.entscheidung) for v in verlauf] == [
        (ids["c"], "mira.k@example.org", "reject"),
        (ids["a"], "felix", "approve"),
    ]
    assert [v.application_id for v in entschiedene_bewerbungen(pult.repository, grenze=1)] == [
        ids["c"]
    ]
    assert [k.application_id for k in _karten(pult)] == [ids["d"]]


@pytest.mark.parametrize("grenze", [0, -1, True, "3", 2.5])
def test_verlauf_verlangt_eine_positive_grenze(pult: _Pult, grenze: object) -> None:
    with pytest.raises(ValueError):
        entschiedene_bewerbungen(pult.repository, grenze=grenze)  # type: ignore[arg-type]


def test_verlauf_zeigt_standardmaessig_hoechstens_zehn(pult: _Pult) -> None:
    """Elf echte Pult-Entscheidungen (je eine Bewerbung): ohne `grenze` kommen die
    zehn neuesten, die aelteste faellt weg."""
    # Erst alle vorlegen (der Tick nimmt sonst das Kommando der vorigen Entscheidung),
    # dann der Reihe nach entscheiden.
    vorgelegt = [(pult.application_id, pult.ergebnis)] + [
        _vorlegen(
            pult.repository,
            pult.artefakte,
            pult.profil,
            url=f"https://jobs.example.test/grenze/{nummer}",
            firma=f"Firma {nummer}",
        )
        for nummer in range(2, 12)
    ]
    entschieden = []
    for application_id, ergebnis in vorgelegt:
        entscheiden_ohne_token(
            pult.repository,
            application_id,
            entscheidung="approve",
            artifact_version=1,
            binding_sha256=umschlag(ergebnis, "approve").binding_sha256,
            actor="sales-ui:felix",
        )
        entschieden.append(application_id)

    verlauf = entschiedene_bewerbungen(pult.repository)

    assert len(entschieden) == 11
    assert [v.application_id for v in verlauf] == entschieden[::-1][:10]
    assert pult.application_id not in {v.application_id for v in verlauf}


def test_verlauf_ueberspringt_verbrauch_ohne_passende_freigabe(pult: _Pult) -> None:
    for nummer in range(12):
        pult.repository.connection.execute(
            "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, "
            "created_at) VALUES (?, 'r', 'approval.consumed', 'sales-ui:felix', ?, ?)",
            (
                pult.application_id,
                json.dumps({"approval_id": "x", "decision": "approve"}),
                f"2026-10-20T10:{nummer:02d}:00+00:00",
            ),
        )
    pult.repository.connection.commit()
    # Ohne passende Freigabe ist die Fassung unbekannt; solche Zeilen zaehlen nicht mit.
    assert entschiedene_bewerbungen(pult.repository) == []


# --- Durchsicht-Sperre auf der Karte (Ruling 1) --------------------------------------------


def test_karte_zeigt_dieselbe_durchsicht_sperre_wie_die_entscheidung(pult: _Pult) -> None:
    assert _karte(pult).wartet_auf_durchsicht is False
    # Mit eingerichteter Durchsicht, nie zugestellt und ohne GO: fail closed.
    karte = _karte(pult, durchsicht_aktiv=True)
    assert karte.wartet_auf_durchsicht is True
    assert karte.application_id == pult.application_id  # die Karte bleibt gelistet

    assert durchsicht.go_erfassen(pult.repository, pult.application_id, 1, quelle="cli")
    assert _karte(pult, durchsicht_aktiv=True).wartet_auf_durchsicht is False


def test_zurueckgehaltene_fassung_wartet_auch_ohne_durchsicht_aktiv(pult: _Pult) -> None:
    pult.repository.append_event(
        pult.application_id,
        umschlag(pult.ergebnis, "approve").run_id,
        zustellung.ZURUECKGEHALTEN,
        "control-plane",
        {
            "approval_ids": [u.approval_id for u in pult.ergebnis.approvals],
            "stage": "documents",
            "artifact_version": 1,
        },
    )
    assert _karte(pult).wartet_auf_durchsicht is True
    assert durchsicht.go_erfassen(pult.repository, pult.application_id, 1, quelle="cli")
    assert _karte(pult).wartet_auf_durchsicht is False


# --- Was ist neu, Pruefhinweise ---------------------------------------------------------


def test_was_neu_ab_fassung_2(pult: _Pult) -> None:
    _zweite_fassung(pult)

    karte = _karte(pult)

    assert (karte.fassung, karte.bindung != _bindung(pult)) == (2, True)
    assert karte.was_neu is not None
    assert any("Kennenlernen" in zeile for zeile in karte.was_neu)
    assert all(isinstance(zeile, str) and "\n" not in zeile for zeile in karte.was_neu)
    assert "Kennenlernen" in karte.anschreiben


def test_was_neu_ohne_vergleich_nennt_es_statt_none(pult: _Pult) -> None:
    """None heisst "Fassung 1". Ab Fassung 2 steht der Grund da, wie in der
    Durchsicht-Mail."""
    _zweite_fassung(pult)
    # Der Entwurf der Vorfassung ist unlesbar (Hash passt nicht mehr).
    pult.repository.connection.execute(
        "UPDATE events SET payload_json = replace(payload_json, 'sha256:', 'sha256:00') "
        "WHERE event_type = 'entwurf.eingereicht' AND payload_json LIKE '%\"basis_version\": 0%'"
    )
    pult.repository.connection.commit()

    assert _karte(pult).was_neu == ("Vergleich mit Fassung 1 nicht verfügbar",)


def test_unlesbarer_entwurf_gibt_einen_leeren_brieftext(pult: _Pult) -> None:
    pult.repository.connection.execute(
        "UPDATE events SET payload_json = replace(payload_json, 'sha256:', 'sha256:00') "
        "WHERE event_type = 'entwurf.eingereicht'"
    )
    pult.repository.connection.commit()

    karte = _karte(pult)

    assert karte.anschreiben == ""
    assert karte.application_id == pult.application_id


def test_pruefhinweise_nicht_lesbar_sind_ein_fester_hinweis(pult: _Pult, tmp_path: Path) -> None:
    """Nicht lesbar ist nicht "keine Hinweise": Felix soll das sehen. Der Text
    ist fest, nie ein Pfad oder ein Ausnahmetext."""
    pfad = Path(
        pult.repository.connection.execute(
            "SELECT path FROM artifacts WHERE kind = 'processing-result'"
        ).fetchone()["path"]
    )
    pfad.write_text("{}", encoding="utf-8")  # Hash weicht vom Beleg ab

    karte = _karte(pult)
    assert karte.pruefhinweise == ("Prüfhinweise nicht lesbar",)

    fehlende_wurzel = offene_bewerbungen(pult.repository, artifact_root=tmp_path / "gibt-es-nicht")
    assert [k.pruefhinweise for k in fehlende_wurzel] == [("Prüfhinweise nicht lesbar",)]


# --- als_dict ----------------------------------------------------------------------------


def test_karte_als_dict_ist_json_und_ohne_geheimnisse(pult: _Pult) -> None:
    _zweite_fassung(pult)
    karte = _karte(pult)

    daten = karte.als_dict()

    assert set(daten) == {f.name for f in fields(PultKarte)}
    assert isinstance(daten["pruefhinweise"], list) and isinstance(daten["was_neu"], list)
    text = json.dumps(daten, ensure_ascii=False)
    assert json.loads(text) == daten
    for umschlag_ in pult.ergebnis.approvals:
        assert umschlag_.token not in text and umschlag_.approval_id not in text
    assert "token" not in text.lower() and "?t=" not in text


def test_karte_als_dict_bei_fassung_1_hat_was_neu_none(pult: _Pult) -> None:
    daten = _karte(pult).als_dict()
    assert daten["was_neu"] is None
    assert isinstance(daten["pruefhinweise"], list)
    assert daten["score"] == 4.2 and daten["wartet_auf_durchsicht"] is False
    assert daten["versand"] == {"kanal": "portal", "an": None, "warnung": None}


def test_verlauf_als_dict_ist_json_und_ohne_geheimnisse(pult: _Pult) -> None:
    _entscheiden(pult)
    (eintrag,) = entschiedene_bewerbungen(pult.repository)

    daten = eintrag.als_dict()

    assert set(daten) == {f.name for f in fields(PultVerlauf)}
    assert set(daten) == {
        "application_id",
        "firma",
        "rolle",
        "fassung",
        "entscheidung",
        "von",
        "am",
        "status",
        "anzeige_url",
        "ausgang",
        "versand_an",
        "grund",
        "anzeige_status",
    }
    assert daten["anzeige_url"] == "https://jobs.example.test/stelle/1"
    assert (daten["ausgang"], daten["versand_an"]) == ("offen", None)
    text = json.dumps(daten, ensure_ascii=False)
    assert json.loads(text) == daten
    for umschlag_ in pult.ergebnis.approvals:
        assert umschlag_.token not in text and umschlag_.approval_id not in text


# --- Versendet (23.11.2026) ------------------------------------------------------------------


def _altimport(pult: _Pult, nr: int, gesendet: str) -> str:
    """Eine importierte Altbewerbung: `versendet` ohne Statuswechsel, ohne Fassung."""
    application_id = f"bw-alt-{nr}"
    pult.repository.import_legacy_application(
        NewApplication(
            application_id=application_id,
            job_id=f"job-alt-{nr}",
            company=f"Alt{nr} GmbH",
            role="Entwickler",
            channel="email",
            run_id=f"lauf-alt-{nr}",
        ),
        ApplicationStatus.VERSENDET,
        sent_on=gesendet,
    )
    return application_id


def test_versendet_ist_leer_solange_nichts_raus_ist(pult: _Pult) -> None:
    """Eine offene Karte und eine abgelehnte Bewerbung sind nicht raus."""
    assert versendete_bewerbungen(pult.repository) == []
    _entscheiden(pult, "reject")
    assert tick(werkstatt_runtime(pult.repository, pult.artefakte, pult.profil)).code == "completed"

    assert pult.repository.get_application(pult.application_id).status is ApplicationStatus.ARCHIVIERT
    assert versendete_bewerbungen(pult.repository) == []


def test_versendet_neueste_zuerst_mit_grenze_und_importiertem_datum(pult: _Pult) -> None:
    alt = _altimport(pult, 1, "2026-10-01")
    neu = _altimport(pult, 2, "2026-11-02")

    liste = versendete_bewerbungen(pult.repository)

    assert [(v.application_id, v.am) for v in liste] == [(neu, "2026-11-02"), (alt, "2026-10-01")]
    erste = liste[0]
    assert (erste.firma, erste.rolle, erste.kanal, erste.ausgang) == (
        "Alt2 GmbH",
        "Entwickler",
        "email",
        "versendet",
    )
    # Altbewerbungen haben keine Fassung (kein Anschreiben-PDF) und keine bekannte Adresse.
    assert (erste.fassung, erste.versand_an, erste.anzeige_url) == (None, None, None)
    assert [v.application_id for v in versendete_bewerbungen(pult.repository, grenze=1)] == [neu]


@pytest.mark.parametrize("grenze", [0, -1, True, "3", 2.5])
def test_versendet_verlangt_eine_positive_grenze(pult: _Pult, grenze: object) -> None:
    with pytest.raises(ValueError):
        versendete_bewerbungen(pult.repository, grenze=grenze)  # type: ignore[arg-type]


def test_versendet_als_dict_ist_json(pult: _Pult) -> None:
    _altimport(pult, 1, "2026-10-01")
    (eintrag,) = versendete_bewerbungen(pult.repository)

    daten = eintrag.als_dict()

    assert set(daten) == {f.name for f in fields(PultVersendet)}
    assert set(daten) == {
        "application_id",
        "firma",
        "rolle",
        "kanal",
        "ausgang",
        "am",
        "fassung",
        "versand_an",
        "anzeige_url",
    }
    assert json.loads(json.dumps(daten, ensure_ascii=False)) == daten


# --- Versandziel (H4, Task 4) ------------------------------------------------------------


def _ziel(pult: _Pult, kanal: str = "email", an: str | None = None) -> None:
    versandziel_setzen(
        pult.repository,
        pult.application_id,
        kanal=kanal,  # type: ignore[arg-type]
        an=an,
        quelle="cli",
        von="operator",
    )


def _ziel_ereignisse(pult: _Pult) -> list[tuple[str, dict]]:
    return [
        (e.actor, e.payload)
        for e in pult.repository.list_events(pult.application_id)
        if e.event_type == "versand.ziel_gesetzt"
    ]


def test_karte_zeigt_versandziel_und_freemail_warnung(pult: _Pult) -> None:
    # Die Aufnahme fand in der Anzeige keine Adresse: Portal (Handarbeit).
    assert _karte(pult).versand == {"kanal": "portal", "an": None, "warnung": None}

    _ziel(pult, an="Bewerbung@Firma.example")
    assert _karte(pult).versand == {
        "kanal": "email",
        "an": "bewerbung@firma.example",
        "warnung": None,
    }

    # Eine Freemail-Adresse (etwa aus einer praeparierten Anzeige) wird nur gewarnt.
    _ziel(pult, an="max.muster@gmx.de")
    assert _karte(pult).versand == {
        "kanal": "email",
        "an": "max.muster@gmx.de",
        "warnung": FREEMAIL_WARNUNG,
    }

    _ziel(pult, kanal="portal")
    assert _karte(pult).versand == {"kanal": "portal", "an": None, "warnung": None}


def test_karte_einer_bewerbung_vor_h4_zeigt_email_ohne_adresse(pult: _Pult) -> None:
    """Ohne Ziel-Ereignis gilt der Kanal der Aufnahme, ohne Empfaenger."""
    pult.repository.connection.execute(
        "DELETE FROM events WHERE event_type = 'versand.ziel_gesetzt'"
    )
    pult.repository.connection.commit()

    assert _karte(pult).versand == {"kanal": "email", "an": None, "warnung": None}


def test_karte_versand_im_dict_ist_json_und_eine_kopie(pult: _Pult) -> None:
    _ziel(pult, an="jobs@firma.example")
    karte = _karte(pult)

    daten = karte.als_dict()

    erwartet = {"kanal": "email", "an": "jobs@firma.example", "warnung": None}
    assert daten["versand"] == erwartet
    assert json.loads(json.dumps(daten))["versand"] == erwartet
    # Wer das dict aendert, aendert nicht die Karte.
    daten["versand"]["an"] = "boese@example.org"  # type: ignore[index]
    assert karte.versand == erwartet


def test_unlesbares_versandziel_haelt_die_liste_nicht_auf(pult: _Pult) -> None:
    pult.repository.append_event(
        pult.application_id,
        pult.repository.get_application(pult.application_id).run_id,
        "versand.ziel_gesetzt",
        "operator",
        {"kanal": "fax", "an": None, "quelle": "kaputt"},
    )

    karte = _karte(pult)

    assert karte.versand == {
        "kanal": "email",
        "an": None,
        "warnung": pult_daten.VERSANDZIEL_UNLESBAR,
    }
    assert karte.versand["warnung"]


def _im_pult_setzen(pult: _Pult, **werte: object):
    angaben: dict[str, object] = {
        "fassung": 1,
        "kanal": "email",
        "an": "Jobs@Firma.example",
        "von": "felix",
        **werte,
    }
    return pult_daten.versandziel_im_pult_setzen(
        pult.repository, pult.application_id, **angaben  # type: ignore[arg-type]
    )


def test_versandziel_im_pult_setzen_schreibt_ereignis_mit_quelle_pult(pult: _Pult) -> None:
    vorher = len(_ziel_ereignisse(pult))

    ziel = _im_pult_setzen(pult)

    assert (ziel.kanal, ziel.an, ziel.quelle) == ("email", "jobs@firma.example", "pult")
    assert versandziel_lesen(pult.repository, pult.application_id) == ziel
    ereignisse = _ziel_ereignisse(pult)
    assert len(ereignisse) == vorher + 1
    assert ereignisse[-1] == (
        "sales-ui:felix",
        {"kanal": "email", "an": "jobs@firma.example", "quelle": "pult"},
    )
    assert pult.repository.connection.in_transaction is False
    # Portal braucht keine Adresse; das juengste Ziel gilt.
    assert _im_pult_setzen(pult, kanal="portal", an=None).an is None
    assert _karte(pult).versand["kanal"] == "portal"


@pytest.mark.parametrize("fassung", [0, 2])
def test_versandziel_im_pult_nur_fuer_die_aktuelle_fassung(pult: _Pult, fassung: int) -> None:
    vorher = _ziel_ereignisse(pult)
    with pytest.raises(PultAblehnung) as fehler:
        _im_pult_setzen(pult, fassung=fassung)

    assert fehler.value.grund == "fassung_veraltet"
    assert _ziel_ereignisse(pult) == vorher
    assert pult.repository.connection.in_transaction is False


def test_versandziel_im_pult_nach_der_neuen_fassung_nur_fuer_die_neue(pult: _Pult) -> None:
    _zweite_fassung(pult)
    with pytest.raises(PultAblehnung) as fehler:
        _im_pult_setzen(pult, fassung=1)
    assert fehler.value.grund == "fassung_veraltet"
    assert _im_pult_setzen(pult, fassung=2).an == "jobs@firma.example"


def test_versandziel_im_pult_nur_in_wartet_auf_unterlagenfreigabe(pult: _Pult) -> None:
    archivieren(pult.repository, pult.application_id, "Stelle passt nicht")
    vorher = _ziel_ereignisse(pult)

    # Der Zustand kommt vor der Fassung: auch eine veraltete Fassung ist `nicht_offen`.
    for fassung in (1, 0):
        with pytest.raises(PultAblehnung) as fehler:
            _im_pult_setzen(pult, fassung=fassung)
        assert fehler.value.grund == "nicht_offen"
    assert _ziel_ereignisse(pult) == vorher


@pytest.mark.parametrize("entscheidung", ["approve", "reject"])
def test_versandziel_im_pult_nach_der_entscheidung_ist_schon_entschieden(
    pult: _Pult, entscheidung: str
) -> None:
    """Ein alter Tab darf das Ziel nach der Entscheidung nicht mehr aendern: Die
    Bewerbung wartet noch auf die Unterlagenfreigabe (das Kommando ist nicht
    verarbeitet), aber ueber die Fassung ist entschieden."""
    _entscheiden(pult, entscheidung)
    vorher = _ziel_ereignisse(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _im_pult_setzen(pult, an="anders@firma.example")

    assert fehler.value.grund == "schon_entschieden"
    assert _ziel_ereignisse(pult) == vorher
    assert pult.repository.connection.in_transaction is False


def test_versandziel_im_pult_unbekannte_bewerbung_ist_ein_keyerror(pult: _Pult) -> None:
    with pytest.raises(KeyError):
        pult_daten.versandziel_im_pult_setzen(
            pult.repository, "bw-xx-unbekannt", fassung=1, kanal="email", an="a@b.de", von="felix"
        )
    assert pult.repository.connection.in_transaction is False


@pytest.mark.parametrize(
    "werte",
    [
        {"an": None},
        {"an": ""},
        {"an": "keine adresse"},
        {"an": "a@firma.example, b@firma.example"},
        {"an": "Max <max@firma.example>"},
        {"an": "max@firma.example\n"},
        {"an": "max@firma.example", "kanal": "portal"},
        {"kanal": "fax"},
        {"von": "a b"},
        {"von": ""},
        {"von": 7},
        {"fassung": True},
        {"fassung": "1"},
        {"fassung": None},
    ],
)
def test_versandziel_im_pult_ungueltige_eingabe_ist_ein_valueerror_ohne_schreiben(
    pult: _Pult, werte: dict[str, object]
) -> None:
    vorher = _ziel_ereignisse(pult)
    with pytest.raises(ValueError):
        _im_pult_setzen(pult, **werte)

    assert _ziel_ereignisse(pult) == vorher
    assert pult.repository.connection.in_transaction is False


def test_versandziel_im_pult_prueft_und_schreibt_in_einer_transaktion(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwischen der Pruefung von Zustand und Fassung und dem Schreiben darf keine
    Entscheidung dazwischenkommen: beides unter einer Schreibsperre."""
    gesehen: list[bool] = []
    echt = ZentraleRepository.get_application

    def beobachtet(self: ZentraleRepository, application_id: str):
        gesehen.append(self.connection.in_transaction)
        return echt(self, application_id)

    monkeypatch.setattr(ZentraleRepository, "get_application", beobachtet)
    _im_pult_setzen(pult)

    assert gesehen and all(gesehen)
    assert pult.repository.connection.in_transaction is False


def test_versandziel_im_pult_scheitert_das_schreiben_bleibt_alles_beim_alten(
    pult: _Pult,
) -> None:
    pult.repository.connection.execute(
        """
        CREATE TRIGGER versandziel_abgelehnt BEFORE INSERT ON events
        WHEN NEW.event_type = 'versand.ziel_gesetzt'
        BEGIN
            SELECT RAISE(ABORT, 'versandziel abgelehnt');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="versandziel abgelehnt"):
        _im_pult_setzen(pult)

    assert pult.repository.connection.in_transaction is False
    assert _karte(pult).versand["an"] is None


# --- Verlauf: Ausgang und Versandadresse (H4, Task 4) ----------------------------------------


@pytest.mark.parametrize(
    ("status", "ausgang"),
    [
        ("versendet", "versendet"),
        ("versand_unklar", "unklar"),
        ("blockiert", "handarbeit"),
        ("absenden_laeuft", "wird_versendet"),
        ("archiviert", "abgelehnt"),
        ("wartet_auf_unterlagenfreigabe", "offen"),
        ("portal_wird_ausgefuellt", "offen"),
        ("verarbeitung_laeuft", "offen"),
        ("neu", "offen"),
    ],
)
def test_verlauf_ausgang_je_status(pult: _Pult, status: str, ausgang: str) -> None:
    _entscheiden(pult)
    pult.repository.connection.execute("UPDATE applications SET status = ?", (status,))
    pult.repository.connection.commit()

    (eintrag,) = entschiedene_bewerbungen(pult.repository)

    assert (eintrag.status, eintrag.ausgang) == (status, ausgang)
    assert eintrag.als_dict()["ausgang"] == ausgang


def test_verlauf_ausgang_beim_warten_auf_den_versand(pult: _Pult) -> None:
    """`wartet_auf_absendefreigabe`: Steht noch ein Kommando an, fuehrt der naechste
    Tick eine Entscheidung aus (`wird_versendet`). Ohne lebendige Versand-Freigabe und
    ohne Kommando geht es von selbst nicht weiter (`haengt`). Die lebendige
    Versand-Freigabe (`freigabe_per_mail`) pruefen die Ablauf-Tests mit echter Runtime."""
    _entscheiden(pult)  # das Kommando documents.approve steht noch an
    verbindung = pult.repository.connection
    verbindung.execute("UPDATE applications SET status = 'wartet_auf_absendefreigabe'")
    verbindung.commit()

    assert entschiedene_bewerbungen(pult.repository)[0].ausgang == "wird_versendet"

    verbindung.execute("UPDATE commands SET consumed_at = '2026-10-27T00:00:00+00:00'")
    verbindung.commit()

    (eintrag,) = entschiedene_bewerbungen(pult.repository)
    assert (eintrag.status, eintrag.ausgang) == ("wartet_auf_absendefreigabe", "haengt")
    assert eintrag.als_dict()["ausgang"] == "haengt"


def _ereignis_schreiben(pult: _Pult, art: str, nutzlast: dict[str, object]) -> None:
    pult.repository.append_event(
        pult.application_id,
        pult.repository.get_application(pult.application_id).run_id,
        art,
        "sales-ui:felix",
        nutzlast,
    )


def test_verlauf_versand_an_ist_die_bestaetigte_adresse(pult: _Pult) -> None:
    _ziel(pult, an="jobs@firma.example")
    _entscheiden(pult, versand_an="Jobs@Firma.example")

    (eintrag,) = entschiedene_bewerbungen(pult.repository)

    assert eintrag.versand_an == "jobs@firma.example"
    assert eintrag.als_dict()["versand_an"] == "jobs@firma.example"


@pytest.mark.parametrize("spaeter", ["anders@firma.example", "jobs@firma.example"])
def test_verlauf_versand_an_nach_spaeter_gesetztem_ziel_ist_das_aktuelle(
    pult: _Pult, spaeter: str
) -> None:
    """Wurde nach der Bestaetigung ein Ziel gesetzt (auch dieselbe Adresse noch
    einmal), deckt die Freigabe den Versand nicht mehr (`freigaben._bestaetigtes_ziel`):
    Die Versand-Freigabe-Mail geht an Felix und der Versand an das aktuelle Ziel. Der
    Verlauf nennt die Adresse, an die die Mail geht."""
    _ziel(pult, an="jobs@firma.example")
    _entscheiden(pult, versand_an="jobs@firma.example")
    # Die Bestaetigung nennt eine dritte Adresse: so zeigt sich, welche Regel greift.
    _ereignis_schreiben(
        pult, "versand.ziel_bestaetigt", {"fassung": 1, "kanal": "email", "an": "alt@firma.example"}
    )
    _ziel(pult, an=spaeter)

    (eintrag,) = entschiedene_bewerbungen(pult.repository)

    assert eintrag.versand_an == spaeter
    _ziel(pult, kanal="portal")
    assert entschiedene_bewerbungen(pult.repository)[0].versand_an is None


def test_verlauf_versand_an_ohne_bestaetigung_ist_das_aktuelle_ziel(pult: _Pult) -> None:
    _ziel(pult, an="jobs@firma.example")
    _entscheiden(pult)  # ohne versand_an: keine Bestaetigung

    assert entschiedene_bewerbungen(pult.repository)[0].versand_an == "jobs@firma.example"
    _ziel(pult, kanal="portal")
    assert entschiedene_bewerbungen(pult.repository)[0].versand_an is None


def test_verlauf_versand_an_beim_portal_ist_none(pult: _Pult) -> None:
    _ziel(pult, kanal="portal")
    _entscheiden(pult, versand_an="")

    assert entschiedene_bewerbungen(pult.repository)[0].versand_an is None


def test_verlauf_versand_an_nimmt_die_neueste_bestaetigung_der_fassung(pult: _Pult) -> None:
    _ziel(pult, an="jobs@firma.example")
    _entscheiden(pult, versand_an="jobs@firma.example")
    # Eine neuere Bestaetigung derselben Fassung gewinnt, eine andere Fassung zaehlt nicht.
    _ereignis_schreiben(
        pult, "versand.ziel_bestaetigt", {"fassung": 1, "kanal": "email", "an": "neu@firma.example"}
    )
    _ereignis_schreiben(
        pult, "versand.ziel_bestaetigt", {"fassung": 7, "kanal": "email", "an": "fern@firma.example"}
    )
    assert entschiedene_bewerbungen(pult.repository)[0].versand_an == "neu@firma.example"


def test_verlauf_versand_an_ignoriert_bestaetigungen_anderer_fassungen(pult: _Pult) -> None:
    _ziel(pult, an="jobs@firma.example")
    _entscheiden(pult)
    _ereignis_schreiben(
        pult, "versand.ziel_bestaetigt", {"fassung": 7, "kanal": "email", "an": "fern@firma.example"}
    )
    _ereignis_schreiben(pult, "versand.ziel_bestaetigt", {"kanal": "email", "an": "ohne@fassung.example"})

    assert entschiedene_bewerbungen(pult.repository)[0].versand_an == "jobs@firma.example"


def test_verlauf_mit_unlesbarem_versandziel_bleibt_in_der_liste(pult: _Pult) -> None:
    _entscheiden(pult)
    _ereignis_schreiben(
        pult, "versand.ziel_gesetzt", {"kanal": "fax", "an": None, "quelle": "kaputt"}
    )

    (eintrag,) = entschiedene_bewerbungen(pult.repository)

    assert eintrag.versand_an is None


# --- Feedback ----------------------------------------------------------------------------


def test_feedback_wird_erfasst_und_ist_offen(pult: _Pult) -> None:
    feedback_erfassen(
        pult.repository,
        pult.application_id,
        fassung=1,
        kommentar="weniger förmlich",
        text=None,
        von="felix",
    )

    (eintrag,) = offenes_feedback(pult.repository)
    assert eintrag["kommentar"] == "weniger förmlich"
    assert (eintrag["application_id"], eintrag["fassung"], eintrag["von"]) == (
        pult.application_id,
        1,
        "felix",
    )
    assert (eintrag["firma"], eintrag["rolle"], eintrag["text"]) == (
        "Beispiel GmbH",
        "Automation Engineer (m/w/d)",
        None,
    )
    (ereignis,) = _ereignisse(pult, "feedback.erfasst")
    assert ereignis.actor == "sales-ui:felix"
    assert ereignis.payload == {
        "fassung": 1,
        "kommentar": "weniger förmlich",
        "text": None,
        "von": "felix",
    }
    assert eintrag["am"] == ereignis.created_at
    assert pult.repository.connection.in_transaction is False
    # Feedback ist keine Entscheidung: Die Karte bleibt offen, nichts ist eingereiht.
    assert [k.application_id for k in _karten(pult)] == [pult.application_id]
    assert pult.repository.list_pending_commands() == []


def test_feedback_mit_geaendertem_text(pult: _Pult) -> None:
    neu = entwuerfe.brieftext(TEXT_ZWEI, BRIEF)
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar=None, text=neu, von="felix"
    )

    (eintrag,) = offenes_feedback(pult.repository)
    assert (eintrag["kommentar"], eintrag["text"]) == (None, neu)


@pytest.mark.parametrize(
    ("kommentar", "text"),
    [
        (None, None),
        ("", None),
        ("  \n", "\t"),
        ("x" * 2001, None),
        (None, "y" * 15001),
        ("ok", "y" * 15001),
        ("x" * 2001, "ok"),
        (7, None),
        (None, b"bytes"),
        ("lone \ud800 surrogate", None),
    ],
)
def test_feedback_grenzen(pult: _Pult, kommentar: object, text: object) -> None:
    vorher = pult.repository.list_events(pult.application_id)
    with pytest.raises(ValueError):
        feedback_erfassen(
            pult.repository,
            pult.application_id,
            fassung=1,
            kommentar=kommentar,  # type: ignore[arg-type]
            text=text,  # type: ignore[arg-type]
            von="felix",
        )
    assert pult.repository.list_events(pult.application_id) == vorher
    assert pult.repository.connection.in_transaction is False


def test_feedback_an_den_grenzen_wird_angenommen(pult: _Pult) -> None:
    feedback_erfassen(
        pult.repository,
        pult.application_id,
        fassung=1,
        kommentar="x" * 2000,
        text="y" * 15000,
        von="a" * 60,
    )
    assert len(offenes_feedback(pult.repository)) == 1


@pytest.mark.parametrize(
    "von",
    ["", " ", "a b", "<script>", "x" * 61, "felix\n", "sales-ui:felix", "fé", None, 7],
)
def test_feedback_prueft_von(pult: _Pult, von: object) -> None:
    vorher = pult.repository.list_events(pult.application_id)
    with pytest.raises(ValueError):
        feedback_erfassen(
            pult.repository,
            pult.application_id,
            fassung=1,
            kommentar="k",
            text=None,
            von=von,  # type: ignore[arg-type]
        )
    assert pult.repository.list_events(pult.application_id) == vorher


@pytest.mark.parametrize("fassung", [True, "1", 1.0, None])
def test_feedback_fassung_muss_eine_ganze_zahl_sein(pult: _Pult, fassung: object) -> None:
    with pytest.raises(ValueError):
        feedback_erfassen(
            pult.repository,
            pult.application_id,
            fassung=fassung,  # type: ignore[arg-type]
            kommentar="k",
            text=None,
            von="felix",
        )


@pytest.mark.parametrize("fassung", [0, 2])
def test_feedback_auf_alte_fassung_ist_veraltet(pult: _Pult, fassung: int) -> None:
    vorher = pult.repository.list_events(pult.application_id)
    with pytest.raises(PultAblehnung) as fehler:
        feedback_erfassen(
            pult.repository, pult.application_id, fassung=fassung, kommentar="k", text=None, von="felix"
        )
    assert fehler.value.grund == "fassung_veraltet"
    assert pult.repository.list_events(pult.application_id) == vorher
    assert pult.repository.connection.in_transaction is False


def test_feedback_auf_die_vorfassung_nach_der_ueberarbeitung_ist_veraltet(pult: _Pult) -> None:
    _zweite_fassung(pult)

    with pytest.raises(PultAblehnung) as fehler:
        feedback_erfassen(
            pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
        )
    assert fehler.value.grund == "fassung_veraltet"
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=2, kommentar="k", text=None, von="felix"
    )
    assert [e["fassung"] for e in offenes_feedback(pult.repository)] == [2]


def test_feedback_nur_fuer_eine_wartende_bewerbung(pult: _Pult) -> None:
    archivieren(pult.repository, pult.application_id, "Stelle passt nicht")

    with pytest.raises(PultAblehnung) as fehler:
        feedback_erfassen(
            pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
        )
    assert fehler.value.grund == "nicht_offen"
    with pytest.raises(KeyError):
        feedback_erfassen(
            pult.repository, "bw-xx-unbekannt", fassung=1, kommentar="k", text=None, von="felix"
        )
    assert pult.repository.connection.in_transaction is False


def test_feedback_nach_der_entscheidung_ist_schon_entschieden(pult: _Pult) -> None:
    """Zwei Tabs: Freigeben in dem einen, Feedback im anderen. Das Feedback
    ginge verloren; Felix soll es erfahren."""
    _entscheiden(pult)

    with pytest.raises(PultAblehnung) as fehler:
        feedback_erfassen(
            pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
        )
    assert fehler.value.grund == "schon_entschieden"
    assert _ereignisse(pult, "feedback.erfasst") == []


def test_feedback_ist_auch_waehrend_der_durchsicht_erlaubt(pult: _Pult) -> None:
    """Feedback ist ein Datum, keine Entscheidung (Ruling 2)."""
    assert _karte(pult, durchsicht_aktiv=True).wartet_auf_durchsicht is True

    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
    )

    assert len(offenes_feedback(pult.repository)) == 1


def test_offenes_feedback_endet_mit_der_entscheidung_oder_der_neuen_fassung(pult: _Pult) -> None:
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="eins", text=None, von="felix"
    )
    # Solange es offen ist, nimmt die Zentrale kein weiteres zur Fassung an (Spec §7.2).
    with pytest.raises(PultAblehnung) as fehler:
        feedback_erfassen(
            pult.repository, pult.application_id, fassung=1, kommentar="zwei", text=None, von="mira"
        )
    assert fehler.value.grund == "ueberarbeitung_laeuft"
    assert [e["kommentar"] for e in offenes_feedback(pult.repository)] == ["eins"]

    # Die Sitzung setzt es um: Entwurf, "Ueberarbeiten" - verbucht, noch vor Fassung 2.
    entwurf_einreichen(
        pult.repository,
        pult.application_id,
        TEXT_ZWEI,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    ueberarbeitung_ausloesen(pult.repository, pult.application_id)
    assert offenes_feedback(pult.repository) == []

    tick(werkstatt_runtime(pult.repository, pult.artefakte, pult.profil))
    assert offenes_feedback(pult.repository) == []
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=2, kommentar="drei", text=None, von="felix"
    )
    assert [e["kommentar"] for e in offenes_feedback(pult.repository)] == ["drei"]

    _entscheiden(
        pult,
        "reject",
        artifact_version=2,
        binding_sha256=_karte(pult).bindung,
    )
    assert offenes_feedback(pult.repository) == []


def test_offenes_feedback_endet_mit_der_entscheidung_per_mail_link(pult: _Pult) -> None:
    """Felix gibt Feedback im Pult und entscheidet dann doch per Mail-Link: das
    Kommando wartet noch auf den Tick, umzusetzen ist trotzdem nichts mehr."""
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
    )
    assert len(offenes_feedback(pult.repository)) == 1

    geklickt = umschlag(pult.ergebnis, "approve")
    consume_approval(
        pult.repository,
        geklickt.approval_id,
        geklickt.token,
        approval_binding_by_id(pult.repository, geklickt.approval_id),
        "approve",
    )

    assert offenes_feedback(pult.repository) == []
    assert _karten(pult) == []


def test_offenes_feedback_einer_bewerbung(pult: _Pult) -> None:
    """Mit `application_id` nur das Feedback dieser Bewerbung, nach derselben Regel."""
    andere, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/andere",
        firma="Andere AG",
    )
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="eins", text=None, von="felix"
    )
    feedback_erfassen(pult.repository, andere, fassung=1, kommentar="zwei", text=None, von="felix")

    assert [e["kommentar"] for e in offenes_feedback(pult.repository)] == ["eins", "zwei"]
    assert [
        e["kommentar"] for e in offenes_feedback(pult.repository, application_id=andere)
    ] == ["zwei"]
    assert [
        e["kommentar"]
        for e in offenes_feedback(pult.repository, application_id=pult.application_id)
    ] == ["eins"]
    assert offenes_feedback(pult.repository, application_id="gibt-es-nicht") == []


def test_karte_zeigt_seit_wann_feedback_offen_ist(pult: _Pult) -> None:
    """`feedback_offen_seit`: der Zeitpunkt des neuesten offenen Feedbacks zur
    Fassung der Karte (dieselbe Regel wie `offenes_feedback`), sonst None."""
    assert _karte(pult).feedback_offen_seit is None

    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="eins", text=None, von="felix"
    )
    neuestes = _ereignisse(pult, "feedback.erfasst")[-1]
    assert _karte(pult).feedback_offen_seit == neuestes.created_at
    assert _karte(pult).als_dict()["feedback_offen_seit"] == neuestes.created_at

    # Die Sitzung setzt es um: Fassung 2 wartet, das Feedback zu Fassung 1 ist erledigt.
    _zweite_fassung(pult)
    karte = _karte(pult)
    assert (karte.fassung, karte.feedback_offen_seit) == (2, None)

    # Eine andere Bewerbung mit offenem Feedback faerbt nicht ab.
    andere, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/andere",
        firma="Andere AG",
    )
    feedback_erfassen(pult.repository, andere, fassung=1, kommentar="k", text=None, von="felix")
    seit = {k.application_id: k.feedback_offen_seit for k in _karten(pult)}
    assert seit[pult.application_id] is None
    assert seit[andere] == offenes_feedback(pult.repository)[-1]["am"]


def test_offenes_feedback_einer_archivierten_bewerbung_entfaellt(pult: _Pult) -> None:
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix"
    )
    archivieren(pult.repository, pult.application_id, "Stelle passt nicht")

    assert offenes_feedback(pult.repository) == []


# --- Befehl feedback-offen ------------------------------------------------------------------


def test_befehl_feedback_offen_listet_ohne_den_vollen_text(pult: _Pult, capsys) -> None:
    neu = entwuerfe.brieftext(TEXT_ZWEI, BRIEF)
    feedback_erfassen(
        pult.repository,
        pult.application_id,
        fassung=1,
        kommentar="weniger förmlich\nund kürzer",
        text=neu,
        von="felix",
    )

    assert cli.main(["feedback-offen", "--database", str(pult.datenbank)]) == 0

    ausgabe = capsys.readouterr().out
    assert pult.application_id in ausgabe
    assert "Beispiel GmbH" in ausgabe and "Fassung 1" in ausgabe
    assert "weniger förmlich" in ausgabe and "und kürzer" in ausgabe
    assert "Text geändert: ja" in ausgabe
    assert "Kennenlernen" not in ausgabe
    assert f"feedback-offen --text {pult.application_id}" in ausgabe
    assert "felix" in ausgabe


def test_befehl_feedback_offen_text_geaendert_nein(pult: _Pult, capsys) -> None:
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="kürzer", text=None, von="felix"
    )

    assert cli.main(["feedback-offen", "--database", str(pult.datenbank)]) == 0

    ausgabe = capsys.readouterr().out
    assert "Text geändert: nein" in ausgabe
    assert "feedback-offen --text" not in ausgabe


def test_befehl_feedback_offen_text_zeigt_den_vollen_text(pult: _Pult, capsys) -> None:
    neu = entwuerfe.brieftext(TEXT_ZWEI, BRIEF) + "\x1b[31mrot\x1b[0m"
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar=None, text=neu, von="felix"
    )

    code = cli.main(["feedback-offen", "--text", pult.application_id, "--database", str(pult.datenbank)])

    assert code == 0
    ausgabe = capsys.readouterr().out
    assert "Ich freue mich auf ein Kennenlernen." in ausgabe
    assert "Mit freundlichen Grüßen" in ausgabe
    # Kein Steuerzeichen aus fremder Eingabe im Terminal.
    assert "\x1b" not in ausgabe


def test_befehl_feedback_offen_ohne_eintraege_und_ohne_datenbank(
    pult: _Pult, tmp_path: Path, capsys
) -> None:
    assert cli.main(["feedback-offen", "--database", str(pult.datenbank)]) == 0
    assert "Kein offenes Feedback." in capsys.readouterr().out

    assert cli.main(
        ["feedback-offen", "--text", pult.application_id, "--database", str(pult.datenbank)]
    ) == 2
    assert "Kein offenes Feedback" in capsys.readouterr().err

    fehlt = tmp_path / "fehlt.sqlite3"
    assert cli.main(["feedback-offen", "--database", str(fehlt)]) == 2
    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not fehlt.exists()


# --- Pruefnotiz auf der Karte (H2, Task 7) -----------------------------------------------

_NOTIZ = {
    "zusammenfassung": "Brief gegen das Profil geprüft.",
    "geprueft": ["Zahlen gegen master.yaml"],
    "geaendert": ["Satz zu Kubernetes gestrichen"],
    "quellen": ["profil/master.yaml"],
    "fragen": ["Wie viele Jahre Python?", "Umzug möglich?"],
}


def _notiz_setzen(pult: _Pult, fassung: int = 1, **aenderungen: object) -> None:
    entwurf = entwuerfe.entwurf_fuer_version(pult.repository, pult.application_id, fassung)
    assert entwurf is not None
    pruefnotiz.pruefnotiz_setzen(
        pult.repository,
        pult.application_id,
        entwurf_sha256=entwurf.sha256,
        notiz=pruefnotiz.pruefnotiz_aus_eingabe({**_NOTIZ, **aenderungen}),
    )


def _antworten(pult: _Pult, fassung: int, *antworten: tuple[str, str]) -> None:
    pruefnotiz.antworten_erfassen(
        pult.repository,
        pult.application_id,
        fassung=fassung,
        antworten=list(antworten),
        von="felix",
    )


def test_karte_ohne_pruefnotiz_hat_none(pult: _Pult) -> None:
    karte = _karte(pult)

    assert karte.pruefnotiz is None
    assert "pruefnotiz" in karte.als_dict() and karte.als_dict()["pruefnotiz"] is None


def test_karte_mit_pruefnotiz_und_antwort(pult: _Pult) -> None:
    _notiz_setzen(pult)
    _antworten(pult, 1, ("f1", "Sieben Jahre"))

    karte = _karte(pult)

    assert karte.pruefnotiz == {
        "zusammenfassung": "Brief gegen das Profil geprüft.",
        "geprueft": ["Zahlen gegen master.yaml"],
        "geaendert": ["Satz zu Kubernetes gestrichen"],
        "quellen": ["profil/master.yaml"],
        "fragen": [
            {"id": "f1", "frage": "Wie viele Jahre Python?", "antwort": "Sieben Jahre"},
            {"id": "f2", "frage": "Umzug möglich?", "antwort": None},
        ],
    }
    daten = karte.als_dict()
    assert daten["pruefnotiz"] == karte.pruefnotiz
    assert json.loads(json.dumps(daten, ensure_ascii=False)) == daten


def test_karte_zeigt_die_neueste_antwort_je_frage(pult: _Pult) -> None:
    _notiz_setzen(pult)
    _antworten(pult, 1, ("f1", "Fünf Jahre"), ("f2", "Nein"))
    _antworten(pult, 1, ("f1", "Sieben Jahre"))

    fragen = _karte(pult).pruefnotiz["fragen"]

    assert [(f["id"], f["antwort"]) for f in fragen] == [("f1", "Sieben Jahre"), ("f2", "Nein")]


def test_karte_pruefnotiz_ohne_fragen(pult: _Pult) -> None:
    _notiz_setzen(pult, fragen=[], geprueft=[], geaendert=[], quellen=[])

    assert _karte(pult).pruefnotiz == {
        "zusammenfassung": "Brief gegen das Profil geprüft.",
        "geprueft": [],
        "geaendert": [],
        "quellen": [],
        "fragen": [],
    }


def test_pruefnotiz_und_antworten_gehoeren_zur_fassung(pult: _Pult) -> None:
    _notiz_setzen(pult)
    _antworten(pult, 1, ("f1", "Sieben Jahre"))
    _zweite_fassung(pult)

    # Fassung 2 ist ein anderer Entwurf: die Notiz zu Fassung 1 gilt nicht mehr.
    assert _karte(pult).pruefnotiz is None

    # Eine Notiz zu Fassung 2 mit derselben Frage-ID erbt die Antwort der Fassung 1 nicht.
    _notiz_setzen(pult, fassung=2)
    fragen = _karte(pult).pruefnotiz["fragen"]
    assert [(f["id"], f["antwort"]) for f in fragen] == [("f1", None), ("f2", None)]
    _antworten(pult, 2, ("f2", "Ja"))
    fragen = _karte(pult).pruefnotiz["fragen"]
    assert [(f["id"], f["antwort"]) for f in fragen] == [("f1", None), ("f2", "Ja")]


def test_eine_kaputte_pruefnotiz_haelt_die_karte_nicht_auf(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Ereignis unlesbar")

    monkeypatch.setattr(pruefnotiz, "pruefnotiz_fuer_fassung", kaputt)

    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.pult_daten"):
        karte = _karte(pult)

    assert karte.pruefnotiz is None
    assert karte.application_id == pult.application_id
    # Die Karte bleibt, aber der Grund fehlender Fragen darf nicht verschwinden.
    (eintrag,) = [r for r in caplog.records if r.name == "bewerbung.zentrale.pult_daten"]
    assert eintrag.levelno == logging.WARNING
    assert pult.application_id in eintrag.getMessage()
    assert eintrag.exc_info is not None and eintrag.exc_info[0] is RuntimeError


# --- Lauf fuer das Pult (H2, Task 7) -----------------------------------------------------


def test_lauf_darstellung_bereinigt_fremden_text_und_gleicht_der_uebersicht(pult: _Pult) -> None:
    lauf = laeufe.lauf_anfordern(pult.repository, von="sales-ui:felix")
    laeufe.bewertung_vermerken(
        pult.repository,
        lauf.lauf_id,
        job_id="job-1",
        firma="Muster\x1b[31m GmbH‮",
        rolle="Dev\n(m/w/d)​",
        score=4.2,
        ergebnis="angelegt",
        absagegrund=None,
        application_id=pult.application_id,
    )
    with pult.repository.connection:
        pult.repository.connection.execute(
            "UPDATE laeufe SET auswahl_begruendung = ? WHERE lauf_id = ?",
            ("Zeile 1\n\x1b[2Jzeile 2", lauf.lauf_id),
        )
    laeufe.puls_setzen(
        pult.repository, agent=laeufe.PULS_AGENT, zustand="pausiert", grund="pause\x1b[31m"
    )

    uebersicht = lauf_uebersicht_darstellung(pult.repository)

    (eintrag,) = uebersicht["lauf"]["bewerbungen"]
    assert eintrag["firma"] == "Muster[31m GmbH"
    assert eintrag["rolle"] == "Dev (m/w/d)"
    assert (eintrag["score"], eintrag["stand"]) == (4.2, "vorgelegt")
    assert uebersicht["lauf"]["begruendung"] == "Zeile 1 [2Jzeile 2"
    assert uebersicht["hermes"]["grund"] == "pause[31m"
    # Was kein Text ist oder fehlt, bleibt, wie es ist.
    assert uebersicht["lauf"]["ende_grund"] is None
    assert uebersicht["lauf"]["ziel"] == 5
    # Dieselbe Darstellung gilt fuer den einzelnen Lauf (Antwort auf Neu und Abbrechen).
    gelesen = laeufe.offener_lauf(pult.repository)  # `lauf` kennt die Begruendung noch nicht
    assert gelesen is not None
    assert lauf_darstellung(pult.repository, gelesen) == uebersicht["lauf"]


def test_lauf_darstellung_ohne_texte_und_ohne_puls(pult: _Pult) -> None:
    assert lauf_uebersicht_darstellung(pult.repository) == {
        "lauf": None,
        "hermes": {"zustand": "unbekannt", "grund": None, "gesehen_am": None},
        "neuer_lauf_moeglich": True,
    }


# --- Autonomie-Stand je Karte (A2, Task 9) -----------------------------------------------

JETZT = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
FRAGEN = ("Wie viele Jahre Python?", "Umzug möglich?")
AUTONOM_SCHLUESSEL = {"stand", "grund", "faellig_am", "verfaellt_am"}


@pytest.fixture
def hermes(tmp_path: Path) -> Iterator[ZentraleRepository]:
    """Eine leere Datenbank fuer Hermes-Fassungen (`autonomie_hilfen.hermes_fassung_anlegen`)."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _autonome_karten(
    repository: ZentraleRepository, tmp_path: Path, **optionen: object
) -> dict[str, PultKarte]:
    """Die offenen Karten mit eingeschalteter Autonomie, je `application_id`."""
    optionen.setdefault("autonom", True)
    karten = offene_bewerbungen(
        repository, artifact_root=artefakte_wurzel(tmp_path), **optionen  # type: ignore[arg-type]
    )
    return {karte.application_id: karte for karte in karten}


def _firma(repository: ZentraleRepository, tmp_path: Path, nr: int, **optionen: object) -> str:
    """Eine Hermes-Fassung mit eigener Firma, Adresse und Impressum-Domain."""
    an = optionen.pop("an", f"jobs@firma{nr}.de")
    return hermes_fassung_anlegen(
        repository,
        tmp_path,
        firma=f"Firma{nr} GmbH",
        an=an,  # type: ignore[arg-type]
        impressum=(f"firma{nr}.de", f"Firma{nr} GmbH, Musterstr. {nr}"),
        **optionen,  # type: ignore[arg-type]
    )


def test_karte_autonom_bereit(hermes: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(hermes, tmp_path)

    # Bereit, aber noch ohne Vermerk: die vier Stunden laufen noch nicht.
    vorher = _autonome_karten(hermes, tmp_path)[application_id]
    assert vorher.autonom == {
        "stand": "bereit",
        "grund": None,
        "faellig_am": None,
        "verfaellt_am": None,
    }

    assert autonomie.bereit_vermerken(hermes, jetzt=JETZT) == 1

    karte = _autonome_karten(hermes, tmp_path)[application_id]
    assert karte.autonom is not None
    assert set(karte.autonom) == AUTONOM_SCHLUESSEL
    assert karte.autonom["stand"] == "bereit"
    assert karte.autonom["grund"] is None
    assert karte.autonom["verfaellt_am"] is None
    faellig = karte.autonom["faellig_am"]
    assert isinstance(faellig, str)
    assert datetime.fromisoformat(faellig) == JETZT + autonomie.SENDEVERZOEGERUNG
    # Dieselbe Zeit, die die Autonomie selbst fuer die Freigabe nimmt.
    assert faellig == autonomie.bereitschaft(hermes, application_id).faellig_am


def test_karte_autonom_empfaenger_pruefen(hermes: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(hermes, tmp_path, an="jobs@acme-karriere.de")

    karte = _autonome_karten(hermes, tmp_path)[application_id]

    assert karte.autonom == {
        "stand": "empfaenger_pruefen",
        "grund": "domain_unbelegt",
        "faellig_am": None,
        "verfaellt_am": None,
    }
    # Auch ein Vermerk-Lauf der Autonomie aendert daran nichts: nichts ist bereit.
    assert autonomie.bereit_vermerken(hermes, jetzt=JETZT) == 0
    assert _autonome_karten(hermes, tmp_path)[application_id].autonom == karte.autonom


def test_karte_autonom_offene_fragen_ohne_verfall(
    hermes: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(hermes, tmp_path, fragen=FRAGEN)

    karte = _autonome_karten(hermes, tmp_path)[application_id]

    assert karte.autonom is not None
    assert set(karte.autonom) == AUTONOM_SCHLUESSEL
    assert (karte.autonom["stand"], karte.autonom["grund"]) == ("offene_fragen", None)
    assert karte.autonom["faellig_am"] is None
    # Seit 21.11.2026 verfallen offene Fragen nicht mehr; der Schluessel bleibt.
    assert karte.autonom["verfaellt_am"] is None

    # Mit der Antwort auf alle Fragen laeuft nichts mehr ab.
    pruefnotiz.antworten_erfassen(
        hermes,
        application_id,
        fassung=1,
        antworten=[("f1", "Sieben Jahre"), ("f2", "Nein")],
        von="felix",
    )
    beantwortet = _autonome_karten(hermes, tmp_path)[application_id]
    assert beantwortet.autonom is not None
    assert (beantwortet.autonom["stand"], beantwortet.autonom["verfaellt_am"]) == ("bereit", None)


def test_karte_autonom_feedback_offen(hermes: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(hermes, tmp_path)
    feedback_erfassen(
        hermes, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )

    karte = _autonome_karten(hermes, tmp_path)[application_id]

    assert karte.autonom == {
        "stand": "feedback_offen",
        "grund": None,
        "faellig_am": None,
        "verfaellt_am": None,
    }


def test_karte_ohne_autonomie(hermes: ZentraleRepository, tmp_path: Path) -> None:
    """Ist die Autonomie aus (`BEWERBUNG_AUTONOM`), bleibt jede Karte, wie sie war."""
    application_id = hermes_fassung_anlegen(hermes, tmp_path)

    standard = offene_bewerbungen(hermes, artifact_root=artefakte_wurzel(tmp_path))
    aus = _autonome_karten(hermes, tmp_path, autonom=False)

    assert [karte.autonom for karte in standard] == [None]
    assert aus[application_id].autonom is None
    assert aus[application_id].als_dict()["autonom"] is None
    # Dieselbe Bewerbung mit eingeschalteter Autonomie ist bereit: der Schalter macht den Unterschied.
    assert _autonome_karten(hermes, tmp_path)[application_id].autonom is not None


def test_karte_nicht_autonom_hat_none(pult: _Pult) -> None:
    """Eine Fassung, die nicht von Hermes stammt, bleibt auch bei eingeschalteter Autonomie ohne Stand."""
    assert autonomie.bereitschaft(pult.repository, pult.application_id).stand == "nicht_autonom"

    karte = _karte(pult, autonom=True)

    assert karte.autonom is None
    assert "autonom" in karte.als_dict() and karte.als_dict()["autonom"] is None


def test_karte_autonom_je_karte(hermes: ZentraleRepository, tmp_path: Path) -> None:
    """Jede Karte zeigt ihren eigenen Stand."""
    bereit = _firma(hermes, tmp_path, 1)
    mit_fragen = _firma(hermes, tmp_path, 2, fragen=FRAGEN)
    fremd = _firma(hermes, tmp_path, 3, an="jobs@firma3-karriere.de")
    betreiber = _firma(hermes, tmp_path, 4, entwurf_von="betreiber")

    karten = _autonome_karten(hermes, tmp_path)

    assert {kennung: (karte.autonom or {}).get("stand") for kennung, karte in karten.items()} == {
        bereit: "bereit",
        mit_fragen: "offene_fragen",
        fremd: "empfaenger_pruefen",
        betreiber: None,
    }
    assert karten[betreiber].autonom is None


def test_karte_autonom_als_dict_ist_json(hermes: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(hermes, tmp_path)
    assert autonomie.bereit_vermerken(hermes, jetzt=JETZT) == 1
    karte = _autonome_karten(hermes, tmp_path)[application_id]

    daten = karte.als_dict()

    assert set(daten) == {f.name for f in fields(PultKarte)}
    assert [f.name for f in fields(PultKarte)][-4:] == [
        "portal",
        "ueberarbeitung",
        "abweichungen",
        "anzeige",
    ]
    assert isinstance(daten["autonom"], dict) and daten["autonom"] is not karte.autonom
    assert json.loads(json.dumps(daten, ensure_ascii=False)) == daten


def test_eine_kaputte_autonomie_haelt_die_liste_nicht_auf(
    hermes: ZentraleRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scheitert der Stand einer Bewerbung, fehlt nur ihr Stand; die Karte und alle anderen bleiben.
    Das Protokoll nennt die Bewerbung und den Typ der Ausnahme, nie ihren Text."""
    heil = _firma(hermes, tmp_path, 1)
    kaputt = _firma(hermes, tmp_path, 2)
    echt = autonomie.bereitschaft

    def bereitschaft(repository: ZentraleRepository, application_id: str) -> object:
        if application_id == kaputt:
            raise RuntimeError("geheimer Fehlertext jobs@firma2.de")
        return echt(repository, application_id)

    monkeypatch.setattr(autonomie, "bereitschaft", bereitschaft)

    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.pult_daten"):
        karten = _autonome_karten(hermes, tmp_path)

    assert set(karten) == {heil, kaputt}
    assert karten[kaputt].autonom is None
    assert karten[heil].autonom is not None and karten[heil].autonom["stand"] == "bereit"
    (eintrag,) = [r for r in caplog.records if r.name == "bewerbung.zentrale.pult_daten"]
    assert eintrag.levelno == logging.WARNING
    assert kaputt in eintrag.getMessage() and "RuntimeError" in eintrag.getMessage()
    assert "geheimer Fehlertext" not in caplog.text and "jobs@firma2.de" not in caplog.text
    assert eintrag.exc_info is None


def test_autonomie_stand_wird_nur_bei_eingeschalteter_autonomie_gelesen(
    hermes: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_fassung_anlegen(hermes, tmp_path)

    def nie(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Autonomie ist aus: kein Stand gelesen")

    monkeypatch.setattr(autonomie, "bereitschaft", nie)

    karten = _autonome_karten(hermes, tmp_path, autonom=False)

    assert [karte.autonom for karte in karten.values()] == [None]


def test_pult_daten_und_autonomie_laden_sich_in_jeder_reihenfolge() -> None:
    """`autonomie.bereitschaft` holt `pult_daten` erst beim Aufruf, `pult_daten` laedt `autonomie`
    auf Modulebene: Keine Reihenfolge der ersten Importe darf an einem Kreis scheitern."""
    namen = ("autonomie", "pult_daten", "pult", "web", "betrieb", "tagesuebersicht", "werkstatt")
    for erster in namen:
        folge = [erster, *(name for name in namen if name != erster)]
        code = "".join(f"import bewerbung.zentrale.{name}\n" for name in folge)
        ergebnis = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=False
        )
        assert ergebnis.returncode == 0, f"{erster} zuerst:\n{ergebnis.stderr}"



# --- Stand der Ueberarbeitung und Abweichungen (Anschreiben-Feedback, Task 8) -------------


def _feedback_offen(pult: _Pult, text: str | None = None) -> None:
    feedback_erfassen(
        pult.repository,
        pult.application_id,
        fassung=1,
        kommentar="Bitte kürzer",
        text=text,
        von="felix",
    )


def _abschluss(pult: _Pult, art: str, grund: str | None) -> None:
    feedback = ueberarbeitung.offenes_feedback_lesen(pult.repository, pult.application_id)
    assert feedback is not None
    with schreibtransaktion(pult.repository):
        ueberarbeitung.abschliessen(pult.repository, feedback, art, akteur="hermes", grund=grund)


def _stand(pult: _Pult, **optionen: object) -> dict[str, object] | None:
    return pult_daten.ueberarbeitung_stand(pult.repository, pult.application_id, **optionen)  # type: ignore[arg-type]


def test_karte_zeigt_wartet_und_laeuft(pult: _Pult) -> None:
    assert _karte(pult).ueberarbeitung is None
    _feedback_offen(pult)
    erfasst = _ereignisse(pult, "feedback.erfasst")[-1]

    assert _karte(pult).ueberarbeitung == {
        "stand": "wartet",
        "fassung": 1,
        "seit": erfasst.created_at,
        "grund": None,
    }

    aufgabe = laeufe.aufgabe_holen(pult.repository)
    assert aufgabe.art == "ueberarbeiten"
    karte = _karte(pult)
    assert karte.ueberarbeitung == {
        "stand": "laeuft",
        "fassung": 1,
        "seit": erfasst.created_at,
        "grund": None,
    }
    assert karte.als_dict()["ueberarbeitung"] == karte.ueberarbeitung


def test_karte_wartet_ohne_puls(hermes: ZentraleRepository, tmp_path: Path) -> None:
    """Kein oder veralteter Puls: weiter "wartet" ohne Grund; das Feedback bleibt offen und die
    Karte im Autonomie-Stand `feedback_offen` (Review Focus 4)."""
    application_id = hermes_fassung_anlegen(hermes, tmp_path)
    feedback_erfassen(
        hermes, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )

    def pruefen() -> None:
        karte = _autonome_karten(hermes, tmp_path)[application_id]
        assert karte.ueberarbeitung == {
            "stand": "wartet",
            "fassung": 1,
            "seit": karte.feedback_offen_seit,
            "grund": None,
        }
        assert [e["application_id"] for e in offenes_feedback(hermes)] == [application_id]
        assert karte.autonom is not None and karte.autonom["stand"] == "feedback_offen"

    pruefen()  # kein Puls
    alt = datetime.now(timezone.utc) - laeufe.PULS_VERALTET - timedelta(minutes=1)
    laeufe.puls_setzen(hermes, agent=laeufe.PULS_AGENT, zustand="pausiert", jetzt=alt)
    pruefen()  # veralteter Puls, auch wenn er `pausiert` sagt


def test_alter_offener_schritt_ist_wartet_nicht_laeuft(pult: _Pult) -> None:
    """Stirbt der Treiber mitten im Schritt, bleibt er offen; nach `SCHRITT_VERFALL` zeigt die
    Karte "wartet" (mit der Puls-Regel), nicht fuer immer "laeuft" (Review Focus 4)."""
    _feedback_offen(pult)
    assert laeufe.aufgabe_holen(pult.repository).art == "ueberarbeiten"
    jetzt = datetime.now(timezone.utc)

    frisch = _stand(pult, jetzt=jetzt + laeufe.SCHRITT_VERFALL - timedelta(minutes=1))
    assert frisch is not None and frisch["stand"] == "laeuft"

    spaeter = jetzt + laeufe.SCHRITT_VERFALL + timedelta(minutes=1)
    alt = _stand(pult, jetzt=spaeter)
    assert alt is not None and (alt["stand"], alt["grund"]) == ("wartet", None)

    laeufe.puls_setzen(
        pult.repository, agent=laeufe.PULS_AGENT, zustand="pausiert", grund="x", jetzt=spaeter
    )
    alt = _stand(pult, jetzt=spaeter)
    assert alt is not None and (alt["stand"], alt["grund"]) == ("wartet", "hermes_pausiert")


def test_karte_hermes_pausiert(pult: _Pult) -> None:
    _feedback_offen(pult)
    laeufe.puls_setzen(pult.repository, agent=laeufe.PULS_AGENT, zustand="pausiert", grund="x")

    stand = _karte(pult).ueberarbeitung

    assert stand is not None
    assert (stand["stand"], stand["grund"]) == ("wartet", "hermes_pausiert")
    laeufe.puls_setzen(pult.repository, agent=laeufe.PULS_AGENT, zustand="bereit")
    stand = _karte(pult).ueberarbeitung
    assert stand is not None and stand["grund"] is None


def test_karte_gescheitert_und_abgelehnt(pult: _Pult) -> None:
    _feedback_offen(pult)
    _abschluss(pult, ueberarbeitung.FEEDBACK_GESCHEITERT, "hermes_fehlversuche")
    gescheitert = _ereignisse(pult, "feedback.gescheitert")[-1]

    assert _karte(pult).ueberarbeitung == {
        "stand": "gescheitert",
        "fassung": 1,
        "seit": gescheitert.created_at,
        "grund": "hermes_fehlversuche",
    }

    # Ein neues Feedback zur selben Fassung ist das neueste: wartet, nicht mehr gescheitert.
    _feedback_offen(pult)
    stand = _karte(pult).ueberarbeitung
    assert stand is not None and stand["stand"] == "wartet"

    _abschluss(pult, ueberarbeitung.FEEDBACK_ABGELEHNT, "Der Text passt schon.")
    abgelehnt = _ereignisse(pult, "feedback.abgelehnt")[-1]
    assert _karte(pult).ueberarbeitung == {
        "stand": "abgelehnt",
        "fassung": 1,
        "seit": abgelehnt.created_at,
        "grund": "Der Text passt schon.",
    }


def test_karte_nach_felix_entscheidung_kein_gescheitert(pult: _Pult) -> None:
    _feedback_offen(pult)
    _abschluss(pult, ueberarbeitung.FEEDBACK_GESCHEITERT, "entschieden")
    assert _karte(pult).ueberarbeitung is None
    assert _stand(pult) is None

    # Felix entscheidet selbst: das offene Feedback endet ohne Abschlussereignis.
    anderes = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/entschieden",
        firma="Entschieden AG",
    )[0]
    feedback_erfassen(pult.repository, anderes, fassung=1, kommentar="k", text=None, von="felix")
    vorher = pult_daten.ueberarbeitung_stand(pult.repository, anderes)
    assert vorher is not None and vorher["stand"] == "wartet"
    karte = next(k for k in _karten(pult) if k.application_id == anderes)
    entscheiden_ohne_token(
        pult.repository,
        anderes,
        entscheidung="reject",
        artifact_version=1,
        binding_sha256=karte.bindung,
        actor="sales-ui:felix",
    )
    assert pult_daten.ueberarbeitung_stand(pult.repository, anderes) is None


@pytest.mark.parametrize(
    ("art", "grund"),
    [
        (ueberarbeitung.FEEDBACK_GESCHEITERT, "hermes_fehlversuche"),
        (ueberarbeitung.FEEDBACK_ABGELEHNT, "Der Text passt schon."),
    ],
)
def test_alter_abschluss_ueberlebt_felix_freigabe_nicht(pult: _Pult, art: str, grund: str) -> None:
    """Scheiterte oder lehnte Hermes das Feedback ab und Felix gibt die Fassung trotzdem frei,
    zeigt die neue Karte nichts Altes mehr (Entscheidung nach dem Feedback, nach `event_id`)."""
    _feedback_offen(pult)
    _abschluss(pult, art, grund)
    stand = _stand(pult)
    assert stand is not None and stand["stand"] in ("gescheitert", "abgelehnt")

    karte = _karte(pult)
    entscheiden_ohne_token(
        pult.repository,
        pult.application_id,
        entscheidung="approve",
        artifact_version=1,
        binding_sha256=karte.bindung,
        actor="sales-ui:felix",
    )

    assert _stand(pult) is None


def test_stand_unbekannte_bewerbung_und_umgesetzt_ist_none(pult: _Pult) -> None:
    assert pult_daten.ueberarbeitung_stand(pult.repository, "gibt-es-nicht") is None
    _feedback_offen(pult)
    _abschluss(pult, ueberarbeitung.FEEDBACK_UMGESETZT, None)
    assert _stand(pult) is None


def _mit_fassung_zwei(pult: _Pult, text: str | None) -> None:
    """Feedback zu Fassung 1 (mit `text`), von Hermes umgesetzt; Fassung 2 (TEXT_ZWEI) wartet."""
    _feedback_offen(pult, text)
    _zweite_fassung(pult)
    (zeile,) = pult.repository.connection.execute(
        "SELECT event_id FROM events WHERE event_type = 'feedback.erfasst'"
    ).fetchall()
    feedback = ueberarbeitung.feedback_lesen(pult.repository, zeile["event_id"])
    assert feedback is not None
    with schreibtransaktion(pult.repository):
        ueberarbeitung.abschliessen(
            pult.repository, feedback, ueberarbeitung.FEEDBACK_UMGESETZT, akteur="hermes"
        )


def test_abweichungen_nur_leerraum_leer(pult: _Pult) -> None:
    """Felix' Text weicht nur im Leerraum ab (CRLF, Zeilenend-Leerzeichen, doppelte Leerzeilen)
    (Review Focus 5)."""
    brief = entwuerfe.brieftext(TEXT_ZWEI, BRIEF)
    felix = "  \n" + brief.replace("\n\n", "\n\n\n\n").replace("\n", "  \r\n") + "\r\n\r\n"
    _mit_fassung_zwei(pult, felix)

    assert pult_daten.abweichungen(pult.repository, pult.application_id, 2) == ()
    assert _karte(pult).abweichungen == ()
    assert _karte(pult).als_dict()["abweichungen"] == []


def test_abweichungen_zeigt_geaenderten_satz(pult: _Pult) -> None:
    _mit_fassung_zwei(pult, entwuerfe.brieftext(TEXT_GUT, BRIEF))

    zeilen = pult_daten.abweichungen(pult.repository, pult.application_id, 2)

    assert zeilen
    assert len(zeilen) <= 20
    assert all(z.startswith(("– gestrichen: ", "+ neu: ")) for z in zeilen)
    assert _karte(pult).abweichungen == zeilen


def test_abweichungen_hoechstens_zwanzig_zeilen_und_eine_zaehlzeile(pult: _Pult) -> None:
    felix = "\n\n".join(f"Ganz anderer Satz Nummer {n} steht hier." for n in range(30))
    _mit_fassung_zwei(pult, felix)
    alle = aenderungen._satzzeilen(
        pult_daten._normalisiert(felix),
        pult_daten._normalisiert(entwuerfe.brieftext(TEXT_ZWEI, BRIEF)),
    )
    assert len(alle) > 20

    zeilen = pult_daten.abweichungen(pult.repository, pult.application_id, 2)

    assert zeilen is not None and len(zeilen) == 21
    assert zeilen[:20] == tuple(alle[:20])
    assert zeilen[20] == f"… und {len(alle) - 20} weitere"


def test_abweichungen_none_ohne_umgesetztes_feedback_oder_text(pult: _Pult) -> None:
    assert pult_daten.abweichungen(pult.repository, pult.application_id, 1) is None
    assert _karte(pult).abweichungen is None

    _mit_fassung_zwei(pult, None)  # Feedback ohne geaenderten Text
    assert pult_daten.abweichungen(pult.repository, pult.application_id, 2) is None
    assert _karte(pult).abweichungen is None
    assert pult_daten.abweichungen(pult.repository, pult.application_id, 3) is None


def test_kaputter_stand_oder_abweichungen_halten_die_liste_nicht_auf(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    andere, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/kaputt",
        firma="Kaputt AG",
    )
    feedback_erfassen(pult.repository, pult.application_id, fassung=1, kommentar="k", text=None, von="felix")
    feedback_erfassen(pult.repository, andere, fassung=1, kommentar="k", text=None, von="felix")
    echt_stand, echt_abw = pult_daten.ueberarbeitung_stand, pult_daten.abweichungen

    def stand(repository: ZentraleRepository, application_id: str, **kw: object):
        if application_id == andere:
            raise RuntimeError("geheimer Text")
        return echt_stand(repository, application_id, **kw)

    def abw(repository: ZentraleRepository, application_id: str, fassung: int):
        if application_id == andere:
            raise RuntimeError("geheimer Text")
        return echt_abw(repository, application_id, fassung)

    monkeypatch.setattr(pult_daten, "ueberarbeitung_stand", stand)
    monkeypatch.setattr(pult_daten, "abweichungen", abw)
    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.pult_daten"):
        karten = {k.application_id: k for k in _karten(pult)}

    assert set(karten) == {pult.application_id, andere}
    assert (karten[andere].ueberarbeitung, karten[andere].abweichungen) == (None, None)
    assert karten[andere].firma == "Kaputt AG"
    heil = karten[pult.application_id].ueberarbeitung
    assert heil is not None and heil["stand"] == "wartet"
    assert "geheimer Text" not in caplog.text
    assert caplog.text.count("RuntimeError") == 2


AUSGANG_NACH_ABBRUCH = "abgelehnt"


# --- Pruefstand der Anzeige an der Karte, Kandidaten, Abbruch im Verlauf -------------------


def _portal_bereit(p) -> None:  # type: ignore[no-untyped-def]
    """Der Portal-Lauf nach der Meldung `vorbereitet`: eine Portal-Karte steht."""
    p.vorbereitet()
    p.melden("vorbereitet", hindernis="keins", feldtabelle=PORTAL_ZEILEN, fragen=())
    p.tick()


def _bindung_von(repository: ZentraleRepository, application_id: str) -> str:
    zeile = repository.connection.execute(
        "SELECT b.sha256 AS sha FROM applications AS a "
        "JOIN artifacts AS b ON b.application_id = a.application_id "
        "AND b.kind = 'approval-binding' AND b.version = a.artifact_version "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    return str(zeile["sha"])


def _vermerken(repository: ZentraleRepository, application_id: str, **werte: object) -> None:
    angaben: dict[str, object] = {
        "fassung": 1,
        "adresse": "https://jobs.example.test/stelle/1",
        "ergebnis": "online",
        "code": "200",
        "am": datetime(2026, 11, 21, 8, 0, tzinfo=timezone.utc),
        **werte,
    }
    anzeige_pruefung.vermerken(repository, application_id, **angaben)  # type: ignore[arg-type]


def test_offene_anzeigen_sind_genau_die_offenen_karten(portal) -> None:  # type: ignore[no-untyped-def]
    p = portal()
    _portal_bereit(p)
    repository, artefakte, profil = p.repository, p.umgebung.artefakte, p.umgebung.profil
    offen, _ = _vorlegen(
        repository, artefakte, profil, url="https://jobs.example.test/stelle/zwei", firma="Zwei AG"
    )
    entschieden, _ = _vorlegen(
        repository, artefakte, profil, url="https://jobs.example.test/stelle/drei", firma="Drei AG"
    )
    versand, _ = _vorlegen(
        repository, artefakte, profil, url="https://jobs.example.test/stelle/vier", firma="Vier AG"
    )
    entscheiden_ohne_token(
        repository,
        entschieden,
        entscheidung="approve",
        artifact_version=1,
        binding_sha256=_bindung_von(repository, entschieden),
        actor="sales-ui:felix",
    )
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET status = ? WHERE application_id = ?",
            (ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE.value, versand),
        )

    karten = offene_bewerbungen(repository, artifact_root=artefakte) + portal_karten(
        repository, artifact_root=artefakte, jetzt=PORTAL_JETZT
    )
    kandidaten = offene_anzeigen(repository)

    erwartet = {k.application_id for k in karten}
    assert erwartet == {p.application_id, offen}
    assert {k.application_id for k in kandidaten} == erwartet
    assert len(kandidaten) == len(karten) == 2
    for kandidat in kandidaten:
        assert isinstance(kandidat, anzeige_pruefung.Kandidat)
        karte = next(k for k in karten if k.application_id == kandidat.application_id)
        assert (kandidat.fassung, kandidat.bindung) == (karte.fassung, karte.bindung)
        assert kandidat.portal is (karte.portal is not None)
        url = repository.connection.execute(
            "SELECT j.url FROM applications AS a JOIN jobs AS j ON j.job_id = a.job_id "
            "WHERE a.application_id = ?",
            (kandidat.application_id,),
        ).fetchone()[0]
        assert kandidat.url == url
    assert {k.application_id: k.portal for k in kandidaten} == {p.application_id: True, offen: False}


def test_offene_anzeigen_ueberspringt_eine_kaputte_portal_zeile(portal) -> None:  # type: ignore[no-untyped-def]
    p = portal()
    _portal_bereit(p)
    assert [k.application_id for k in offene_anzeigen(p.repository)] == [p.application_id]
    with p.repository.connection:
        p.repository.connection.execute(
            "UPDATE portal_laeufe SET fragen = ? WHERE lauf_id = ?", ('[{"x": 1}]', p.lauf_id)
        )
    assert portal_karten(p.repository, artifact_root=None, jetzt=PORTAL_JETZT) == []
    assert offene_anzeigen(p.repository) == []


def test_karte_ohne_pruefung_hat_anzeige_none_und_den_schluessel(pult: _Pult) -> None:
    karte = _karte(pult)
    assert karte.anzeige is None
    daten = karte.als_dict()
    assert "anzeige" in daten and daten["anzeige"] is None


def test_karte_traegt_den_pruefstand(pult: _Pult) -> None:
    _vermerken(pult.repository, pult.application_id)
    erwartet = anzeige_pruefung.darstellung(pult.repository, pult.application_id)
    assert erwartet is not None
    karte = _karte(pult)
    assert karte.anzeige == erwartet
    assert karte.als_dict()["anzeige"] == erwartet


def test_portal_karte_traegt_den_pruefstand(portal) -> None:  # type: ignore[no-untyped-def]
    p = portal()
    _portal_bereit(p)
    (karte,) = portal_karten(p.repository, artifact_root=None, jetzt=PORTAL_JETZT)
    assert karte.anzeige is None and "anzeige" in karte.als_dict()
    _vermerken(p.repository, p.application_id, fassung=p.fassung())
    erwartet = anzeige_pruefung.darstellung(p.repository, p.application_id)
    assert erwartet is not None
    (karte,) = portal_karten(p.repository, artifact_root=None, jetzt=PORTAL_JETZT)
    assert karte.anzeige == erwartet


def test_ein_kaputter_pruefstand_haelt_die_karte_nicht_auf(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("geheimer Text")

    monkeypatch.setattr(anzeige_pruefung, "darstellung", kaputt)
    with caplog.at_level(logging.WARNING):
        karte = _karte(pult)
    assert karte.anzeige is None
    assert "RuntimeError" in caplog.text and "geheimer Text" not in caplog.text


def test_verlauf_zeigt_den_abbruch_mit_grund(pult: _Pult) -> None:
    andere, _ = _vorlegen(
        pult.repository,
        pult.artefakte,
        pult.profil,
        url="https://jobs.example.test/stelle/zwei",
        firma="Zwei AG",
    )
    entscheiden_ohne_token(
        pult.repository,
        andere,
        entscheidung="approve",
        artifact_version=1,
        binding_sha256=_bindung_von(pult.repository, andere),
        actor="sales-ui:felix",
    )
    anzeige_offline_ablehnen(
        pult.repository,
        pult.application_id,
        artifact_version=1,
        binding_sha256=_bindung(pult),
        status=404,
        erste_am="2026-11-21T08:00:00+00:00",
        zweite_am="2026-11-21T14:00:00+00:00",
    )

    # Vor dem Tick steht das Kommando noch aus: der Ausgang ist wie bei Felix' eigener Ablehnung "offen".
    (vorher,) = [
        e for e in entschiedene_bewerbungen(pult.repository) if e.application_id == pult.application_id
    ]
    assert vorher.ausgang == "offen"
    for _ in range(3):  # ein Kommando je Tick; die Freigabe der anderen Bewerbung liegt davor
        tick(werkstatt_runtime(pult.repository, pult.artefakte, pult.profil))
    verlauf = {e.application_id: e for e in entschiedene_bewerbungen(pult.repository)}

    abbruch = verlauf[pult.application_id]
    assert abbruch.entscheidung == "reject"
    assert abbruch.von == AKTEUR_ANZEIGE
    assert abbruch.grund == "anzeige_offline"
    assert abbruch.anzeige_status == 404
    assert abbruch.ausgang == AUSGANG_NACH_ABBRUCH
    eigene = verlauf[andere]
    assert eigene.entscheidung == "approve"
    assert eigene.grund is None and eigene.anzeige_status is None
    daten = abbruch.als_dict()
    assert daten["grund"] == "anzeige_offline" and daten["anzeige_status"] == 404
    assert eigene.als_dict()["grund"] is None and "anzeige_status" in eigene.als_dict()
