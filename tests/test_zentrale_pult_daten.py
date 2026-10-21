"""Pult-Daten (H1, Task 2): Karten, Verlauf und Feedback fuer die Freigabeseite.

Die Bewerbungen kommen wie im Betrieb zustande: Aufnahme, Entwurf, Werkstatt-Tick
bis `wartet_auf_unterlagenfreigabe` (tests/bot_hilfen.py). Alle Personendaten sind
erfunden.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass, fields
from pathlib import Path

import pytest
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

from bewerbung import cli
from bewerbung.control.runtime import TickResult
from bewerbung.zentrale import durchsicht, entwuerfe, zustellung
from bewerbung.zentrale.bedienung import archivieren
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    PultAblehnung,
    approval_binding_by_id,
    consume_approval,
    entscheiden_ohne_token,
    ueberarbeitung_ausloesen,
)
from bewerbung.zentrale.pult_daten import (
    PultKarte,
    PultVerlauf,
    entschiedene_bewerbungen,
    feedback_erfassen,
    offene_bewerbungen,
    offenes_feedback,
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
    }
    assert daten["anzeige_url"] == "https://jobs.example.test/stelle/1"
    text = json.dumps(daten, ensure_ascii=False)
    assert json.loads(text) == daten
    for umschlag_ in pult.ergebnis.approvals:
        assert umschlag_.token not in text and umschlag_.approval_id not in text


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
    feedback_erfassen(
        pult.repository, pult.application_id, fassung=1, kommentar="zwei", text=None, von="mira"
    )
    assert [e["kommentar"] for e in offenes_feedback(pult.repository)] == ["eins", "zwei"]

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


def test_karte_zeigt_seit_wann_feedback_offen_ist(pult: _Pult) -> None:
    """`feedback_offen_seit`: der Zeitpunkt des neuesten offenen Feedbacks zur
    Fassung der Karte (dieselbe Regel wie `offenes_feedback`), sonst None."""
    assert _karte(pult).feedback_offen_seit is None

    for kommentar in ("eins", "zwei"):
        feedback_erfassen(
            pult.repository,
            pult.application_id,
            fassung=1,
            kommentar=kommentar,
            text=None,
            von="felix",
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
