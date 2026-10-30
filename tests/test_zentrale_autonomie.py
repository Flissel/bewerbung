"""A2 Task 3: Bereitschaft einer Hermes-Fassung fuer den autonomen Versand, der Vermerk des
Moments, ab dem die vier Stunden laufen, und die Tagesgrenze. Alle Firmen und Adressen sind
erfunden; die Fassungen baut `autonomie_hilfen` mit der echten Werkstatt."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from autonomie_hilfen import hermes_fassung_anlegen
from bot_hilfen import BRIEF, TEXT_ZWEI, neue_bewerbung

from bewerbung.zentrale import agent_werkzeuge, antworten, autonomie, freigaben, pruefnotiz
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_sha256
from bewerbung.zentrale.pult_daten import feedback_erfassen
from bewerbung.zentrale.versandziel import EREIGNIS as ZIEL_GESETZT
from bewerbung.zentrale.versandziel import versandziel_setzen

JETZT = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
FRAGEN = ("Wie viele Jahre Python?", "Umzug möglich?")


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _utc(*zeit: int) -> datetime:
    return datetime(*zeit, tzinfo=timezone.utc)


def _ereignisse(repo: ZentraleRepository, application_id: str, typ: str):
    return [e for e in repo.list_events(application_id) if e.event_type == typ]


def _verbraucht(
    repo: ZentraleRepository,
    application_id: str,
    command_type: str,
    am: datetime,
    *,
    akteur: str = "sales-ui:felix",
) -> None:
    """Ein `approval.consumed`, wie `freigaben._verbrauchen` es schreibt, zum Zeitpunkt `am`."""
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        repo._insert_event(
            application_id,
            bewerbung.run_id,
            "approval.consumed",
            akteur,
            {
                "approval_id": f"a-{application_id}-{command_type}",
                "decision": "reject" if command_type == "application.archive" else "approve",
                "command_id": f"c-{application_id}-{command_type}",
                "command_type": command_type,
            },
            am.isoformat(),
        )


def _bewerbung(repo: ZentraleRepository, nr: int) -> str:
    """Irgendeine Bewerbung (Zustand `neu`), fuer die Zaehlung der Tagesgrenze."""
    return neue_bewerbung(
        repo,
        firma=f"Firma{nr} GmbH",
        url=f"https://jobs.example.test/stelle/{nr}",
    )


# --- Konstanten ---------------------------------------------------------------------------


def test_werte_aus_der_spec() -> None:
    assert autonomie.SENDEVERZOEGERUNG == timedelta(hours=4)
    assert autonomie.TAGESGRENZE == 5
    assert autonomie.FRAGEN_VERFALL == timedelta(days=7)
    assert autonomie.BEREIT == "autonom.bereit"
    assert autonomie.AKTEUR_AUTONOM == freigaben.AKTEUR_AUTONOM == "zentrale:autonom"


def test_hermes_akteur_wie_im_agenten() -> None:
    """`autonomie` laedt `agent_werkzeuge` nicht (Profil, Werkstatt, PDF) und liest den Akteur aus
    `antworten`; beide muessen derselbe Name sein."""
    assert antworten.AKTEUR_HERMES == agent_werkzeuge.AKTEUR == "hermes"


# --- Stand der Bereitschaft -----------------------------------------------------------------


def test_bereit_wenn_alles_passt(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    bereit = autonomie.bereitschaft(repo, application_id)

    assert bereit == autonomie.Bereitschaft(
        stand="bereit",
        fassung=1,
        grund=None,
        an="jobs@acme.de",
        seit=None,
        faellig_am=None,
        fragen_seit=None,
    )


def test_offene_fragen_bis_beantwortet(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    (notiz,) = _ereignisse(repo, application_id, pruefnotiz.PRUEFNOTIZ)

    offen = autonomie.bereitschaft(repo, application_id)

    assert offen.stand == "offene_fragen"
    assert offen.fragen_seit is not None
    assert datetime.fromisoformat(offen.fragen_seit) == datetime.fromisoformat(notiz.created_at)
    assert (offen.grund, offen.seit, offen.faellig_am) == (None, None, None)

    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=1, antworten=[("f1", "Sieben Jahre")], von="felix"
    )
    assert autonomie.bereitschaft(repo, application_id).stand == "offene_fragen"

    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=1, antworten=[("f2", "Ja")], von="felix"
    )
    bereit = autonomie.bereitschaft(repo, application_id)
    assert bereit.stand == "bereit"
    assert bereit.fragen_seit is None


def test_antwort_zu_anderer_fassung_beantwortet_nicht(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Eine Antwort gilt nur fuer die Fassung, zu der sie gegeben wurde."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Umzug möglich?",))
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id,
        bewerbung.run_id,
        pruefnotiz.ANTWORT,
        "sales-ui:felix",
        {"fassung": 2, "frage_id": "f1", "frage": "Umzug möglich?", "antwort": "Ja", "von": "felix"},
    )

    assert autonomie.bereitschaft(repo, application_id).stand == "offene_fragen"


def test_feedback_offen_nicht_bereit(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    feedback_erfassen(
        repo, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )

    bereit = autonomie.bereitschaft(repo, application_id)

    assert bereit.stand == "feedback_offen"
    assert bereit.fassung == 1


def test_feedback_einer_anderen_bewerbung_stoert_nicht(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    eine = hermes_fassung_anlegen(repo, tmp_path)
    andere = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Beta GmbH",
        an="jobs@beta.de",
        impressum=("beta.de", "Beta GmbH, Hauptstr. 2"),
    )
    feedback_erfassen(repo, andere, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix")

    assert autonomie.bereitschaft(repo, eine).stand == "bereit"
    assert autonomie.bereitschaft(repo, andere).stand == "feedback_offen"


def test_feedback_geht_den_fragen_voran(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    feedback_erfassen(
        repo, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )

    assert autonomie.bereitschaft(repo, application_id).stand == "feedback_offen"


def test_empfaenger_pruefen_mit_grund(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, an="jobs@acme-karriere.de")

    bereit = autonomie.bereitschaft(repo, application_id)

    assert bereit.stand == "empfaenger_pruefen"
    assert bereit.grund == "domain_unbelegt"
    assert bereit.an == "jobs@acme-karriere.de"
    assert (bereit.seit, bereit.faellig_am) == (None, None)


def test_empfaenger_pruefen_adresse_nicht_in_der_anzeige(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, anzeige_mit_adresse=False)

    bereit = autonomie.bereitschaft(repo, application_id)

    assert (bereit.stand, bereit.grund) == ("empfaenger_pruefen", "nicht_in_anzeige")


def test_fragen_gehen_dem_empfaenger_voran(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(
        repo, tmp_path, an="jobs@acme-karriere.de", fragen=FRAGEN
    )

    assert autonomie.bereitschaft(repo, application_id).stand == "offene_fragen"


def test_nicht_hermes(repo: ZentraleRepository, tmp_path: Path) -> None:
    vom_betreiber = hermes_fassung_anlegen(repo, tmp_path, entwurf_von="betreiber")
    ohne_lauf = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Beta GmbH",
        an="jobs@beta.de",
        impressum=("beta.de", "Beta GmbH, Hauptstr. 2"),
        im_lauf=False,
    )

    for application_id in (vom_betreiber, ohne_lauf):
        bereit = autonomie.bereitschaft(repo, application_id)
        assert (bereit.stand, bereit.grund) == ("nicht_autonom", "kein_hermes_entwurf")
        assert (bereit.an, bereit.seit, bereit.faellig_am, bereit.fragen_seit) == (
            None,
            None,
            None,
            None,
        )


def test_hermes_fassung_nach_dem_entwurf_und_dem_lauf(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    hermes = hermes_fassung_anlegen(repo, tmp_path)
    vom_betreiber = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Beta GmbH",
        an="jobs@beta.de",
        impressum=("beta.de", "Beta GmbH, Hauptstr. 2"),
        entwurf_von="betreiber",
    )
    ohne_lauf = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Gamma GmbH",
        an="jobs@gamma.de",
        impressum=("gamma.de", "Gamma GmbH, Hauptstr. 3"),
        im_lauf=False,
    )

    assert autonomie.hermes_fassung(repo, hermes, 1) is True
    assert autonomie.hermes_fassung(repo, vom_betreiber, 1) is False
    assert autonomie.hermes_fassung(repo, ohne_lauf, 1) is False
    # Eine Fassung ohne Entwurf und eine unbekannte Bewerbung sind keine Hermes-Fassung.
    assert autonomie.hermes_fassung(repo, hermes, 2) is False
    assert autonomie.hermes_fassung(repo, "gibt-es-nicht", 1) is False


def test_juengster_entwurf_der_fassung_entscheidet(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Reicht der Betreiber vor der Verarbeitung nach Hermes einen Entwurf derselben Fassung ein,
    ersetzt er den von Hermes; der Akteur des juengsten Entwurfs entscheidet."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id,
        bewerbung.run_id,
        "entwurf.eingereicht",
        "betreiber",
        {
            "basis_version": 0,
            "entwurf_sha256": entwurf_sha256(TEXT_ZWEI, BRIEF),
            "anschreiben": TEXT_ZWEI,
            "brief": BRIEF.als_dict(),
        },
    )

    assert autonomie.hermes_fassung(repo, application_id, 1) is False


def test_veraenderter_entwurf_ist_keine_hermes_fassung(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Stimmt der Hash des juengsten Entwurfs nicht, gibt es keinen gueltigen Entwurf der Fassung
    (kein Rueckgriff auf den aelteren von Hermes)."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    (hermes_entwurf,) = _ereignisse(repo, application_id, "entwurf.eingereicht")
    repo.append_event(
        application_id,
        bewerbung.run_id,
        "entwurf.eingereicht",
        "hermes",
        {**hermes_entwurf.payload, "anschreiben": TEXT_ZWEI},
    )

    assert autonomie.hermes_fassung(repo, application_id, 1) is False


def test_portal_nicht_autonom(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    versandziel_setzen(
        repo, application_id, kanal="portal", an=None, quelle="pult", von="felix"
    )

    bereit = autonomie.bereitschaft(repo, application_id)

    assert (bereit.stand, bereit.grund) == ("nicht_autonom", "portal")


def test_ziel_unlesbar_nicht_autonom(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Ein kaputtes Ziel-Ereignis darf nicht den Lesenden treffen (Pult, Tick)."""
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id, bewerbung.run_id, ZIEL_GESETZT, "felix", {"kanal": "brieftaube"}
    )

    bereit = autonomie.bereitschaft(repo, application_id)

    assert (bereit.stand, bereit.grund) == ("nicht_autonom", "ziel_unlesbar")


