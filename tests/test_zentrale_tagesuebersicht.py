"""A2 Task 7: Die Tagesuebersicht an Felix um 20:30 Berliner Zeit. Wann sie faellig ist (einmal je
Berliner Tag, Wiederholung nach Fehlern), was sie enthaelt und dass fremder Text nur einzeilig und
gekuerzt hineinkommt. Alle Firmen, Adressen und Mails sind erfunden."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import get_args

import pytest
from autonomie_hilfen import hermes_fassung_anlegen
from bot_hilfen import neue_bewerbung

from bewerbung.zentrale import antworten, autonomie, empfaenger, freigaben, pruefnotiz, pult
from bewerbung.zentrale import not_aus as not_aus_modul
from bewerbung.zentrale import tagesuebersicht
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.not_aus import NotAus
from bewerbung.zentrale.pult_daten import feedback_erfassen
from bewerbung.zentrale.ueberarbeitung import (
    FEEDBACK_GESCHEITERT,
    abschliessen,
    offenes_feedback_lesen,
)
from bewerbung.zentrale.tagesuebersicht import (
    uebersicht_bauen,
    uebersicht_faellig,
    uebersicht_senden,
)
from bewerbung.zentrale.versandziel import EREIGNIS as ZIEL_GESETZT
from bewerbung.zentrale.versandziel import versandziel_setzen

# Der 30.10.2026 liegt nach dem Ende der Sommerzeit (25.10.): Berlin ist UTC+1.
JETZT = datetime(2026, 10, 30, 19, 45, tzinfo=timezone.utc)  # 20:45 Berliner Zeit
TAG = date(2026, 10, 30)
AUS = NotAus(an=False, quelle=None, von=None, seit=None, grund=None)


def _utc(*zeit: int) -> datetime:
    return datetime(*zeit, tzinfo=timezone.utc)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


class _Sender:
    """Attrappe fuer `Benachrichtiger.senden`: haelt (Betreff, Text) fest, kein SMTP."""

    def __init__(self, fehler: BaseException | None = None) -> None:
        self.fehler = fehler
        self.gesendet: list[tuple[str, str]] = []
        self.versuche = 0

    def senden(self, betreff: str, text: str, anhaenge: tuple[object, ...] = ()) -> None:
        self.versuche += 1
        if self.fehler is not None:
            raise self.fehler
        self.gesendet.append((betreff, text))


class _Absturz(BaseException):
    """Der Prozess endet mitten im Senden (kein `Exception`, wie SIGTERM oder ein Kill)."""


# --- Bausteine ------------------------------------------------------------------------


def _bewerbung(
    repo: ZentraleRepository, nr: int, *, firma: str | None = None, rolle: str | None = None
) -> str:
    werte: dict[str, object] = {
        "firma": firma or f"Firma{nr} GmbH",
        "url": f"https://jobs.example.test/stelle/{nr}",
    }
    if rolle is not None:
        werte["rolle"] = rolle
    return neue_bewerbung(repo, **werte)


def _versendet(
    repo: ZentraleRepository,
    nr: int,
    am: datetime,
    *,
    firma: str | None = None,
    rolle: str | None = None,
    an: str | None = "auto",
    zustand: str = "completed",
    art: str = "send",
) -> str:
    """Eine Bewerbung mit Versand-Effekt, wie `finish_send_effect` ihn hinterlaesst, am Zeitpunkt
    `am`. `an="auto"`: eine Adresse je Nummer; `None`: kein Versandziel."""
    application_id = _bewerbung(repo, nr, firma=firma, rolle=rolle)
    adresse = f"bewerbung@firma{nr}.example.org" if an == "auto" else an
    if adresse is not None:
        versandziel_setzen(
            repo, application_id, kanal="email", an=adresse, quelle="cli", von="operator"
        )
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET status = 'versendet' WHERE application_id = ?",
            (application_id,),
        )
        repo.connection.execute(
            "INSERT INTO effects (effect_key, application_id, run_id, effect_type, binding_sha256, "
            "state, receipt_ref, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"sha256:{nr:064x}",
                application_id,
                bewerbung.run_id,
                art,
                f"sha256:{nr + 1000:064x}",
                zustand,
                f"receipt-{nr}",
                am.isoformat(),
                am.isoformat(),
            ),
        )
    return application_id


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


def _ereignis(
    repo: ZentraleRepository,
    application_id: str,
    typ: str,
    akteur: str,
    nutzlast: dict[str, object],
    am: datetime,
) -> None:
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    with repo.connection:
        repo._insert_event(application_id, bewerbung.run_id, typ, akteur, nutzlast, am.isoformat())


def _gestoppt(
    repo: ZentraleRepository,
    application_id: str,
    am: datetime,
    *,
    grund: str | None = None,
    akteur: str = "sales-ui:felix",
) -> None:
    """Felix lehnt eine Bewerbung im Pult ab (`approval.consumed` mit `application.archive`), auf
    Wunsch mit dem Grund, den das Pult danach festhaelt."""
    _verbraucht(repo, application_id, "application.archive", am, akteur=akteur)
    if grund is not None:
        _ereignis(
            repo,
            application_id,
            pult.ENTSCHEIDUNG_GRUND,
            akteur,
            {"fassung": 1, "grund": grund, "von": "felix"},
            am + timedelta(seconds=1),
        )


def _verfallen(repo: ZentraleRepository, application_id: str, am: datetime) -> None:
    """Die Autonomie lehnt die Bewerbung ab, weil die Fragen unbeantwortet blieben."""
    _verbraucht(
        repo, application_id, "application.archive", am, akteur=freigaben.AKTEUR_AUTONOM
    )
    _ereignis(
        repo,
        application_id,
        autonomie.VERFALLEN,
        freigaben.AKTEUR_AUTONOM,
        {"fassung": 1, "grund": "offene_fragen_verfallen"},
        am,
    )


def _antwort(
    repo: ZentraleRepository,
    nr: int,
    application_id: str | None,
    art: str,
    eingeordnet: datetime,
    *,
    betreff: str = "Ihre Bewerbung",
    postfach: str = "gmail",
    reserviert: datetime | None = None,
    gesendet: datetime | None = None,
) -> str:
    """Eine eingeordnete Mail (Zeile in `antwort_mails`); `reserviert` und `gesendet` sind die
    Zeiten der Sofort-Nachricht. Liefert die `message_id`."""
    message_id = f"<m{nr}@firma.example>"
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, text, "
            "kandidaten_json, gemeldet_am, eingeordnet_am, application_id, art, zitat, "
            "sofort_reserviert_am, sofort_gesendet_am) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, '[]', ?, ?, ?, ?, ?, ?, ?)",
            (
                message_id,
                postfach,
                "personal@firma.example",
                "felix@example.org",
                betreff,
                eingeordnet.isoformat(),
                eingeordnet.isoformat(),
                eingeordnet.isoformat(),
                application_id,
                art,
                "Zitat",
                reserviert.isoformat() if reserviert else None,
                gesendet.isoformat() if gesendet else None,
            ),
        )
    return message_id


def _hermes(repo: ZentraleRepository, tmp_path: Path, nr: int, **werte: object) -> str:
    """Eine Hermes-Fassung mit eigener Firma, Adresse und Impressum-Domain (siehe
    `autonomie_hilfen`). `an=...` und alle anderen Schalter des Helfers gehen durch."""
    werte.setdefault("an", f"jobs@firma{nr}.de")
    werte.setdefault("impressum", (f"firma{nr}.de", f"Firma{nr} GmbH, Musterstr. {nr}"))
    return hermes_fassung_anlegen(repo, tmp_path, firma=f"Firma{nr} GmbH", **werte)  # type: ignore[arg-type]


def _vermerken(repo: ZentraleRepository, am: datetime) -> None:
    assert autonomie.bereit_vermerken(repo, jetzt=am) >= 1


def _vergeben(repo: ZentraleRepository, anzahl: int, am: datetime, *, ab_nr: int = 100) -> None:
    """`anzahl` Bewerbungen, die am Zeitpunkt `am` einen Versand freigegeben bekamen."""
    for nr in range(ab_nr, ab_nr + anzahl):
        _verbraucht(repo, _bewerbung(repo, nr), "send.approve", am)


def _bauen(repo: ZentraleRepository, *, tag: date = TAG, jetzt: datetime = JETZT,
           not_aus: NotAus = AUS) -> tuple[str, str]:
    return uebersicht_bauen(repo, tag=tag, jetzt=jetzt, not_aus=not_aus)


def _abschnitt(text: str, ueberschrift: str) -> list[str]:
    """Die Zeilen unter der Ueberschrift (genau diese Zeile) bis zur Leerzeile."""
    zeilen = text.split("\n")
    assert ueberschrift in zeilen, text
    start = zeilen.index(ueberschrift) + 1
    ende = start
    while ende < len(zeilen) and zeilen[ende] != "":
        ende += 1
    return zeilen[start:ende]


def _ueberschriften(text: str) -> list[str]:
    """Alle Zeilen, die keine Eintraege sind (Aufzaehlung oder Einzug), und nicht leer."""
    return [z for z in text.split("\n") if z and not z.startswith(("- ", "  "))]


# --- Konstanten -----------------------------------------------------------------------


def test_werte_aus_dem_brief() -> None:
    assert tagesuebersicht.UEBERSICHT_AB == time(20, 30)
    assert tagesuebersicht.WIEDERHOLEN_NACH == timedelta(minutes=15)
    assert tagesuebersicht.MAX_FEHLVERSUCHE == 5
    assert tagesuebersicht.LEER == "Heute nichts Neues."


def test_grund_text_wortlaut() -> None:
    assert tagesuebersicht.GRUND_TEXT == {
        "keine_adresse": "keine Adresse",
        "nicht_in_anzeige": "Adresse steht nicht in der Anzeige",
        "freemail": "Freemail-Adresse",
        "domain_unbelegt": "Domain nicht durch ein Impressum belegt",
    }


def test_grund_text_deckt_jeden_grund_der_empfaenger_regel() -> None:
    # `kein_email_weg` erreicht den Stand `empfaenger_pruefen` nie: `bereitschaft` macht daraus
    # `nicht_autonom` mit dem Grund `portal` (Abschnitt "Braucht dich", `NICHT_AUTONOM_TEXT`).
    gruende = set(get_args(empfaenger.EmpfaengerGrund)) - {"ok", "kein_email_weg"}
    assert set(tagesuebersicht.GRUND_TEXT) == gruende


def test_kein_email_weg_ist_kein_empfaenger_pruefen_grund(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Warum `GRUND_TEXT` keinen Eintrag `kein_email_weg` hat: Die Empfaenger-Regel nennt ihn
    (Ziel ist ein Portal), die Bereitschaft stuft die Bewerbung aber vorher als `nicht_autonom`
    ein."""
    kennung = _hermes(repo, tmp_path, 1)
    versandziel_setzen(repo, kennung, kanal="portal", an=None, quelle="pult", von="felix")

    assert empfaenger.empfaenger_pruefen(repo, kennung).grund == "kein_email_weg"
    stand = autonomie.bereitschaft(repo, kennung)
    assert (stand.stand, stand.grund) == ("nicht_autonom", "portal")


