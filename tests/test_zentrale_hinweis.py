"""A2 Task 5: Der Autonomie-Hinweis in der Bewerbungsmail. Er muss fuer genau den Weg der Fassung
wahr sein: Der volle Satz ("ohne menschliches Zutun") steht nur, wenn die Zentrale in den
Ereignissen der Bewerbung nichts von Felix findet. Alle Firmen und Adressen sind erfunden; die
Fassungen baut `autonomie_hilfen` mit der echten Werkstatt."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from autonomie_hilfen import (
    DienstAttrappe,
    artefakte_wurzel,
    autonom_runtime,
    hermes_fassung_anlegen,
    profil_pfad,
)
from bot_hilfen import BRIEF, KORPUS, TEXT_ZWEI, VERBOTEN, ZAHL_KONTEXTE, tick, werkstatt_runtime

from bewerbung.zentrale import freigaben, hinweis, pruefnotiz, ueberarbeitung, versand
from bewerbung.zentrale.antworten import AKTEUR_HERMES
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.pult_daten import FEEDBACK_ERFASST, feedback_erfassen
from bewerbung.zentrale.versandziel import EREIGNIS_BESTAETIGT, versandziel_setzen

ADRESSE = "jobs@acme.de"
VORSPANN = "Erstellt und versendet von meinem Agentensystem; ich habe nur "


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


# --- Wege, auf denen die Unterlagen freigegeben werden -----------------------------------------


def _offen(repo: ZentraleRepository, application_id: str, stage: str = "documents"):
    offen = freigaben.offene_freigabe(
        repo, application_id, stage=stage, entscheidung="approve"  # type: ignore[arg-type]
    )
    assert offen is not None
    return offen


def _autonom_frei(repo: ZentraleRepository, application_id: str) -> None:
    """Die Zentrale gibt die Unterlagen selbst frei (Akteur `zentrale:autonom`). Nach Feedback geht
    das nie (Spec §7.6): Diese Tests gehen dann ueber `_pult_frei` und zaehlen die Freigabe mit."""
    offen = _offen(repo, application_id)
    freigaben.autonom_unterlagen_freigeben(
        repo,
        application_id,
        artifact_version=offen.artifact_version,
        binding_sha256=offen.binding_sha256,
        an=ADRESSE,
    )


def _pult_frei(
    repo: ZentraleRepository,
    application_id: str,
    *,
    versand_an: str | None = ADRESSE,
    actor: str = "sales-ui:felix",
) -> None:
    """Felix gibt die Unterlagen im Pult frei; mit `versand_an` bestaetigt er das Ziel der Karte."""
    offen = _offen(repo, application_id)
    freigaben.entscheiden_ohne_token(
        repo,
        application_id,
        entscheidung="approve",
        artifact_version=offen.artifact_version,
        binding_sha256=offen.binding_sha256,
        actor=actor,
        versand_an=versand_an,
    )


def _link_frei(repo: ZentraleRepository, application_id: str) -> None:
    """Felix klickt den Link in der Freigabe-Mail (Akteur `user`, kein Ziel bestaetigt). Der Token
    steht nur als Pruefsumme in der Datenbank; der Test setzt eine bekannte."""
    offen = _offen(repo, application_id)
    token = "token-aus-der-mail"
    with repo.connection:
        repo.connection.execute(
            "UPDATE approvals SET token_sha256 = ? WHERE approval_id = ?",
            (hashlib.sha256(token.encode("utf-8")).hexdigest(), offen.approval_id),
        )
    binding = freigaben.approval_binding_by_id(repo, offen.approval_id)
    assert binding is not None
    freigaben.consume_approval(repo, offen.approval_id, token, binding, "approve")


def _antwort(repo: ZentraleRepository, application_id: str, fassung: int = 1) -> None:
    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=fassung, antworten=[("f1", "Sieben Jahre")], von="felix"
    )


def _feedback(
    repo: ZentraleRepository,
    application_id: str,
    fassung: int = 1,
    *,
    kommentar: str | None = "Bitte kuerzer.",
    text: str | None = None,
) -> None:
    """Felix' Feedback im Pult: ein Kommentar, sein eigener Text, oder beides."""
    feedback_erfassen(
        repo,
        application_id,
        fassung=fassung,
        kommentar=kommentar,
        text=text,
        von="felix",
    )


