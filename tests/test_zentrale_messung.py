"""Messung je Bewerbung (A1, Task 6): was aus einer versendeten Bewerbung wurde - Bestaetigung,
Entscheidung oder keine Antwort, jeweils in Tagen ab dem Versand - und die Zusammenfassung
(Quote der Einladungen, Mediane, Anteil "keine Antwort", je Stellenart und je Stil-Stand)."""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot_hilfen import neue_bewerbung
from bewerbung.zentrale.agent_werkzeuge import BERICHT_EREIGNIS, MERKMALE, STELLENARTEN
from bewerbung.zentrale.antworten import (
    EINGEORDNET,
    KEINE,
    einordnen,
    keine_antwort_setzen,
    mail_melden,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.messung import UNBEKANNT, Verlauf, verlaeufe, zusammenfassung
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication

# Sonntag 23:30 UTC ist in Berlin (MEZ, nach der Zeitumstellung am 25.10.) schon Montag 00:30.
T = datetime(2026, 10, 25, 23, 30, tzinfo=timezone.utc)
BERLIN = timezone(timedelta(hours=1))

_MAIL_NUMMER = itertools.count(1)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


# --- Bausteine ------------------------------------------------------------------------


def _effekt(
    repo: ZentraleRepository,
    application_id: str,
    gesendet: datetime,
    *,
    schluessel: int,
    art: str = "send",
    zustand: str = "completed",
) -> None:
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    stempel = gesendet.isoformat()
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO effects (effect_key, application_id, run_id, effect_type, binding_sha256, "
            "state, receipt_ref, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"sha256:{schluessel:064x}",
                application_id,
                bewerbung.run_id,
                art,
                f"sha256:{schluessel + 1000:064x}",
                zustand,
                f"receipt-{schluessel}",
                stempel,
                stempel,
            ),
        )


def _versendet(
    repo: ZentraleRepository,
    nr: int,
    gesendet: datetime = T,
    *,
    status: str = "versendet",
    effekt_art: str = "send",
    effekt_zustand: str = "completed",
    kanal: str = "email",
) -> str:
    """Eine Bewerbung mit Versand-Effekt zur Zeit `gesendet`, wie `finish_send_effect` ihn laesst."""
    application_id = neue_bewerbung(
        repo,
        firma=f"Firma{nr} GmbH",
        url=f"https://jobs.example.test/stelle/{nr}",
        kanal=kanal,
    )
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET status = ? WHERE application_id = ?", (status, application_id)
        )
    _effekt(repo, application_id, gesendet, schluessel=nr, art=effekt_art, zustand=effekt_zustand)
    return application_id


def _ereignis(
    repo: ZentraleRepository,
    application_id: str,
    ereignis: str,
    nutzlast: dict[str, object],
    akteur: str = "hermes",
) -> None:
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    repo.append_event(application_id, bewerbung.run_id, ereignis, akteur, nutzlast)


def _antwort(
    repo: ZentraleRepository,
    application_id: str,
    art: str,
    datum: datetime,
    zitat: str = "Zitat aus der Mail",
    feedback_zitat: object = None,
) -> None:
    """Das Ereignis, das `antworten.einordnen` an die Bewerbung schreibt (`feedback_zitat` nur,
    wenn die Einordnung eines nennt)."""
    nutzlast: dict[str, object] = {
        "mail_id": next(_MAIL_NUMMER),
        "art": art,
        "zitat": zitat,
        "datum": datum.isoformat(),
        "postfach": "gmail",
    }
    if feedback_zitat is not None:
        nutzlast["feedback_zitat"] = feedback_zitat
    _ereignis(repo, application_id, EINGEORDNET, nutzlast)


def _bericht(
    repo: ZentraleRepository, application_id: str, *, stellenart: object, score: object = 4.0
) -> None:
    _ereignis(
        repo,
        application_id,
        BERICHT_EREIGNIS,
        {
            "lauf_id": "lauf-1",
            "score": score,
            "bericht": "Passt gut.",
            "groesste_luecke": "",
            "absagegrund": None,
            "stellenart": stellenart,
        },
    )


