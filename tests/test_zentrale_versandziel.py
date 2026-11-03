"""H4 Task 1: das Versandziel je Bewerbung (Kanal und Empfaenger), ereignisbasiert.

Alle Adressen und Personendaten sind erfunden; das echte profil/ kommt nicht vor.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bot_hilfen import ANZEIGE, kandidat, neue_bewerbung, profil_anlegen
from bewerbung import cli
from bewerbung.zentrale.aufnahme import nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import NewApplication
from bewerbung.zentrale.versandziel import (
    FREEMAIL_DOMAINS,
    Versandziel,
    adresse_pruefen,
    anzeigentext_lesen,
    freemail_warnung,
    steht_in_anzeige,
    versandziel_lesen,
    versandziel_setzen,
    vorschlag_aus_anzeige,
)

EIGENE = "erika@example.org"  # kontakt.email aus bot_hilfen.PROFIL_YAML
ANZEIGE_MIT_ADRESSE = ANZEIGE + " Bewerbungen bitte an bewerbung@firma.example."
ZIEL_EREIGNIS = "versand.ziel_gesetzt"


@pytest.fixture
def repo(tmp_path: Path):
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _ziel_ereignisse(repository: ZentraleRepository, application_id: str):
    return [e for e in repository.list_events(application_id) if e.event_type == ZIEL_EREIGNIS]


# --- lesen / setzen ----------------------------------------------------------------


def test_ohne_ereignis_gilt_der_aufnahme_kanal(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo, kanal="portal")

    assert versandziel_lesen(repo, app) == Versandziel("portal", None, "aufnahme", None)


def test_ohne_ereignis_bleibt_ein_email_kanal_ohne_empfaenger(repo: ZentraleRepository) -> None:
    # Eine Bewerbung ohne Ziel-Ereignis (etwa vor H4 angelegt): der Kanal gilt,
    # einen Empfaenger gibt es nicht.
    repo.create_application(NewApplication("alt-1", "alt-job-1", "Firma", "Rolle", "email", "lauf"))

    assert versandziel_lesen(repo, "alt-1") == Versandziel("email", None, "aufnahme", None)


def test_setzen_und_lesen_nimmt_das_juengste(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)
    versandziel_setzen(repo, app, kanal="email", an="Jobs@Firma.DE", quelle="cli", von="felix")
    versandziel_setzen(repo, app, kanal="email", an="hr@firma.de", quelle="pult", von="felix")

    assert versandziel_lesen(repo, app).an == "hr@firma.de"


def test_setzen_speichert_klein_und_schreibt_das_ereignis(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)
    ereignisse_vorher = len(_ziel_ereignisse(repo, app))

    gesetzt = versandziel_setzen(
        repo, app, kanal="email", an="Jobs@Firma.DE", quelle="cli", von="felix"
    )

    neu = _ziel_ereignisse(repo, app)[ereignisse_vorher:]
    assert len(neu) == 1
    assert (neu[0].actor, neu[0].payload) == (
        "felix",
        {"kanal": "email", "an": "jobs@firma.de", "quelle": "cli"},
    )
    assert gesetzt == Versandziel("email", "jobs@firma.de", "cli", neu[0].created_at)
    assert versandziel_lesen(repo, app) == gesetzt


def test_auf_portal_umstellen_loescht_die_adresse(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)
    versandziel_setzen(repo, app, kanal="email", an="hr@firma.de", quelle="pult", von="felix")

    versandziel_setzen(repo, app, kanal="portal", an=None, quelle="pult", von="felix")

    ziel = versandziel_lesen(repo, app)
    assert (ziel.kanal, ziel.an, ziel.quelle) == ("portal", None, "pult")


@pytest.mark.parametrize(
    "an",
    [
        "",
        "kein-at",
        "a@b",
        "x@y.de, z@y.de",
        "Name <x@y.de>",
        "x@bü.de",
        "x@y.de\nBcc: z@y.de",
        "x@y.de\n",
        " x@y.de",
        "ü@y.de",
        "x@y.d",
    ],
    ids=repr,
)
def test_ungueltige_adresse_valueerror(repo: ZentraleRepository, an: str) -> None:
    app = neue_bewerbung(repo)
    vorher = versandziel_lesen(repo, app)

    with pytest.raises(ValueError):
        adresse_pruefen(an)
    with pytest.raises(ValueError):
        versandziel_setzen(repo, app, kanal="email", an=an, quelle="cli", von="felix")

    assert versandziel_lesen(repo, app) == vorher  # nichts geschrieben


def test_adresse_pruefen_normalisiert_auf_kleinschreibung() -> None:
    assert adresse_pruefen("Vor.Name+Jobs@Firma-X.Example.DE") == "vor.name+jobs@firma-x.example.de"


def test_email_ohne_adresse_valueerror(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)

    with pytest.raises(ValueError):
        versandziel_setzen(repo, app, kanal="email", an=None, quelle="cli", von="felix")


def test_portal_mit_adresse_valueerror(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)
    vorher = versandziel_lesen(repo, app)

    with pytest.raises(ValueError):
        versandziel_setzen(repo, app, kanal="portal", an="hr@firma.de", quelle="cli", von="felix")

    assert versandziel_lesen(repo, app) == vorher


def test_unbekannter_kanal_valueerror(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo)

    with pytest.raises(ValueError):
        versandziel_setzen(repo, app, kanal="fax", an=None, quelle="cli", von="felix")


def test_unbekannte_bewerbung_keyerror(repo: ZentraleRepository) -> None:
    with pytest.raises(KeyError):
        versandziel_lesen(repo, "gibt-es-nicht")
    with pytest.raises(KeyError):
        versandziel_setzen(
            repo, "gibt-es-nicht", kanal="portal", an=None, quelle="cli", von="felix"
        )
    with pytest.raises(KeyError):
        vorschlag_aus_anzeige(repo, "gibt-es-nicht", EIGENE)


# --- Freemail ----------------------------------------------------------------------


def test_freemail_warnung() -> None:
    assert freemail_warnung("max@gmx.de") == "Freemail-Adresse – passt sie zur Firma?"
    assert freemail_warnung("jobs@firma.de") is None
    assert freemail_warnung(None) is None


def test_freemail_domains_sind_die_der_warnung() -> None:
    """Die Warteliste (`antworten`) nutzt dieselbe Menge: Was die Warnung ausloest, ist
    keine Firmen-Domain."""
    assert FREEMAIL_DOMAINS == {
        "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "web.de",
        "t-online.de", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
        "gmx.at", "gmx.ch", "gmx.com", "outlook.de", "hotmail.de", "live.de",
        "live.com", "yahoo.de", "aol.com", "aol.de", "freenet.de", "posteo.de",
        "mail.de", "arcor.de", "online.de", "me.com", "proton.me",
        "protonmail.com", "mailbox.org",
    }  # fmt: skip
    assert all(freemail_warnung(f"max@{domain}") for domain in FREEMAIL_DOMAINS)


@pytest.mark.parametrize(
    "domain",
    [
        "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "web.de",
        "t-online.de", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
        "gmx.at", "gmx.ch", "gmx.com", "outlook.de", "hotmail.de", "live.de",
        "live.com", "yahoo.de", "aol.com", "aol.de", "freenet.de", "posteo.de",
        "mail.de", "arcor.de", "online.de", "me.com", "proton.me",
        "protonmail.com", "mailbox.org",
    ],
)  # fmt: skip
def test_freemail_warnung_fuer_alle_domains(domain: str) -> None:
    assert freemail_warnung(f"max@{domain}") is not None
    assert freemail_warnung(f"Max@{domain.upper()}") is not None  # Gross-/Kleinschreibung egal
    assert freemail_warnung(f"max@mail.{domain}") is None  # nur die Domain selbst


# --- Vorschlag aus der Anzeige -----------------------------------------------------


def test_vorschlag_nimmt_bewerbungsadresse_nicht_eigene(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(
        repo,
        anzeigentext=(
            "Kontakt zur Bewerbung: erika@example.org (Felix' eigene Adresse), "
            "Rueckfragen und Bewerbung an Bewerbung@Firma.DE. " + ANZEIGE
        ),
    )

    assert vorschlag_aus_anzeige(repo, app, EIGENE) == "bewerbung@firma.de"


def test_vorschlag_ohne_brauchbare_adresse_ist_none(repo: ZentraleRepository) -> None:
    ohne = neue_bewerbung(repo)
    nur_eigene = neue_bewerbung(
        repo,
        url="https://jobs.example.test/stelle/2",
        firma="Andere AG",
        anzeigentext=ANZEIGE + " Schreib an erika@example.org",
    )

    assert vorschlag_aus_anzeige(repo, ohne, EIGENE) is None
    assert vorschlag_aus_anzeige(repo, nur_eigene, EIGENE) is None


def test_vorschlag_ohne_job_datensatz_ist_none(repo: ZentraleRepository) -> None:
    repo.create_application(NewApplication("alt-1", "alt-job-1", "Firma", "Rolle", "email", "lauf"))

    assert vorschlag_aus_anzeige(repo, "alt-1", EIGENE) is None


def test_vorschlag_gibt_keine_adresse_zurueck_die_nicht_gesetzt_werden_koennte(
    repo: ZentraleRepository,
) -> None:
    # Die Suche in der Anzeige kennt Umlaute; das Versandziel nur ASCII.
    app = neue_bewerbung(repo, anzeigentext=ANZEIGE + " Bewerbung an jobs@bü-firma.de")

    assert vorschlag_aus_anzeige(repo, app, EIGENE) is None


def test_vorschlag_schreibt_nichts(repo: ZentraleRepository) -> None:
    # Eine praeparierte Anzeige mit fremder Freemail-Adresse wird nur vorgeschlagen.
    app = neue_bewerbung(
        repo, kanal="portal", anzeigentext=ANZEIGE + " Bewerbung an betrueger@gmail.com"
    )
    ereignisse = repo.list_events(app)

    vorschlag = vorschlag_aus_anzeige(repo, app, EIGENE)

    assert vorschlag == "betrueger@gmail.com" and freemail_warnung(vorschlag)
    assert repo.list_events(app) == ereignisse
    assert versandziel_lesen(repo, app).an is None


# --- Anzeigentext lesen, Adresse darin suchen --------------------------------------


def test_anzeigentext_lesen_gibt_den_anzeigentext_der_bewerbung(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo, anzeigentext=ANZEIGE_MIT_ADRESSE)

    assert anzeigentext_lesen(repo, app) == ANZEIGE_MIT_ADRESSE


def test_anzeigentext_lesen_ohne_anzeige_oder_bewerbung_ist_leer(repo: ZentraleRepository) -> None:
    # Eine Bewerbung ohne Job-Datensatz hat keinen Text; eine unbekannte ist kein Fehler.
    repo.create_application(NewApplication("alt-1", "alt-job-1", "Firma", "Rolle", "email", "lauf"))

    assert anzeigentext_lesen(repo, "alt-1") == ""
    assert anzeigentext_lesen(repo, "gibt-es-nicht") == ""


@pytest.mark.parametrize(
    ("adresse", "anzeige", "erwartet"),
    [
        ("jobs@firma.de", "Bewerbung an jobs@firma.de.", True),  # Satzzeichen dahinter
        ("jobs@firma.de", "Bewerbung an (Jobs@Firma.DE) bitte", True),  # Schreibweise egal
        ("obs@firma.de", "Bewerbung an jobs@firma.de", False),  # Ende einer laengeren Adresse
        ("jobs@firma.de", "Bewerbung an xjobs@firma.de", False),
        ("jobs@firma.de", "Bewerbung an jobs@firma.de.evil.com", False),  # Anfang einer laengeren
        ("jobs@firma.de", "Bewerbung an jobs@firma.deutschland", False),
        ("jobs@firma.de", "Bewerbung an jobs@firma.de-evil.com", False),
        ("jobs@firma.de", "keine Adresse", False),
        ("jobs@firma.de", "", False),
    ],
)
def test_steht_in_anzeige_nur_als_ganze_adresse(adresse: str, anzeige: str, erwartet: bool) -> None:
    assert steht_in_anzeige(adresse, anzeige) is erwartet


# --- Aufnahme ----------------------------------------------------------------------


def test_aufnahme_email_ohne_adresse_wird_portal(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo, kanal="email")

    ziel = versandziel_lesen(repo, app)
    assert (ziel.kanal, ziel.an, ziel.quelle) == ("portal", None, "keine_adresse")
    assert ziel.gesetzt_am is not None
    assert [e.actor for e in _ziel_ereignisse(repo, app)] == ["aufnahme"]
    # Der Kanal der Bewerbung selbst bleibt, wie career-ops ihn gemeldet hat.
    assert repo.get_application(app).channel == "email"


def test_aufnahme_email_mit_adresse_setzt_das_ziel_aus_der_anzeige(
    repo: ZentraleRepository,
) -> None:
    ergebnis = nimm_auf(
        repo, kandidat(anzeigentext=ANZEIGE_MIT_ADRESSE), eigene_adresse=EIGENE
    )

    assert ergebnis.application_id is not None
    ziel = versandziel_lesen(repo, ergebnis.application_id)
    assert (ziel.kanal, ziel.an, ziel.quelle) == ("email", "bewerbung@firma.example", "anzeige")
    assert [e.actor for e in _ziel_ereignisse(repo, ergebnis.application_id)] == ["aufnahme"]


def test_aufnahme_schlaegt_nie_die_eigene_adresse_vor(repo: ZentraleRepository) -> None:
    ergebnis = nimm_auf(
        repo, kandidat(anzeigentext=ANZEIGE + " Kopie an erika@example.org"), eigene_adresse=EIGENE
    )

    ziel = versandziel_lesen(repo, ergebnis.application_id)
    assert (ziel.kanal, ziel.an, ziel.quelle) == ("portal", None, "keine_adresse")


def test_aufnahme_portal_kanal_setzt_kein_ziel(repo: ZentraleRepository) -> None:
    app = neue_bewerbung(repo, kanal="portal", anzeigentext=ANZEIGE_MIT_ADRESSE)

    assert _ziel_ereignisse(repo, app) == []
    assert versandziel_lesen(repo, app) == Versandziel("portal", None, "aufnahme", None)


def test_zweite_aufnahme_laesst_das_gesetzte_ziel_in_ruhe(repo: ZentraleRepository) -> None:
    ersten = nimm_auf(repo, kandidat(anzeigentext=ANZEIGE_MIT_ADRESSE), eigene_adresse=EIGENE)
    app = ersten.application_id
    assert app is not None
    versandziel_setzen(repo, app, kanal="email", an="hr@firma.example", quelle="pult", von="felix")

    zweiten = nimm_auf(repo, kandidat(anzeigentext=ANZEIGE_MIT_ADRESSE), eigene_adresse=EIGENE)

    assert zweiten.grund == "bewerbung_existiert"
    ziel = versandziel_lesen(repo, app)
    assert (ziel.an, ziel.quelle) == ("hr@firma.example", "pult")
    assert len(_ziel_ereignisse(repo, app)) == 2


# --- Kommando ----------------------------------------------------------------------


@pytest.fixture
def cli_umgebung(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Datenbankpfad; das Profil kommt aus einer erfundenen master.yaml."""
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(profil_anlegen(tmp_path / "profil")))
    return tmp_path / "zentrale.sqlite3"