def test_braucht_dich_wortlaut() -> None:
    assert tagesuebersicht.BRAUCHT_DICH == "Braucht dich"
    assert tagesuebersicht.NICHT_AUTONOM_TEXT == {
        "portal": "Portal-Bewerbung, bitte selbst abgeben",
        "keine_pruefnotiz": "keine Prüfnotiz von Hermes",
        "ziel_unlesbar": "Versandziel nicht lesbar",
    }


def test_art_text_deckt_jede_art_ausser_fremd() -> None:
    assert set(tagesuebersicht.ART_TEXT) == set(antworten.ARTEN) - {antworten.FREMD}
    assert tagesuebersicht.ART_TEXT["rueckfrage"] == "Rückfrage"


def test_grund_ereignis_wie_im_pult() -> None:
    """`pult` laedt FastAPI und darf im Tick nicht importiert werden; der Name steht darum hier,
    ein Test haelt beide gleich."""
    assert tagesuebersicht._GRUND_EREIGNIS == pult.ENTSCHEIDUNG_GRUND


def test_verfall_text_deckt_den_grund_alter_ereignisse() -> None:
    assert set(tagesuebersicht.VERFALLEN_TEXT) == {"offene_fragen_verfallen"}


# --- Faelligkeit ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("jahr", "monat", "tag", "stunde"),
    [(2026, 10, 30, 19), (2026, 7, 15, 18)],
    ids=["MEZ", "MESZ"],
)
def test_vor_halb_neun_nicht_faellig(
    repo: ZentraleRepository, jahr: int, monat: int, tag: int, stunde: int
) -> None:
    """20:29 Berliner Zeit (Winter: 19:29 UTC, Sommer: 18:29 UTC) ist zu frueh, 20:30 genau
    faellig."""
    knapp_davor = datetime(jahr, monat, tag, stunde, 29, 59, 999999, tzinfo=timezone.utc)
    um_halb = datetime(jahr, monat, tag, stunde, 30, tzinfo=timezone.utc)

    assert uebersicht_faellig(repo, jetzt=knapp_davor) is None
    assert uebersicht_faellig(repo, jetzt=um_halb) == date(jahr, monat, tag)
    assert uebersicht_faellig(repo, jetzt=um_halb + timedelta(hours=3)) == date(jahr, monat, tag)


def test_der_berliner_tag_zaehlt_nicht_der_utc_tag(repo: ZentraleRepository) -> None:
    # 22:59 UTC sind 23:59 Berliner Zeit am 30.10.; 23:00 UTC sind schon 00:00 am 31.10.
    assert uebersicht_faellig(repo, jetzt=_utc(2026, 10, 30, 22, 59)) == date(2026, 10, 30)
    assert uebersicht_faellig(repo, jetzt=_utc(2026, 10, 30, 23, 0)) is None


def test_einmal_je_tag(repo: ZentraleRepository) -> None:
    sender = _Sender()
    um_halb = _utc(2026, 10, 30, 19, 30)

    assert uebersicht_senden(repo, sender, jetzt=um_halb, not_aus=AUS) == "gesendet"
    assert len(sender.gesendet) == 1

    spaeter_am_abend = (
        um_halb + timedelta(seconds=30),
        um_halb + timedelta(minutes=15),
        _utc(2026, 10, 30, 22, 59),
    )
    for spaeter in spaeter_am_abend:
        assert uebersicht_faellig(repo, jetzt=spaeter) is None
        assert uebersicht_senden(repo, sender, jetzt=spaeter, not_aus=AUS) is None
    assert len(sender.gesendet) == 1

    naechster = _utc(2026, 10, 31, 19, 30)
    assert uebersicht_faellig(repo, jetzt=naechster) == date(2026, 10, 31)
    assert uebersicht_senden(repo, sender, jetzt=naechster, not_aus=AUS) == "gesendet"
    assert [betreff.split(":")[0] for betreff, _text in sender.gesendet] == [
        "Bewerbungen am 30.10.2026",
        "Bewerbungen am 31.10.2026",
    ]
    zeilen = repo.connection.execute(
        "SELECT tag, letzter_versuch_am, fehlversuche, gesendet_am FROM tagesuebersichten "
        "ORDER BY tag"
    ).fetchall()
    assert [tuple(z) for z in zeilen] == [
        ("2026-10-30", um_halb.isoformat(), 0, um_halb.isoformat()),
        ("2026-10-31", naechster.isoformat(), 0, naechster.isoformat()),
    ]


def test_vor_halb_neun_wird_nichts_gesendet_und_nichts_geschrieben(
    repo: ZentraleRepository,
) -> None:
    sender = _Sender()

    assert uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 12, 0), not_aus=AUS) is None

    assert sender.versuche == 0
    assert repo.connection.execute("SELECT COUNT(*) FROM tagesuebersichten").fetchone()[0] == 0


def test_fehler_wiederholt_nach_15_min(repo: ZentraleRepository) -> None:
    sender = _Sender(OSError("smtp.example.org: Verbindung abgelehnt"))
    start = _utc(2026, 10, 30, 19, 30)

    assert uebersicht_senden(repo, sender, jetzt=start, not_aus=AUS) == "fehler:OSError"
    assert sender.versuche == 1
    # Nach 5 Minuten (und knapp vor 15) kein neuer Versuch.
    zu_frueh_nach = (timedelta(seconds=30), timedelta(minutes=5), timedelta(minutes=14, seconds=59))
    for zu_frueh in zu_frueh_nach:
        assert uebersicht_faellig(repo, jetzt=start + zu_frueh) is None
        assert uebersicht_senden(repo, sender, jetzt=start + zu_frueh, not_aus=AUS) is None
    assert sender.versuche == 1
    # Nach 15 Minuten ein neuer Versuch, danach wieder 15 Minuten Pause.
    zweiter = start + timedelta(minutes=15)
    assert uebersicht_faellig(repo, jetzt=zweiter) == TAG
    assert uebersicht_senden(repo, sender, jetzt=zweiter, not_aus=AUS) == "fehler:OSError"
    assert sender.versuche == 2
    danach = zweiter + timedelta(minutes=5)
    assert uebersicht_senden(repo, sender, jetzt=danach, not_aus=AUS) is None