def _merkmale(repo: ZentraleRepository, application_id: str, woerter: object, stil_stand: object) -> None:
    _ereignis(repo, application_id, MERKMALE, {"woerter": woerter, "stil_stand": stil_stand})


def _keine(repo: ZentraleRepository, application_id: str, gesendet: datetime) -> None:
    _ereignis(
        repo, application_id, KEINE, {"gesendet_am": gesendet.isoformat()}, akteur="zentrale"
    )


def _melden_und_einordnen(
    repo: ZentraleRepository, application_id: str, art: str, datum: datetime, nr: int
) -> None:
    """Der echte Weg: Sales meldet die Mail, Hermes ordnet sie ein."""
    message_id = f"<{art}-{nr}@firma.example>"
    mail_melden(
        repo,
        postfach="gmail",
        message_id=message_id,
        von="personal@firma.example",
        an="felix@example.org",
        betreff="Ihre Bewerbung",
        datum=datum.isoformat(),
        text="Wir melden uns mit einer Antwort.",
        kalender=None,
        kandidaten=[application_id],
    )
    mail_id = repo.connection.execute(
        "SELECT mail_id FROM antwort_mails WHERE message_id = ?", (message_id,)
    ).fetchone()["mail_id"]
    einordnen(
        repo, mail_id, art=art, application_id=application_id, zitat="Wir melden uns"
    )


def _verlauf(repo: ZentraleRepository, application_id: str) -> Verlauf:
    return next(v for v in verlaeufe(repo) if v.application_id == application_id)


# --- Verlauf --------------------------------------------------------------------------


def test_verlauf_bestaetigung_dann_absage_tage(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _bericht(repo, application_id, stellenart="ai_developer", score=3.8)
    _merkmale(repo, application_id, 312, "sha256:aaa")
    # Die Mails tragen die Zeit der Firma, hier mit der Zone Berlins.
    _antwort(repo, application_id, "eingangsbestaetigung", (T + timedelta(hours=6)).astimezone(BERLIN))
    _antwort(repo, application_id, "absage", (T + timedelta(days=3, hours=12)).astimezone(BERLIN))
    _antwort(repo, application_id, "feedback", T + timedelta(days=4), "Wirkte zu förmlich.")

    assert verlaeufe(repo) == [
        Verlauf(
            application_id=application_id,
            firma="Firma1 GmbH",
            rolle="Automation Engineer (m/w/d)",
            stellenart="ai_developer",
            score=3.8,
            kanal="email",
            woerter=312,
            stil_stand="sha256:aaa",
            gesendet_am="2026-10-25T23:30:00+00:00",
            wochentag=0,
            bestaetigt_nach_tagen=0.25,
            entscheidung="absage",
            entscheidung_nach_tagen=3.5,
            feedback=("Wirkte zu förmlich.",),
        )
    ]


def test_verlauf_kanal_firma_und_rolle_der_bewerbung(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1, kanal="portal")

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.kanal, verlauf.firma, verlauf.rolle) == (
        "portal",
        "Firma1 GmbH",
        "Automation Engineer (m/w/d)",
    )


def test_wochentag_ist_der_in_berlin(repo: ZentraleRepository) -> None:
    sonntag_utc = _versendet(repo, 1, datetime(2026, 10, 25, 23, 30, tzinfo=timezone.utc))
    samstag_utc = _versendet(repo, 2, datetime(2026, 10, 24, 23, 30, tzinfo=timezone.utc))
    mittag = _versendet(repo, 3, datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc))

    # 23:30 UTC ist in Berlin 00:30 des Folgetags.
    assert _verlauf(repo, sonntag_utc).wochentag == 0  # Montag
    assert _verlauf(repo, samstag_utc).wochentag == 6  # Sonntag
    assert _verlauf(repo, mittag).wochentag == 2  # Mittwoch


def test_ohne_antworten_ist_die_bewerbung_offen(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.bestaetigt_nach_tagen, verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == (
        None,
        "offen",
        None,
    )
    assert verlauf.feedback == ()


@pytest.mark.parametrize("art", ["rueckfrage", "feedback", "unklar", "fremd", "eingangsbestaetigung"])
def test_nur_absage_einladung_testaufgabe_entscheiden(repo: ZentraleRepository, art: str) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, art, T + timedelta(days=2))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("offen", None)