def _lauf(datenbank: Path, *argumente: str) -> int:
    return cli.main(["versandziel", *argumente, "--database", str(datenbank)])


def _status(repository: ZentraleRepository, status: str, *apps: str) -> None:
    for app in apps:
        repository.connection.execute(
            "UPDATE applications SET status = ? WHERE application_id = ?", (status, app)
        )
    repository.connection.commit()


def _wartend(repository: ZentraleRepository, *apps: str) -> None:
    """Wie nach dem ersten Tick: die Bewerbung wartet auf die Unterlagenfreigabe."""
    _status(repository, "wartet_auf_unterlagenfreigabe", *apps)


def test_cli_versandziel_setzen_zeigen_vorschlag(cli_umgebung: Path, capsys) -> None:
    datenbank = cli_umgebung
    repository = ZentraleRepository.open(datenbank)
    ohne_adresse = neue_bewerbung(repository)  # E-Mail-Kanal ohne Adresse -> Portal
    mit_adresse = neue_bewerbung(
        repository,
        url="https://jobs.example.test/stelle/2",
        firma="Andere AG",
        anzeigentext=ANZEIGE_MIT_ADRESSE,
    )
    _wartend(repository, ohne_adresse, mit_adresse)
    repository.connection.close()

    # Zeigen: ohne Option das aktuelle Ziel.
    assert _lauf(datenbank, ohne_adresse) == 0
    ausgabe = capsys.readouterr().out
    assert ohne_adresse in ausgabe and "Portal" in ausgabe and "keine_adresse" in ausgabe

    # Setzen: Adresse wird klein gespeichert; Freemail warnt, sperrt aber nicht.
    assert _lauf(datenbank, ohne_adresse, "--email", "Jobs@Firma.DE") == 0
    ausgabe = capsys.readouterr().out
    assert "jobs@firma.de" in ausgabe and "Freemail" not in ausgabe
    assert _lauf(datenbank, ohne_adresse, "--email", "max@gmx.de") == 0
    assert "Freemail-Adresse – passt sie zur Firma?" in capsys.readouterr().out
    assert _lauf(datenbank, ohne_adresse) == 0
    ausgabe = capsys.readouterr().out
    assert "max@gmx.de" in ausgabe and "cli" in ausgabe

    # Ungueltig: Exit 1, deutsche Zeile, nichts geaendert.
    assert _lauf(datenbank, ohne_adresse, "--email", "x@y.de, z@y.de") == 1
    ausgabe = capsys.readouterr()
    assert ausgabe.err.startswith("FEHLER  ") and "Traceback" not in ausgabe.err
    assert ausgabe.out == ""

    # Vorschlag ohne Adresse in der Anzeige: Exit 1, Ziel bleibt.
    assert _lauf(datenbank, ohne_adresse, "--vorschlag") == 1
    assert "keine Adresse in der Anzeige" in capsys.readouterr().err

    # Vorschlag mit Adresse: gesetzt mit Quelle "anzeige".
    assert _lauf(datenbank, mit_adresse, "--portal") == 0
    capsys.readouterr()
    assert _lauf(datenbank, mit_adresse, "--vorschlag") == 0
    assert "bewerbung@firma.example" in capsys.readouterr().out

    repository = ZentraleRepository.open(datenbank)
    try:
        ziel = versandziel_lesen(repository, mit_adresse)
        assert (ziel.kanal, ziel.an, ziel.quelle) == ("email", "bewerbung@firma.example", "anzeige")
        assert versandziel_lesen(repository, ohne_adresse).an == "max@gmx.de"
        assert _ziel_ereignisse(repository, ohne_adresse)[-1].actor == "operator"
    finally:
        repository.connection.close()