def _feedback_roh(
    repo: ZentraleRepository,
    application_id: str,
    nutzlast_json: str,
    akteur: str = "sales-ui:felix",
) -> None:
    """Ein `feedback.erfasst` mit genau dieser Nutzlast (auch einer unlesbaren), am Pult vorbei."""
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO events (application_id, run_id, event_type, actor,"
            " payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, '2026-10-30T08:00:00+00:00')",
            (application_id, bewerbung.run_id, FEEDBACK_ERFASST, akteur, nutzlast_json),
        )


def _ziel(repo: ZentraleRepository, application_id: str, *, von: str) -> None:
    versandziel_setzen(repo, application_id, kanal="email", an=ADRESSE, quelle="cli", von=von)


def _hinweis(repo: ZentraleRepository, application_id: str, fassung: int = 1) -> str:
    return hinweis.autonomie_hinweis(repo, application_id, fassung)


def _beitraege(repo: ZentraleRepository, application_id: str, fassung: int = 1):
    return hinweis.beitraege(repo, application_id, fassung)


# --- Wortlaut ---------------------------------------------------------------------------------


def test_wortlaut_wie_von_felix_festgelegt() -> None:
    assert hinweis.VOLL == (
        "Diese Bewerbung hat ein Agentensystem, das ich gebaut habe, "
        "ohne menschliches Zutun gefunden, bewertet, geschrieben, geprüft und versendet."
    )
    assert hinweis.BEIGETRAGEN == (
        "Erstellt und versendet von meinem Agentensystem; ich habe nur {beitrag}."
    )
    assert hinweis.BEITRAG_TEXT == {
        "angaben": "Angaben ergänzt",
        "hinweise": "Hinweise zum Text gegeben",
        "text": "den Text selbst überarbeitet",
        "empfaenger": "den Empfänger bestätigt",
        "freigabe": "den Versand freigegeben",
    }
    # Die Reihenfolge der Beitraege ist die dieser Tabelle.
    assert list(hinweis.BEITRAG_TEXT) == [
        "angaben",
        "hinweise",
        "text",
        "empfaenger",
        "freigabe",
    ]


# --- Der volle Satz ---------------------------------------------------------------------------


