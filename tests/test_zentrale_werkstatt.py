from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
    tick,
    werkstatt_runtime,
)
from bewerbung import profil as profil_modul
from bewerbung.anschreiben import AnschreibenFehler
from bewerbung.render import RenderError
from bewerbung.zentrale import entwuerfe, werkstatt
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.modelle import ApplicationStatus


def _artefakte(repository: ZentraleRepository, application_id: str) -> dict:
    return {
        (zeile["kind"], zeile["version"]): (zeile["path"], zeile["sha256"])
        for zeile in repository.connection.execute(
            "SELECT kind, version, path, sha256 FROM artifacts WHERE application_id = ?",
            (application_id,),
        )
    }


def _manifest(artefakte: dict) -> dict:
    return json.loads(Path(artefakte[("processing-result", 1)][0]).read_text(encoding="utf-8"))


def test_bestandener_entwurf_wird_gerendert_veroeffentlicht_und_zur_freigabe_gestellt(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")

    application_id, ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )

    assert {e.decision for e in ergebnis.approvals} == {"approve", "revise", "reject"}
    assert all(e.token for e in ergebnis.approvals)
    bewerbung = repository.get_application(application_id)
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    artefakte = _artefakte(repository, application_id)
    pdf_pfad, pdf_hash = artefakte[("anschreiben-pdf", 1)]
    assert sha256(Path(pdf_pfad).read_bytes()).hexdigest() == pdf_hash
    assert ("approval-binding", 1) in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "pruefbereit"
    assert BRIEF.betreff in manifest["draft"]["cover_letter"]
    assert "12 Agenten" in manifest["draft"]["cover_letter"]
    assert manifest["review"]["issues"] == ["Bitte sichten: Alltag, Augenmaß, Gespräch"]


def test_pflichtpruefung_in_der_werkstatt_blockiert_ohne_freigabe(tmp_path: Path) -> None:
    """Bruch: die Werkstatt prueft nur bei der Einreichung — eine seither
    verbotene Formulierung gelangt in eine Freigabe-Anfrage."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    text = TEXT_GUT + "\n\nIch arbeite leidenschaftlich gern."
    assert entwurf_einreichen(
        repository,
        application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=(),
    ).angenommen

    ergebnis = tick(
        werkstatt_runtime(repository, tmp_path / "applications", profil, verboten=("leidenschaftlich",))
    )

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert manifest["review"]["verdict"] == "blocked"
    assert "verbotene Formulierung: leidenschaftlich" in manifest["review"]["issues"]
    assert repository.connection.execute(
        "SELECT COUNT(*) FROM approvals WHERE application_id = ?", (application_id,)
    ).fetchone()[0] == 0


def test_ohne_entwurf_wird_nichts_gerendert_und_nichts_freigegeben(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    repository.enqueue_processing_start(application_id, actor="test")

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert ergebnis.code == "blocked"
    assert _artefakte(repository, application_id) == {}


def test_mehrseitiges_anschreiben_blockiert_ohne_pdf_artefakt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen

    def zwei_seiten(_text, _brief, _absender, ausgabe):
        raise AnschreibenFehler(
            f"{Path(ausgabe).name}: 2 Seiten — der Brief muss auf eine Seite passen. Kuerzen."
        )

    ergebnis = tick(
        werkstatt_runtime(repository, tmp_path / "applications", profil, pdf_bauen=zwei_seiten)
    )

    assert ergebnis.code == "blocked"
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    assert any(
        zeile.startswith("anschreiben_nicht_gebaut:") and "2 Seiten" in zeile
        for zeile in _manifest(artefakte)["review"]["issues"]
    )


# --- Ruling 1: dieselbe Pruefung wie bei der Annahme ------------------------------


def test_werkstatt_teilt_die_wortgrenze_der_annahme() -> None:
    assert werkstatt.MAX_WOERTER is entwuerfe.MAX_WOERTER


@pytest.mark.parametrize(
    ("optionen", "zeile"),
    [
        # "12" steht im Korpus, aber das Profil belegt "12 Agenten" nicht mehr:
        # ohne zahl_kontexte (None) bliebe das unbemerkt.
        (
            {"zahl_kontexte": frozenset()},
            "unbelegt (zahl): 12 Agenten – im Profil nur mit anderem Wort",
        ),
        # Die Empfaengeradresse steht im Brief: verbotene Formulierungen dort
        # blockieren wie bei der Annahme.
        ({"verboten": ("Musterstraße",)}, "verbotene Formulierung: Musterstraße"),
    ],
)
def test_werkstatt_prueft_zahl_kontexte_und_adressblock_wie_die_annahme(
    tmp_path: Path, optionen: dict, zeile: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil, **optionen))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert zeile in manifest["review"]["issues"]


# --- Ruling 4: jeder Fehler endet in einem veroeffentlichten `blockiert` -----------


def _render_fehler(_text, _brief, _absender, _ausgabe):
    raise RenderError("LibreOffice lieferte kein PDF")


def _platte_voll(_text, _brief, _absender, _ausgabe):
    raise OSError(28, "No space left on device")


def _profil_kaputt(_verzeichnis: Path) -> set[str]:
    raise profil_modul.ProfileError("master.yaml: kontakt fehlt")


@pytest.mark.parametrize(
    ("optionen", "praefix"),
    [
        ({"pdf_bauen": _render_fehler}, "rendern_fehlgeschlagen: RenderError:"),
        ({"pdf_bauen": _platte_voll}, "rendern_fehlgeschlagen: OSError:"),
        ({"korpus": _profil_kaputt}, "profil_nicht_lesbar: ProfileError:"),
    ],
)
def test_render_und_profilfehler_enden_veroeffentlicht_in_blockiert(
    tmp_path: Path, optionen: dict, praefix: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil, **optionen))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert any(zeile.startswith(praefix) for zeile in manifest["review"]["issues"])
