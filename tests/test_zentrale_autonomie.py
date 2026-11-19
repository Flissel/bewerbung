"""A2 Task 3: Bereitschaft einer Hermes-Fassung fuer den autonomen Versand, der Vermerk des
Moments, ab dem die vier Stunden laufen, und die Tagesgrenze. Alle Firmen und Adressen sind
erfunden; die Fassungen baut `autonomie_hilfen` mit der echten Werkstatt."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from dataclasses import FrozenInstanceError, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from autonomie_hilfen import (
    DienstAttrappe,
    artefakte_wurzel,
    autonom_runtime,
    hermes_fassung_anlegen,
    profil_pfad,
)
from bot_hilfen import BRIEF, TEXT_ZWEI, neue_bewerbung, tick, werkstatt_runtime

from bewerbung.control.runtime import ControlRuntime
from bewerbung.zentrale import agent_werkzeuge, antworten, autonomie, freigaben, pruefnotiz
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_sha256
from bewerbung.zentrale.modelle import ApplicationStatus, CommandRecord
from bewerbung.zentrale.pult_daten import feedback_erfassen
from bewerbung.zentrale.ueberarbeitung import (
    FEEDBACK_GESCHEITERT,
    FEEDBACK_UMGESETZT,
    abschliessen,
    offenes_feedback_lesen,
)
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


def _feedback_abschliessen(repo: ZentraleRepository, application_id: str, art: str) -> None:
    feedback = offenes_feedback_lesen(repo, application_id)
    assert feedback is not None
    with schreibtransaktion(repo):
        abschliessen(repo, feedback, art, akteur="zentrale")


def test_nach_gescheitertem_feedback_nicht_bereit(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    feedback_erfassen(
        repo, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )
    _feedback_abschliessen(repo, application_id, FEEDBACK_GESCHEITERT)

    bereit = autonomie.bereitschaft(repo, application_id)

    assert bereit.stand == "nach_feedback"
    assert bereit.fassung == 1
    assert bereit.faellig_am is None and bereit.fragen_seit is None


def test_fassung_aus_feedback_nicht_bereit(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    feedback_erfassen(
        repo, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )
    _feedback_abschliessen(repo, application_id, FEEDBACK_UMGESETZT)

    assert autonomie.bereitschaft(repo, application_id).stand == "nach_feedback"


def test_nach_feedback_mit_offener_frage_verfaellt_nicht(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    seit = _seit(repo, application_id)
    feedback_erfassen(
        repo, application_id, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix"
    )
    _feedback_abschliessen(repo, application_id, FEEDBACK_GESCHEITERT)
    lebendig = _lebendig(repo, application_id, "documents")
    assert lebendig > 0

    bilanz = _schritt(repo, uhr, seit + timedelta(days=8))

    assert bilanz == BILANZ()
    assert _kommandos(repo, "application.archive") == []
    assert _ereignisse(repo, application_id, autonomie.VERFALLEN) == []
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert _lebendig(repo, application_id, "documents") == lebendig


def test_ohne_feedback_wie_bisher(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    assert autonomie.bereitschaft(repo, application_id).stand == "bereit"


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


# --- Autonomer Schritt (Task 4) -----------------------------------------------------------------
#
# Die Uhr der Tests ist `jetzt`: `uhr` setzt sie auch fuer die Verbraucher in `freigaben`
# (`_utc_now`), damit jedes `approval.consumed` zu dem Berliner Tag gehoert, den der Test meint.
# Ohne sie stuende dort die Wanduhr, und die Tests wuerden vom Kalendertag abhaengen.

ADRESSE = "jobs@acme.de"
FAELLIG = JETZT + timedelta(hours=4)
BILANZ = autonomie.AutonomBilanz


class _Uhr:
    def __init__(self) -> None:
        self.jetzt = JETZT

    def __call__(self) -> str:
        return self.jetzt.astimezone(timezone.utc).isoformat()


@pytest.fixture
def uhr(monkeypatch: pytest.MonkeyPatch) -> _Uhr:
    uhr = _Uhr()
    monkeypatch.setattr(freigaben, "_utc_now", uhr)
    return uhr


def _schritt(
    repo: ZentraleRepository, uhr: _Uhr, jetzt: datetime, *, not_aus: bool = False
) -> autonomie.AutonomBilanz:
    uhr.jetzt = jetzt
    return autonomie.autonom_schritt(repo, jetzt=jetzt, not_aus=not_aus)


def _kommandos(repo: ZentraleRepository, art: str) -> list[CommandRecord]:
    return [k for k in repo.list_pending_commands() if k.command_type == art]


def _verbucht(repo: ZentraleRepository, application_id: str) -> list[tuple[str, str]]:
    """(Kommandoart, Akteur) jeder verbrauchten Freigabe der Bewerbung, aelteste zuerst."""
    return [
        (e.payload["command_type"], e.actor)  # type: ignore[misc]
        for e in repo.list_events(application_id)
        if e.event_type == "approval.consumed"
    ]


def _firma(repo: ZentraleRepository, tmp_path: Path, nr: int, **werte: object) -> str:
    """Eine weitere Hermes-Fassung mit eigener Firma, Adresse und Impressum."""
    return hermes_fassung_anlegen(
        repo,
        tmp_path,
        firma=f"Firma{nr} GmbH",
        an=f"jobs@firma{nr}.de",
        impressum=(f"firma{nr}.de", f"Firma{nr} GmbH, Musterstr. {nr}"),
        **werte,  # type: ignore[arg-type]
    )


def _freigabe(repo: ZentraleRepository, application_id: str, stage: str, entscheidung: str):
    """(artifact_version, binding_sha256) der lebendigen Freigabe, sonst None."""
    zeile = repo.connection.execute(
        "SELECT artifact_version, binding_sha256 FROM approvals WHERE application_id = ? "
        "AND stage = ? AND approved_decision = ? AND consumed_at IS NULL AND revoked_at IS NULL",
        (application_id, stage, entscheidung),
    ).fetchone()
    return None if zeile is None else (zeile[0], zeile[1])


def _lebendig(repo: ZentraleRepository, application_id: str, stage: str) -> int:
    return repo.connection.execute(
        "SELECT COUNT(*) FROM approvals WHERE application_id = ? AND stage = ? "
        "AND consumed_at IS NULL AND revoked_at IS NULL",
        (application_id, stage),
    ).fetchone()[0]


def _felix(
    repo: ZentraleRepository, application_id: str, entscheidung: str, an: str = ADRESSE
) -> None:
    """Felix entscheidet die Unterlagen im Pult (`sales-ui:felix`, freigeben mit dem Ziel der Karte)."""
    fassung, bindung = _freigabe(repo, application_id, "documents", entscheidung)  # type: ignore[misc]
    freigaben.entscheiden_ohne_token(
        repo,
        application_id,
        entscheidung=entscheidung,  # type: ignore[arg-type]
        artifact_version=fassung,
        binding_sha256=bindung,
        actor="sales-ui:felix",
        versand_an=an if entscheidung == "approve" else None,
    )


def _seit(repo: ZentraleRepository, application_id: str) -> datetime:
    """Seit wann die Fragen der Fassung offen sind (Zeit der Pruefnotiz)."""
    seit = autonomie.bereitschaft(repo, application_id).fragen_seit
    assert seit is not None
    return datetime.fromisoformat(seit)


@dataclass
class _Lage:
    application_id: str
    runtime: ControlRuntime
    dienst: DienstAttrappe


def _bis_zur_absendefreigabe(
    repo: ZentraleRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    uhr: _Uhr,
    *,
    wer: str = "autonom",
    **fassung: object,
) -> _Lage:
    """Eine Hermes-Fassung, deren Unterlagen `wer` freigab (`autonom` nach vier Stunden, oder
    `felix` im Pult) und die die Runtime bis `wartet_auf_absendefreigabe` gefuehrt hat."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, **fassung)  # type: ignore[arg-type]
    dienst = DienstAttrappe()
    runtime = autonom_runtime(repo, tmp_path, monkeypatch, dienst=dienst)
    if wer == "autonom":
        assert _schritt(repo, uhr, JETZT) == BILANZ(vermerkt=1)
        assert _schritt(repo, uhr, FAELLIG) == BILANZ(freigegeben=1)
    else:
        uhr.jetzt = FAELLIG
        _felix(repo, application_id, "approve")
    ergebnis = tick(runtime)
    assert ergebnis.code == "awaiting_send_approval", ergebnis
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    return _Lage(application_id, runtime, dienst)