def test_nach_fuenf_fehlversuchen_nicht_mehr(repo: ZentraleRepository) -> None:
    sender = _Sender(OSError("kaputt"))
    start = _utc(2026, 10, 30, 19, 30)

    for versuch in range(5):
        jetzt = start + timedelta(minutes=15 * versuch)
        assert uebersicht_senden(repo, sender, jetzt=jetzt, not_aus=AUS) == "fehler:OSError"
    assert sender.versuche == 5

    # Nicht nach 15 Minuten und nicht Stunden spaeter am selben Abend.
    for spaeter in (timedelta(minutes=75), timedelta(hours=2), timedelta(hours=3)):
        assert uebersicht_faellig(repo, jetzt=start + spaeter) is None
        assert uebersicht_senden(repo, sender, jetzt=start + spaeter, not_aus=AUS) is None
    assert sender.versuche == 5
    zeile = repo.connection.execute(
        "SELECT fehlversuche, gesendet_am FROM tagesuebersichten WHERE tag = '2026-10-30'"
    ).fetchone()
    assert tuple(zeile) == (5, None)
    # Am naechsten Abend gilt ein neuer Tag mit frischem Zaehler.
    assert uebersicht_faellig(repo, jetzt=_utc(2026, 10, 31, 19, 30)) == date(2026, 10, 31)


def test_erfolg_nach_fehlern_zaehlt_nur_die_fehler(repo: ZentraleRepository) -> None:
    sender = _Sender(OSError("kaputt"))
    start = _utc(2026, 10, 30, 19, 30)
    assert uebersicht_senden(repo, sender, jetzt=start, not_aus=AUS) == "fehler:OSError"
    assert (
        uebersicht_senden(repo, sender, jetzt=start + timedelta(minutes=15), not_aus=AUS)
        == "fehler:OSError"
    )

    sender.fehler = None
    gelungen = start + timedelta(minutes=30)
    assert uebersicht_senden(repo, sender, jetzt=gelungen, not_aus=AUS) == "gesendet"

    zeile = repo.connection.execute(
        "SELECT letzter_versuch_am, fehlversuche, gesendet_am FROM tagesuebersichten"
    ).fetchone()
    assert tuple(zeile) == (gelungen.isoformat(), 2, gelungen.isoformat())
    assert uebersicht_senden(repo, sender, jetzt=gelungen + timedelta(hours=1), not_aus=AUS) is None
    assert len(sender.gesendet) == 1


def test_fehler_nach_mitternacht_wird_nicht_nachgeholt(repo: ZentraleRepository) -> None:
    sender = _Sender(OSError("kaputt"))
    assert (
        uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 22, 50), not_aus=AUS)
        == "fehler:OSError"
    )

    # 00:05 Berliner Zeit am 31.10.: ein neuer Tag, vor 20:30.
    assert uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 23, 5), not_aus=AUS) is None
    assert sender.versuche == 1


def test_versuch_steht_vor_dem_senden_fest_und_der_erfolg_danach(repo: ZentraleRepository) -> None:
    gesehen: list[tuple[object, ...]] = []

    class Spaeher(_Sender):
        def senden(self, betreff: str, text: str, anhaenge: tuple[object, ...] = ()) -> None:
            zeile = repo.connection.execute(
                "SELECT letzter_versuch_am, fehlversuche, gesendet_am FROM tagesuebersichten "
                "WHERE tag = '2026-10-30'"
            ).fetchone()
            gesehen.append(tuple(zeile))
            assert not repo.connection.in_transaction  # keine Sperre waehrend des Sendens
            super().senden(betreff, text, anhaenge)

    jetzt = _utc(2026, 10, 30, 19, 30)
    assert uebersicht_senden(repo, Spaeher(), jetzt=jetzt, not_aus=AUS) == "gesendet"

    # Im Senden: Versuch vermerkt, noch nicht gesendet.
    assert gesehen == [(jetzt.isoformat(), 1, None)]
    nachher = repo.connection.execute("SELECT gesendet_am FROM tagesuebersichten").fetchone()
    assert nachher[0] == jetzt.isoformat()


def test_absturz_im_senden_laesst_den_versuch_stehen_und_wiederholt_spaeter(
    repo: ZentraleRepository,
) -> None:
    """Eine doppelte Uebersicht nach einem Absturz ist hinnehmbar, eine verlorene nicht."""
    start = _utc(2026, 10, 30, 19, 30)
    with pytest.raises(_Absturz):
        uebersicht_senden(repo, _Sender(_Absturz()), jetzt=start, not_aus=AUS)
    zeile = repo.connection.execute(
        "SELECT letzter_versuch_am, fehlversuche, gesendet_am FROM tagesuebersichten"
    ).fetchone()
    assert tuple(zeile) == (start.isoformat(), 1, None)

    sender = _Sender()
    assert uebersicht_senden(repo, sender, jetzt=start + timedelta(minutes=14), not_aus=AUS) is None
    nach_15 = start + timedelta(minutes=15)
    assert uebersicht_senden(repo, sender, jetzt=nach_15, not_aus=AUS) == "gesendet"
    assert len(sender.gesendet) == 1


