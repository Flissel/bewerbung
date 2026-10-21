"""C1 (finale Fix-Runde M3): aus `blockiert` und unzustellbaren Wartezustaenden
fuehrt ein Betreiber-Eingriff heraus — archivieren, und eine nie versendete
Bewerbung wieder nach `neu` holen. M4 Teil 1, Task 4: Ueberarbeiten einer
wartenden Bewerbung ohne Archivieren und Reaktivieren."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ERFUNDEN,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    kandidat,
    neue_bewerbung,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_runtime,
)
from bewerbung import cli, fakten
from bewerbung.anschreiben import AnschreibenFehler
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale.aufnahme import nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalError, approval_token_matches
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


# --- Ueberarbeiten ohne Archivieren (M4 Teil 1, Task 4) ------------------------------


@pytest.fixture
def bis_freigabe(
    tmp_path: Path,
) -> Iterator[tuple[ZentraleRepository, ControlRuntime, str, TickResult]]:
    """Fassung 1 wartet auf die Unterlagenfreigabe; Freigeben, Ueberarbeiten und
    Ablehnen sind lebendig. Dazu eine Runtime fuer den naechsten Tick."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(
            repository, tmp_path / "applications", profil
        )
        runtime = werkstatt_runtime(repository, tmp_path / "applications", profil)
        yield repository, runtime, application_id, ergebnis
    finally:
        repository.connection.close()


def _ueberarbeiten(repository: ZentraleRepository, application_id: str, text: str):
    from bewerbung.zentrale.bedienung import ueberarbeiten

    return ueberarbeiten(
        repository,
        application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )


def _stand(repository: ZentraleRepository, application_id: str) -> tuple[str, int]:
    bewerbung = repository.get_application(application_id)
    return bewerbung.status.value, bewerbung.artifact_version


def _letztes(repository: ZentraleRepository, application_id: str, event_type: str) -> dict:
    zeile = repository.connection.execute(
        "SELECT * FROM events WHERE application_id = ? AND event_type = ? "
        "ORDER BY event_id DESC LIMIT 1",
        (application_id, event_type),
    ).fetchone()
    assert zeile is not None, event_type
    return dict(zeile)


def _offene_kommandos(repository: ZentraleRepository, application_id: str) -> int:
    return repository.connection.execute(
        "SELECT COUNT(*) FROM commands WHERE application_id = ? AND consumed_at IS NULL",
        (application_id,),
    ).fetchone()[0]


def test_ueberarbeiten_baut_die_naechste_fassung(bis_freigabe) -> None:
    repository, runtime, application_id, ergebnis = bis_freigabe
    alt = umschlag(ergebnis, "approve")
    ablehnen = umschlag(ergebnis, "reject")

    ueberarbeitung = _ueberarbeiten(repository, application_id, TEXT_ZWEI)

    assert ueberarbeitung.angenommen and ueberarbeitung.command_id
    assert ueberarbeitung.grund == "angenommen" and ueberarbeitung.quittung.angenommen
    assert not approval_token_matches(repository, alt.approval_id, alt.token)
    assert not approval_token_matches(repository, ablehnen.approval_id, ablehnen.token)
    widerrufen = repository.connection.execute(
        "SELECT revocation_reason FROM approvals WHERE approval_id IN (?, ?)",
        (alt.approval_id, ablehnen.approval_id),
    ).fetchall()
    assert [z["revocation_reason"] for z in widerrufen] == ["ueberarbeitung"] * 2
    assert _offene_kommandos(repository, application_id) == 1

    bericht = tick(runtime)  # documents.revise

    assert bericht.code == "awaiting_documents_approval", bericht
    assert _stand(repository, application_id) == ("wartet_auf_unterlagenfreigabe", 2)
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht["actor"] == "operator"
    assert json.loads(verbraucht["payload_json"])["command_id"] == ueberarbeitung.command_id
    eingereicht = _letztes(repository, application_id, "entwurf.eingereicht")
    assert json.loads(eingereicht["payload_json"])["anschreiben"] == TEXT_ZWEI
    assert eingereicht["actor"] == "operator"