def test_cli_vorschlag_nimmt_nie_die_eigene_adresse_aus_dem_profil(
    cli_umgebung: Path, capsys
) -> None:
    datenbank = cli_umgebung
    repository = ZentraleRepository.open(datenbank)
    app = neue_bewerbung(
        repository, kanal="portal", anzeigentext=ANZEIGE + " Schreib an erika@example.org"
    )
    repository.connection.close()

    assert _lauf(datenbank, app, "--vorschlag") == 1
    assert "keine Adresse in der Anzeige" in capsys.readouterr().err


def test_cli_portal_und_unbekannte_bewerbung(cli_umgebung: Path, capsys) -> None:
    datenbank = cli_umgebung
    repository = ZentraleRepository.open(datenbank)
    app = neue_bewerbung(repository, anzeigentext=ANZEIGE_MIT_ADRESSE)
    _wartend(repository, app)
    repository.connection.close()

    assert _lauf(datenbank, app, "--portal") == 0
    assert "Portal" in capsys.readouterr().out
    assert _lauf(datenbank, "gibt-es-nicht") == 1
    assert "Bewerbung unbekannt: gibt-es-nicht" in capsys.readouterr().err


@pytest.mark.parametrize(
    "status", ["neu", "wartet_auf_absendefreigabe", "absenden_laeuft", "versendet", "archiviert"]
)
@pytest.mark.parametrize("option", [("--email", "hr@firma.example"), ("--portal",)])
def test_cli_setzt_das_ziel_nur_solange_die_bewerbung_auf_die_unterlagenfreigabe_wartet(
    cli_umgebung: Path, capsys, status: str, option: tuple[str, ...]
) -> None:
    """Nach der Freigabe (oder vor der Vorlage) aendert der Betreiber das Ziel nicht:
    Exit 1, eine deutsche Zeile, nichts geschrieben. Zeigen geht immer."""
    datenbank = cli_umgebung
    repository = ZentraleRepository.open(datenbank)
    app = neue_bewerbung(repository, anzeigentext=ANZEIGE_MIT_ADRESSE)
    _status(repository, status, app)
    vorher = _ziel_ereignisse(repository, app)
    repository.connection.close()

    assert _lauf(datenbank, app, *option) == 1

    ausgabe = capsys.readouterr()
    assert ausgabe.err.startswith("FEHLER  ") and "Traceback" not in ausgabe.err
    assert "wartet nicht auf die Unterlagenfreigabe" in ausgabe.err and status in ausgabe.err
    assert "hr@firma.example" not in ausgabe.out + ausgabe.err
    assert ausgabe.out == ""
    repository = ZentraleRepository.open(datenbank)
    try:
        assert _ziel_ereignisse(repository, app) == vorher
        assert repository.connection.in_transaction is False
    finally:
        repository.connection.close()
    assert _lauf(datenbank, app) == 0  # zeigen
    assert app in capsys.readouterr().out