@pytest.mark.parametrize("art", ["absage", "einladung", "testaufgabe"])
def test_jede_entscheidung_mit_tagen(repo: ZentraleRepository, art: str) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, art, T + timedelta(days=2, hours=6))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == (art, 2.25)


def test_die_fruehste_entscheidung_zaehlt(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    # Die spaetere Absage wurde zuerst eingeordnet; entscheidend ist, was die Firma zuerst schrieb.
    _antwort(repo, application_id, "absage", T + timedelta(days=10))
    _antwort(repo, application_id, "einladung", T + timedelta(days=3))
    _antwort(repo, application_id, "testaufgabe", T + timedelta(days=5))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("einladung", 3.0)


def test_die_fruehste_bestaetigung_zaehlt(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, "eingangsbestaetigung", T + timedelta(days=2))
    _antwort(repo, application_id, "eingangsbestaetigung", T + timedelta(days=1))
    _antwort(repo, application_id, "absage", T + timedelta(days=9))

    verlauf = _verlauf(repo, application_id)

    assert verlauf.bestaetigt_nach_tagen == 1.0


def test_bestaetigung_nach_der_entscheidung_zaehlt_weiter(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, "absage", T + timedelta(days=1))
    _antwort(repo, application_id, "eingangsbestaetigung", T + timedelta(days=2))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.bestaetigt_nach_tagen, verlauf.entscheidung_nach_tagen) == (2.0, 1.0)


def test_feedback_aelteste_zuerst_auch_ohne_entscheidung(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, "feedback", T + timedelta(days=6), "Zweites Zitat.")
    _antwort(repo, application_id, "feedback", T + timedelta(days=4), "Erstes Zitat.")

    verlauf = _verlauf(repo, application_id)

    assert verlauf.feedback == ("Erstes Zitat.", "Zweites Zitat.")
    assert verlauf.entscheidung == "offen"


def test_feedback_zitat_der_einordnungen_kommt_ins_feedback(repo: ZentraleRepository) -> None:
    """Die Begruendung einer Absage (oder einer anderen Antwort) steht neben den Zitaten der Mails
    der Art `feedback`, in der Reihenfolge der Mails (nach ihrem `datum`)."""
    application_id = _versendet(repo, 1)
    _antwort(
        repo, application_id, "absage", T + timedelta(days=5), "Leider eine Absage.",
        feedback_zitat="Das Anschreiben war zu allgemein.",
    )
    _antwort(repo, application_id, "feedback", T + timedelta(days=6), "Wirkte zu förmlich.")
    _antwort(
        repo, application_id, "rueckfrage", T + timedelta(days=2), "Bitte senden Sie Zeugnisse.",
        feedback_zitat="Der Lebenslauf wirkte lueckenhaft.",
    )
    _antwort(repo, application_id, "eingangsbestaetigung", T + timedelta(days=1), "Danke.")

    verlauf = _verlauf(repo, application_id)

    assert verlauf.feedback == (
        "Der Lebenslauf wirkte lueckenhaft.",
        "Das Anschreiben war zu allgemein.",
        "Wirkte zu förmlich.",
    )
    assert verlauf.entscheidung == "absage"