def test_abgelehnter_entwurf_aendert_nichts(bis_freigabe) -> None:
    repository, _runtime, application_id, ergebnis = bis_freigabe

    ueberarbeitung = _ueberarbeiten(repository, application_id, TEXT_ERFUNDEN)

    assert not ueberarbeitung.angenommen and ueberarbeitung.command_id is None
    assert ueberarbeitung.grund == "pruefung_nicht_bestanden"
    assert "unbelegt (zahl): 400" in "\n".join(ueberarbeitung.quittung.meldungen)
    assert _stand(repository, application_id) == ("wartet_auf_unterlagenfreigabe", 1)
    assert _offene_kommandos(repository, application_id) == 0
    for decision in ("approve", "revise", "reject"):
        lebendig = umschlag(ergebnis, decision)
        assert approval_token_matches(repository, lebendig.approval_id, lebendig.token)


def _eingereichte_entwuerfe(repository: ZentraleRepository, application_id: str) -> int:
    return repository.connection.execute(
        "SELECT COUNT(*) FROM events WHERE application_id = ? AND event_type = ?",
        (application_id, "entwurf.eingereicht"),
    ).fetchone()[0]


def _anschreiben_der_fassung(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> str:
    """Der Brieftext, aus dem die Werkstatt die Fassung gebaut hat (Manifest)."""
    pfad, _sha = repository.document_artifact(application_id, "processing-result", fassung)
    return json.loads(Path(pfad).read_text(encoding="utf-8"))["draft"]["cover_letter"]


def test_zweimal_hintereinander_legt_kein_zweites_kommando_an(bis_freigabe) -> None:
    """Review Focus 1: Der zweite Aufruf vor dem Tick wird vor der Annahme
    abgewiesen. Sein Entwurf wird nicht gespeichert, Fassung 2 entsteht aus dem
    ersten."""
    repository, runtime, application_id, _ergebnis = bis_freigabe
    assert _ueberarbeiten(repository, application_id, TEXT_ZWEI).angenommen
    entwuerfe = _eingereichte_entwuerfe(repository, application_id)

    with pytest.raises(ApprovalError, match="Eine Überarbeitung dieser Fassung ist bereits eingereiht"):
        _ueberarbeiten(repository, application_id, TEXT_ZWEI + " Noch ein Satz.")

    assert _eingereichte_entwuerfe(repository, application_id) == entwuerfe
    assert _offene_kommandos(repository, application_id) == 1
    assert repository.connection.in_transaction is False
    assert tick(runtime).code == "awaiting_documents_approval"
    assert _stand(repository, application_id) == ("wartet_auf_unterlagenfreigabe", 2)
    brief = _anschreiben_der_fassung(repository, application_id, 2)
    assert TEXT_ZWEI.strip() in brief and "Noch ein Satz." not in brief


@pytest.mark.parametrize("entscheidung", ["approve", "reject"])
def test_nach_klick_auf_freigeben_oder_ablehnen_wird_nichts_eingereicht(
    bis_freigabe, entscheidung: str
) -> None:
    """Der Nutzer hat in der Mail schon entschieden, das Kommando wartet auf den
    Tick: Ueberarbeiten speichert keinen Entwurf und reiht nichts ein."""
    from bewerbung.zentrale.freigaben import approval_binding_by_id, consume_approval

    repository, _runtime, application_id, ergebnis = bis_freigabe
    geklickt = umschlag(ergebnis, entscheidung)
    consume_approval(
        repository,
        geklickt.approval_id,
        geklickt.token,
        approval_binding_by_id(repository, geklickt.approval_id),
        entscheidung,
    )
    entwuerfe = _eingereichte_entwuerfe(repository, application_id)

    with pytest.raises(ApprovalError, match="Über diese Fassung ist schon entschieden"):
        _ueberarbeiten(repository, application_id, TEXT_ZWEI)

    assert _eingereichte_entwuerfe(repository, application_id) == entwuerfe
    assert _offene_kommandos(repository, application_id) == 1
    ueberarbeiten_umschlag = umschlag(ergebnis, "revise")
    assert approval_token_matches(
        repository, ueberarbeiten_umschlag.approval_id, ueberarbeiten_umschlag.token
    )


def test_klick_zwischen_vorpruefung_und_verbrauch_reiht_nichts_ein(
    bis_freigabe, monkeypatch
) -> None:
    """Der Wettlauf hinter der Vorpruefung: Der Nutzer klickt Freigeben, nachdem
    die Vorpruefung durch ist. Die Pruefung in der Transaktion faengt das ab."""
    from bewerbung.zentrale import bedienung
    from bewerbung.zentrale.freigaben import approval_binding_by_id, consume_approval

    repository, _runtime, application_id, ergebnis = bis_freigabe
    geklickt = umschlag(ergebnis, "approve")

    def vorpruefung_und_dann_klick(repository_, application_id_):
        consume_approval(
            repository,
            geklickt.approval_id,
            geklickt.token,
            approval_binding_by_id(repository, geklickt.approval_id),
            "approve",
        )

    monkeypatch.setattr(bedienung, "ueberarbeitung_pruefen", vorpruefung_und_dann_klick)
    entwuerfe = _eingereichte_entwuerfe(repository, application_id)

    with pytest.raises(
        bedienung.UeberarbeitungNichtAusgeloest, match="Über diese Fassung ist schon entschieden"
    ):
        _ueberarbeiten(repository, application_id, TEXT_ZWEI)

    assert _eingereichte_entwuerfe(repository, application_id) == entwuerfe + 1
    assert [k.command_type for k in repository.list_pending_commands()] == ["documents.approve"]
    ueberarbeiten_umschlag = umschlag(ergebnis, "revise")
    assert approval_token_matches(
        repository, ueberarbeiten_umschlag.approval_id, ueberarbeiten_umschlag.token
    )
    assert repository.connection.in_transaction is False


def test_archivierte_bewerbung_verweist_auf_reaktivieren(bis_freigabe) -> None:
    from bewerbung.zentrale.bedienung import BedienungsFehler, archivieren

    repository, _runtime, application_id, _ergebnis = bis_freigabe
    archivieren(repository, application_id, "Stelle passt nicht")
    vorher = len(repository.list_events(application_id))

    with pytest.raises(BedienungsFehler, match="reaktivieren"):
        _ueberarbeiten(repository, application_id, TEXT_ZWEI)

    assert len(repository.list_events(application_id)) == vorher
    assert _stand(repository, application_id) == ("archiviert", 1)


_AUSWEGE = {
    "neu": "In 'neu' genügt entwurf-einreichen.",
    "verarbeitung_laeuft": "warten, bis die laufende Verarbeitung fertig ist",
    "portal_wird_ausgefuellt": "warten, bis die laufende Verarbeitung fertig ist",
    "absenden_laeuft": "warten, bis die laufende Verarbeitung fertig ist",
    "versendet": "Nicht möglich, die Bewerbung ist versendet",
    "versand_unklar": "Nicht möglich, die Bewerbung ist versendet",
    "archiviert": "bewerbung-reaktivieren",
    "blockiert": "bewerbung-archivieren",
    "wartet_auf_absendefreigabe": "bewerbung-archivieren",
}


def test_jeder_andere_zustand_hat_einen_ausweg() -> None:
    assert set(_AUSWEGE) == {
        status.value for status in ApplicationStatus
    } - {"wartet_auf_unterlagenfreigabe"}


@pytest.mark.parametrize("status", sorted(_AUSWEGE))
def test_anderer_zustand_nennt_den_passenden_ausweg(tmp_path: Path, status: str) -> None:
    from bewerbung.zentrale.bedienung import BedienungsFehler

    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    try:
        application_id = neue_bewerbung(repository)
        repository.connection.execute(
            "UPDATE applications SET status = ? WHERE application_id = ?",
            (status, application_id),
        )
        repository.connection.commit()
        vorher = len(repository.list_events(application_id))

        with pytest.raises(BedienungsFehler) as fehler:
            _ueberarbeiten(repository, application_id, TEXT_ZWEI)

        meldung = str(fehler.value)
        assert f"im Zustand '{status}'" in meldung
        assert _AUSWEGE[status] in meldung
        if status not in {"archiviert", "blockiert", "wartet_auf_absendefreigabe"}:
            assert "archivieren" not in meldung and "reaktivieren" not in meldung
        assert len(repository.list_events(application_id)) == vorher
        assert _offene_kommandos(repository, application_id) == 0
    finally:
        repository.connection.close()


def _cli_freigabe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path, Path]:
    """Datenbank mit Fassung 1 in der Unterlagenfreigabe, ein brief.json und die
    Test-Werte fuer das Profil (wie `_cli_bewerbung` in test_zentrale_entwuerfe.py)."""
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    try:
        application_id, _ergebnis = bis_zur_unterlagenfreigabe(
            repository, tmp_path / "applications", profil_anlegen(tmp_path / "profil")
        )
    finally:
        repository.connection.close()
    monkeypatch.setattr(fakten, "korpus", lambda _verzeichnis: set(KORPUS))
    monkeypatch.setattr(fakten, "zahl_kontexte", lambda _verzeichnis: set(ZAHL_KONTEXTE))
    monkeypatch.setattr(fakten, "verbotene_formulierungen", lambda _verzeichnis: VERBOTEN)
    brief = tmp_path / "brief.json"
    brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8")
    return application_id, datenbank, brief