def test_cli_legt_keine_leere_datenbank_an(cli_umgebung: Path, capsys) -> None:
    datenbank = cli_umgebung

    assert _lauf(datenbank, "irgendeine") == 1

    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not datenbank.exists()


def test_cli_ohne_bewerbung_und_ohne_alle_offenen_ist_ein_aufruffehler(
    cli_umgebung: Path, capsys
) -> None:
    assert _lauf(cli_umgebung) == 2
    assert capsys.readouterr().err.startswith("FEHLER  ")


def test_cli_alle_offenen_setzt_nur_wartende_ohne_ziel(cli_umgebung: Path, capsys) -> None:
    datenbank = cli_umgebung
    repository = ZentraleRepository.open(datenbank)

    def anlegen(nr: int, anzeigentext: str) -> str:
        return neue_bewerbung(
            repository,
            kanal="portal",
            url=f"https://jobs.example.test/stelle/{nr}",
            firma=f"Firma {nr} GmbH",
            anzeigentext=anzeigentext,
        )

    offen = anlegen(1, ANZEIGE + " Bewerbung an hr@erste-firma.example")
    ohne_adresse = anlegen(2, ANZEIGE)
    schon_gesetzt = anlegen(3, ANZEIGE + " Bewerbung an hr@dritte-firma.example")
    noch_neu = anlegen(4, ANZEIGE + " Bewerbung an hr@vierte-firma.example")
    for app in (offen, ohne_adresse, schon_gesetzt):
        repository.connection.execute(
            "UPDATE applications SET status = 'wartet_auf_unterlagenfreigabe' "
            "WHERE application_id = ?",
            (app,),
        )
    repository.connection.commit()
    versandziel_setzen(
        repository, schon_gesetzt, kanal="portal", an=None, quelle="cli", von="felix"
    )
    repository.connection.close()

    assert cli.main(["versandziel", "--alle-offenen", "--database", str(datenbank)]) == 0
    ausgabe = capsys.readouterr().out
    assert offen in ausgabe and ohne_adresse in ausgabe
    assert schon_gesetzt not in ausgabe and noch_neu not in ausgabe

    repository = ZentraleRepository.open(datenbank)
    try:
        ziel = versandziel_lesen(repository, offen)
        assert (ziel.kanal, ziel.an, ziel.quelle) == ("email", "hr@erste-firma.example", "anzeige")
        assert _ziel_ereignisse(repository, ohne_adresse) == []
        assert versandziel_lesen(repository, schon_gesetzt).kanal == "portal"
        assert len(_ziel_ereignisse(repository, schon_gesetzt)) == 1
        assert _ziel_ereignisse(repository, noch_neu) == []
    finally:
        repository.connection.close()

    # Ein zweiter Lauf findet nichts mehr, was ein Ziel braucht, ausser der Bewerbung ohne Adresse.
    assert cli.main(["versandziel", "--alle-offenen", "--database", str(datenbank)]) == 0
    ausgabe = capsys.readouterr().out
    assert offen not in ausgabe and ohne_adresse in ausgabe