def test_feedback_zitat_gleich_dem_zitat_der_feedback_mail_nur_einmal(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _antwort(
        repo, application_id, "feedback", T + timedelta(days=4), "Wirkte zu förmlich.",
        feedback_zitat="Wirkte zu förmlich.",
    )

    assert _verlauf(repo, application_id).feedback == ("Wirkte zu förmlich.",)


def test_gleiches_feedback_zitat_zweier_mails_steht_zweimal_da(repo: ZentraleRepository) -> None:
    """Nur innerhalb einer Mail wird zusammengelegt; zwei Mails mit derselben Rueckmeldung sind zwei."""
    application_id = _versendet(repo, 1)
    for tag in (4, 5):
        _antwort(
            repo, application_id, "rueckfrage", T + timedelta(days=tag), "Bitte Zeugnisse.",
            feedback_zitat="Der Lebenslauf war zu lang.",
        )

    assert _verlauf(repo, application_id).feedback == ("Der Lebenslauf war zu lang.",) * 2


@pytest.mark.parametrize("wert", [5, ["x"], {"a": 1}, "", "  "])
def test_feedback_zitat_das_kein_text_ist_wird_uebergangen(repo: ZentraleRepository, wert: object) -> None:
    application_id = _versendet(repo, 1)
    _antwort(repo, application_id, "absage", T + timedelta(days=4), "Absage.", feedback_zitat=wert)

    verlauf = _verlauf(repo, application_id)

    assert verlauf.feedback == ()
    assert verlauf.entscheidung == "absage"


def test_tage_sind_nie_negativ(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    # Eine Uhr, die vorgeht: Die Mail traegt ein Datum vor dem Versand.
    _antwort(repo, application_id, "eingangsbestaetigung", T - timedelta(hours=1))
    _antwort(repo, application_id, "absage", T - timedelta(days=1))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.bestaetigt_nach_tagen, verlauf.entscheidung_nach_tagen) == (0.0, 0.0)


def test_ereignisse_anderer_bewerbungen_zaehlen_nicht(repo: ZentraleRepository) -> None:
    eins = _versendet(repo, 1)
    zwei = _versendet(repo, 2)
    _antwort(repo, eins, "einladung", T + timedelta(days=2))
    _antwort(repo, zwei, "absage", T + timedelta(days=4))

    assert (_verlauf(repo, eins).entscheidung, _verlauf(repo, zwei).entscheidung) == (
        "einladung",
        "absage",
    )


def test_verlaeufe_aelteste_zuerst(repo: ZentraleRepository) -> None:
    spaet = _versendet(repo, 1, T + timedelta(days=5))
    frueh = _versendet(repo, 2, T)
    mitte = _versendet(repo, 3, T + timedelta(days=2))

    assert [v.application_id for v in verlaeufe(repo)] == [frueh, mitte, spaet]


# --- Stellenart, Score, Merkmale ------------------------------------------------------


def test_ohne_bericht_und_merkmale_fehlen_die_angaben_der_score_kommt_aus_dem_ranking(
    repo: ZentraleRepository,
) -> None:
    application_id = _versendet(repo, 1)

    verlauf = _verlauf(repo, application_id)

    # `neue_bewerbung` bewertet mit 4.2; das Ranking hat fit = 84 (Score x 20).
    assert (verlauf.stellenart, verlauf.score) == (None, 4.2)
    assert (verlauf.woerter, verlauf.stil_stand) == (None, None)


def test_der_score_des_berichts_geht_dem_ranking_vor(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _bericht(repo, application_id, stellenart="andere", score=3.0)

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.stellenart, verlauf.score) == ("andere", 3.0)


@pytest.mark.parametrize("stellenart", STELLENARTEN)
def test_jede_stellenart_wird_uebernommen(repo: ZentraleRepository, stellenart: str) -> None:
    application_id = _versendet(repo, 1)
    _bericht(repo, application_id, stellenart=stellenart)

    assert _verlauf(repo, application_id).stellenart == stellenart


@pytest.mark.parametrize("stellenart", ["automation_engineer", 7, None, ""])
def test_eine_unbekannte_stellenart_zaehlt_als_fehlend(
    repo: ZentraleRepository, stellenart: object
) -> None:
    application_id = _versendet(repo, 1)
    _bericht(repo, application_id, stellenart=stellenart, score=3.5)

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.stellenart, verlauf.score) == (None, 3.5)


def test_spaetere_merkmale_ersetzen_fruehere(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    # Ein Entwurf, der den ersten ersetzt, bekommt eigene Merkmale; gesendet wurde der letzte.
    _merkmale(repo, application_id, 250, "sha256:alt")
    _merkmale(repo, application_id, 301, "sha256:neu")

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.woerter, verlauf.stil_stand) == (301, "sha256:neu")


