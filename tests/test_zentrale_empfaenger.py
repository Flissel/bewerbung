"""A2 Task 1: die Empfaenger-Regel des autonomen Versands - wann eine Bewerbung ohne Felix'
Blick an ihre Adresse gehen darf. Alle Firmen, Domains und Adressen sind erfunden."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from bot_hilfen import ANZEIGE, neue_bewerbung
from bewerbung.zentrale import antworten
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.empfaenger import Empfaengerurteil, empfaenger_pruefen
from bewerbung.zentrale.modelle import NewApplication
from bewerbung.zentrale.versandziel import versandziel_setzen

FIRMA = "Acme GmbH"


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _impressum(repo: ZentraleRepository, application_id: str, domain: str, text: str) -> None:
    """Das Ereignis eines erfolgreich geholten Impressums, wie `impressum_holen` es schreibt."""
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id, bewerbung.run_id, antworten._IMPRESSUM_EREIGNIS, "hermes",
        {"domain": domain, "url": f"https://{domain}/impressum", "text": text},
    )


def _bewerbung(
    repo: ZentraleRepository,
    ziel: str,
    *,
    anzeige_nennt: str | None = None,
    impressum: bool = True,
) -> str:
    """Eine E-Mail-Bewerbung der Firma "Acme GmbH" mit dem Ziel `ziel` (im Pult gesetzt). Die
    Anzeige nennt `anzeige_nennt`, sonst `ziel`. Mit `impressum` hat `acme.de` ein Impressum, das
    die Firma nennt."""
    adresse = anzeige_nennt or ziel
    application_id = neue_bewerbung(
        repo, firma=FIRMA, anzeigentext=f"{ANZEIGE} Bewerbungen bitte an {adresse}."
    )
    versandziel_setzen(repo, application_id, kanal="email", an=ziel, quelle="pult", von="felix")
    if impressum:
        _impressum(repo, application_id, "acme.de", "Impressum\nAcme GmbH\nMusterstr. 1\n80331 Muenchen")
    return application_id


def test_empfaenger_ok_subdomain(repo: ZentraleRepository) -> None:
    application_id = _bewerbung(repo, "jobs@karriere.acme.de")

    urteil = empfaenger_pruefen(repo, application_id)

    assert urteil == Empfaengerurteil("ok", "jobs@karriere.acme.de")
    assert urteil.ok is True


def test_empfaenger_ok_domain_selbst_und_kleinschreibung(repo: ZentraleRepository) -> None:
    """Die Adresse kommt klein zurueck, auch wenn Anzeige und Eingabe gross schreiben."""
    application_id = _bewerbung(repo, "Jobs@ACME.de")

    assert empfaenger_pruefen(repo, application_id) == Empfaengerurteil("ok", "jobs@acme.de")


def test_empfaenger_doppelgaenger_domain(repo: ZentraleRepository) -> None:
    application_id = _bewerbung(repo, "jobs@acme-karriere.de")

    urteil = empfaenger_pruefen(repo, application_id)

    assert urteil == Empfaengerurteil("domain_unbelegt", "jobs@acme-karriere.de")
    assert urteil.ok is False


def test_empfaenger_suffix_ohne_punkt(repo: ZentraleRepository) -> None:
    """"evilacme.de" endet auf "acme.de", ist aber keine Subdomain davon."""
    application_id = _bewerbung(repo, "jobs@evilacme.de")

    assert empfaenger_pruefen(repo, application_id).grund == "domain_unbelegt"


def test_empfaenger_freemail(repo: ZentraleRepository) -> None:
    application_id = _bewerbung(repo, "acme.jobs@gmail.com")

    urteil = empfaenger_pruefen(repo, application_id)

    assert urteil == Empfaengerurteil("freemail", "acme.jobs@gmail.com")
    assert urteil.ok is False


def test_empfaenger_nicht_in_anzeige(repo: ZentraleRepository) -> None:
    """Felix stellt das Ziel im Pult um auf eine Adresse, die die Anzeige nicht nennt."""
    application_id = _bewerbung(repo, "bewerbung@acme.de", anzeige_nennt="jobs@acme.de")

    urteil = empfaenger_pruefen(repo, application_id)

    assert urteil == Empfaengerurteil("nicht_in_anzeige", "bewerbung@acme.de")
    assert urteil.ok is False


def test_empfaenger_nur_ein_stueck_einer_laengeren_adresse_steht_nicht_in_der_anzeige(
    repo: ZentraleRepository,
) -> None:
    application_id = _bewerbung(repo, "jobs@acme.de", anzeige_nennt="jobs@acme.de.evil.example")

    assert empfaenger_pruefen(repo, application_id).grund == "nicht_in_anzeige"


def test_empfaenger_portal_und_ohne_adresse(repo: ZentraleRepository) -> None:
    # Portal aus der Aufnahme, ohne Ziel-Ereignis.
    portal = neue_bewerbung(repo, kanal="portal", url="https://jobs.example.test/stelle/2")
    # Im Pult auf Portal umgestellt.
    umgestellt = _bewerbung(repo, "jobs@acme.de")
    versandziel_setzen(repo, umgestellt, kanal="portal", an=None, quelle="pult", von="felix")
    # E-Mail ohne Adresse: eine vor H4 angelegte Bewerbung.
    repo.create_application(NewApplication("alt-1", "alt-job-1", FIRMA, "Rolle", "email", "lauf"))

    assert empfaenger_pruefen(repo, portal) == Empfaengerurteil("kein_email_weg", None)
    assert empfaenger_pruefen(repo, umgestellt) == Empfaengerurteil("kein_email_weg", None)
    ohne = empfaenger_pruefen(repo, "alt-1")
    assert ohne == Empfaengerurteil("keine_adresse", None)
    assert ohne.ok is False


def test_empfaenger_ohne_impressum(repo: ZentraleRepository) -> None:
    application_id = _bewerbung(repo, "jobs@acme.de", impressum=False)

    assert empfaenger_pruefen(repo, application_id) == Empfaengerurteil("domain_unbelegt", "jobs@acme.de")


def test_empfaenger_impressum_ohne_den_firmennamen_belegt_nichts(repo: ZentraleRepository) -> None:
    application_id = _bewerbung(repo, "jobs@acme.de", impressum=False)
    _impressum(repo, application_id, "acme.de", "Impressum\nAcmesoft Logistik GmbH\nHafenstr. 3")

    assert empfaenger_pruefen(repo, application_id).grund == "domain_unbelegt"


def test_empfaenger_unbekannte_bewerbung(repo: ZentraleRepository) -> None:
    with pytest.raises(KeyError):
        empfaenger_pruefen(repo, "bw-gibt-es-nicht")


def test_empfaenger_aktuelles_ziel_gilt(repo: ZentraleRepository) -> None:
    """Stellt Felix das Ziel um, gilt die neue Adresse - und die Regel prueft sie neu."""
    application_id = _bewerbung(repo, "jobs@acme.de", anzeige_nennt="jobs@acme.de und hr@acme-karriere.de")
    assert empfaenger_pruefen(repo, application_id) == Empfaengerurteil("ok", "jobs@acme.de")

    versandziel_setzen(
        repo, application_id, kanal="email", an="hr@acme-karriere.de", quelle="pult", von="felix"
    )

    assert empfaenger_pruefen(repo, application_id) == Empfaengerurteil(
        "domain_unbelegt", "hr@acme-karriere.de"
    )


def test_empfaenger_reihenfolge_der_pruefungen(repo: ZentraleRepository) -> None:
    """Steht die Adresse nicht in der Anzeige, sagt das Urteil das - vor Freemail und Domain."""
    application_id = _bewerbung(repo, "acme.jobs@gmail.com", anzeige_nennt="jobs@acme.de")

    assert empfaenger_pruefen(repo, application_id).grund == "nicht_in_anzeige"


def test_empfaenger_liest_nur_in_laufender_transaktion(repo: ZentraleRepository) -> None:
    """Die Regel darf unter einer offenen Schreibsperre laufen, ohne sie zu beenden oder zu
    schreiben."""
    application_id = _bewerbung(repo, "jobs@acme.de")
    verbindung = repo.connection
    vorher = verbindung.total_changes

    verbindung.execute("BEGIN IMMEDIATE")
    try:
        urteil = empfaenger_pruefen(repo, application_id)
        assert verbindung.in_transaction
    finally:
        verbindung.rollback()

    assert urteil.grund == "ok"
    assert verbindung.total_changes == vorher