def _cli_ueberarbeiten(
    tmp_path: Path, application_id: str, datenbank: Path, brief: Path, text: str
) -> int:
    anschreiben = tmp_path / "anschreiben.txt"
    anschreiben.write_text(text, encoding="utf-8")
    return cli.main(
        [
            "entwurf-ueberarbeiten",
            application_id,
            str(anschreiben),
            "--brief",
            str(brief),
            "--database",
            str(datenbank),
            "--profil-verzeichnis",
            str(tmp_path / "profil"),
        ]
    )


def test_kommando_entwurf_ueberarbeiten(tmp_path: Path, monkeypatch, capsys) -> None:
    application_id, datenbank, brief = _cli_freigabe(tmp_path, monkeypatch)

    abgewiesen = _cli_ueberarbeiten(tmp_path, application_id, datenbank, brief, TEXT_ERFUNDEN)
    abgewiesen_ausgabe = capsys.readouterr()
    angenommen = _cli_ueberarbeiten(tmp_path, application_id, datenbank, brief, TEXT_ZWEI)
    angenommen_ausgabe = capsys.readouterr()
    zweiter = _cli_ueberarbeiten(tmp_path, application_id, datenbank, brief, TEXT_ZWEI + " Ja.")
    zweiter_ausgabe = capsys.readouterr()

    assert (abgewiesen, angenommen, zweiter) == (1, 0, 2)
    assert "Entwurf abgewiesen (pruefung_nicht_bestanden)" in abgewiesen_ausgabe.err
    assert abgewiesen_ausgabe.err.count("unbelegt (zahl): 400") == 1
    assert abgewiesen_ausgabe.out == ""
    assert "angenommen, Fassung 2 wird gebaut (Kommando " in angenommen_ausgabe.out
    repository = ZentraleRepository.open(datenbank)
    try:
        (kommando,) = repository.list_pending_commands()
    finally:
        repository.connection.close()
    assert kommando.command_type == "documents.revise"
    assert f"(Kommando {kommando.command_id})" in angenommen_ausgabe.out
    assert "Eine Überarbeitung dieser Fassung ist bereits eingereiht" in zweiter_ausgabe.err
    assert "Der Entwurf wurde nicht gespeichert" in zweiter_ausgabe.err
    assert "angenommen und gespeichert" not in zweiter_ausgabe.err
    assert zweiter_ausgabe.out == ""