def test_unter_der_sperre_wird_neu_geprueft(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein zweiter Prozess kann zwischen Pruefung und Sperre gesendet haben: Dann wird nichts
    gesendet."""
    echt = tagesuebersicht.uebersicht_faellig
    ergebnisse: list[date | None] = []

    def spion(repository: ZentraleRepository, *, jetzt: datetime) -> date | None:
        ergebnis = echt(repository, jetzt=jetzt)
        ergebnisse.append(ergebnis)
        if len(ergebnisse) == 1:
            with repository.connection:
                repository.connection.execute(
                    "INSERT INTO tagesuebersichten (tag, letzter_versuch_am, fehlversuche, "
                    "gesendet_am) VALUES ('2026-10-30', ?, 0, ?)",
                    (jetzt.isoformat(), jetzt.isoformat()),
                )
        return ergebnis

    monkeypatch.setattr(tagesuebersicht, "uebersicht_faellig", spion)
    sender = _Sender()

    assert uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 19, 30), not_aus=AUS) is None

    assert ergebnisse == [TAG, None]
    assert sender.versuche == 0


def test_ausnahme_ausserhalb_des_sendens_erscheint_nur_als_typname(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt(*_werte: object, **_optionen: object) -> tuple[str, str]:
        raise KeyError("geheim@example.org")

    monkeypatch.setattr(tagesuebersicht, "uebersicht_bauen", kaputt)
    sender = _Sender()
    caplog.set_level(logging.DEBUG)

    ergebnis = uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 19, 30), not_aus=AUS)

    assert ergebnis == "fehler:KeyError"
    assert sender.versuche == 0
    assert "geheim" not in caplog.text
    # Der Versuch zaehlt trotzdem: Ein dauernder Fehler macht nicht alle 30 Sekunden einen neuen.
    zeile = repo.connection.execute(
        "SELECT fehlversuche, gesendet_am FROM tagesuebersichten"
    ).fetchone()
    assert tuple(zeile) == (1, None)


def test_fehlertext_und_adresse_bleiben_aus_ergebnis_und_log(
    repo: ZentraleRepository, caplog: pytest.LogCaptureFixture
) -> None:
    _versendet(repo, 1, _utc(2026, 10, 30, 9, 0), an="bewerbung@acme-geheim.example")
    sender = _Sender(OSError("535 Zugang fuer passwort-geheim abgelehnt"))
    caplog.set_level(logging.DEBUG)

    ergebnis = uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 19, 30), not_aus=AUS)

    assert ergebnis == "fehler:OSError"
    assert "geheim" not in caplog.text


def test_speicherfehler_beim_vermerken_des_erfolgs_ist_ein_fehler(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ging die Mail raus, liess sich das aber nicht vermerken, melden wir `fehler:...`; die
    Wiederholung nach 15 Minuten ist eine doppelte Uebersicht, keine verlorene."""
    def kaputt(*_werte: object) -> None:
        raise RuntimeError("platte voll")

    monkeypatch.setattr(tagesuebersicht, "_erfolg_festhalten", kaputt)
    sender = _Sender()

    ergebnis = uebersicht_senden(repo, sender, jetzt=_utc(2026, 10, 30, 19, 30), not_aus=AUS)

    assert ergebnis == "fehler:RuntimeError"
    assert len(sender.gesendet) == 1


@pytest.mark.parametrize("name", ["faellig", "bauen", "senden"])
def test_jetzt_ohne_zeitzone_ist_ein_fehler(repo: ZentraleRepository, name: str) -> None:
    naiv = datetime(2026, 10, 30, 20, 45)
    with pytest.raises(ValueError, match="Zeitzone"):
        if name == "faellig":
            uebersicht_faellig(repo, jetzt=naiv)
        elif name == "bauen":
            uebersicht_bauen(repo, tag=TAG, jetzt=naiv, not_aus=AUS)
        else:
            uebersicht_senden(repo, _Sender(), jetzt=naiv, not_aus=AUS)


# --- Betreff und leerer Tag -----------------------------------------------------------


def test_betreff(repo: ZentraleRepository) -> None:
    _versendet(repo, 1, _utc(2026, 10, 30, 8, 0))
    _versendet(repo, 2, _utc(2026, 10, 30, 9, 0))
    anja = _bewerbung(repo, 3)
    _antwort(repo, 1, anja, "absage", _utc(2026, 10, 30, 17, 0))

    betreff, _text = _bauen(repo)

    assert betreff == "Bewerbungen am 30.10.2026: 2 versendet, 1 Antwort"


def test_betreff_einzahl_und_mehrzahl(repo: ZentraleRepository) -> None:
    _versendet(repo, 1, _utc(2026, 10, 30, 8, 0))
    firma = _bewerbung(repo, 2)
    _antwort(repo, 1, firma, "absage", _utc(2026, 10, 30, 17, 0))
    _antwort(repo, 2, firma, "feedback", _utc(2026, 10, 30, 17, 5))

    assert _bauen(repo)[0] == "Bewerbungen am 30.10.2026: 1 versendet, 2 Antworten"


def test_betreff_ohne_versand_und_antwort(repo: ZentraleRepository) -> None:
    assert _bauen(repo)[0] == "Bewerbungen am 30.10.2026: 0 versendet, 0 Antworten"


def test_leerer_tag(repo: ZentraleRepository) -> None:
    betreff, text = _bauen(repo)
    assert (betreff, text) == (
        "Bewerbungen am 30.10.2026: 0 versendet, 0 Antworten",
        "Heute nichts Neues.",
    )

    sender = _Sender()
    um_halb = _utc(2026, 10, 30, 19, 30)
    assert uebersicht_senden(repo, sender, jetzt=um_halb, not_aus=AUS) == "gesendet"
    assert sender.gesendet == [(betreff, "Heute nichts Neues.")]


def test_nicht_leer_ist_nicht_nichts_neues(repo: ZentraleRepository) -> None:
    _versendet(repo, 1, _utc(2026, 10, 30, 8, 0))

    assert tagesuebersicht.LEER not in _bauen(repo)[1]


def test_nur_ein_not_aus_ist_kein_leerer_tag(repo: ZentraleRepository) -> None:
    stand = not_aus_modul.not_aus_setzen(repo, an=True, von="felix", grund=None)

    text = _bauen(repo, not_aus=stand)[1]

    assert tagesuebersicht.LEER not in text
    assert _ueberschriften(text) == ["Not-Aus"]


# --- Abschnitte -----------------------------------------------------------------------


def test_versendet_firma_rolle_adresse(repo: ZentraleRepository) -> None:
    _versendet(
        repo, 1, _utc(2026, 10, 30, 14, 40), firma="Echo AG", rolle="Python Entwickler",
        an="bewerbung@echo.example",
    )
    _versendet(repo, 2, _utc(2026, 10, 30, 8, 15), firma="Delta GmbH", an="jobs@delta.example")
    # Gestern, nicht abgeschlossen oder keine Mail: nicht dabei.
    _versendet(repo, 3, _utc(2026, 10, 29, 13, 0))
    _versendet(repo, 4, _utc(2026, 10, 30, 10, 0), zustand="blocked_before_effect")
    _versendet(repo, 5, _utc(2026, 10, 30, 10, 0), art="portal_prepare")

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Versendet"]
    assert _abschnitt(text, "Versendet") == [
        "- Delta GmbH – Automation Engineer (m/w/d) → jobs@delta.example",
        "- Echo AG – Python Entwickler → bewerbung@echo.example",
    ]


def test_versendet_zaehlt_jede_bewerbung_einmal_und_ohne_ziel_ohne_pfeil(
    repo: ZentraleRepository,
) -> None:
    ohne = _versendet(repo, 1, _utc(2026, 10, 30, 8, 0), an=None)
    doppelt = _versendet(repo, 2, _utc(2026, 10, 30, 9, 0))
    bewerbung = repo.get_application(doppelt)
    assert bewerbung is not None
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO effects (effect_key, application_id, run_id, effect_type, "
            "binding_sha256, state, receipt_ref, created_at, updated_at) "
            "VALUES (?, ?, ?, 'send', ?, 'completed', 'receipt', ?, ?)",
            (
                f"sha256:{99:064x}", doppelt, bewerbung.run_id, f"sha256:{98:064x}",
                _utc(2026, 10, 30, 11, 0).isoformat(), _utc(2026, 10, 30, 11, 0).isoformat(),
            ),
        )
    assert ohne

    betreff, text = _bauen(repo)

    assert "2 versendet" in betreff
    assert _abschnitt(text, "Versendet") == [
        "- Firma1 GmbH – Automation Engineer (m/w/d)",
        "- Firma2 GmbH – Automation Engineer (m/w/d) → bewerbung@firma2.example.org",
    ]


def test_berliner_tag(repo: ZentraleRepository) -> None:
    """Der Berliner Tag zaehlt, nicht der UTC-Tag: 23:30 UTC am 30.10. sind 00:30 am 31.10."""
    spaet = _utc(2026, 10, 30, 23, 30)
    versendet = _versendet(repo, 1, spaet, firma="Spaet AG")
    _antwort(repo, 1, versendet, "einladung", spaet)
    _gestoppt(repo, _bewerbung(repo, 2, firma="Stopp AG"), spaet)
    jetzt = _utc(2026, 10, 31, 19, 45)

    am_30 = _bauen(repo, tag=date(2026, 10, 30), jetzt=_utc(2026, 10, 30, 19, 45))
    am_31 = _bauen(repo, tag=date(2026, 10, 31), jetzt=jetzt)

    assert am_30 == (
        "Bewerbungen am 30.10.2026: 0 versendet, 0 Antworten",
        "Heute nichts Neues.",
    )
    assert am_31[0] == "Bewerbungen am 31.10.2026: 1 versendet, 1 Antwort"
    assert _ueberschriften(am_31[1]) == ["Versendet", "Gestoppt oder verfallen", "Antworten heute"]
    assert "Spaet AG" in am_31[1] and "Stopp AG" in am_31[1]


@pytest.mark.parametrize(
    ("grenze", "tag_davor", "tag_danach"),
    [
        # Winter: 23:00 UTC ist Mitternacht in Berlin.
        (_utc(2026, 10, 30, 23, 0), date(2026, 10, 30), date(2026, 10, 31)),
        # Sommer: 22:00 UTC ist Mitternacht in Berlin.
        (_utc(2026, 7, 14, 22, 0), date(2026, 7, 14), date(2026, 7, 15)),
    ],
    ids=["MEZ", "MESZ"],
)
def test_berliner_tagesgrenze_winter_und_sommer(
    repo: ZentraleRepository, grenze: datetime, tag_davor: date, tag_danach: date
) -> None:
    davor = _versendet(repo, 1, grenze - timedelta(microseconds=1), firma="Davor AG")
    danach = _versendet(repo, 2, grenze, firma="Danach AG")
    assert davor and danach
    jetzt = grenze + timedelta(days=1)

    text_davor = _bauen(repo, tag=tag_davor, jetzt=jetzt)[1]
    text_danach = _bauen(repo, tag=tag_danach, jetzt=jetzt)[1]

    assert "Davor AG" in text_davor and "Danach AG" not in text_davor
    assert "Danach AG" in text_danach and "Davor AG" not in text_danach


def test_gestoppt_mit_und_ohne_grund_und_verfallen(repo: ZentraleRepository) -> None:
    foxtrot = _bewerbung(repo, 1, firma="Foxtrot GmbH", rolle="Entwickler")
    golf = _bewerbung(repo, 2, firma="Golf GmbH", rolle="Tester")
    hotel = _bewerbung(repo, 3, firma="Hotel GmbH", rolle="Admin")
    _gestoppt(repo, foxtrot, _utc(2026, 10, 30, 10, 0), grund="Zu weit weg")
    _gestoppt(repo, golf, _utc(2026, 10, 30, 11, 0))
    _verfallen(repo, hotel, _utc(2026, 10, 30, 6, 0))
    # Gestern gestoppt, und eine Absage ist kein Stopp: nicht dabei.
    _gestoppt(repo, _bewerbung(repo, 4, firma="Gestern GmbH"), _utc(2026, 10, 29, 10, 0))
    frei = _bewerbung(repo, 5, firma="Frei GmbH")
    _verbraucht(repo, frei, "documents.approve", _utc(2026, 10, 30, 9, 0))

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Gestoppt oder verfallen"]
    assert _abschnitt(text, "Gestoppt oder verfallen") == [
        "- Hotel GmbH – Admin: verfallen, offene Fragen nicht innerhalb von 7 Tagen beantwortet",
        "- Foxtrot GmbH – Entwickler: gestoppt, Grund: Zu weit weg",
        "- Golf GmbH – Tester: gestoppt",
    ]


def test_altes_verfallen_bleibt_lesbar(repo: ZentraleRepository) -> None:
    """Ein `autonom.verfallen` aus der Zeit vor dem 21.11.2026 steht weiter in der Uebersicht."""
    _verfallen(repo, _bewerbung(repo, 1, firma="Alt GmbH", rolle="Admin"), _utc(2026, 10, 30, 6, 0))

    assert _abschnitt(_bauen(repo)[1], "Gestoppt oder verfallen") == [
        "- Alt GmbH – Admin: verfallen, offene Fragen nicht innerhalb von 7 Tagen beantwortet"
    ]


def _anzeige_abbruch(repo: ZentraleRepository, application_id: str, am: datetime) -> None:
    """Die Zentrale bricht ab, weil die Anzeige offline ist: `approval.consumed` des Akteurs
    `zentrale:anzeige`, danach `anzeige.offline`."""
    _verbraucht(
        repo, application_id, "application.archive", am, akteur=freigaben.AKTEUR_ANZEIGE
    )
    _ereignis(
        repo,
        application_id,
        freigaben.ANZEIGE_OFFLINE,
        freigaben.AKTEUR_ANZEIGE,
        {
            "fassung": 1,
            "status": 410,
            "erste_am": (am - timedelta(hours=7)).isoformat(),
            "zweite_am": am.isoformat(),
        },
        am + timedelta(seconds=1),
    )


def test_anzeige_offline_abschnitt(repo: ZentraleRepository) -> None:
    _anzeige_abbruch(repo, _bewerbung(repo, 1), _utc(2026, 10, 30, 8, 0))
    _anzeige_abbruch(repo, _bewerbung(repo, 2), _utc(2026, 10, 30, 9, 0))
    # Gestern abgebrochen: zaehlt heute nicht.
    _anzeige_abbruch(repo, _bewerbung(repo, 3), _utc(2026, 10, 29, 9, 0))

    text = _bauen(repo)[1]

    assert (
        "Anzeige offline\n- 2 Bewerbungen abgebrochen, die Anzeigen sind nicht mehr online"
        in text
    )
    # Der Verbrauch durch `zentrale:anzeige` steht nicht zusaetzlich unter "Gestoppt".
    assert _ueberschriften(text) == ["Anzeige offline"]
    assert "Gestoppt oder verfallen" not in text


def test_anzeige_offline_abschnitt_bei_einem_abbruch(repo: ZentraleRepository) -> None:
    _anzeige_abbruch(repo, _bewerbung(repo, 1), _utc(2026, 10, 30, 8, 0))

    assert _abschnitt(_bauen(repo)[1], "Anzeige offline") == [
        "- 1 Bewerbung abgebrochen, die Anzeige ist nicht mehr online"
    ]


def test_anzeige_offline_steht_nach_gestoppt_und_neben_dem_stopp_von_felix(
    repo: ZentraleRepository,
) -> None:
    _anzeige_abbruch(repo, _bewerbung(repo, 1), _utc(2026, 10, 30, 8, 0))
    _gestoppt(repo, _bewerbung(repo, 2, firma="Golf GmbH", rolle="Tester"), _utc(2026, 10, 30, 11, 0))

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Gestoppt oder verfallen", "Anzeige offline"]
    assert _abschnitt(text, "Gestoppt oder verfallen") == ["- Golf GmbH – Tester: gestoppt"]


def test_ohne_abbruch_kein_anzeige_offline_abschnitt(repo: ZentraleRepository) -> None:
    _gestoppt(repo, _bewerbung(repo, 1), _utc(2026, 10, 30, 11, 0))

    assert "Anzeige offline" not in _bauen(repo)[1]


def test_ein_verfall_steht_nur_einmal_da(repo: ZentraleRepository) -> None:
    """Die Autonomie schreibt `autonom.verfallen` und ein `approval.consumed` mit
    `application.archive`: Das ist ein Eintrag, kein Stopp dazu."""
    _verfallen(repo, _bewerbung(repo, 1), _utc(2026, 10, 30, 6, 0))

    zeilen = _abschnitt(_bauen(repo)[1], "Gestoppt oder verfallen")

    assert len(zeilen) == 1 and "verfallen" in zeilen[0]


def test_stopp_grund_gehoert_zur_eigenen_bewerbung(repo: ZentraleRepository) -> None:
    eins = _bewerbung(repo, 1, firma="Eins AG")
    zwei = _bewerbung(repo, 2, firma="Zwei AG")
    _gestoppt(repo, eins, _utc(2026, 10, 30, 10, 0), grund="Grund fuer Eins")
    _gestoppt(repo, zwei, _utc(2026, 10, 30, 11, 0))

    zeilen = _abschnitt(_bauen(repo)[1], "Gestoppt oder verfallen")

    assert [z for z in zeilen if "Zwei AG" in z] == [
        "- Zwei AG – Automation Engineer (m/w/d): gestoppt"
    ]
    assert "Grund fuer Eins" in "".join(z for z in zeilen if "Eins AG" in z)


def test_antworten_heute_art_und_firma(repo: ZentraleRepository) -> None:
    delta = _bewerbung(repo, 1, firma="Delta GmbH")
    echo = _bewerbung(repo, 2, firma="Echo AG")
    _antwort(
        repo, 1, delta, "einladung", _utc(2026, 10, 30, 17, 0), betreff="Einladung zum Gespräch"
    )
    _antwort(repo, 2, echo, "eingangsbestaetigung", _utc(2026, 10, 30, 8, 0), betreff="Eingegangen")
    _antwort(repo, 3, None, "unklar", _utc(2026, 10, 30, 18, 0), betreff="Rückruf?")
    _antwort(repo, 4, echo, "rueckfrage", _utc(2026, 10, 30, 18, 30), betreff="")
    # Fremde Mails, Mails von gestern und noch uneingeordnete: nicht dabei.
    _antwort(repo, 5, None, "fremd", _utc(2026, 10, 30, 17, 0), betreff="")
    _antwort(repo, 6, delta, "absage", _utc(2026, 10, 29, 17, 0))
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, text, "
            "kandidaten_json, gemeldet_am) VALUES ('<neu@firma.example>', 'gmail', 'a', 'b', "
            "'Noch offen', 'd', 'text', '[]', ?)",
            (_utc(2026, 10, 30, 17, 0).isoformat(),),
        )

    betreff, text = _bauen(repo)

    assert betreff.endswith("4 Antworten")
    assert _ueberschriften(text) == ["Antworten heute"]
    assert _abschnitt(text, "Antworten heute") == [
        "- Eingangsbestätigung – Echo AG: „Eingegangen“",
        "- Einladung – Delta GmbH: „Einladung zum Gespräch“",
        "- Unklar – (keiner Bewerbung zugeordnet): „Rückruf?“",
        "- Rückfrage – Echo AG",
    ]