def test_cli_alle_offenen_nicht_zusammen_mit_einer_bewerbung(cli_umgebung: Path, capsys) -> None:
    with pytest.raises(SystemExit) as beenden:
        cli.main(
            ["versandziel", "app-1", "--alle-offenen", "--portal", "--database", str(cli_umgebung)]
        )

    assert beenden.value.code == 2


def test_stelle_aufnehmen_setzt_das_versandziel_aus_der_anzeige(
    cli_umgebung: Path, tmp_path: Path, capsys
) -> None:
    zaun = "`" * 3
    report = tmp_path / "007.md"
    report.write_text(
        "# Bewertung: Beispiel GmbH — Automation Engineer (m/w/d)\n\n"
        "**Score:** 4.3/5\n**URL:** https://jobs.example.test/stelle/7\n\n---\n\n"
        f"## Job Description (archived verbatim)\n\n{zaun}text\n"
        "Wir suchen Python-Erfahrung. Bewerbung an hr@beispiel.example\n"
        f"{zaun}\n\n## Bewertung\n",
        encoding="utf-8",
    )
    datenbank = cli_umgebung

    code = cli.main(
        ["stelle-aufnehmen", "--report", str(report), "--kanal", "email", "--database", str(datenbank)]
    )

    assert code == 0, capsys.readouterr()
    repository = ZentraleRepository.open(datenbank)
    try:
        (zeile,) = repository.connection.execute("SELECT application_id FROM applications").fetchall()
        ziel = versandziel_lesen(repository, zeile[0])
        assert (ziel.kanal, ziel.an, ziel.quelle) == ("email", "hr@beispiel.example", "anzeige")
    finally:
        repository.connection.close()
