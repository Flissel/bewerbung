"""C1 (finale Fix-Runde M3): aus `blockiert` und unzustellbaren Wartezustaenden
fuehrt ein Betreiber-Eingriff heraus — archivieren, und eine nie versendete
Bewerbung wieder nach `neu` holen."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    kandidat,
    neue_bewerbung,
    profil_anlegen,
    tick,
    werkstatt_runtime,
)
from bewerbung import cli
from bewerbung.anschreiben import AnschreibenFehler
from bewerbung.zentrale.aufnahme import nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def _zwei_seiten(_text, _brief, _absender, ausgabe):
    raise AnschreibenFehler(
        f"{Path(ausgabe).name}: 2 Seiten — der Brief muss auf eine Seite passen. Kuerzen."
    )


def _einreichen(repository: ZentraleRepository, application_id: str, text: str = TEXT_GUT):
    quittung = entwurf_einreichen(
        repository,
        application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    return quittung


def _blockiert(tmp_path: Path) -> tuple[Path, str]:
    """Seitenueberlauf ("Kuerzen.") — der Fall aus dem Review."""
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id = neue_bewerbung(repository)
        _einreichen(repository, application_id)
        ergebnis = tick(
            werkstatt_runtime(repository, tmp_path / "applications", profil, pdf_bauen=_zwei_seiten)
        )
        assert ergebnis.code == "blocked"
        assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    finally:
        repository.connection.close()
    return datenbank, application_id


def _status(datenbank: Path, application_id: str) -> ApplicationStatus:
    repository = ZentraleRepository.open(datenbank)
    try:
        return repository.get_application(application_id).status
    finally:
        repository.connection.close()


def _ereignisse(datenbank: Path, application_id: str):
    repository = ZentraleRepository.open(datenbank)
    try:
        return repository.list_events(application_id)
    finally:
        repository.connection.close()


def test_blockierte_bewerbung_wird_archiviert_und_sperrt_die_firma_nicht_mehr(
    tmp_path: Path, capsys
) -> None:
    datenbank, application_id = _blockiert(tmp_path)
    repository = ZentraleRepository.open(datenbank)
    try:
        # Die blockierte Bewerbung sperrt die Firma fuer eine andere Stelle.
        gesperrt = nimm_auf(repository, kandidat(url="https://jobs.example.test/stelle/2"))
        assert gesperrt.grund == "sperrfrist"
    finally:
        repository.connection.close()

    code = cli.main(
        [
            "bewerbung-archivieren",
            application_id,
            "--grund",
            "Seitenueberlauf, Stelle passt nicht",
            "--database",
            str(datenbank),
        ]
    )

    assert code == 0
    assert "archiviert" in capsys.readouterr().out
    assert _status(datenbank, application_id) is ApplicationStatus.ARCHIVIERT
    letztes = _ereignisse(datenbank, application_id)[-1]
    assert letztes.event_type == "status.changed"
    assert letztes.actor == "operator"
    assert letztes.payload == {
        "from": "blockiert",
        "to": "archiviert",
        "reason": "Seitenueberlauf, Stelle passt nicht",
    }
    repository = ZentraleRepository.open(datenbank)
    try:
        frei = nimm_auf(repository, kandidat(url="https://jobs.example.test/stelle/2"))
        assert frei.grund == "angelegt"
    finally:
        repository.connection.close()


def test_wartende_bewerbung_wird_archiviert_und_ihre_freigaben_widerrufen(
    tmp_path: Path, capsys
) -> None:
    """Bruch: `unterlage_fehlt` laesst die Bewerbung in ihrem Wartezustand
    stehen; nach dem Archivieren wirkte ein alter Freigabe-Link weiter."""
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(
            repository, tmp_path / "applications", profil
        )
    finally:
        repository.connection.close()
    tokens = [umschlag.token for umschlag in ergebnis.approvals]

    code = cli.main(
        [
            "bewerbung-archivieren",
            application_id,
            "--grund",
            "Unterlage fehlt",
            "--database",
            str(datenbank),
        ]
    )

    assert code == 0
    assert _status(datenbank, application_id) is ApplicationStatus.ARCHIVIERT
    repository = ZentraleRepository.open(datenbank)
    try:
        zeilen = repository.connection.execute(
            "SELECT revoked_at, revocation_reason, consumed_at FROM approvals "
            "WHERE application_id = ?",
            (application_id,),
        ).fetchall()
    finally:
        repository.connection.close()
    assert len(zeilen) == 3
    assert all(z["revoked_at"] and z["revocation_reason"] == "archiviert" for z in zeilen)
    assert all(z["consumed_at"] is None for z in zeilen)
    ereignisse = _ereignisse(datenbank, application_id)
    assert [e.event_type for e in ereignisse[-4:]] == [
        "approval.revoked",
        "approval.revoked",
        "approval.revoked",
        "status.changed",
    ]
    ausgabe = capsys.readouterr()
    for token in tokens:
        assert token not in str([e.payload for e in ereignisse])
        assert token not in ausgabe.out + ausgabe.err


@pytest.mark.parametrize("status", ["neu", "archiviert", "versendet"])
def test_archivieren_verweigert_andere_zustaende_ohne_aenderung(
    tmp_path: Path, capsys, status: str
) -> None:
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    try:
        if status == "versendet":
            repository.import_legacy_application(
                NewApplication("app-alt", "job-alt", "Alt GmbH", "Rolle", "email", "run-alt"),
                ApplicationStatus.VERSENDET,
                sent_on="2026-09-01",
            )
            application_id = "app-alt"
        else:
            application_id = neue_bewerbung(repository)
            if status == "archiviert":
                repository.transition_status(
                    application_id,
                    ApplicationStatus.NEU,
                    ApplicationStatus.ARCHIVIERT,
                    "test",
                    "verworfen",
                )
        vorher = len(repository.list_events(application_id))
    finally:
        repository.connection.close()

    code = cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "weg", "--database", str(datenbank)]
    )

    assert code == 1
    fehler = capsys.readouterr().err
    assert f"im Zustand '{status}'" in fehler
    assert "archivieren lässt sich nur" in fehler
    assert _status(datenbank, application_id).value == status
    assert len(_ereignisse(datenbank, application_id)) == vorher


def test_archivieren_ohne_grund_oder_unbekannte_bewerbung_endet_mit_exit_1(
    tmp_path: Path, capsys
) -> None:
    datenbank, application_id = _blockiert(tmp_path)

    leer = cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "   ", "--database", str(datenbank)]
    )
    unbekannt = cli.main(
        ["bewerbung-archivieren", "bw-gibtsnicht", "--grund", "x", "--database", str(datenbank)]
    )
    ohne_datenbank = cli.main(
        [
            "bewerbung-archivieren",
            application_id,
            "--grund",
            "x",
            "--database",
            str(tmp_path / "fehlt.sqlite3"),
        ]
    )

    assert (leer, unbekannt, ohne_datenbank) == (1, 1, 1)
    fehler = capsys.readouterr().err
    assert "Grund fehlt" in fehler
    assert "Bewerbung unbekannt: bw-gibtsnicht" in fehler
    assert "Datenbank nicht gefunden" in fehler
    assert not (tmp_path / "fehlt.sqlite3").exists()
    assert _status(datenbank, application_id) is ApplicationStatus.BLOCKIERT
    with pytest.raises(SystemExit):
        cli.main(["bewerbung-archivieren", application_id, "--database", str(datenbank)])


def test_reaktivierte_bewerbung_nimmt_einen_neuen_entwurf_an_und_wird_verarbeitet(
    tmp_path: Path, capsys
) -> None:
    """Der Ausweg aus C1: blockiert -> archiviert -> neu -> neuer Entwurf ->
    Verarbeitung der naechsten Fassung bis zur Unterlagenfreigabe."""
    datenbank, application_id = _blockiert(tmp_path)
    assert cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "Kuerzen", "--database", str(datenbank)]
    ) == 0

    code = cli.main(["bewerbung-reaktivieren", application_id, "--database", str(datenbank)])

    assert code == 0
    assert "'neu'" in capsys.readouterr().out
    letztes = _ereignisse(datenbank, application_id)[-1]
    assert (letztes.event_type, letztes.actor) == ("status.changed", "operator")
    assert letztes.payload == {"from": "archiviert", "to": "neu", "reason": "reaktiviert"}
    repository = ZentraleRepository.open(datenbank)
    try:
        assert repository.get_application(application_id).artifact_version == 1
        quittung = _einreichen(repository, application_id, TEXT_ZWEI)
        assert quittung.verarbeitung_eingereiht

        ergebnis = tick(
            werkstatt_runtime(repository, tmp_path / "applications", tmp_path / "profil" / "master.yaml")
        )

        assert ergebnis.code == "awaiting_documents_approval", ergebnis
        bewerbung = repository.get_application(application_id)
        assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
        assert bewerbung.artifact_version == 2
        assert {e.artifact_version for e in ergebnis.approvals} == {2}
        assert repository.document_artifact(application_id, "anschreiben-pdf", 2) is not None
    finally:
        repository.connection.close()


def test_reaktivieren_verweigert_nicht_archivierte_und_versendete_bewerbungen(
    tmp_path: Path, capsys
) -> None:
    datenbank, application_id = _blockiert(tmp_path)

    blockiert = cli.main(["bewerbung-reaktivieren", application_id, "--database", str(datenbank)])

    assert blockiert == 1
    assert "nur eine archivierte" in capsys.readouterr().err
    assert _status(datenbank, application_id) is ApplicationStatus.BLOCKIERT

    assert cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "x", "--database", str(datenbank)]
    ) == 0
    repository = ZentraleRepository.open(datenbank)
    try:
        # Statusverlauf mit Versand (in M3 nicht erreichbar, der Versand ist
        # gesperrt): die Bewerbung bleibt archiviert.
        repository.append_event(
            application_id,
            repository.get_application(application_id).run_id,
            "status.changed",
            "control-plane",
            {"from": "absenden_laeuft", "to": "versand_unklar", "reason": "send_unclear"},
        )
    finally:
        repository.connection.close()

    versendet = cli.main(["bewerbung-reaktivieren", application_id, "--database", str(datenbank)])

    assert versendet == 1
    assert "schon versendet" in capsys.readouterr().err
    assert _status(datenbank, application_id) is ApplicationStatus.ARCHIVIERT


def test_reaktivieren_verweigert_bei_laufender_sperrfrist_einer_anderen_bewerbung(
    tmp_path: Path, capsys
) -> None:
    datenbank, application_id = _blockiert(tmp_path)
    assert cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "x", "--database", str(datenbank)]
    ) == 0
    repository = ZentraleRepository.open(datenbank)
    try:
        # Nach dem Archivieren entsteht eine andere Bewerbung derselben Firma.
        andere = nimm_auf(repository, kandidat(url="https://jobs.example.test/stelle/2"))
        assert andere.grund == "angelegt"
    finally:
        repository.connection.close()

    code = cli.main(["bewerbung-reaktivieren", application_id, "--database", str(datenbank)])

    assert code == 1
    assert "Sperrfrist von 180 Tagen" in capsys.readouterr().err
    assert _status(datenbank, application_id) is ApplicationStatus.ARCHIVIERT


def test_eigene_bewerbung_zaehlt_nicht_zur_sperrfrist_eine_alte_andere_schon(
    tmp_path: Path,
) -> None:
    from bewerbung.zentrale.bedienung import BedienungsFehler, reaktivieren

    datenbank, application_id = _blockiert(tmp_path)
    assert cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "x", "--database", str(datenbank)]
    ) == 0
    repository = ZentraleRepository.open(datenbank)
    try:
        andere = nimm_auf(repository, kandidat(url="https://jobs.example.test/stelle/3"))
        assert andere.application_id is not None
        angelegt = datetime.fromisoformat(
            repository.get_application(andere.application_id).created_at
        ).date()
        with pytest.raises(BedienungsFehler):
            reaktivieren(repository, application_id, heute=angelegt + timedelta(days=179))
        assert reaktivieren(
            repository, application_id, heute=angelegt + timedelta(days=180)
        ).status is ApplicationStatus.NEU
    finally:
        repository.connection.close()


def test_reaktivieren_ohne_datum_nimmt_heute(tmp_path: Path) -> None:
    from bewerbung.zentrale.bedienung import reaktivieren

    datenbank, application_id = _blockiert(tmp_path)
    repository = ZentraleRepository.open(datenbank)
    try:
        repository.transition_status(
            application_id,
            ApplicationStatus.BLOCKIERT,
            ApplicationStatus.ARCHIVIERT,
            "test",
            "x",
        )
        assert reaktivieren(repository, application_id).status is ApplicationStatus.NEU
    finally:
        repository.connection.close()