def test_sofort_nachricht_nicht_sicher_zugestellt(repo: ZentraleRepository) -> None:
    delta = _bewerbung(repo, 1, firma="Delta GmbH")
    echo = _bewerbung(repo, 2, firma="Echo AG")
    zeit = _utc(2026, 10, 25, 12, 0)  # nicht heute eingeordnet
    unklar = _antwort(repo, 1, delta, "einladung", zeit, betreff="Einladung",
                      reserviert=JETZT - timedelta(minutes=11))
    alt = _antwort(repo, 2, echo, "rueckfrage", zeit - timedelta(days=5), betreff="Frage",
                   postfach="gmx", reserviert=JETZT - timedelta(days=5))
    # Nicht dabei: erst vor 5 Minuten reserviert (unterwegs), gesendet, nie reserviert, zu alt.
    _antwort(repo, 3, delta, "testaufgabe", zeit, reserviert=JETZT - timedelta(minutes=5))
    _antwort(repo, 4, delta, "einladung", zeit, reserviert=JETZT - timedelta(hours=1),
             gesendet=JETZT - timedelta(minutes=50))
    _antwort(repo, 5, delta, "einladung", zeit)
    _antwort(repo, 6, delta, "einladung", zeit - timedelta(days=100),
             reserviert=JETZT - timedelta(days=95))

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Sofort-Nachricht nicht sicher zugestellt"]
    assert _abschnitt(text, "Sofort-Nachricht nicht sicher zugestellt") == [
        "- Rückfrage – Echo AG: „Frage“",
        f"  Message-ID: {alt}",
        "- Einladung – Delta GmbH: „Einladung“",
        f"  Mail: {antworten.GMAIL_SUCHE}%3Cm1%40firma.example%3E",
    ]
    assert unklar == "<m1@firma.example>"