def test_ohne_pruefnotiz(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, mit_pruefnotiz=False)

    bereit = autonomie.bereitschaft(repo, application_id)

    assert (bereit.stand, bereit.grund) == ("nicht_autonom", "keine_pruefnotiz")


def test_nicht_wartend(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET status = 'versendet' WHERE application_id = ?",
            (application_id,),
        )

    bereit = autonomie.bereitschaft(repo, application_id)

    assert (bereit.stand, bereit.grund) == ("nicht_autonom", "nicht_wartend")


def test_unbekannte_bewerbung(repo: ZentraleRepository) -> None:
    with pytest.raises(KeyError):
        autonomie.bereitschaft(repo, "gibt-es-nicht")


# --- Vermerk ------------------------------------------------------------------------------


def test_bereit_vermerken_einmal(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT + timedelta(minutes=5)) == 0

    bereit = autonomie.bereitschaft(repo, application_id)
    assert bereit.stand == "bereit"
    assert bereit.seit is not None and bereit.faellig_am is not None
    seit, faellig = datetime.fromisoformat(bereit.seit), datetime.fromisoformat(bereit.faellig_am)
    assert seit == JETZT
    assert faellig == seit + timedelta(hours=4)
    assert seit.utcoffset() == faellig.utcoffset() == timedelta(0)
    (vermerk,) = _ereignisse(repo, application_id, autonomie.BEREIT)
    assert vermerk.actor == "zentrale:autonom"
    assert vermerk.payload == {"fassung": 1, "an": "jobs@acme.de", "faellig_am": bereit.faellig_am}
    assert vermerk.created_at == bereit.seit