def test_voll_ohne_beitrag_autonom(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _autonom_frei(repo, application_id)

    assert _beitraege(repo, application_id) == ()
    assert _hinweis(repo, application_id) == hinweis.VOLL


def test_autonome_freigabe_ist_nach_feedback_gesperrt(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Spec §7.6: Hat Felix je Feedback gegeben, gibt die Zentrale die Fassung nie selbst frei
    (`nicht_offen`); nichts aendert sich."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id)
    vorher = len(repo.list_events(application_id))

    with pytest.raises(freigaben.PultAblehnung) as fehler:
        _autonom_frei(repo, application_id)

    assert fehler.value.grund == "nicht_offen"
    assert len(repo.list_events(application_id)) == vorher
    assert freigaben.unterlagen_freigabe_akteur(
        repo, application_id, repo.get_application(application_id).run_id, 1  # type: ignore[union-attr]
    ) is None


def test_ziel_von_aufnahme_oder_hermes_ist_kein_beitrag(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Die Adresse stammt aus der Anzeige (Aufnahme) oder von Hermes: Das ist das Agentensystem."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _ziel(repo, application_id, von="aufnahme")
    _ziel(repo, application_id, von="hermes")
    _autonom_frei(repo, application_id)

    assert _beitraege(repo, application_id) == ()
    assert _hinweis(repo, application_id) == hinweis.VOLL


def test_autonome_bestaetigung_des_ziels_ist_kein_beitrag(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _autonom_frei(repo, application_id)

    ereignisse = repo.list_events(application_id)
    bestaetigungen = [e.actor for e in ereignisse if e.event_type == EREIGNIS_BESTAETIGT]
    assert bestaetigungen == ["zentrale:autonom"]
    assert _beitraege(repo, application_id) == ()


# --- Ohne Hermes kein Hinweis -----------------------------------------------------------------


@pytest.mark.parametrize("schalter", [{"entwurf_von": "betreiber"}, {"im_lauf": False}])
def test_kein_hinweis_ohne_hermes_entwurf(
    repo: ZentraleRepository, tmp_path: Path, schalter: dict[str, object]
) -> None:
    """Ein Entwurf des Betreibers, oder eine Stelle, die kein Hermes-Lauf angelegt hat (Felix hat
    den Link eingetragen): kein Hinweis, auch wenn alles andere autonom aussieht."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, **schalter)  # type: ignore[arg-type]
    _autonom_frei(repo, application_id)

    assert _hinweis(repo, application_id) == ""


def test_kein_hinweis_fuer_eine_fassung_ohne_entwurf(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    assert _hinweis(repo, application_id, 2) == ""


def test_unbekannte_bewerbung_ist_ein_keyerror(repo: ZentraleRepository) -> None:
    with pytest.raises(KeyError):
        hinweis.beitraege(repo, "gibt-es-nicht", 1)
    with pytest.raises(KeyError):
        hinweis.autonomie_hinweis(repo, "gibt-es-nicht", 1)


# --- Was Felix beigetragen hat ----------------------------------------------------------------


def test_angaben_ergaenzt(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Wie viele Jahre Python?",))
    _antwort(repo, application_id)
    _autonom_frei(repo, application_id)

    assert _beitraege(repo, application_id) == ("angaben",)
    assert _hinweis(repo, application_id) == VORSPANN + "Angaben ergänzt."


def test_kommentar_allein(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id)
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("hinweise", "freigabe")
    assert _hinweis(repo, application_id) == VORSPANN + "Hinweise zum Text gegeben und den Versand freigegeben."


def test_eigener_text(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Felix aendert den Brief im Pult selbst (`text`, ohne Kommentar): Er hat den Text
    ueberarbeitet, aber keine Hinweise gegeben."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id, kommentar=None, text="Sehr geehrte Damen und Herren, ...")
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("text", "freigabe")
    assert _hinweis(repo, application_id) == VORSPANN + "den Text selbst überarbeitet und den Versand freigegeben."


def test_kommentar_und_text(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Ein Ereignis mit beidem nennt beides, in der Reihenfolge der Tabelle."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id, kommentar="Bitte kuerzer.", text="Sehr geehrte Damen, ...")
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("hinweise", "text", "freigabe")
    assert _hinweis(repo, application_id) == (
        VORSPANN + "Hinweise zum Text gegeben, den Text selbst überarbeitet und den Versand freigegeben."
    )


def test_kommentar_und_text_in_getrennten_ereignissen(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Irgendein Feedback der Bewerbung genuegt, auch wenn Kommentar und Text in verschiedenen
    Ereignissen (und zu verschiedenen Fassungen) stehen."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id, kommentar=None, text="Sehr geehrte Damen, ...")
    # Ein zweites Feedback nimmt die Zentrale erst an, wenn das erste beendet ist.
    offen = ueberarbeitung.offenes_feedback_lesen(repo, application_id)
    assert offen is not None
    with schreibtransaktion(repo):
        ueberarbeitung.abschliessen(
            repo, offen, ueberarbeitung.FEEDBACK_GESCHEITERT, akteur="zentrale"
        )
    _feedback(repo, application_id)
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("hinweise", "text", "freigabe")


@pytest.mark.parametrize("leer", ["", "   ", "\n\t "])
def test_leerer_text_zaehlt_nicht_als_text(
    repo: ZentraleRepository, tmp_path: Path, leer: str
) -> None:
    """Nach `strip` leer ist kein Text: Das Ereignis bleibt, was sein Kommentar sagt."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback_roh(
        repo,
        application_id,
        json.dumps({"fassung": 1, "kommentar": "Bitte kuerzer.", "text": leer, "von": "felix"}),
    )
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("hinweise", "freigabe")


def test_leerer_kommentar_ist_kein_hinweis(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Ein Ereignis nur mit Text ist kein `hinweise`, auch wenn der Kommentar als leere Zeichenkette
    statt als null dasteht."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback_roh(
        repo,
        application_id,
        json.dumps({"fassung": 1, "kommentar": "  ", "text": "Mein Brief.", "von": "felix"}),
    )
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("text", "freigabe")


def test_feedback_ohne_kommentar_und_ohne_text_zaehlt_im_zweifel_als_hinweis(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Das Pult schreibt so ein Ereignis nicht. Steht es doch da, ist es ein Ereignis von Felix, das
    sich nicht einordnen laesst: im Zweifel mehr Beitrag (wie bisher jedes `feedback.erfasst`)."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback_roh(repo, application_id, json.dumps({"fassung": 1, "kommentar": None, "text": None}))
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("hinweise", "freigabe")


def test_unlesbares_feedback_zaehlt_als_text(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Im Zweifel mehr Beitrag: Ist die Nutzlast nicht zu lesen, kann Felix auch den Text selbst
    geaendert haben."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback_roh(repo, application_id, "kein json")
    _pult_frei(repo, application_id, versand_an=None)

    assert "text" in _beitraege(repo, application_id)
    assert "den Text selbst überarbeitet" in _hinweis(repo, application_id)


def test_pult_freigabe_nennt_beides(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Felix gibt im Pult frei und bestaetigt dabei das Ziel der Karte (`versand_an`): Das ist
    beides, der Empfaenger und die Freigabe des Versands, und der Hinweis nennt beides."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _pult_frei(repo, application_id)

    assert _beitraege(repo, application_id) == ("empfaenger", "freigabe")
    assert _hinweis(repo, application_id) == (
        VORSPANN + "den Empfänger bestätigt und den Versand freigegeben."
    )


def test_freigabe_ohne_bestaetigung(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Freigabe per Mail-Link: Es gibt kein `versand.ziel_bestaetigt`, also nur die Freigabe."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _link_frei(repo, application_id)

    ereignisse = [e.event_type for e in repo.list_events(application_id)]
    assert EREIGNIS_BESTAETIGT not in ereignisse
    assert _beitraege(repo, application_id) == ("freigabe",)
    assert _hinweis(repo, application_id) == VORSPANN + "den Versand freigegeben."


def test_freigabe_im_pult_ohne_ziel_ist_eine_freigabe(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Die Pult-Freigabe ohne `versand_an` (wie bisher) bestaetigt kein Ziel."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id) == ("freigabe",)
    assert _hinweis(repo, application_id) == VORSPANN + "den Versand freigegeben."


def test_jeder_andere_freigebende_ist_eine_freigabe(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _pult_frei(repo, application_id, versand_an=None, actor="operator")

    assert _beitraege(repo, application_id) == ("freigabe",)


@pytest.mark.parametrize("von", ["operator", "sales-ui:felix"])
def test_ziel_vom_betreiber_oder_aus_dem_pult_ist_ein_beitrag(
    repo: ZentraleRepository, tmp_path: Path, von: str
) -> None:
    """Felix stellt das Ziel um (CLI oder Pult), die Autonomie gibt danach frei."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _ziel(repo, application_id, von=von)
    _autonom_frei(repo, application_id)

    assert _hinweis(repo, application_id) == VORSPANN + "den Empfänger bestätigt."


def test_bestaetigung_eines_anderen_akteurs_und_freigabe_stehen_beide(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Die Freigabe steht immer, wenn ein Akteur ausser `zentrale:autonom` die Unterlagen freigab,
    gleich wer das Ziel bestaetigte (die Bestaetigung ist ein eigener Beitrag, `empfaenger`)."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id,
        bewerbung.run_id,
        EREIGNIS_BESTAETIGT,
        "sales-ui:felix",
        {"fassung": 1, "kanal": "email", "an": ADRESSE},
    )
    _link_frei(repo, application_id)

    assert _beitraege(repo, application_id) == ("empfaenger", "freigabe")


def test_bestaetigung_einer_anderen_fassung_und_freigabe_stehen_beide(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Auch die Bestaetigung desselben Akteurs fuer eine andere Fassung ist ein Beitrag
    (`empfaenger`, er gilt fuer die ganze Bewerbung); die Freigabe seiner Fassung steht daneben."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id,
        bewerbung.run_id,
        EREIGNIS_BESTAETIGT,
        "user",
        {"fassung": 2, "kanal": "email", "an": ADRESSE},
    )
    _link_frei(repo, application_id)  # Akteur `user`, Fassung 1

    assert _beitraege(repo, application_id) == ("empfaenger", "freigabe")


def test_beitrag_zaehlt_auch_mit_unlesbarer_nutzlast(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Im Zweifel mehr Beitrag, nie weniger: Ein Ereignis von Felix zaehlt, auch wenn seine
    Nutzlast nicht zu lesen ist. Ein unlesbares Feedback kann Hinweise und seinen eigenen Text
    enthalten haben und zaehlt als beides."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        for art in ("fakten.antwort", FEEDBACK_ERFASST, EREIGNIS_BESTAETIGT):
            repo.connection.execute(
                "INSERT INTO events (application_id, run_id, event_type, actor,"
                " payload_json, created_at)"
                " VALUES (?, ?, ?, 'sales-ui:felix', 'kein json', '2026-10-30T08:00:00+00:00')",
                (application_id, bewerbung.run_id, art),
            )

    assert _beitraege(repo, application_id) == ("angaben", "hinweise", "text", "empfaenger")


# --- Mehrere Beitraege: Reihenfolge und Verbindung --------------------------------------------


def test_mehrere_beitraege_reihenfolge(repo: ZentraleRepository, tmp_path: Path) -> None:
    frage = ("Wie viele Jahre Python?",)
    zwei = hermes_fassung_anlegen(repo, tmp_path, fragen=frage)
    drei = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Beta GmbH",
        an="jobs@beta.de",
        impressum=("beta.de", "Beta GmbH, Hauptstr. 2"),
        fragen=frage,
    )

    # Zwei Beitraege: "a und b".
    _antwort(repo, zwei)
    _link_frei(repo, zwei)
    assert _hinweis(repo, zwei) == VORSPANN + "Angaben ergänzt und den Versand freigegeben."

    # Drei Beitraege: "a, b und c". Die Antwort kam nach dem Feedback, steht aber vorn: Die
    # Reihenfolge ist die der Tabelle, nicht die der Ereignisse.
    _feedback(repo, drei)
    _antwort(repo, drei)
    _pult_frei(repo, drei, versand_an=None)
    assert _beitraege(repo, drei) == ("angaben", "hinweise", "freigabe")
    assert _hinweis(repo, drei) == (
        VORSPANN + "Angaben ergänzt, Hinweise zum Text gegeben und den Versand freigegeben."
    )


def test_fuenf_teile_reihenfolge(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Alle fuenf Beitraege, in der Reihenfolge der Tabelle (nicht der Ereignisse)."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Wie viele Jahre Python?",))
    _antwort(repo, application_id)
    _feedback(repo, application_id, kommentar="Bitte kuerzer.", text="Sehr geehrte Damen, ...")
    _ziel(repo, application_id, von="operator")
    _link_frei(repo, application_id)

    assert _beitraege(repo, application_id) == (
        "angaben",
        "hinweise",
        "text",
        "empfaenger",
        "freigabe",
    )
    assert _hinweis(repo, application_id) == VORSPANN + (
        "Angaben ergänzt, Hinweise zum Text gegeben, den Text selbst überarbeitet, "
        "den Empfänger bestätigt und den Versand freigegeben."
    )


# --- Eine spaetere Fassung ---------------------------------------------------------------------


def _fassung_zwei_von_hermes(repo: ZentraleRepository, tmp_path: Path, application_id: str) -> None:
    """Felix hat zu Fassung 1 Feedback gegeben (in den Tests davor); Hermes reicht den Text fuer
    Fassung 2 ein, der Betreiber loest die Ueberarbeitung aus, die Werkstatt baut Fassung 2."""
    quittung = entwurf_einreichen(
        repo,
        application_id,
        TEXT_ZWEI,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
        actor=AKTEUR_HERMES,
    )
    assert quittung.angenommen, quittung
    freigaben.ueberarbeitung_ausloesen(repo, application_id)
    ergebnis = tick(werkstatt_runtime(repo, artefakte_wurzel(tmp_path), profil_pfad(tmp_path)))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None and bewerbung.artifact_version == 2


def test_beitrag_frueherer_fassung_zaehlt(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Felix gab zu Fassung 1 Feedback; Hermes schrieb Fassung 2, die autonom versendet wird. Der
    volle Satz waere falsch: Der Text beruht auf Felix' Hinweisen."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _feedback(repo, application_id)
    _fassung_zwei_von_hermes(repo, tmp_path, application_id)
    _pult_frei(repo, application_id, versand_an=None)

    assert _beitraege(repo, application_id, 2) == ("hinweise", "freigabe")
    assert _hinweis(repo, application_id, 2) == VORSPANN + "Hinweise zum Text gegeben und den Versand freigegeben."


def test_antwort_zu_fassung_eins_zaehlt_fuer_fassung_zwei(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Wie viele Jahre Python?",))
    _antwort(repo, application_id)
    _feedback(repo, application_id)
    _fassung_zwei_von_hermes(repo, tmp_path, application_id)
    _pult_frei(repo, application_id, versand_an=None)

    assert _hinweis(repo, application_id, 2) == (
        VORSPANN + "Angaben ergänzt, Hinweise zum Text gegeben und den Versand freigegeben."
    )


def test_freigabe_wird_je_fassung_gelesen(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Felix' Link-Freigabe gilt der Fassung, die er freigab: Fuer eine andere Fassung der
    Bewerbung ist sie kein Beitrag."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _link_frei(repo, application_id)

    assert _beitraege(repo, application_id, 1) == ("freigabe",)
    assert _beitraege(repo, application_id, 2) == ()


# --- Fail closed ------------------------------------------------------------------------------


def test_ohne_freigabe_und_ohne_beitrag_kein_hinweis(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Solange niemand die Unterlagen freigab, laesst sich nicht sagen, wer sie freigibt. Weder der
    volle Satz noch ein "ich habe nur ."."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    assert _beitraege(repo, application_id) == ()
    assert _hinweis(repo, application_id) == ""


def test_zwei_freigebende_sind_kein_voller_satz(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Nennen die Ereignisse zwei Akteure fuer dieselbe Freigabe, gilt keine Freigabe als
    autonom (`unterlagen_freigabe_akteur` liefert None): kein Hinweis, nie der volle Satz."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _autonom_frei(repo, application_id)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    (verbraucht,) = [
        e for e in repo.list_events(application_id) if e.event_type == "approval.consumed"
    ]
    repo.append_event(
        application_id, bewerbung.run_id, "approval.consumed", "operator", verbraucht.payload
    )

    assert freigaben.unterlagen_freigabe_akteur(repo, application_id, bewerbung.run_id, 1) is None
    assert _hinweis(repo, application_id) == ""


def test_hinweis_aendert_keinen_zustand(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _link_frei(repo, application_id)
    vorher = len(repo.list_events(application_id))

    _hinweis(repo, application_id)

    assert len(repo.list_events(application_id)) == vorher
    assert repo.connection.in_transaction is False
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE


# --- In der Mail --------------------------------------------------------------------------------


def test_mail_traegt_den_hinweis_der_fassung(
    repo: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ende zu Ende: autonom freigegeben, vom Mail-Weg versendet. Im Text steht der volle Satz
    nach dem Namen und vor den Angaben zur Stelle."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    dienst = DienstAttrappe()
    runtime = autonom_runtime(repo, tmp_path, monkeypatch, dienst=dienst)
    _autonom_frei(repo, application_id)
    assert tick(runtime).code == "awaiting_send_approval"
    offen = _offen(repo, application_id, "send")
    freigaben.autonom_versand_freigeben(
        repo,
        application_id,
        artifact_version=offen.artifact_version,
        binding_sha256=offen.binding_sha256,
        approval_id=offen.approval_id,
    )

    assert tick(runtime).code == "completed"

    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    vor_den_angaben, trenner, _angaben = auftrag.text.partition("\n--\nAngaben zur Stelle\n")
    assert trenner
    assert vor_den_angaben.endswith(
        "Mit freundlichen Grüßen\nErika Muster\n\n" + hinweis.VOLL + "\n"
    )
    assert "{hinweis}" not in auftrag.text


def test_mail_nach_pult_freigabe_traegt_den_beitrag(
    repo: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Felix gibt im Pult frei und bestaetigt das Ziel, die Runtime versendet nach seiner
    Versand-Freigabe: Die Bindung aus dem Tick nach der Unterlagen-Freigabe passt zum Text beim
    Versand (der Hinweis bleibt zwischen den beiden stabil), und der Text nennt den Beitrag."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    dienst = DienstAttrappe()
    runtime = autonom_runtime(repo, tmp_path, monkeypatch, dienst=dienst)
    _pult_frei(repo, application_id)
    assert tick(runtime).code == "awaiting_send_approval"
    offen = _offen(repo, application_id, "send")
    freigaben.versand_freigeben_ohne_token(
        repo,
        application_id,
        artifact_version=offen.artifact_version,
        binding_sha256=offen.binding_sha256,
        actor="sales-ui:felix",
        approval_id=offen.approval_id,
    )

    assert tick(runtime).code == "completed"

    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    erwartet = (
        "\n\n"
        + VORSPANN
        + "den Empfänger bestätigt und den Versand freigegeben.\n\n--\nAngaben zur Stelle\n"
    )
    assert erwartet in auftrag.text
    assert hinweis.VOLL not in auftrag.text


def test_hinweis_stabil_zwischen_bindung_und_versand(
    repo: ZentraleRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Der Hinweis aendert sich zwischen dem Tick nach der Unterlagen-Freigabe (er baut die Bindung
    mit dem Fingerabdruck) und dem Tick nach der Versand-Freigabe nicht: Felix' Pult-Freigabe nennt
    schon beim ersten Mal beides ("den Empfaenger bestaetigt und den Versand freigegeben"). Sonst
    stuende dort ein anderer Text als beim Versand, die Bindung waere veraltet, und die Mail ginge
    nie hinaus."""
    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.versand")
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    dienst = DienstAttrappe()
    runtime = autonom_runtime(repo, tmp_path, monkeypatch, dienst=dienst)
    _pult_frei(repo, application_id)
    assert tick(runtime).code == "awaiting_send_approval"
    vor_dem_tick = _hinweis(repo, application_id)
    offen = _offen(repo, application_id, "send")
    freigaben.versand_freigeben_ohne_token(
        repo,
        application_id,
        artifact_version=offen.artifact_version,
        binding_sha256=offen.binding_sha256,
        actor="sales-ui:felix",
        approval_id=offen.approval_id,
    )
    assert _hinweis(repo, application_id) == vor_dem_tick

    assert tick(runtime).code == "completed"

    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    assert "den Empfänger bestätigt und den Versand freigegeben" in auftrag.text
    assert _hinweis(repo, application_id) == vor_dem_tick
    assert vor_dem_tick in auftrag.text
    assert not [m.getMessage() for m in caplog.records if "bindung_veraltet" in m.getMessage()]


def test_bindung_folgt_den_ereignissen(
    repo: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dieselbe Fassung, dieselbe Adresse: Gibt Felix nach der Bindung noch einen Beitrag dazu
    (hier setzt er das Ziel per CLI auf dieselbe Adresse), aendert sich der Hinweis, und die
    Bindung ist veraltet. So geht die Mail mit dem vollen Satz nie hinaus, wenn Felix etwas getan
    hat."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    autonom_runtime(repo, tmp_path, monkeypatch)  # legt Vorlagen und Lebenslauf-Vorlage an
    verarbeitung = versand.verarbeitungsbindung(repo, application_id, 1)
    assert verarbeitung is not None
    quellen = versand.VersandQuellen(
        artifact_root=artefakte_wurzel(tmp_path),
        profil_pfad=profil_pfad(tmp_path),
        mailtext_vorlage=tmp_path / "vorlagen" / "versand_mail.txt",
        lebenslauf_vorlage=tmp_path / "vorlagen" / "lebenslauf_de.docx",
    )

    def bauen() -> versand.Versandauftrag:
        return versand.versandauftrag_bauen(
            repo, application_id, 1, quellen, processing_binding=verarbeitung, mit_anhaengen=False
        )

    _autonom_frei(repo, application_id)
    voll = bauen()
    assert hinweis.VOLL in voll.text

    _ziel(repo, application_id, von="operator")
    beigetragen = bauen()

    assert beigetragen.an == voll.an
    assert hinweis.VOLL not in beigetragen.text
    assert VORSPANN + "den Empfänger bestätigt." in beigetragen.text
    assert beigetragen.fingerabdruck != voll.fingerabdruck