def test_bilanz_hat_nur_nullen_und_kein_not_aus() -> None:
    assert BILANZ() == BILANZ(0, 0, 0, 0, 0, 0, False)
    with pytest.raises(FrozenInstanceError):
        BILANZ().fehler = 1  # type: ignore[misc]


def test_ohne_bewerbungen_nichts_zu_tun(repo: ZentraleRepository, uhr: _Uhr) -> None:
    assert _schritt(repo, uhr, JETZT) == BILANZ()
    assert _schritt(repo, uhr, JETZT, not_aus=True) == BILANZ(not_aus=True)


def test_schritt_ohne_zeitzone(repo: ZentraleRepository, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)

    with pytest.raises(ValueError):
        autonomie.autonom_schritt(repo, jetzt=datetime(2026, 10, 30, 8, 0), not_aus=False)

    assert _ereignisse(repo, application_id, autonomie.BEREIT) == []
    assert repo.connection.in_transaction is False


def test_verfallen_ist_die_konstante_aus_freigaben() -> None:
    assert autonomie.VERFALLEN == freigaben.VERFALLEN == "autonom.verfallen"


# --- Unterlagen freigeben -----------------------------------------------------------------


def test_vor_ablauf_nichts(repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    assert _schritt(repo, uhr, JETZT) == BILANZ(vermerkt=1)

    bilanz = _schritt(repo, uhr, JETZT + timedelta(hours=3, minutes=59))

    assert bilanz.freigegeben == 0
    assert bilanz == BILANZ()
    assert _kommandos(repo, "documents.approve") == []
    assert _verbucht(repo, application_id) == []
    assert _lebendig(repo, application_id, "documents") == 3


def test_nach_vier_stunden_unterlagen_frei(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _schritt(repo, uhr, JETZT)

    bilanz = _schritt(repo, uhr, FAELLIG)

    assert bilanz.freigegeben == 1
    assert bilanz == BILANZ(freigegeben=1)
    (kommando,) = _kommandos(repo, "documents.approve")
    assert kommando.application_id == application_id
    assert _verbucht(repo, application_id) == [("documents.approve", "zentrale:autonom")]
    (bestaetigt,) = _ereignisse(repo, application_id, "versand.ziel_bestaetigt")
    assert (bestaetigt.actor, bestaetigt.payload) == (
        "zentrale:autonom",
        {"fassung": 1, "kanal": "email", "an": ADRESSE},
    )
    # Felix' Mail-Links wirken nicht mehr, und die Tagesgrenze zaehlt die Freigabe (der Akteur
    # im `approval.consumed` ist genau `AKTEUR_AUTONOM`).
    assert _lebendig(repo, application_id, "documents") == 0
    assert autonomie.heute_vergeben(repo, jetzt=FAELLIG) == 1
    assert autonomie.heute_vergeben(repo, jetzt=FAELLIG, ausser=application_id) == 0


def test_zweimal_laufen_einmal_freigegeben(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _schritt(repo, uhr, JETZT)
    assert _schritt(repo, uhr, FAELLIG).freigegeben == 1

    zweiter = _schritt(repo, uhr, FAELLIG + timedelta(minutes=1))

    assert (zweiter.freigegeben, zweiter.fehler) == (0, 0)
    assert zweiter == BILANZ()
    assert len(_kommandos(repo, "documents.approve")) == 1
    assert _verbucht(repo, application_id) == [("documents.approve", "zentrale:autonom")]
    assert len(_ereignisse(repo, application_id, "versand.ziel_bestaetigt")) == 1


def test_nicht_hermes_wird_nie_autonom_freigegeben(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, entwurf_von="betreiber")

    assert _schritt(repo, uhr, JETZT) == BILANZ()
    assert _schritt(repo, uhr, FAELLIG) == BILANZ()
    assert _schritt(repo, uhr, FAELLIG + timedelta(days=30)) == BILANZ()

    assert _verbucht(repo, application_id) == []


def test_offene_fragen_halten_die_freigabe_an(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=("Umzug möglich?",))
    assert _schritt(repo, uhr, JETZT) == BILANZ()
    assert _schritt(repo, uhr, FAELLIG) == BILANZ()

    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=1, antworten=[("f1", "Ja")], von="felix"
    )
    # Mit der Antwort laufen die vier Stunden an; vorher gab es keinen Vermerk.
    antwort_am = FAELLIG + timedelta(hours=1)
    assert _schritt(repo, uhr, antwort_am) == BILANZ(vermerkt=1)
    assert _schritt(repo, uhr, antwort_am + timedelta(hours=3, minutes=59)) == BILANZ()
    assert _schritt(repo, uhr, antwort_am + timedelta(hours=4)) == BILANZ(freigegeben=1)


def test_neues_ziel_vor_ablauf_beginnt_die_vier_stunden_neu(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, auch_in_anzeige=("bewerbung@acme.de",))
    assert _schritt(repo, uhr, JETZT) == BILANZ(vermerkt=1)
    # Felix stellt das Ziel um, kurz bevor die vier Stunden um sind.
    versandziel_setzen(
        repo, application_id, kanal="email", an="bewerbung@acme.de", quelle="pult", von="felix"
    )

    umgestellt = _schritt(repo, uhr, FAELLIG)

    assert umgestellt == BILANZ(vermerkt=1)
    assert _kommandos(repo, "documents.approve") == []
    assert _schritt(repo, uhr, FAELLIG + timedelta(hours=3, minutes=59)) == BILANZ()
    assert _schritt(repo, uhr, FAELLIG + timedelta(hours=4)) == BILANZ(freigegeben=1)
    (bestaetigt,) = _ereignisse(repo, application_id, "versand.ziel_bestaetigt")
    assert bestaetigt.payload["an"] == "bewerbung@acme.de"


def test_ziel_zwischen_pruefung_und_freigabe_geaendert(
    repo: ZentraleRepository,
    tmp_path: Path,
    uhr: _Uhr,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Der Waechter prueft das Ziel noch einmal unter der Schreibsperre: Wer es zwischen der
    Bereitschaft und dem Verbrauch umstellt, bekommt keine Freigabe fuer die alte Adresse. Das ist
    kein Fehler und keine Tagesgrenze, und das Log nennt nur den festen Grund."""
    application_id = hermes_fassung_anlegen(repo, tmp_path, auch_in_anzeige=("bewerbung@acme.de",))
    _schritt(repo, uhr, JETZT)
    echt = freigaben.autonom_unterlagen_freigeben

    def umgestellt(*args: object, **werte: object):
        versandziel_setzen(
            repo, application_id, kanal="email", an="bewerbung@acme.de", quelle="pult", von="felix"
        )
        return echt(*args, **werte)  # type: ignore[arg-type]

    monkeypatch.setattr(freigaben, "autonom_unterlagen_freigeben", umgestellt)
    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.autonomie")

    assert _schritt(repo, uhr, FAELLIG) == BILANZ()

    assert _verbucht(repo, application_id) == []
    assert _lebendig(repo, application_id, "documents") == 3
    assert application_id in caplog.text and "versandziel_geaendert" in caplog.text
    assert "bewerbung@acme.de" not in caplog.text and ADRESSE not in caplog.text


def test_felix_stoppt_vor_ablauf(repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _schritt(repo, uhr, JETZT)
    uhr.jetzt = JETZT + timedelta(hours=1)
    _felix(repo, application_id, "reject")

    # Das Kommando von Felix steht an, die Bewerbung wartet formal noch: kein Fehler, nichts.
    assert _schritt(repo, uhr, FAELLIG) == BILANZ()
    assert [k.command_type for k in repo.list_pending_commands()] == ["application.archive"]

    # Danach archiviert die Runtime sie, und auch dann bleibt es still.
    ergebnis = tick(
        werkstatt_runtime(repo, artefakte_wurzel(tmp_path), profil_pfad(tmp_path))
    )
    assert ergebnis.code == "completed"
    assert _schritt(repo, uhr, FAELLIG + timedelta(days=30)) == BILANZ()
    assert _verbucht(repo, application_id) == [("application.archive", "sales-ui:felix")]


def test_felix_gibt_im_pult_frei_die_autonomie_fasst_nichts_an(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path)
    _schritt(repo, uhr, JETZT)
    uhr.jetzt = JETZT + timedelta(hours=1)
    _felix(repo, application_id, "approve")

    assert _schritt(repo, uhr, FAELLIG) == BILANZ()

    assert _verbucht(repo, application_id) == [("documents.approve", "sales-ui:felix")]


# --- Tagesgrenze --------------------------------------------------------------------------


def test_tagesgrenze_fuenf(repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr) -> None:
    bewerbungen = [_firma(repo, tmp_path, nr) for nr in range(1, 8)]
    assert _schritt(repo, uhr, JETZT) == BILANZ(vermerkt=7)

    # Am 30.10. werden sieben Bewerbungen faellig: fuenf gehen, zwei warten.
    erster = _schritt(repo, uhr, FAELLIG)
    assert (erster.freigegeben, erster.tagesgrenze) == (5, 2)
    assert erster == BILANZ(freigegeben=5, tagesgrenze=2)
    # Die aeltesten zuerst.
    assert [bool(_verbucht(repo, a)) for a in bewerbungen] == [True] * 5 + [False] * 2
    assert len(_kommandos(repo, "documents.approve")) == 5

    # Am selben Tag spaeter, bis 23:59 Berlin: weiter 0 und 2 (die fuenf sind schon entschieden).
    spaeter = _schritt(repo, uhr, _utc(2026, 10, 30, 22, 59))
    assert (spaeter.freigegeben, spaeter.tagesgrenze) == (0, 2)
    assert spaeter == BILANZ(tagesgrenze=2)

    # Am 31.10. ab 00:00 Berlin (23:00 UTC) gilt ein neuer Tag: die zwei gehen.
    naechster = _schritt(repo, uhr, _utc(2026, 10, 30, 23, 0))
    assert naechster == BILANZ(freigegeben=2)
    assert [bool(_verbucht(repo, a)) for a in bewerbungen] == [True] * 7
    assert len(_kommandos(repo, "documents.approve")) == 7
    assert _schritt(repo, uhr, _utc(2026, 10, 31, 12, 0)) == BILANZ()


def test_tagesgrenze_zaehlt_auch_felix_versaende(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    """Die Grenze zaehlt jeden Mail-Versand des Tages, auch den von Felix freigegebenen; sie bremst
    aber nur die Autonomie."""
    fremde = [_bewerbung(repo, nr) for nr in range(1, 4)]
    for fremd in fremde:
        _verbraucht(repo, fremd, "send.approve", FAELLIG - timedelta(hours=1))
    for nr in range(4, 8):
        _firma(repo, tmp_path, nr)
    _schritt(repo, uhr, JETZT)

    assert _schritt(repo, uhr, FAELLIG) == BILANZ(freigegeben=2, tagesgrenze=2)


def test_tagesgrenze_im_schritt_ueber_mitternacht(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    """Beginnt der Schritt vor Mitternacht (Berlin) und stehen die Zeiten seiner Freigaben schon
    hinter ihr, zaehlt er trotzdem, was er selbst vergeben hat: Er gibt nicht sieben statt fuenf
    frei, nur weil die ersten Freigaben auf dem naechsten Tag verbucht sind."""
    for nr in range(1, 8):
        _firma(repo, tmp_path, nr)
    _schritt(repo, uhr, JETZT)
    uhr.jetzt = _utc(2026, 10, 30, 23, 0, 1)  # 00:00:01 Berlin, 31.10.

    bilanz = autonomie.autonom_schritt(repo, jetzt=_utc(2026, 10, 30, 22, 59, 59), not_aus=False)

    assert bilanz == BILANZ(freigegeben=5, tagesgrenze=2)
    # Verbucht sind die fuenf auf dem 31.10.; dort sind auch sie schon voll.
    assert autonomie.heute_vergeben(repo, jetzt=_utc(2026, 10, 31, 8, 0)) == 5
    assert _schritt(repo, uhr, _utc(2026, 10, 31, 8, 0)) == BILANZ(tagesgrenze=2)


def test_tagesgrenze_gestern_zaehlt_heute_nicht(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    for nr in range(1, 6):
        _verbraucht(repo, _bewerbung(repo, nr), "send.approve", _utc(2026, 10, 30, 20, nr))
    _firma(repo, tmp_path, 6)
    assert _schritt(repo, uhr, _utc(2026, 10, 30, 18, 0)) == BILANZ(vermerkt=1)

    # Faellig um 22:00 UTC (23:00 Berlin), aber heute sind fuenf vergeben ...
    assert _schritt(repo, uhr, _utc(2026, 10, 30, 22, 0)) == BILANZ(tagesgrenze=1)
    # ... und eine Stunde spaeter beginnt in Berlin der naechste Tag.
    assert _schritt(repo, uhr, _utc(2026, 10, 30, 23, 0)) == BILANZ(freigegeben=1)


# --- Not-Aus ------------------------------------------------------------------------------


def test_not_aus_haelt_alles(repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr) -> None:
    faellig = hermes_fassung_anlegen(repo, tmp_path)
    ablaufend = _firma(repo, tmp_path, 2, fragen=("Umzug möglich?",))
    # Die Pruefnotiz der Fragen traegt die Wanduhr; darum beginnt dieser Test mit ihr.
    start = datetime.now(timezone.utc)
    assert _schritt(repo, uhr, start) == BILANZ(vermerkt=1)
    neu = _firma(repo, tmp_path, 3)
    ablauf = _seit(repo, ablaufend) + timedelta(days=7)

    bilanz = _schritt(repo, uhr, ablauf, not_aus=True)

    assert bilanz.freigegeben == 0 and bilanz.versendet == 0 and bilanz.not_aus is True
    # Vermerken und Verfall laufen weiter.
    assert bilanz == BILANZ(vermerkt=1, verfallen=1, not_aus=True)
    assert _verbucht(repo, faellig) == []
    assert _ereignisse(repo, neu, autonomie.BEREIT) != []
    assert [k.application_id for k in _kommandos(repo, "application.archive")] == [ablaufend]

    # Nach dem Loesen geht die faellige Bewerbung raus (die neue wartet ihre vier Stunden ab).
    geloest = _schritt(repo, uhr, ablauf + timedelta(minutes=1))
    assert geloest == BILANZ(freigegeben=1)
    assert _verbucht(repo, faellig) == [("documents.approve", "zentrale:autonom")]


def test_not_aus_haelt_die_versandfreigabe(
    repo: ZentraleRepository,
    tmp_path: Path,
    uhr: _Uhr,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)

    bilanz = _schritt(repo, uhr, FAELLIG + timedelta(minutes=5), not_aus=True)

    assert bilanz == BILANZ(not_aus=True)
    assert _kommandos(repo, "send.approve") == []
    assert _lebendig(repo, lage.application_id, "send") == 2
    assert _schritt(repo, uhr, FAELLIG + timedelta(minutes=6)) == BILANZ(versendet=1)


# --- Versand-Freigabe ---------------------------------------------------------------------


def test_versand_nach_autonomer_unterlagenfreigabe(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)
    application_id = lage.application_id

    bilanz = _schritt(repo, uhr, FAELLIG + timedelta(minutes=5))

    assert bilanz.versendet == 1
    assert bilanz == BILANZ(versendet=1)
    (kommando,) = _kommandos(repo, "send.approve")
    assert kommando.application_id == application_id
    assert _verbucht(repo, application_id) == [
        ("documents.approve", "zentrale:autonom"),
        ("send.approve", "zentrale:autonom"),
    ]
    queued = [e for e in repo.list_events(application_id) if e.event_type == "command.queued"]
    assert [(e.payload["command_type"], e.actor) for e in queued][-1] == (
        "send.approve",
        "zentrale:autonom",
    )
    assert _lebendig(repo, application_id, "send") == 0
    # Zweimal laufen: keine zweite Freigabe (auch nicht nach einem Absturz dazwischen).
    assert _schritt(repo, uhr, FAELLIG + timedelta(minutes=6)) == BILANZ()
    assert len(_kommandos(repo, "send.approve")) == 1
    # Die Bewerbung zaehlt fuer den Tag einmal, nicht je Freigabe.
    assert autonomie.heute_vergeben(repo, jetzt=FAELLIG) == 1

    # Die Runtime nimmt die Freigabe an und versendet genau einmal ueber den Mail-Weg.
    ergebnis = tick(lage.runtime)
    assert ergebnis.code == "completed", ergebnis
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None and bewerbung.status is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, probe),) = lage.dienst.aufrufe
    assert (auftrag.an, probe) == (ADRESSE, False)
    assert _schritt(repo, uhr, FAELLIG + timedelta(minutes=7)) == BILANZ()


def test_versand_nicht_fuer_pult_freigabe(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hat Felix die Unterlagen im Pult freigegeben, laeuft der Versand ueber seinen Weg
    (`betrieb.pult_versand_freigeben`); die Autonomie fasst ihn nicht an."""
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr, wer="felix")

    bilanz = _schritt(repo, uhr, FAELLIG + timedelta(minutes=5))

    assert bilanz == BILANZ()
    assert _kommandos(repo, "send.approve") == []
    assert _lebendig(repo, lage.application_id, "send") == 2
    assert _verbucht(repo, lage.application_id) == [("documents.approve", "sales-ui:felix")]


def test_versand_ziel_geaendert_haelt_an(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    lage = _bis_zur_absendefreigabe(
        repo, tmp_path, monkeypatch, uhr, auch_in_anzeige=("bewerbung@acme.de",)
    )
    # Felix setzt ein anderes Ziel, nachdem die Autonomie die Unterlagen freigab.
    versandziel_setzen(
        repo, lage.application_id, kanal="email", an="bewerbung@acme.de", quelle="pult", von="felix"
    )

    bilanz = _schritt(repo, uhr, FAELLIG + timedelta(minutes=5))

    assert bilanz.versendet == 0 and bilanz.fehler == 0
    assert bilanz == BILANZ()
    assert _kommandos(repo, "send.approve") == []
    # Die Versand-Freigabe bleibt lebendig: Felix kann sie im Pult entscheiden.
    assert _lebendig(repo, lage.application_id, "send") == 2
    assert lage.dienst.aufrufe == []


def test_versand_ziel_gleiche_adresse_neu_gesetzt_haelt_an(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auch ein neues Ziel mit derselben Adresse nimmt der Autonomie die Bestaetigung."""
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)
    versandziel_setzen(
        repo, lage.application_id, kanal="email", an=ADRESSE, quelle="pult", von="felix"
    )

    assert _schritt(repo, uhr, FAELLIG + timedelta(minutes=5)) == BILANZ()
    assert _kommandos(repo, "send.approve") == []


def test_versand_tagesgrenze(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)
    jetzt = FAELLIG + timedelta(hours=1)
    # Heute sind schon fuenf andere Bewerbungen vergeben.
    for nr in range(1, 6):
        _verbraucht(repo, _bewerbung(repo, nr), "send.approve", jetzt - timedelta(minutes=nr))

    bilanz = _schritt(repo, uhr, jetzt)

    assert bilanz == BILANZ(tagesgrenze=1)
    assert _kommandos(repo, "send.approve") == []
    assert _lebendig(repo, lage.application_id, "send") == 2

    # Bis zum naechsten Berliner Tag (31.10., 00:00 = 23:00 UTC am 30.10.) bleibt sie liegen.
    assert _schritt(repo, uhr, _utc(2026, 10, 30, 22, 59)) == BILANZ(tagesgrenze=1)
    assert _schritt(repo, uhr, _utc(2026, 10, 30, 23, 0)) == BILANZ(versendet=1)
    assert [k.application_id for k in _kommandos(repo, "send.approve")] == [lage.application_id]


def test_versand_vier_andere_lassen_den_fuenften_zu(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)
    jetzt = FAELLIG + timedelta(hours=1)
    for nr in range(1, 5):
        _verbraucht(repo, _bewerbung(repo, nr), "send.approve", jetzt - timedelta(minutes=nr))

    assert _schritt(repo, uhr, jetzt) == BILANZ(versendet=1)
    assert [k.application_id for k in _kommandos(repo, "send.approve")] == [lage.application_id]


def test_versand_geht_den_neuen_freigaben_voran(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Was gestern freigegeben wurde und auf den Versand wartet, kommt vor neuen
    Unterlagenfreigaben desselben Schritts: Bei vier anderen Versaenden heute geht die wartende
    raus, die neue bleibt liegen (andersherum bekaeme die neue den fuenften Platz)."""
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)  # freigegeben am 30.10.
    neu = _firma(repo, tmp_path, 9)
    # Am Morgen des 31.10. unter Not-Aus: nur vermerken, nichts geht raus.
    assert _schritt(repo, uhr, _utc(2026, 10, 31, 5, 0), not_aus=True) == BILANZ(
        vermerkt=1, not_aus=True
    )
    jetzt = _utc(2026, 10, 31, 10, 0)  # `neu` ist seit 09:00 faellig
    for nr in range(1, 5):
        _verbraucht(repo, _bewerbung(repo, nr), "send.approve", jetzt - timedelta(minutes=nr))

    bilanz = _schritt(repo, uhr, jetzt)

    assert bilanz == BILANZ(versendet=1, tagesgrenze=1)
    assert [k.application_id for k in _kommandos(repo, "send.approve")] == [lage.application_id]
    assert _verbucht(repo, neu) == []


# --- Verfall ------------------------------------------------------------------------------


def test_verfall_nach_sieben_tagen(repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    seit = _seit(repo, application_id)

    # Seit 6 Tagen und 23 Stunden: nichts.
    fast = _schritt(repo, uhr, seit + timedelta(days=6, hours=23))
    assert fast.verfallen == 0
    assert fast == BILANZ()
    assert _kommandos(repo, "application.archive") == []

    # Seit 7 Tagen: archiviert, mit Grund.
    soweit = _schritt(repo, uhr, seit + timedelta(days=7))
    assert soweit.verfallen == 1
    assert soweit == BILANZ(verfallen=1)
    (kommando,) = _kommandos(repo, "application.archive")
    assert kommando.application_id == application_id
    (verfallen,) = _ereignisse(repo, application_id, autonomie.VERFALLEN)
    assert verfallen.actor == "zentrale:autonom"
    assert verfallen.payload == {"fassung": 1, "grund": "offene_fragen_verfallen"}
    assert verfallen.payload["grund"] == "offene_fragen_verfallen"
    assert _verbucht(repo, application_id) == [("application.archive", "zentrale:autonom")]
    assert _lebendig(repo, application_id, "documents") == 0

    # Zweimal laufen: kein zweiter Verfall, kein Fehler.
    assert _schritt(repo, uhr, seit + timedelta(days=7, minutes=1)) == BILANZ()
    assert len(_ereignisse(repo, application_id, autonomie.VERFALLEN)) == 1

    # Die Runtime archiviert; danach ist die Bewerbung nicht mehr wartend.
    ergebnis = tick(werkstatt_runtime(repo, artefakte_wurzel(tmp_path), profil_pfad(tmp_path)))
    assert ergebnis.code == "completed"
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None and bewerbung.status is ApplicationStatus.ARCHIVIERT
    assert _schritt(repo, uhr, seit + timedelta(days=30)) == BILANZ()


def test_verfall_nur_mit_offenen_fragen(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    ohne_fragen = hermes_fassung_anlegen(repo, tmp_path)
    beantwortet = _firma(repo, tmp_path, 2, fragen=("Umzug möglich?",))
    fremd = _firma(repo, tmp_path, 3, fragen=("Umzug möglich?",), entwurf_von="betreiber")
    pruefnotiz.antworten_erfassen(
        repo, beantwortet, fassung=1, antworten=[("f1", "Ja")], von="felix"
    )
    spaet = datetime.now(timezone.utc) + timedelta(days=8)

    bilanz = _schritt(repo, uhr, spaet)

    # Nichts verfaellt: Die Bewerbung ohne Fragen und die beantwortete wurden bereit (vermerkt),
    # die mit Betreiber-Entwurf ist keine Sache der Autonomie.
    assert bilanz == BILANZ(vermerkt=2)
    assert _kommandos(repo, "application.archive") == []
    assert _ereignisse(repo, fremd, autonomie.VERFALLEN) == []
    assert _ereignisse(repo, ohne_fragen, autonomie.VERFALLEN) == []
    assert _ereignisse(repo, beantwortet, autonomie.VERFALLEN) == []


def test_verfall_teilweise_beantwortet_laeuft_weiter(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    pruefnotiz.antworten_erfassen(
        repo, application_id, fassung=1, antworten=[("f1", "Fuenf Jahre")], von="felix"
    )

    bilanz = _schritt(repo, uhr, _seit(repo, application_id) + timedelta(days=7))

    assert bilanz == BILANZ(verfallen=1)


def test_verfall_laeuft_auch_unter_not_aus(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr
) -> None:
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)

    bilanz = _schritt(repo, uhr, _seit(repo, application_id) + timedelta(days=7), not_aus=True)

    assert bilanz == BILANZ(verfallen=1, not_aus=True)


@pytest.mark.parametrize("teil", ["unterlagen", "verfall"])
def test_neuere_fassung_erbt_weder_vermerk_noch_verfall(
    repo: ZentraleRepository,
    tmp_path: Path,
    uhr: _Uhr,
    monkeypatch: pytest.MonkeyPatch,
    teil: str,
) -> None:
    """Vermerk (vier Stunden) und offene Fragen gehoeren zu einer Fassung. Wechselt die Fassung
    zwischen dem Lesen der Bereitschaft und dem der Freigabe (hier: Die Bereitschaft nennt eine
    andere Fassung als die lebendige Freigabe), wird nichts verbraucht."""
    fragen = ("Umzug möglich?",) if teil == "verfall" else ()
    application_id = hermes_fassung_anlegen(repo, tmp_path, fragen=fragen)
    if teil == "unterlagen":
        _schritt(repo, uhr, JETZT)
        jetzt = FAELLIG
    else:
        jetzt = _seit(repo, application_id) + timedelta(days=7)
    echt = autonomie.bereitschaft

    def veraltet(repository: ZentraleRepository, kennung: str):
        return replace(echt(repository, kennung), fassung=0)

    monkeypatch.setattr(autonomie, "bereitschaft", veraltet)

    assert _schritt(repo, uhr, jetzt) == BILANZ()

    assert _verbucht(repo, application_id) == []
    assert _lebendig(repo, application_id, "documents") == 3


# --- Eine kaputte Bewerbung haelt die anderen nicht auf ------------------------------------


def test_eine_kaputte_bewerbung_haelt_die_anderen_nicht_auf(
    repo: ZentraleRepository,
    tmp_path: Path,
    uhr: _Uhr,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a = hermes_fassung_anlegen(repo, tmp_path)
    kaputt = _firma(repo, tmp_path, 2)
    c = _firma(repo, tmp_path, 3)
    echt = autonomie.bereitschaft

    def bereitschaft(repository: ZentraleRepository, application_id: str):
        if application_id == kaputt:
            raise RuntimeError("Firmentext, der nie ins Log darf")
        return echt(repository, application_id)

    monkeypatch.setattr(autonomie, "bereitschaft", bereitschaft)
    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.autonomie")

    # Die kaputte Bewerbung zaehlt einmal je Schritt, auch wenn mehrere Teile sie anfassen.
    assert _schritt(repo, uhr, JETZT) == BILANZ(vermerkt=2, fehler=1)
    assert _schritt(repo, uhr, FAELLIG) == BILANZ(freigegeben=2, fehler=1)

    assert _verbucht(repo, a) and _verbucht(repo, c)
    assert _verbucht(repo, kaputt) == []
    assert _ereignisse(repo, kaputt, autonomie.BEREIT) == []
    # Das Log nennt die Bewerbung und den Typnamen, nie den Text der Ausnahme.
    assert kaputt in caplog.text and "RuntimeError" in caplog.text
    assert "Firmentext" not in caplog.text


def test_bereit_vermerken_laesst_eine_kaputte_bewerbung_aus(
    repo: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kaputt = hermes_fassung_anlegen(repo, tmp_path)
    gut = _firma(repo, tmp_path, 2)
    echt = autonomie.bereitschaft

    def bereitschaft(repository: ZentraleRepository, application_id: str):
        if application_id == kaputt:
            raise RuntimeError("kaputt")
        return echt(repository, application_id)

    monkeypatch.setattr(autonomie, "bereitschaft", bereitschaft)

    assert autonomie.bereit_vermerken(repo, jetzt=JETZT) == 1

    assert len(_ereignisse(repo, gut, autonomie.BEREIT)) == 1
    assert _ereignisse(repo, kaputt, autonomie.BEREIT) == []


@pytest.mark.parametrize("fehler", [RuntimeError("x"), sqlite3.OperationalError("database is locked")])
def test_fehler_beim_freigeben_haelt_die_anderen_nicht_auf(
    repo: ZentraleRepository,
    tmp_path: Path,
    uhr: _Uhr,
    monkeypatch: pytest.MonkeyPatch,
    fehler: Exception,
) -> None:
    erste = hermes_fassung_anlegen(repo, tmp_path)
    zweite = _firma(repo, tmp_path, 2)
    _schritt(repo, uhr, JETZT)
    echt = freigaben.autonom_unterlagen_freigeben

    def freigeben(repository: ZentraleRepository, application_id: str, **werte: object):
        if application_id == erste:
            raise fehler
        return echt(repository, application_id, **werte)  # type: ignore[arg-type]

    monkeypatch.setattr(freigaben, "autonom_unterlagen_freigeben", freigeben)

    assert _schritt(repo, uhr, FAELLIG) == BILANZ(freigegeben=1, fehler=1)

    assert _verbucht(repo, erste) == []
    assert _verbucht(repo, zweite) == [("documents.approve", "zentrale:autonom")]
    assert repo.connection.in_transaction is False


def test_fehler_beim_versand_freigeben_haelt_den_schritt_nicht_auf(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    lage = _bis_zur_absendefreigabe(repo, tmp_path, monkeypatch, uhr)
    echt = freigaben.autonom_versand_freigeben

    def kaputt(*_args: object, **_werte: object):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(freigaben, "autonom_versand_freigeben", kaputt)
    jetzt = FAELLIG + timedelta(minutes=5)

    assert _schritt(repo, uhr, jetzt) == BILANZ(fehler=1)
    assert _kommandos(repo, "send.approve") == []

    # Beim naechsten Schritt klappt es; nichts blieb halb geschrieben.
    monkeypatch.setattr(freigaben, "autonom_versand_freigeben", echt)
    assert _schritt(repo, uhr, jetzt + timedelta(minutes=1)) == BILANZ(versendet=1)
    assert [k.application_id for k in _kommandos(repo, "send.approve")] == [lage.application_id]


def test_fehler_beim_verfall_haelt_die_anderen_nicht_auf(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    erste = hermes_fassung_anlegen(repo, tmp_path, fragen=FRAGEN)
    zweite = _firma(repo, tmp_path, 2, fragen=FRAGEN)
    echt = freigaben.autonom_ablehnen

    def ablehnen(repository: ZentraleRepository, application_id: str, **werte: object):
        if application_id == erste:
            raise RuntimeError("kaputt")
        return echt(repository, application_id, **werte)  # type: ignore[arg-type]

    monkeypatch.setattr(freigaben, "autonom_ablehnen", ablehnen)

    bilanz = _schritt(repo, uhr, _seit(repo, zweite) + timedelta(days=7))

    assert bilanz == BILANZ(verfallen=1, fehler=1)
    assert [k.application_id for k in _kommandos(repo, "application.archive")] == [zweite]


def test_unlesbare_liste_haelt_den_schritt_nicht_auf(
    repo: ZentraleRepository, tmp_path: Path, uhr: _Uhr, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_fassung_anlegen(repo, tmp_path)

    def kaputt(*_args: object, **_werte: object):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(autonomie, "_kennungen", kaputt)

    bilanz = _schritt(repo, uhr, FAELLIG)

    assert bilanz.fehler >= 1
    assert (bilanz.vermerkt, bilanz.freigegeben, bilanz.versendet, bilanz.verfallen) == (0, 0, 0, 0)
    assert repo.connection.in_transaction is False