def test_bereit_vermerken_rechnet_in_utc(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    berlin = timezone(timedelta(hours=1))

    assert autonomie.bereit_vermerken(repo, jetzt=datetime(2026, 10, 30, 9, 0, tzinfo=berlin)) == 1

    bereit = autonomie.bereitschaft(repo, application_id)
    assert bereit.seit == "2026-10-30T08:00:00+00:00"
    assert bereit.faellig_am == "2026-10-30T12:00:00+00:00"


def test_bereit_vermerken_nur_fuer_bereite(repo: ZentraleRepository, tmp_path: Path) -> None:
    mit_fragen = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    fremd = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Beta GmbH",
        an="jobs@beta.de",
        impressum=("beta.de", "Beta GmbH, Hauptstr. 2"),
        entwurf_von="betreiber",
    )
    bereit = hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma="Gamma GmbH",
        an="jobs@gamma.de",
        impressum=("gamma.de", "Gamma GmbH, Hauptstr. 3"),
    )

    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1

    assert _ereignisse(repo, mit_fragen, autonomie.BEREIT) == []
    assert _ereignisse(repo, fremd, autonomie.BEREIT) == []
    assert len(_ereignisse(repo, bereit, autonomie.BEREIT)) == 1


def test_vermerk_beginnt_mit_der_antwort(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Solange Fragen offen sind, laeuft nichts; die vier Stunden beginnen mit der letzten Antwort."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Umzug möglich?",))
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 0

    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=1, antworten=[("f1", "Ja")], von="felix"
    )
    spaeter = JETZT + timedelta(days=2)

    assert autonomie.bereit_vermerken(repo, jetzt=spaeter) == 1
    assert autonomie.bereitschaft(repo, application_id).faellig_am == (
        spaeter + timedelta(hours=4)
    ).isoformat()


