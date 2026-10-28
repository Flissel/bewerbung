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
from bewerbung.processing.publish import PublishConflict
from bewerbung.render import RenderError
from bewerbung.zentrale import entwuerfe, werkstatt
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ArtifactPublicationPreconditionError,
    ControlPreconditionError,
    ZentraleRepository,
)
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


# --- Fix-Runde 1: keine PDF-Zeile ohne Ergebnis, atomarer PDF-Bau -----------------


def _eingereicht(tmp_path: Path) -> tuple[ZentraleRepository, Path, str]:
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
    return repository, profil, application_id


def _freigaben(repository: ZentraleRepository, application_id: str) -> int:
    return repository.connection.execute(
        "SELECT COUNT(*) FROM approvals WHERE application_id = ?", (application_id,)
    ).fetchone()[0]


def _pdf_dateien(wurzel: Path) -> list[Path]:
    return sorted(pfad for pfad in wurzel.rglob("*") if pfad.is_file() and ".pdf" in pfad.name)


def _wirft(fehler: BaseException):
    def werfen(*_werte: object, **_benannt: object) -> None:
        raise fehler

    return werfen


@pytest.mark.parametrize(
    "fehler",
    [
        PublishConflict("anders gebunden"),
        ArtifactPublicationPreconditionError("Zustand weg"),
        RuntimeError("Lease verloren"),
    ],
    ids=["publish_conflict", "precondition", "anderer_fehler"],
)
def test_gescheiterte_veroeffentlichung_nimmt_die_pdf_bindung_zurueck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fehler: BaseException
) -> None:
    """I1: Das PDF ist gebunden, die Veroeffentlichung scheitert — keine
    `anschreiben-pdf`-Zeile ohne Verarbeitungsergebnis, keine Datei."""
    repository, profil, application_id = _eingereicht(tmp_path)
    monkeypatch.setattr(werkstatt, "publish_processing_result", _wirft(fehler))

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _artefakte(repository, application_id) == {}
    assert _freigaben(repository, application_id) == 0
    assert _pdf_dateien(tmp_path / "applications") == []


@pytest.mark.parametrize(
    "fehler",
    [
        ArtifactPublicationConflictError("document artifact is already bound to different bytes"),
        ArtifactPublicationPreconditionError("artifact publication precondition failed"),
    ],
    ids=["conflict", "precondition"],
)
def test_gescheiterte_pdf_bindung_blockiert_ohne_zeilen_und_datei(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fehler: BaseException
) -> None:
    repository, profil, application_id = _eingereicht(tmp_path)
    monkeypatch.setattr(repository, "record_document_artifact", _wirft(fehler))

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _artefakte(repository, application_id) == {}
    assert _freigaben(repository, application_id) == 0
    assert _pdf_dateien(tmp_path / "applications") == []


def test_pdf_entsteht_unter_anderem_pfad_und_ein_abbruch_hinterlaesst_nichts(
    tmp_path: Path,
) -> None:
    """Der Bauer schreibt nie direkt auf das gebundene Anschreiben.pdf: ein halb
    geschriebenes PDF darf nach einem Abbruch nicht als Unterlage liegen bleiben."""
    repository, profil, application_id = _eingereicht(tmp_path)
    ziele: list[Path] = []

    def halb_geschrieben(_text, _brief, _absender, ausgabe):
        ziele.append(Path(ausgabe))
        Path(ausgabe).write_bytes(b"%PDF-1.7 halb")
        raise RenderError("LibreOffice abgebrochen")

    ergebnis = tick(
        werkstatt_runtime(repository, tmp_path / "applications", profil, pdf_bauen=halb_geschrieben)
    )

    assert ergebnis.code == "blocked"
    assert ziele and ziele[0].name == "Anschreiben.pdf"
    assert ziele[0].parent.name != "v001"  # eigener Bauordner, nicht der Versionsordner
    assert _pdf_dateien(tmp_path / "applications") == []
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    assert _manifest(artefakte)["validation"]["status"] == "blockiert"