def test_sofort_unklar_grenzen(repo: ZentraleRepository) -> None:
    delta = _bewerbung(repo, 1, firma="Delta GmbH")
    zeit = _utc(2026, 10, 1, 12, 0)
    # Genau SOFORT_UNKLAR_NACH: noch nicht; eine Sekunde mehr: unklar. Genau LAUSCHEN_BIS: noch
    # dabei, eine Sekunde mehr: nicht mehr.
    _antwort(repo, 1, delta, "einladung", zeit, reserviert=JETZT - antworten.SOFORT_UNKLAR_NACH)
    _antwort(repo, 2, delta, "einladung", zeit,
             reserviert=JETZT - antworten.SOFORT_UNKLAR_NACH - timedelta(seconds=1))
    _antwort(repo, 3, delta, "einladung", zeit, reserviert=JETZT - antworten.LAUSCHEN_BIS)
    _antwort(repo, 4, delta, "einladung", zeit,
             reserviert=JETZT - antworten.LAUSCHEN_BIS - timedelta(seconds=1))

    zeilen = _abschnitt(_bauen(repo)[1], "Sofort-Nachricht nicht sicher zugestellt")

    # Die am laengsten Wartende zuerst.
    assert re.findall(r"%3Cm(\d)%40", "\n".join(zeilen)) == ["3", "2"]


def test_sofort_unklar_steht_an_jedem_tag_da(repo: ZentraleRepository) -> None:
    delta = _bewerbung(repo, 1, firma="Delta GmbH")
    _antwort(repo, 1, delta, "einladung", _utc(2026, 10, 20, 12, 0),
             reserviert=_utc(2026, 10, 20, 12, 1))

    for tag in (date(2026, 10, 21), date(2026, 10, 30), date(2026, 11, 20)):
        text = _bauen(repo, tag=tag, jetzt=datetime.combine(tag, time(19, 45), timezone.utc))[1]
        assert "Sofort-Nachricht nicht sicher zugestellt" in text, tag
        assert "Antworten heute" not in text, tag