@pytest.mark.parametrize(
    "woerter, stil_stand", [("viele", 5), (True, None), (None, "sha256:x"), (3.5, ["a"])]
)
def test_unlesbare_merkmale_zaehlen_als_fehlend(
    repo: ZentraleRepository, woerter: object, stil_stand: object
) -> None:
    application_id = _versendet(repo, 1)
    _merkmale(repo, application_id, woerter, stil_stand)

    verlauf = _verlauf(repo, application_id)

    erwartet_woerter = woerter if isinstance(woerter, int) and not isinstance(woerter, bool) else None
    erwartet_stil = stil_stand if isinstance(stil_stand, str) else None
    assert (verlauf.woerter, verlauf.stil_stand) == (erwartet_woerter, erwartet_stil)


# --- keine Antwort ------------------------------------------------------------------


def test_keine_antwort_ohne_entscheidung(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    _keine(repo, application_id, T)
    _antwort(repo, application_id, "eingangsbestaetigung", T + timedelta(days=1))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("keine", None)
    # Eine Bestaetigung ist keine Entscheidung, sie bleibt aber gemessen.
    assert verlauf.bestaetigt_nach_tagen == 1.0


def test_spaete_einladung_ersetzt_keine_antwort(repo: ZentraleRepository) -> None:
    """Mit den echten Erzeugern: `keine_antwort_setzen` nach 30 Tagen, danach die Einladung
    ueber `mail_melden` und `einordnen`."""
    gesendet = datetime.now(timezone.utc) - timedelta(days=80)
    application_id = _versendet(repo, 1, gesendet)
    assert keine_antwort_setzen(repo) == 1

    davor = _verlauf(repo, application_id)
    assert (davor.entscheidung, davor.entscheidung_nach_tagen) == ("keine", None)
    assert zusammenfassung(repo)["einladungsquote"] == 0.0

    _melden_und_einordnen(repo, application_id, "einladung", gesendet + timedelta(days=45), 1)

    danach = _verlauf(repo, application_id)
    assert (danach.entscheidung, danach.entscheidung_nach_tagen) == ("einladung", 45.0)
    zusammen = zusammenfassung(repo)
    assert (zusammen["einladungsquote"], zusammen["keine_antwort_anteil"]) == (1.0, 0.0)


def test_verlauf_aus_den_echten_erzeugern(repo: ZentraleRepository) -> None:
    gesendet = datetime.now(timezone.utc) - timedelta(days=10)
    application_id = _versendet(repo, 1, gesendet)
    _melden_und_einordnen(repo, application_id, "eingangsbestaetigung", gesendet + timedelta(hours=12), 1)
    _melden_und_einordnen(repo, application_id, "testaufgabe", gesendet + timedelta(days=6), 2)

    verlauf = _verlauf(repo, application_id)

    assert verlauf.bestaetigt_nach_tagen == 0.5
    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("testaufgabe", 6.0)


# --- Welche Bewerbungen zaehlen ---------------------------------------------------------


def test_altimport_zaehlt_nicht(repo: ZentraleRepository) -> None:
    echt = _versendet(repo, 1)
    # Eine importierte Altbewerbung ist `versendet`, hat aber keinen Versand-Effekt.
    repo.import_legacy_application(
        NewApplication(
            application_id="bw-alt-1",
            job_id="job-alt-1",
            company="Alt1 GmbH",
            role="Entwickler",
            channel="email",
            run_id="lauf-alt-1",
        ),
        ApplicationStatus.VERSENDET,
        sent_on="2026-10-20",
    )
    _antwort(repo, "bw-alt-1", "einladung", T + timedelta(days=1))
    # Auch ein Versand, der nicht abgeschlossen ist oder nicht `send` heisst, zaehlt nicht.
    _versendet(repo, 2, effekt_zustand="started")
    _versendet(repo, 3, effekt_zustand="unknown")
    _versendet(repo, 4, effekt_art="documents")
    # Und eine Bewerbung ohne jeden Effekt.
    neue_bewerbung(repo, firma="Ohne Effekt GmbH", url="https://jobs.example.test/stelle/9")

    assert [v.application_id for v in verlaeufe(repo)] == [echt]
    zusammen = zusammenfassung(repo)
    assert (zusammen["gesamt"], zusammen["einladungsquote"]) == (1, None)


def test_archivierte_versendete_bewerbung_zaehlt(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1, status="archiviert")
    _antwort(repo, application_id, "absage", T + timedelta(days=2))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("absage", 2.0)


def test_mehrere_versaende_zaehlen_einmal_mit_dem_juengsten(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1, T)
    _effekt(repo, application_id, T + timedelta(days=2), schluessel=77)
    _antwort(repo, application_id, "absage", T + timedelta(days=5))

    liste = verlaeufe(repo)

    assert len(liste) == 1
    assert liste[0].gesendet_am == (T + timedelta(days=2)).isoformat()
    assert liste[0].entscheidung_nach_tagen == 3.0


def test_kaputte_ereignisse_werden_uebergangen(repo: ZentraleRepository) -> None:
    application_id = _versendet(repo, 1)
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    kaputt = [
        "das ist kein JSON",
        "[]",
        '{"art": "absage"}',
        '{"art": "absage", "datum": "gestern"}',
        '{"art": "absage", "datum": "2026-10-26T10:00:00"}',
        '{"art": 5, "datum": "2026-10-26T10:00:00+00:00"}',
    ]
    with repo.connection:
        for nutzlast in kaputt:
            repo.connection.execute(
                "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, "
                "created_at) VALUES (?, ?, ?, 'hermes', ?, '2026-10-26T10:00:00+00:00')",
                (application_id, bewerbung.run_id, EINGEORDNET, nutzlast),
            )
    _antwort(repo, application_id, "einladung", T + timedelta(days=2))

    verlauf = _verlauf(repo, application_id)

    assert (verlauf.entscheidung, verlauf.entscheidung_nach_tagen) == ("einladung", 2.0)


# --- Zusammenfassung ------------------------------------------------------------------


def _gemischter_bestand(repo: ZentraleRepository) -> None:
    """Fuenf Bewerbungen: Einladung und Testaufgabe (ki_automatisierung, Stil a), Absage und
    offene Bewerbung (ai_developer, Stil b) und eine ohne Angaben mit keiner Antwort."""
    eins = _versendet(repo, 1, T)
    _bericht(repo, eins, stellenart="ki_automatisierung")
    _merkmale(repo, eins, 300, "sha256:a")
    _antwort(repo, eins, "eingangsbestaetigung", T + timedelta(days=1))
    _antwort(repo, eins, "einladung", T + timedelta(days=2))

    zwei = _versendet(repo, 2, T + timedelta(days=1))
    _bericht(repo, zwei, stellenart="ki_automatisierung")
    _merkmale(repo, zwei, 280, "sha256:a")
    zwei_gesendet = T + timedelta(days=1)
    _antwort(repo, zwei, "eingangsbestaetigung", zwei_gesendet + timedelta(days=2))
    _antwort(repo, zwei, "testaufgabe", zwei_gesendet + timedelta(days=3))

    drei = _versendet(repo, 3, T + timedelta(days=2))
    _bericht(repo, drei, stellenart="ai_developer")
    _merkmale(repo, drei, 350, "sha256:b")
    drei_gesendet = T + timedelta(days=2)
    _antwort(repo, drei, "eingangsbestaetigung", drei_gesendet + timedelta(days=5))
    _antwort(repo, drei, "absage", drei_gesendet + timedelta(days=10))

    vier = _versendet(repo, 4, T + timedelta(days=3))
    _keine(repo, vier, T + timedelta(days=3))

    fuenf = _versendet(repo, 5, T + timedelta(days=4))
    _bericht(repo, fuenf, stellenart="ai_developer")
    _merkmale(repo, fuenf, 340, "sha256:b")
    fuenf_gesendet = T + timedelta(days=4)
    _antwort(repo, fuenf, "eingangsbestaetigung", fuenf_gesendet + timedelta(days=9))
    _antwort(repo, fuenf, "rueckfrage", fuenf_gesendet + timedelta(days=10))


def test_quote_und_mediane(repo: ZentraleRepository) -> None:
    _gemischter_bestand(repo)

    zusammen = zusammenfassung(repo)

    # Abgeschlossen sind vier: Einladung, Testaufgabe, Absage und keine Antwort; die fuenfte
    # Bewerbung ist noch offen. Zwei Erfolge von vier, eine Bewerbung ohne Antwort von vier.
    assert zusammen["gesamt"] == 5
    assert zusammen["einladungsquote"] == 0.5
    assert zusammen["keine_antwort_anteil"] == 0.25
    # Bestaetigungen nach 1, 2, 5 und 9 Tagen; Entscheidungen nach 2, 3 und 10 Tagen.
    assert zusammen["median_bestaetigung_tage"] == 3.5
    assert zusammen["median_entscheidung_tage"] == 3.0


def test_zusammenfassung_je_stellenart(repo: ZentraleRepository) -> None:
    _gemischter_bestand(repo)

    zusammen = zusammenfassung(repo)

    assert zusammen["je_stellenart"] == {
        "ki_automatisierung": {"anzahl": 2, "quote": 1.0},
        "ai_developer": {"anzahl": 2, "quote": 0.0},
        UNBEKANNT: {"anzahl": 1, "quote": 0.0},
    }
    # Die Stellenarten stehen in der Reihenfolge von STELLENARTEN, "unbekannt" zuletzt.
    assert list(zusammen["je_stellenart"]) == ["ki_automatisierung", "ai_developer", "unbekannt"]


def test_zusammenfassung_je_stil_stand(repo: ZentraleRepository) -> None:
    _gemischter_bestand(repo)

    zusammen = zusammenfassung(repo)

    assert zusammen["je_stil_stand"] == {
        "sha256:a": {"anzahl": 2, "quote": 1.0},
        "sha256:b": {"anzahl": 2, "quote": 0.0},
        "unbekannt": {"anzahl": 1, "quote": 0.0},
    }
    # Der Stil-Stand steht in der Reihenfolge, in der er zuerst versendet wurde.
    assert list(zusammen["je_stil_stand"]) == ["sha256:a", "sha256:b", "unbekannt"]


def test_gruppe_ohne_abgeschlossene_bewerbung_hat_keine_quote(repo: ZentraleRepository) -> None:
    offen = _versendet(repo, 1)
    _bericht(repo, offen, stellenart="ai_consulting")
    _merkmale(repo, offen, 300, "sha256:a")

    zusammen = zusammenfassung(repo)

    assert zusammen["je_stellenart"] == {"ai_consulting": {"anzahl": 1, "quote": None}}
    assert zusammen["je_stil_stand"] == {"sha256:a": {"anzahl": 1, "quote": None}}
    assert zusammen["einladungsquote"] is None
    assert zusammen["keine_antwort_anteil"] is None


def test_ohne_bewerbungen_ist_alles_leer(repo: ZentraleRepository) -> None:
    assert verlaeufe(repo) == []
    assert zusammenfassung(repo) == {
        "gesamt": 0,
        "einladungsquote": None,
        "keine_antwort_anteil": None,
        "median_bestaetigung_tage": None,
        "median_entscheidung_tage": None,
        "je_stellenart": {},
        "je_stil_stand": {},
    }


def test_zusammenfassung_hat_genau_die_vertragsschluessel(repo: ZentraleRepository) -> None:
    _gemischter_bestand(repo)

    assert list(zusammenfassung(repo)) == [
        "gesamt",
        "einladungsquote",
        "keine_antwort_anteil",
        "median_bestaetigung_tage",
        "median_entscheidung_tage",
        "je_stellenart",
        "je_stil_stand",
    ]


def test_nur_absagen_geben_die_quote_null(repo: ZentraleRepository) -> None:
    for nr in (1, 2):
        _antwort(repo, _versendet(repo, nr), "absage", T + timedelta(days=nr))

    zusammen = zusammenfassung(repo)

    assert (zusammen["einladungsquote"], zusammen["keine_antwort_anteil"]) == (0.0, 0.0)
    assert zusammen["median_entscheidung_tage"] == 1.5
    assert zusammen["median_bestaetigung_tage"] is None


def test_zusammenfassung_ist_json_tauglich(repo: ZentraleRepository) -> None:
    import json

    _gemischter_bestand(repo)

    zusammen = zusammenfassung(repo)

    assert json.loads(json.dumps(zusammen)) == zusammen