def test_gebundenes_pdf_liegt_als_anschreiben_pdf_im_versionsordner(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")

    application_id, _ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )

    artefakte = _artefakte(repository, application_id)
    pdf_pfad, pdf_hash = artefakte[("anschreiben-pdf", 1)]
    pdf = Path(pdf_pfad)
    assert (pdf.name, pdf.parent.name) == ("Anschreiben.pdf", "v001")
    assert pdf.parent == Path(artefakte[("processing-result", 1)][0]).parent
    assert sha256(pdf.read_bytes()).hexdigest() == pdf_hash
    # Kein Bauordner und keine Teildatei bleibt zurueck.
    assert sorted(p.name for p in pdf.parent.iterdir()) == ["Anschreiben.pdf", "processing.json"]


def test_unlesbares_profil_beim_rendern_endet_veroeffentlicht_in_blockiert(
    tmp_path: Path,
) -> None:
    """profil.load(profile_path) in _rendern: ProfileError ist ein Befund."""
    repository, profil, application_id = _eingereicht(tmp_path)
    profil.write_text("kontakt: [\n", encoding="utf-8")

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert any(
        zeile.startswith("rendern_fehlgeschlagen: ProfileError:")
        for zeile in manifest["review"]["issues"]
    )


def test_mkdir_fehler_im_versionsordner_endet_veroeffentlicht_in_blockiert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Der erste mkdir des Versionsordners (Werkstatt) scheitert, der zweite
    (Veroeffentlichung) gelingt: der Fehler wird ein Befund, kein Absturz."""
    repository, profil, application_id = _eingereicht(tmp_path)
    echtes_mkdir = Path.mkdir
    gescheitert: list[Path] = []

    def mkdir_einmal_voll(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == "v001" and not gescheitert:
            gescheitert.append(self)
            raise OSError(28, "No space left on device")
        echtes_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir_einmal_voll)

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert gescheitert
    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert any(
        zeile.startswith("rendern_fehlgeschlagen: OSError:")
        for zeile in manifest["review"]["issues"]
    )


def test_versionsordner_ausserhalb_der_wurzel_bindet_kein_pdf(tmp_path: Path) -> None:
    """Ein Symlink in einer Pfadkomponente darf das PDF nicht aus output_root
    hinaus verlegen."""
    repository, profil, application_id = _eingereicht(tmp_path)
    wurzel = tmp_path / "applications"
    draussen = tmp_path / "draussen"
    wurzel.mkdir()
    draussen.mkdir()
    try:
        (wurzel / application_id).symlink_to(draussen, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks sind hier nicht erlaubt")

    ergebnis = tick(werkstatt_runtime(repository, wurzel, profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _artefakte(repository, application_id) == {}
    assert _pdf_dateien(draussen) == []


# --- C1 (finale Fix-Runde): jeder Werkstatt-Block nennt seinen Grund -------------


def _blockgruende(repository: ZentraleRepository, application_id: str) -> list:
    return [
        (e.actor, e.payload)
        for e in repository.list_events(application_id)
        if e.event_type == "werkstatt.blockiert"
    ]


def _keine_inhalte(repository: ZentraleRepository, application_id: str) -> None:
    for _akteur, nutzlast in _blockgruende(repository, application_id):
        text = json.dumps(nutzlast, ensure_ascii=False)
        for inhalt in ("Agenten", BRIEF.betreff, BRIEF.anrede, "Kuerzen", "anders gebunden"):
            assert inhalt not in text, inhalt


def _zwei_seiten(_text, _brief, _absender, ausgabe):
    raise AnschreibenFehler(f"{Path(ausgabe).name}: 2 Seiten. Kuerzen.")


@pytest.mark.parametrize(
    ("optionen", "code"),
    [
        ({"pdf_bauen": _zwei_seiten}, "anschreiben_nicht_gebaut"),
        ({"pdf_bauen": _render_fehler}, "rendern_fehlgeschlagen"),
        ({"korpus": _profil_kaputt}, "profil_nicht_lesbar"),
        ({"verboten": ("leidenschaftlich", "Agenten")}, "pflichtpruefung_nicht_bestanden"),
    ],
)
def test_veroeffentlichter_block_vermerkt_einen_festen_grund(
    tmp_path: Path, optionen: dict, code: str
) -> None:
    """Bruch: eine blockierte Bewerbung zeigt im Ereignisprotokoll nur
    `status.changed`; warum, steht nur im Manifest."""
    repository, profil, application_id = _eingereicht(tmp_path)

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil, **optionen))

    assert ergebnis.code == "blocked"
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {"code": code, "artifact_version": 1})
    ]
    _keine_inhalte(repository, application_id)


def test_block_ohne_entwurf_vermerkt_entwurf_fehlt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    repository.enqueue_processing_start(application_id, actor="test")

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert ergebnis.code == "blocked"
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {"code": "entwurf_fehlt", "artifact_version": 1})
    ]


@pytest.mark.parametrize(
    ("fehler", "erwartet"),
    [
        (PublishConflict("anders gebunden"), {"code": "publication_conflict"}),
        (
            ArtifactPublicationPreconditionError("Zustand weg"),
            {"code": "processing_precondition_failed"},
        ),
        (RuntimeError("anders gebunden"), {"code": "unerwarteter_fehler", "art": "RuntimeError"}),
    ],
    ids=["publish_conflict", "precondition", "anderer_fehler"],
)
def test_unveroeffentlichter_block_vermerkt_seinen_grund_ohne_inhalt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fehler: BaseException, erwartet: dict
) -> None:
    repository, profil, application_id = _eingereicht(tmp_path)
    monkeypatch.setattr(werkstatt, "publish_processing_result", _wirft(fehler))

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert ergebnis.code == "blocked"
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {**erwartet, "artifact_version": 1})
    ]
    _keine_inhalte(repository, application_id)


def test_vorbedingung_ohne_permit_vermerkt_den_grund(tmp_path: Path) -> None:
    import asyncio

    from bewerbung.zentrale.werkstatt import eingabe_anbieter

    repository, profil, application_id = _eingereicht(tmp_path)
    bewerbung = repository.get_application(application_id)
    anfrage, _pfad = eingabe_anbieter(repository, profil)(application_id, bewerbung.run_id, 1)
    port = werkstatt_runtime(repository, tmp_path / "applications", profil)._processing_service

    ergebnis = asyncio.run(port.process(anfrage, profil, publication_permit=None))

    assert ergebnis.status == "blockiert"
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {"code": "processing_precondition_failed", "artifact_version": 1})
    ]


def test_bereite_verarbeitung_vermerkt_keinen_block(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")

    application_id, _ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )

    assert _blockgruende(repository, application_id) == []


@pytest.mark.parametrize(
    ("fehler", "erwartet"),
    [
        (
            ArtifactPublicationConflictError("anders gebunden"),
            {"code": "publication_conflict"},
        ),
        (
            ArtifactPublicationPreconditionError("Zustand weg"),
            {"code": "processing_precondition_failed"},
        ),
        (ControlPreconditionError("Lease weg"), {"code": "processing_precondition_failed"}),
    ],
    ids=["conflict", "artifact_precondition", "control_precondition"],
)
def test_gescheiterte_pdf_bindung_vermerkt_ihren_grund(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fehler: BaseException, erwartet: dict
) -> None:
    """Re-Review: Ausnahmen in _rendern (Bindung des PDFs) liefen ohne
    `werkstatt.blockiert` in den Block der Runtime."""
    repository, profil, application_id = _eingereicht(tmp_path)
    monkeypatch.setattr(repository, "record_document_artifact", _wirft(fehler))

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {**erwartet, "artifact_version": 1})
    ]
    _keine_inhalte(repository, application_id)
    assert _pdf_dateien(tmp_path / "applications") == []


def test_unsicherer_versionsordner_vermerkt_den_grund(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, profil, application_id = _eingereicht(tmp_path)
    monkeypatch.setattr(
        werkstatt.WerkstattVerarbeitung,
        "_versionsordner",
        _wirft(ValueError("Anschreiben-Pfad muss unter output_root bleiben")),
    )

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert ergebnis.code == "blocked"
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {"code": "rendern_fehlgeschlagen", "art": "ValueError", "artifact_version": 1})
    ]
    _keine_inhalte(repository, application_id)


# --- H2 Task 2: Fakten der einen Bewerbung zaehlen auch in der Werkstatt ---------------

# "2026" steht weder im Testkorpus noch im Testprofil: die Annahme kennt es nur
# ueber den Zusatzkorpus, die Werkstatt nur ueber `zusatzfakten`.
TEXT_EINTRITT = TEXT_GUT + "\n\nIch kann ab dem 01.12.2026 beginnen."
EINTRITT_FAKT = "Frühester Eintritt 01.12.2026"


def _zusatz_kaputt(_application_id: str) -> tuple[str, ...]:
    raise profil_modul.ProfileError("standardwerte.yaml: gehaltswunsch_brutto_jahr kaputt")


def _mit_fakt_eingereicht(tmp_path: Path) -> tuple[ZentraleRepository, Path, str]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_EINTRITT,
        BRIEF,
        korpus={*KORPUS, "2026"},
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    return repository, profil, application_id


def test_werkstatt_blockiert_den_fakt_ohne_zusatzfakten(tmp_path: Path) -> None:
    repository, profil, application_id = _mit_fakt_eingereicht(tmp_path)

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    manifest = _manifest(_artefakte(repository, application_id))
    assert "unbelegt (jahr): 2026" in manifest["review"]["issues"]


def test_werkstatt_akzeptiert_fakt_der_bewerbung(tmp_path: Path) -> None:
    repository, profil, application_id = _mit_fakt_eingereicht(tmp_path)
    gefragt: list[str] = []

    def zusatzfakten(gesuchte: str) -> tuple[str, ...]:
        gefragt.append(gesuchte)
        return (EINTRITT_FAKT,)

    ergebnis = tick(
        werkstatt_runtime(
            repository, tmp_path / "applications", profil, zusatzfakten=zusatzfakten
        )
    )

    assert ergebnis.code == "awaiting_documents_approval"
    assert {e.decision for e in ergebnis.approvals} == {"approve", "revise", "reject"}
    assert gefragt == [application_id]  # genau diese Bewerbung, einmal je Verarbeitung
    assert (
        repository.get_application(application_id).status
        is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    )
    manifest = _manifest(_artefakte(repository, application_id))
    assert manifest["validation"]["status"] == "pruefbereit"
    assert "01.12.2026" in manifest["draft"]["cover_letter"]
    assert _blockgruende(repository, application_id) == []


def test_werkstatt_nimmt_zahl_kontexte_aus_den_zusatzfakten(tmp_path: Path) -> None:
    """Der Fakt belegt die Zahl mit ihrem Folgewort, nicht die Zahl allein."""
    repository, profil, application_id = _eingereicht(tmp_path)
    ohne_kontext = {"zahl_kontexte": frozenset()}

    blockiert = tick(
        werkstatt_runtime(
            repository,
            tmp_path / "applications",
            profil,
            zusatzfakten=lambda _a: ("12 Jahre im Einsatz",),
            **ohne_kontext,
        )
    )
    assert blockiert.code == "blocked"
    assert (
        "unbelegt (zahl): 12 Agenten – im Profil nur mit anderem Wort"
        in _manifest(_artefakte(repository, application_id))["review"]["issues"]
    )

    zweite = tmp_path / "zweite"
    zweite.mkdir()
    repository, profil, application_id = _eingereicht(zweite)
    belegt = tick(
        werkstatt_runtime(
            repository,
            zweite / "applications",
            profil,
            zusatzfakten=lambda _a: ("12 Agenten im Einsatz",),
            **ohne_kontext,
        )
    )
    assert belegt.code == "awaiting_documents_approval"


def test_unlesbare_zusatzfakten_blockieren_wie_ein_unlesbares_profil(tmp_path: Path) -> None:
    repository, profil, application_id = _eingereicht(tmp_path)

    ergebnis = tick(
        werkstatt_runtime(
            repository, tmp_path / "applications", profil, zusatzfakten=_zusatz_kaputt
        )
    )

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert _blockgruende(repository, application_id) == [
        ("werkstatt", {"code": "profil_nicht_lesbar", "artifact_version": 1})
    ]
    issues = _manifest(_artefakte(repository, application_id))["review"]["issues"]
    assert any(zeile.startswith("profil_nicht_lesbar: ProfileError:") for zeile in issues)