def test_kommando_entwurf_ueberarbeiten_bedienfehler_enden_mit_exit_2(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    application_id, datenbank, brief = _cli_freigabe(tmp_path, monkeypatch)
    assert cli.main(
        ["bewerbung-archivieren", application_id, "--grund", "x", "--database", str(datenbank)]
    ) == 0
    capsys.readouterr()

    archiviert = _cli_ueberarbeiten(tmp_path, application_id, datenbank, brief, TEXT_ZWEI)
    archiviert_fehler = capsys.readouterr().err
    unbekannt = _cli_ueberarbeiten(tmp_path, "bw-gibtsnicht", datenbank, brief, TEXT_ZWEI)
    unbekannt_fehler = capsys.readouterr().err
    ohne_datenbank = _cli_ueberarbeiten(
        tmp_path, application_id, tmp_path / "fehlt.sqlite3", brief, TEXT_ZWEI
    )
    ohne_datenbank_fehler = capsys.readouterr().err

    assert (archiviert, unbekannt, ohne_datenbank) == (2, 2, 2)
    assert "reaktivieren" in archiviert_fehler
    assert "Bewerbung unbekannt: bw-gibtsnicht" in unbekannt_fehler
    assert "Datenbank nicht gefunden" in ohne_datenbank_fehler
    assert not (tmp_path / "fehlt.sqlite3").exists()