def test_empfaenger_pruefen_und_geht_noch_raus_mit_hermes(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    bereit = _hermes(repo, tmp_path, 1)
    frei = _hermes(repo, tmp_path, 2, an="firma.zwei@gmail.com")
    _vermerken(repo, _utc(2026, 10, 30, 18, 15))  # bereit ab 22:15 UTC = 23:15 Berliner Zeit
    assert autonomie.bereitschaft(repo, bereit).stand == "bereit"
    assert autonomie.bereitschaft(repo, frei).stand == "empfaenger_pruefen"

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Geht noch raus", "Empfänger prüfen"]
    assert _abschnitt(text, "Geht noch raus") == [
        "- Firma1 GmbH – Automation Engineer (m/w/d) → jobs@firma1.de, ab 23:15 Uhr"
    ]
    assert _abschnitt(text, "Empfänger prüfen") == [
        "- Firma2 GmbH – Automation Engineer (m/w/d) → firma.zwei@gmail.com: Freemail-Adresse"
    ]


@pytest.mark.parametrize(
    ("werte", "erwartet"),
    [
        ({"an": "firma1@gmail.com"}, "Freemail-Adresse"),
        ({"anzeige_mit_adresse": False}, "Adresse steht nicht in der Anzeige"),
        ({"impressum": None}, "Domain nicht durch ein Impressum belegt"),
    ],
    ids=["freemail", "nicht_in_anzeige", "domain_unbelegt"],
)
def test_empfaenger_pruefen_nennt_den_grund_lesbar(
    repo: ZentraleRepository, tmp_path: Path, werte: dict[str, object], erwartet: str
) -> None:
    kennung = _hermes(repo, tmp_path, 1, **werte)
    assert autonomie.bereitschaft(repo, kennung).stand == "empfaenger_pruefen"

    zeilen = _abschnitt(_bauen(repo)[1], "Empfänger prüfen")

    assert len(zeilen) == 1 and zeilen[0].endswith(f": {erwartet}")


def test_geht_noch_raus_ohne_vermerk_hat_keine_zeit(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    _hermes(repo, tmp_path, 1)

    zeilen = _abschnitt(_bauen(repo)[1], "Geht noch raus")

    assert zeilen == [
        "- Firma1 GmbH – Automation Engineer (m/w/d) → jobs@firma1.de, Zeit steht noch nicht fest"
    ]


def test_geht_noch_raus_ueber_mitternacht_nennt_den_tag(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    _hermes(repo, tmp_path, 1)
    _vermerken(repo, _utc(2026, 10, 30, 20, 15))  # bereit ab 00:15 UTC = 01:15 am 31.10.

    zeilen = _abschnitt(_bauen(repo, jetzt=_utc(2026, 10, 30, 22, 0))[1], "Geht noch raus")

    assert zeilen[0].endswith("ab 01:15 Uhr am 31.10.")


def test_tagesgrenze_wartet_auf_morgen(repo: ZentraleRepository, tmp_path: Path) -> None:
    _hermes(repo, tmp_path, 1)
    _vermerken(repo, _utc(2026, 10, 30, 14, 0))  # faellig seit 18:00 UTC
    _vergeben(repo, 4, JETZT - timedelta(hours=1))

    vier = _bauen(repo)[1]
    assert _ueberschriften(vier) == ["Geht noch raus"]
    assert _abschnitt(vier, "Geht noch raus")[0].endswith("ab 19:00 Uhr")

    _vergeben(repo, 1, JETZT - timedelta(hours=1), ab_nr=200)
    fuenf = _bauen(repo)[1]
    assert _ueberschriften(fuenf) == ["Wartet auf morgen (Tagesgrenze)"]
    assert _abschnitt(fuenf, "Wartet auf morgen (Tagesgrenze)") == [
        "- Firma1 GmbH – Automation Engineer (m/w/d) → jobs@firma1.de"
    ]


def test_tagesgrenze_gestern_zaehlt_nicht(repo: ZentraleRepository, tmp_path: Path) -> None:
    _hermes(repo, tmp_path, 1)
    _vermerken(repo, _utc(2026, 10, 30, 14, 0))
    _vergeben(repo, 5, _utc(2026, 10, 29, 12, 0))

    assert _ueberschriften(_bauen(repo)[1]) == ["Geht noch raus"]


def test_tagesgrenze_gilt_auch_vor_der_faelligkeit_am_selben_tag(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Sind heute schon fuenf vergeben, geht die Bewerbung auch dann nicht mehr heute raus, wenn
    ihre vier Stunden erst spaeter am Abend ablaufen. Faellt der Ablauf auf den naechsten Berliner
    Tag, gilt die Grenze nicht."""
    _hermes(repo, tmp_path, 1)
    _vermerken(repo, _utc(2026, 10, 30, 18, 15))  # faellig 22:15 UTC = 23:15, noch heute
    _vergeben(repo, 5, JETZT - timedelta(hours=1))

    assert _ueberschriften(_bauen(repo)[1]) == ["Wartet auf morgen (Tagesgrenze)"]

    # Zweite Bewerbung, deren vier Stunden erst nach Mitternacht Berliner Zeit ablaufen.
    _hermes(repo, tmp_path, 3)
    _vermerken(repo, _utc(2026, 10, 30, 20, 15))
    text = _bauen(repo, jetzt=_utc(2026, 10, 30, 22, 0))[1]
    assert [z for z in _abschnitt(text, "Geht noch raus") if "Firma3" in z][0].endswith(
        "ab 01:15 Uhr am 31.10."
    )


def test_offene_fragen_ohne_verfallsdatum(repo: ZentraleRepository, tmp_path: Path) -> None:
    kennung = _hermes(repo, tmp_path, 1, fragen=("Wie viele Jahre Python?",))
    gestellt = _utc(2026, 10, 1, 8, 0)  # lange her: nichts verfaellt mehr
    with repo.connection:
        repo.connection.execute(
            "UPDATE events SET created_at = ? WHERE application_id = ? AND event_type = ?",
            (gestellt.isoformat(), kennung, pruefnotiz.PRUEFNOTIZ),
        )

    text = _bauen(repo)[1]

    assert _ueberschriften(text) == ["Offene Fragen"]
    assert _abschnitt(text, "Offene Fragen") == ["- Firma1 GmbH – Automation Engineer (m/w/d)"]
    assert "verfällt" not in text


def test_beantwortete_fragen_stehen_nicht_mehr_da(repo: ZentraleRepository, tmp_path: Path) -> None:
    kennung = _hermes(repo, tmp_path, 1, fragen=("Wie viele Jahre Python?",))
    pruefnotiz.antworten_erfassen(
        repo, kennung, fassung=1, antworten=[("f1", "Sieben Jahre")], von="felix"
    )

    text = _bauen(repo)[1]

    assert "Offene Fragen" not in text
    assert _ueberschriften(text) == ["Geht noch raus"]


def test_fassungen_ohne_hermes_stehen_nicht_in_der_uebersicht(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Felix' eigene Fassungen laufen ueber das Pult, nicht ueber die Autonomie."""
    _hermes(repo, tmp_path, 1, entwurf_von="operator")

    assert _bauen(repo) == (
        "Bewerbungen am 30.10.2026: 0 versendet, 0 Antworten",
        "Heute nichts Neues.",
    )


def _portal(repo: ZentraleRepository, kennung: str) -> None:
    versandziel_setzen(repo, kennung, kanal="portal", an=None, quelle="pult", von="felix")


def _ziel_unlesbar(repo: ZentraleRepository, kennung: str) -> None:
    bewerbung = repo.get_application(kennung)
    assert bewerbung is not None
    repo.append_event(kennung, bewerbung.run_id, ZIEL_GESETZT, "felix", {"kanal": "brieftaube"})


@pytest.mark.parametrize(
    ("grund", "text", "aufbau"),
    [
        ("portal", "Portal-Bewerbung, bitte selbst abgeben", {"nachher": _portal}),
        ("keine_pruefnotiz", "keine Prüfnotiz von Hermes", {"mit_pruefnotiz": False}),
        ("ziel_unlesbar", "Versandziel nicht lesbar", {"nachher": _ziel_unlesbar}),
    ],
)
def test_braucht_dich_nennt_hermes_fassungen_die_die_autonomie_nicht_entscheidet(
    repo: ZentraleRepository,
    tmp_path: Path,
    grund: str,
    text: str,
    aufbau: dict[str, object],
) -> None:
    """Final-Review F2: Mit Autonomie bekommt Felix fuer Hermes-Fassungen keine Freigabe-Mail. Eine
    Fassung, die die Autonomie nicht entscheiden kann (Portal, keine Pruefnotiz, Ziel unlesbar),
    soll nicht unsichtbar bleiben: Sie steht in "Braucht dich", mit lesbarem Grund."""
    werte = dict(aufbau)
    nachher = werte.pop("nachher", None)
    kennung = _hermes(repo, tmp_path, 1, **werte)
    if callable(nachher):
        nachher(repo, kennung)
    stand = autonomie.bereitschaft(repo, kennung)
    assert (stand.stand, stand.grund) == ("nicht_autonom", grund)

    antwort = _bauen(repo)
    zeilen = _abschnitt(antwort[1], "Braucht dich")

    assert _ueberschriften(antwort[1]) == ["Braucht dich"]
    assert zeilen == [f"- Firma1 GmbH – Automation Engineer (m/w/d): {text}"]


def test_braucht_dich_nennt_fassung_nach_feedback(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """R13: Nach Feedback gibt Felix selbst frei und nichts verfaellt; die Fassung darf in der
    Uebersicht nicht unsichtbar bleiben."""
    kennung = _hermes(repo, tmp_path, 1)
    feedback_erfassen(repo, kennung, fassung=1, kommentar="Bitte kürzer.", text=None, von="felix")
    assert autonomie.bereitschaft(repo, kennung).stand == "feedback_offen"
    with schreibtransaktion(repo):
        abschliessen(
            repo, offenes_feedback_lesen(repo, kennung), FEEDBACK_GESCHEITERT, akteur="zentrale"
        )
    assert autonomie.bereitschaft(repo, kennung).stand == "nach_feedback"

    antwort = _bauen(repo)

    assert _ueberschriften(antwort[1]) == ["Braucht dich"]
    assert _abschnitt(antwort[1], "Braucht dich") == [
        "- Firma1 GmbH – Automation Engineer (m/w/d): nach deinem Feedback – bitte selbst freigeben"
    ]


def test_braucht_dich_nennt_jede_fassung_einzeln_die_aeltesten_zuerst(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    portal = _hermes(repo, tmp_path, 1)
    _portal(repo, portal)
    _hermes(repo, tmp_path, 2, mit_pruefnotiz=False)
    _hermes(repo, tmp_path, 3)  # bereit: gehoert nicht hierher

    zeilen = _abschnitt(_bauen(repo)[1], "Braucht dich")

    assert zeilen == [
        "- Firma1 GmbH – Automation Engineer (m/w/d): Portal-Bewerbung, bitte selbst abgeben",
        "- Firma2 GmbH – Automation Engineer (m/w/d): keine Prüfnotiz von Hermes",
    ]


def test_braucht_dich_nennt_keine_fassung_ohne_hermes(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    """Felix' eigene Fassungen (und die ohne Hermes-Lauf) bekommen ihre Mail; sie stehen nicht in
    der Uebersicht, auch nicht mit Portal-Ziel."""
    eigene = _hermes(repo, tmp_path, 1, entwurf_von="operator")
    _portal(repo, eigene)
    ohne_lauf = _hermes(repo, tmp_path, 2, im_lauf=False, mit_pruefnotiz=False)
    _portal(repo, ohne_lauf)

    assert _bauen(repo) == (
        "Bewerbungen am 30.10.2026: 0 versendet, 0 Antworten",
        "Heute nichts Neues.",
    )


def test_braucht_dich_fehlt_ohne_eintraege(repo: ZentraleRepository, tmp_path: Path) -> None:
    """Ein leerer Abschnitt entfaellt wie die anderen: Eine bereite Fassung und eine mit offener
    Frage gehoeren in ihre eigenen Abschnitte, nicht hierher."""
    _hermes(repo, tmp_path, 1)
    _hermes(repo, tmp_path, 2, fragen=("Frage?",))

    text = _bauen(repo)[1]

    assert "Braucht dich" not in text
    assert _ueberschriften(text) == ["Geht noch raus", "Offene Fragen"]


def test_braucht_dich_fremdtext_einzeilig_und_gekuerzt(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    kennung = _hermes(repo, tmp_path, 1)
    _portal(repo, kennung)
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET company = ?, role = ? WHERE application_id = ?",
            ("Firma\nEins\u202e GmbH", "R" * 300, kennung),
        )

    (zeile,) = _abschnitt(_bauen(repo)[1], "Braucht dich")

    assert "\n" not in zeile and "\u202e" not in zeile
    assert zeile.startswith("- Firma Eins GmbH – RRRR")
    assert "…" in zeile and zeile.endswith(": Portal-Bewerbung, bitte selbst abgeben")


def test_not_aus_aus_dem_pult(repo: ZentraleRepository) -> None:
    stand = not_aus_modul.not_aus_setzen(repo, an=True, von="felix", grund="Probelauf")

    zeilen = _abschnitt(_bauen(repo, not_aus=stand)[1], "Not-Aus")

    assert len(zeilen) == 2
    assert zeilen[0] == "- Der Not-Aus ist an: Es geht nichts raus, bis er gelöst ist."
    assert re.fullmatch(
        r"- Gesetzt im Pult von felix am \d\d\.\d\d\. um \d\d:\d\d Uhr\. Grund: Probelauf",
        zeilen[1],
    )


def test_not_aus_zeit_ist_berliner_zeit(repo: ZentraleRepository) -> None:
    stand = NotAus(
        an=True, quelle="pult", von="sales-ui:felix", seit="2026-10-30T16:12:00+00:00", grund=None
    )

    zeilen = _abschnitt(_bauen(repo, not_aus=stand)[1], "Not-Aus")

    assert zeilen[1] == "- Gesetzt im Pult von felix am 30.10. um 17:12 Uhr."


def test_not_aus_aus_bot_env(repo: ZentraleRepository) -> None:
    stand = not_aus_modul.not_aus_lesen(repo, umgebung=True)

    zeilen = _abschnitt(_bauen(repo, not_aus=stand)[1], "Not-Aus")

    assert zeilen == [
        "- Der Not-Aus ist an: Es geht nichts raus, bis er gelöst ist.",
        "- Er steht in bot.env (BEWERBUNG_NOT_AUS) und lässt sich im Pult nicht lösen.",
    ]


def test_not_aus_aus_fehlt(repo: ZentraleRepository) -> None:
    geloest = not_aus_modul.not_aus_setzen(repo, an=False, von="felix", grund=None)

    for stand in (AUS, geloest):
        assert "Not-Aus" not in _bauen(repo, not_aus=stand)[1]


def test_inhalt_abschnitte(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    _hermes(repo, tmp_path, 1)
    _hermes(repo, tmp_path, 2, an="zwei@gmail.com")
    _hermes(repo, tmp_path, 3, fragen=("Frage?",))
    _hermes(repo, tmp_path, 4, mit_pruefnotiz=False)
    _vermerken(repo, _utc(2026, 10, 30, 18, 15))
    versendet = _versendet(repo, 10, _utc(2026, 10, 30, 8, 0))
    _gestoppt(repo, _bewerbung(repo, 11), _utc(2026, 10, 30, 9, 0))
    _antwort(repo, 1, versendet, "einladung", _utc(2026, 10, 30, 17, 0),
             reserviert=_utc(2026, 10, 30, 17, 1))
    stand = not_aus_modul.not_aus_setzen(repo, an=True, von="felix", grund=None)

    text = _bauen(repo, not_aus=stand)[1]

    assert _ueberschriften(text) == [
        "Versendet",
        "Geht noch raus",
        "Empfänger prüfen",
        "Offene Fragen",
        "Braucht dich",
        "Gestoppt oder verfallen",
        "Antworten heute",
        "Sofort-Nachricht nicht sicher zugestellt",
        "Not-Aus",
    ]
    # Jeder Abschnitt steht genau einmal da, getrennt durch eine Leerzeile.
    assert "\n\n\n" not in text and not text.startswith("\n") and not text.endswith("\n")
    # "Wartet auf morgen" ist leer und fehlt.
    assert "Wartet auf morgen" not in text


def test_bauen_ist_nur_lesend(repo: ZentraleRepository, tmp_path: Path) -> None:
    _hermes(repo, tmp_path, 1)
    _versendet(repo, 10, _utc(2026, 10, 30, 8, 0))
    davor = repo.connection.total_changes

    _bauen(repo)
    _bauen(repo)

    assert repo.connection.total_changes == davor
    assert not repo.connection.in_transaction


# --- Fremder Text ---------------------------------------------------------------------


def test_fremdtext_einzeilig(repo: ZentraleRepository) -> None:
    kennung = _versendet(repo, 1, _utc(2026, 10, 30, 8, 0), an="bewerbung@echo.example")
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET company = ?, role = ? WHERE application_id = ?",
            (
                "Acme\nGmbH\r\n\x07‮ (Zeile 2) und\u0085mehr",
                "Rolle\twaagerecht\x00 mit https://boese.example/pfad",
                kennung,
            ),
        )

    text = _bauen(repo)[1]

    (zeile,) = _abschnitt(text, "Versendet")
    assert zeile.startswith("- Acme GmbH ")
    assert "hxxps[:]//boese.example/pfad" in zeile
    assert "https://" not in text
    erlaubt = {"\n"}
    for zeichen in text:
        verboten = {"Cc", "Cf", "Cs", "Zl", "Zp"}
        assert zeichen in erlaubt or unicodedata.category(zeichen) not in verboten
    assert "\r" not in text


def test_fremdtext_ist_gekuerzt(repo: ZentraleRepository) -> None:
    lang = "x" * 250  # die Aufnahme erlaubt Namen bis 300 Zeichen
    delta = _bewerbung(repo, 1, firma=lang, rolle=lang)
    _antwort(repo, 1, delta, "einladung", _utc(2026, 10, 30, 17, 0),
             betreff="Einladung zum\nGespräch " + lang)
    stopp_id = _bewerbung(repo, 2, firma="Stopp AG")
    _gestoppt(repo, stopp_id, _utc(2026, 10, 30, 9, 0), grund="x" * 500)

    text = _bauen(repo)[1]

    (antwort,) = _abschnitt(text, "Antworten heute")
    betreff = antwort.split("„", 1)[1].rsplit("“", 1)[0]
    assert len(betreff) <= 120 and betreff.endswith("…")
    assert betreff.startswith("Einladung zum Gespräch ")
    firma = antwort.split(" – ", 1)[1].split(":", 1)[0]
    assert len(firma) <= tagesuebersicht.MAX_NAME
    (stopp,) = _abschnitt(text, "Gestoppt oder verfallen")
    grund = stopp.split("Grund: ", 1)[1]
    assert len(grund) <= 120 and grund.endswith("…")
    for zeile in text.split("\n"):
        assert len(zeile) <= 400, zeile


def test_kurzer_fremdtext_bleibt_unveraendert() -> None:
    assert tagesuebersicht._kurz("Acme GmbH", 80) == "Acme GmbH"
    assert tagesuebersicht._kurz("x" * 80, 80) == "x" * 80
    assert tagesuebersicht._kurz("x" * 81, 80) == "x" * 79 + "…"
    assert tagesuebersicht._kurz("ab " + "x" * 200, 4) == "ab…"
    assert tagesuebersicht._kurz(None, 80) == ""


def test_betreff_des_ergebnisses_enthaelt_keinen_fremdtext(repo: ZentraleRepository) -> None:
    kennung = _versendet(repo, 1, _utc(2026, 10, 30, 8, 0))
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET company = ? WHERE application_id = ?",
            ("Zeile1\nBcc: boese@example.org", kennung),
        )

    betreff, text = _bauen(repo)

    assert betreff == "Bewerbungen am 30.10.2026: 1 versendet, 0 Antworten"
    assert "\nBcc:" not in text


def test_gmail_link_bleibt_unveraendert_und_die_message_id_wird_entschaerft(
    repo: ZentraleRepository,
) -> None:
    delta = _bewerbung(repo, 1, firma="Delta GmbH")
    zeit = _utc(2026, 10, 30, 18, 0)
    reserviert = JETZT - timedelta(hours=1)
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, "
            "kandidaten_json, gemeldet_am, eingeordnet_am, application_id, art, zitat, "
            "sofort_reserviert_am) VALUES (?, 'vibemind', 'a', 'b', 'Hallo', 'd', '[]', ?, ?, ?, "
            "'einladung', 'z', ?)",
            (
                "<x@https://boese.example>",
                zeit.isoformat(),
                zeit.isoformat(),
                delta,
                reserviert.isoformat(),
            ),
        )

    zeilen = _abschnitt(_bauen(repo)[1], "Sofort-Nachricht nicht sicher zugestellt")

    assert zeilen[1] == "  Message-ID: <x@hxxps[:]//boese.example>"