def test_neues_ziel_neuer_vermerk(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(
        repo, tmp_path, auch_in_anzeige=("bewerbung@acme.de",)
    )
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1

    versandziel_setzen(
        repo, application_id, kanal="email", an="bewerbung@acme.de", quelle="pult", von="felix"
    )
    bereit = autonomie.bereitschaft(repo, application_id)
    assert (bereit.stand, bereit.an) == ("bereit", "bewerbung@acme.de")
    assert (bereit.seit, bereit.faellig_am) == (None, None)

    spaeter = JETZT + timedelta(hours=1)
    assert autonomie.bereit_vermerken(repo, jetzt=spaeter) == 1
    assert autonomie.bereit_vermerken(repo, jetzt=spaeter) == 0

    bereit = autonomie.bereitschaft(repo, application_id)
    assert bereit.an == "bewerbung@acme.de"
    assert bereit.seit == spaeter.isoformat()
    assert bereit.faellig_am == (spaeter + timedelta(hours=4)).isoformat()
    assert [e.payload["an"] for e in _ereignisse(repo, application_id, autonomie.BEREIT)] == [
        "jobs@acme.de",
        "bewerbung@acme.de",
    ]


def test_ziel_zurueckgestellt_beginnt_wieder_neu(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Wechselt das Ziel von A auf B und zurueck auf A, zaehlen die vier Stunden nicht von
    dem alten Vermerk zu A: Der juengste Vermerk der Fassung gilt, und er nennt B."""
    application_id = hermes_fassung_anlegen(
        repo, tmp_path, auch_in_anzeige=("bewerbung@acme.de",)
    )
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1
    versandziel_setzen(
        repo, application_id, kanal="email", an="bewerbung@acme.de", quelle="pult", von="felix"
    )
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT + timedelta(hours=1)) == 1
    versandziel_setzen(
        repo, application_id, kanal="email", an="jobs@acme.de", quelle="pult", von="felix"
    )

    bereit = autonomie.bereitschaft(repo, application_id)
    assert (bereit.stand, bereit.an, bereit.seit) == ("bereit", "jobs@acme.de", None)

    spaeter = JETZT + timedelta(hours=2)
    assert autonomie.bereit_vermerken(repo, jetzt=spaeter) == 1
    assert autonomie.bereitschaft(repo, application_id).faellig_am == (
        spaeter + timedelta(hours=4)
    ).isoformat()


def test_vermerk_einer_anderen_fassung_gilt_nicht(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(
        application_id,
        bewerbung.run_id,
        autonomie.BEREIT,
        "zentrale:autonom",
        {"fassung": 7, "an": "jobs@acme.de", "faellig_am": JETZT.isoformat()},
    )

    assert autonomie.bereitschaft(repo, application_id).seit is None
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1


def test_unlesbarer_vermerk_zaehlt_nicht(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (application_id, bewerbung.run_id, autonomie.BEREIT, "zentrale:autonom", "kein json", JETZT.isoformat()),
        )

    assert autonomie.bereitschaft(repo, application_id).seit is None
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1


def test_bereit_vermerken_ohne_zeitzone(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    with pytest.raises(ValueError):
        autonomie.bereit_vermerken(repo, jetzt=datetime(2026, 10, 30, 8, 0))

    assert _ereignisse(repo, application_id, autonomie.BEREIT) == []


def test_bereit_vermerken_ohne_wartende(repo: ZentraleRepository) -> None:
    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 0


# --- Tagesgrenze --------------------------------------------------------------------------


def test_heute_vergeben_berliner_tag(repo: ZentraleRepository) -> None:
    a, b, c, d = (_bewerbung(repo, nr) for nr in range(1, 5))
    # Berlin ist im Oktober (nach dem 25.) MEZ, also UTC+1.
    _verbraucht(repo, a, "send.approve", _utc(2026, 10, 30, 22, 59))  # 30.10., 23:59 Berlin
    _verbraucht(repo, b, "send.approve", _utc(2026, 10, 30, 23, 1))  # 31.10., 00:01 Berlin

    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 30, 22, 0)) == 1
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0)) == 1

    # Die autonome Unterlagenfreigabe einer anderen Bewerbung am selben Tag zaehlt mit ...
    _verbraucht(
        repo, c, "documents.approve", _utc(2026, 10, 31, 8, 0), akteur="zentrale:autonom"
    )
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0)) == 2
    # ... die von Felix nicht.
    _verbraucht(repo, d, "documents.approve", _utc(2026, 10, 31, 8, 30), akteur="sales-ui:felix")
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0)) == 2
    # Ein Tag davor sieht nur die erste.
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 30, 12, 0)) == 1

    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0), ausser=b) == 1
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0), ausser=c) == 1
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 10, 0), ausser="unbekannt") == 2


def test_heute_vergeben_zaehlt_eine_bewerbung_einmal(repo: ZentraleRepository) -> None:
    a = _bewerbung(repo, 1)
    _verbraucht(repo, a, "documents.approve", _utc(2026, 10, 30, 8, 0), akteur="zentrale:autonom")
    _verbraucht(repo, a, "send.approve", _utc(2026, 10, 30, 9, 0), akteur="zentrale:autonom")

    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 30, 12, 0)) == 1


def test_heute_vergeben_zaehlt_nur_versand_und_unterlagen(repo: ZentraleRepository) -> None:
    a, b = _bewerbung(repo, 1), _bewerbung(repo, 2)
    # Eine Ablehnung (auch die der Autonomie) vergibt nichts.
    _verbraucht(repo, a, "application.archive", _utc(2026, 10, 30, 8, 0), akteur="zentrale:autonom")
    _verbraucht(repo, b, "documents.revise", _utc(2026, 10, 30, 8, 0), akteur="zentrale:autonom")

    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 30, 12, 0)) == 0


def test_heute_vergeben_send_approve_von_jedem_akteur(repo: ZentraleRepository) -> None:
    a, b = _bewerbung(repo, 1), _bewerbung(repo, 2)
    _verbraucht(repo, a, "send.approve", _utc(2026, 10, 30, 8, 0), akteur="user")
    _verbraucht(repo, b, "send.approve", _utc(2026, 10, 30, 9, 0), akteur="zentrale:autonom")

    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 30, 12, 0)) == 2


@pytest.mark.parametrize(
    ("tag_beginnt", "tag_endet", "jetzt"),
    [
        # 29.3.2026: Umstellung auf MESZ um 01:00 UTC; der Tag hat 23 Stunden.
        (_utc(2026, 3, 28, 23, 0), _utc(2026, 3, 29, 22, 0), _utc(2026, 3, 29, 12, 0)),
        # 25.10.2026: Umstellung auf MEZ um 01:00 UTC; der Tag hat 25 Stunden.
        (_utc(2026, 10, 24, 22, 0), _utc(2026, 10, 25, 23, 0), _utc(2026, 10, 25, 12, 0)),
    ],
)
def test_heute_vergeben_an_der_zeitumstellung(
    repo: ZentraleRepository, tag_beginnt: datetime, tag_endet: datetime, jetzt: datetime
) -> None:
    """Der Berliner Tag reicht von `tag_beginnt` (einschliesslich) bis `tag_endet` (ausschliesslich)."""
    davor, anfang, ende, danach = (_bewerbung(repo, nr) for nr in range(1, 5))
    _verbraucht(repo, davor, "send.approve", tag_beginnt - timedelta(minutes=1))
    _verbraucht(repo, anfang, "send.approve", tag_beginnt)
    _verbraucht(repo, ende, "send.approve", tag_endet - timedelta(minutes=1))
    _verbraucht(repo, danach, "send.approve", tag_endet)

    assert autonomie.heute_vergeben(repo, jetzt=jetzt) == 2
    assert autonomie.heute_vergeben(repo, jetzt=jetzt, ausser=anfang) == 1


def test_heute_vergeben_ohne_ereignisse(repo: ZentraleRepository) -> None:
    assert autonomie.heute_vergeben(repo, jetzt=JETZT) == 0


def test_heute_vergeben_ohne_zeitzone(repo: ZentraleRepository) -> None:
    with pytest.raises(ValueError):
        autonomie.heute_vergeben(repo, jetzt=datetime(2026, 10, 30, 8, 0))
