"""Absende-Erkennung: Anfrage erkennen, Antwort bewerten."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from bewerbung.portal.absenden import (
    ABSENDE_SKRIPT,
    DIENSTE,
    SCHARF_S,
    AbsendeErkennung,
    bewerte_antwort,
)

FIX = Path(__file__).parent / "fixtures" / "portal_antworten"
JSON = "application/json; charset=utf-8"


def _lies(name: str) -> bytes:
    return (FIX / name).read_bytes()


@pytest.mark.parametrize("status", [200, 201, 204, 301, 302])
def test_2xx_und_3xx_sind_abgeschickt(status: int) -> None:
    assert bewerte_antwort(status, JSON, _lies("json_ok.json")) == ("abgeschickt", None)
    assert bewerte_antwort(status, "text/html", _lies("html_ok.html")) == ("abgeschickt", None)
    assert bewerte_antwort(status, "", b"") == ("abgeschickt", None)


@pytest.mark.parametrize(
    ("ct", "name"),
    [
        (JSON, "json_errors.json"),
        ("APPLICATION/JSON", "json_success_false.json"),
        ("text/html; charset=utf-8", "html_alert.html"),
    ],
)
def test_200_mit_fehlerliste_ist_nicht_abgeschickt(ct: str, name: str) -> None:
    assert bewerte_antwort(200, ct, _lies(name)) == ("fehlgeschlagen", "fehlerliste")


@pytest.mark.parametrize(
    "body",
    [
        b'{"errors": []}',
        b'{"errors": {}}',
        b'{"error": null}',
        b'{"error": false}',
        b'{"error": ""}',
        b'{"error": 0}',
        b'{"error": []}',
        b'{"error": {}}',
        b'{"success": "false"}',
        b'{kaputt',
    ],
)
def test_leere_fehlerfelder_sind_kein_fehler(body: bytes) -> None:
    assert bewerte_antwort(200, JSON, body) == ("abgeschickt", None)


@pytest.mark.parametrize(
    "body",
    [
        b'{"error": "boom"}',
        b'{"validation_errors": ["x"]}',
        b'{"errors": "x"}',
        b'{"error": true}',
        b'{"error": 1}',
        b'{"error": {"code": "x"}}',
    ],
)
def test_nicht_leere_fehlerfelder_sind_fehler(body: bytes) -> None:
    assert bewerte_antwort(200, JSON, body) == ("fehlgeschlagen", "fehlerliste")


@pytest.mark.parametrize(
    "html",
    [
        b'<input ARIA-INVALID=\'true\'>',
        b'<input aria-invalid=true>',
        b'<div ROLE="alert"><span>Fehler</span></div>',
    ],
)
def test_html_fehlermarken(html: bytes) -> None:
    assert bewerte_antwort(200, "text/html", html) == ("fehlgeschlagen", "fehlerliste")


def test_html_aria_invalid_false_ist_kein_fehler() -> None:
    assert bewerte_antwort(200, "text/html", b'<input aria-invalid="false">') == ("abgeschickt", None)


def test_nur_erstes_mibibyte_wird_gelesen() -> None:
    body = b" " * (1024 * 1024) + b'{"errors": ["x"]}'
    assert bewerte_antwort(200, JSON, body) == ("abgeschickt", None)


@pytest.mark.parametrize("status", [400, 404, 422, 500, 503])
def test_4xx_5xx_und_abbruch_sind_fehlgeschlagen(status: int) -> None:
    assert bewerte_antwort(status, JSON, b"{}") == ("fehlgeschlagen", f"http_{status}")
    assert bewerte_antwort(None, "", b"") == ("fehlgeschlagen", "abgebrochen")


def _erkennung(zeit: list[float]) -> AbsendeErkennung:
    return AbsendeErkennung(formular_host="Jobs.Example.org.", portal="", uhr=lambda: zeit[0])


def test_nur_scharfe_nicht_get_an_formular_host_zaehlt() -> None:
    zeit = [100.0]
    e = _erkennung(zeit)
    url = "https://jobs.example.org/bewerbung/senden"
    assert not e.ist_absendeanfrage("POST", url)  # ungescharft
    e.scharf()
    for methode in ("GET", "head", "OPTIONS"):
        assert not e.ist_absendeanfrage(methode, url)
    assert not e.ist_absendeanfrage("POST", "https://fremd.example.com/x")
    assert e.ist_absendeanfrage("POST", url)
    e.gruppe_schliessen()
    assert not e.ist_absendeanfrage("POST", url)  # nach der Gruppe unscharf
    e.scharf()
    zeit[0] += SCHARF_S + 1
    assert not e.ist_absendeanfrage("POST", url)  # nach 61 s
    e.scharf()
    zeit[0] += SCHARF_S
    assert e.ist_absendeanfrage("PUT", url)  # genau 60 s zaehlt noch


def test_nach_dem_ersten_treffer_sammelt_die_erkennung_bis_die_gruppe_schliesst() -> None:
    """Die Entscheidung faellt nicht nach der ersten Anfrage: Weitere passende Anfragen gehoeren
    zur Gruppe, auch nach SCHARF_S, bis der Worker sie schliesst (R42)."""
    zeit = [0.0]
    e = _erkennung(zeit)
    url = "https://jobs.example.org/bewerbung/senden"
    e.scharf()
    assert e.ist_absendeanfrage("POST", "https://jobs.example.org/upload")
    assert e.sammelt
    zeit[0] = SCHARF_S + 10
    assert e.ist_absendeanfrage("POST", url)
    assert not e.ist_absendeanfrage("GET", url)
    assert not e.ist_absendeanfrage("POST", "https://fremd.example.com/x")
    e.entschaerfen()  # Eingabe beendet nur den Klick, nicht die offene Gruppe
    assert e.ist_absendeanfrage("POST", url)
    e.gruppe_schliessen()
    assert not e.sammelt
    assert not e.ist_absendeanfrage("POST", url)


def test_arbeitnow_zaehlt_nur_den_absende_endpunkt() -> None:
    """Spec §9: Bei arbeitnow ist `POST …/api/<anzeige>/send_application` das Absenden; andere
    Nicht-GET-Anfragen an arbeitnow (Upload, Statistik) zaehlen nicht (R42)."""
    e = AbsendeErkennung(formular_host="www.arbeitnow.com", portal="arbeitnow", uhr=lambda: 0.0)
    e.scharf()
    assert not e.ist_absendeanfrage("POST", "https://www.arbeitnow.com/api/abc/upload")
    assert not e.ist_absendeanfrage("POST", "https://www.arbeitnow.com/api/abc/send_application/x")
    assert not e.ist_absendeanfrage("POST", "https://www.arbeitnow.com/send_application")
    assert not e.sammelt
    assert e.ist_absendeanfrage("POST", "https://arbeitnow.com/api/abc-123/send_application?x=1")
    assert e.ist_absendeanfrage("PUT", "https://www.arbeitnow.com/api/abc/send_application/")
    # Fuer den Zweifel vor der Uebergabe (R28) bleibt jede Nicht-GET-Anfrage an den Host verdaechtig.
    assert e.geht_ans_formular("POST", "https://www.arbeitnow.com/api/abc/upload")


def test_endpunkt_ohne_klick_nur_bei_portalen_mit_endpunkt() -> None:
    """R72: Nicht-GET an den bekannten Absende-Endpunkt, ob scharf oder nicht, nur fuer Portale
    mit Endpunkt (arbeitnow); derselbe Pfad wie beim Schaerfen, keine Beacons, kein GET."""
    e = AbsendeErkennung(formular_host="www.arbeitnow.com", portal="arbeitnow", uhr=lambda: 0.0)
    assert e.geht_an_den_endpunkt("POST", "https://www.arbeitnow.com/api/abc/send_application")
    assert e.geht_an_den_endpunkt("PUT", "https://arbeitnow.com/api/abc-123/send_application?x=1")
    assert not e.geht_an_den_endpunkt("GET", "https://www.arbeitnow.com/api/abc/send_application")
    assert not e.geht_an_den_endpunkt("POST", "https://www.arbeitnow.com/api/abc/upload")
    assert not e.geht_an_den_endpunkt("POST", "https://www.arbeitnow.com/send_application")
    assert not e.geht_an_den_endpunkt("POST", "https://evil.example/api/abc/send_application")
    assert not e.geht_an_den_endpunkt(
        "POST", "https://www.arbeitnow.com/api/abc/send_application", "ping"
    )
    assert not e.sammelt  # oeffnet keine Gruppe
    allgemein = AbsendeErkennung(formular_host="jobs.beispiel.de", portal="unbekannt")
    assert not allgemein.geht_an_den_endpunkt("POST", "https://jobs.beispiel.de/api/x/send_application")


@pytest.mark.parametrize("art", ["ping", "beacon", " PING "])
def test_beacons_gehoeren_nie_zur_gruppe(art: str) -> None:
    """sendBeacon (Playwright-Ressourcentyp `ping`) eroeffnet keine Gruppe und tritt keiner
    offenen bei, auch nicht am arbeitnow-Endpunkt (R58)."""
    e = _erkennung([0.0])
    url = "https://jobs.example.org/bewerbung/senden"
    e.scharf()
    assert not e.ist_absendeanfrage("POST", url, art)
    assert not e.sammelt
    assert e.ist_absendeanfrage("POST", url, "fetch")
    assert not e.ist_absendeanfrage("POST", url, art)  # auch nicht in der offenen Gruppe
    a = AbsendeErkennung(formular_host="www.arbeitnow.com", portal="arbeitnow", uhr=lambda: 0.0)
    a.scharf()
    endpunkt = "https://www.arbeitnow.com/api/abc/send_application"
    assert not a.ist_absendeanfrage("POST", endpunkt, art)
    assert a.ist_absendeanfrage("POST", endpunkt, "xhr")


def test_scharf_startet_fenster_neu() -> None:
    zeit = [0.0]
    e = _erkennung(zeit)
    e.scharf()
    zeit[0] = 50.0
    e.scharf()
    zeit[0] = 100.0
    assert e.ist_absendeanfrage("POST", "https://jobs.example.org/apply")


def test_formular_host_vergleich() -> None:
    zeit = [0.0]
    e = _erkennung(zeit)
    e.scharf()
    assert e.ist_absendeanfrage("POST", "https://JOBS.example.org:443/apply?x=1")
    e = AbsendeErkennung(formular_host="jobs.example.org:8443", portal="x", uhr=lambda: 0.0)
    e.scharf()
    assert not e.ist_absendeanfrage("POST", "https://jobs.example.org/apply")
    assert e.ist_absendeanfrage("POST", "https://jobs.example.org:8443/apply")


def test_geht_ans_formular_ohne_scharf() -> None:
    """Fuer den Zweifel vor der Uebergabe (R28): dieselbe Host-Regel, ohne Klick-Fenster."""
    e = AbsendeErkennung(formular_host="Jobs.Example.org.", portal="arbeitnow", uhr=lambda: 0.0)
    assert e.geht_ans_formular("POST", "https://JOBS.example.org:443/apply?x=1")
    assert e.geht_ans_formular("PUT", "https://www.arbeitnow.com/api/abc/send_application")
    for methode in ("GET", "head", "OPTIONS"):
        assert not e.geht_ans_formular(methode, "https://jobs.example.org/apply")
    assert not e.geht_ans_formular("POST", "https://fremd.example.com/x")
    assert not e.ist_absendeanfrage("POST", "https://jobs.example.org/apply")  # schaerft nicht


def test_ergebnis_delegiert() -> None:
    e = _erkennung([0.0])
    assert e.ergebnis(500, "", b"") == ("fehlgeschlagen", "http_500")


def test_dienste_arbeitnow() -> None:
    assert DIENSTE["arbeitnow"] == frozenset({"www.arbeitnow.com", "arbeitnow.com"})


def test_absende_skript_loest_nichts_aus() -> None:
    for verboten in (".click(", ".submit(", "requestSubmit", "dispatchEvent",
                     "preventDefault", "stopPropagation"):
        assert verboten not in ABSENDE_SKRIPT
    assert 'typeof window.__bewerbung_absenden === "function"' in ABSENDE_SKRIPT
    assert 'typeof window.__bewerbung_eingabe === "function"' in ABSENDE_SKRIPT
    assert "true)" in ABSENDE_SKRIPT and "try" in ABSENDE_SKRIPT
    for ereignis in ('"submit"', '"click"', '"keydown"', '"pointerdown"'):
        assert ereignis in ABSENDE_SKRIPT


def test_entschaerfen_beendet_scharf_ohne_ergebnis() -> None:
    zeit = [0.0]
    e = _erkennung(zeit)
    url = "https://jobs.example.org/apply"
    e.entschaerfen()  # ungescharft: harmlos
    e.scharf()
    e.entschaerfen()
    assert not e.ist_absendeanfrage("POST", url)
    e.scharf()
    assert e.ist_absendeanfrage("POST", url)


@pytest.mark.parametrize(
    ("beschriftung", "schritt"),
    [
        ("Weiter", True),
        ("  weiter\n zu Schritt 2 ", True),
        ("Weiter zur Bewerbung", True),
        ("Nächste Seite", True),
        ("NÄCHSTE", True),
        ("Next", True),
        ("Continue", True),
        ("Fortfahren", True),
        ("Zurück", True),
        ("Back", True),
        ("Vorherige Seite", True),
        ("Previous step", True),
        ("Speichern", True),
        ("Save draft", True),
        ("Bewerbung absenden", False),
        ("Jetzt bewerben", False),
        ("Absenden", False),
        ("Senden", False),
        ("", False),
        ("Weiter und absenden", False),
        ("Speichern und Bewerbung abschicken", False),
        ("Weiter: Bewerbung senden", False),
        ("Continue to submit application", False),
        # Upload-Knoepfe (R27a): Die Beschriftung enthaelt das Muster irgendwo.
        ("Bewerbungsunterlagen hochladen", True),
        ("Lebenslauf HOCHLADEN", True),
        ("Upload CV", True),
        ("Anhang hinzufügen", True),
        ("Zeugnisse anhängen", True),
        ("Attach resume", True),
        ("Datei auswählen", True),
        ("Durchsuchen…", True),
        ("Browse files", True),
        ("Choose file", True),
        ("Dokumente auswählen", True),
        ("Hochladen und Bewerbung absenden", False),
        ("Anhänge prüfen und abschicken", False),
        ("Mit Lebenslauf bewerben", False),
        # Nebenknoepfe servergerenderter Formulare (R59): irgendwo in der Beschriftung.
        ("Hinzufügen", True),
        ("Weitere Sprache hinzufuegen", True),
        ("Add", True),
        ("Add language", True),
        ("Eintrag entfernen", True),
        ("Remove", True),
        ("Löschen", True),
        ("Zeile loeschen", True),
        ("Delete", True),
        ("Entwurf speichern", True),
        ("Bewerbung speichern", True),
        ("Save", True),
        ("Als Entwurf ablegen", True),
        ("Draft", True),
        ("Eine Seite zurück", True),
        ("Go back", True),
        ("Vorschau", True),
        ("Preview", True),
        ("Abbrechen", True),
        ("Cancel", True),
        ("Bewerbung speichern und absenden", False),
        ("Entwurf verwerfen und Bewerbung absenden", True),  # Entwurf: nie, auch ueber ECHT (R71)
        ("Address", False),
        # Kombinierte Beschriftungen, die selbst absenden (R69) ...
        ("Speichern und absenden", False),
        ("Save and submit", False),
        ("Save & Submit", False),
        ("Save and apply", False),
        ("Preview and submit", False),
        ("Vorschau und absenden", False),
        ("Daten speichern und bewerben", False),
        ("Speichern und abschicken", False),
        # ... aber nicht Speichern allein oder mit einem Schritt.
        ("Speichern", True),
        ("Speichern und weiter", True),
        ("Save and continue", True),
        ("Save and close", True),
        ("Preview application", True),
    ],
)
def test_schritt_und_upload_knoepfe_machen_nicht_scharf(beschriftung: str, schritt: bool) -> None:
    from bewerbung.portal.absenden import schaerft_nicht

    assert schaerft_nicht(beschriftung) is schritt


@pytest.mark.parametrize(
    ("beschriftung", "formular_submit", "scharf"),
    [
        # Positivliste (R42): Beschriftung mit starkem Absende-Muster ...
        ("Bewerbung absenden", False, True),
        ("Jetzt bewerben", False, True),
        ("Apply now", False, True),
        ("Senden", False, True),
        ("Submit", False, True),
        ("Antrag abschicken", False, True),
        # ... oder der ausdrueckliche Submit-Knopf des erkannten Bewerbungsformulars.
        ("OK", True, True),
        ("", True, True),
        # Typlose Knoepfe ohne Treffer schaerfen nicht, auch im Formular.
        ("Hinzufügen", False, False),
        ("OK", False, False),
        ("", False, False),
        ("Weitere Sprache", False, False),
        # Schritt- und Upload-Knoepfe nie, auch als Submit des Formulars (R24, R27a).
        ("Weiter", True, False),
        ("Lebenslauf hochladen", True, False),
        ("Weiter und absenden", False, True),
        # Nebenknoepfe mit type=submit im markierten Formular schaerfen nicht (R59) ...
        ("Hinzufügen", True, False),
        ("Entfernen", True, False),
        ("Entwurf speichern", True, False),
        ("Vorschau", True, False),
        ("Abbrechen", True, False),
        ("Bewerbung speichern", False, False),
        # ... ausser die Beschriftung sagt selbst, dass sie absendet (ECHT_MUSTER).
        ("Bewerbung speichern und absenden", True, True),
        ("Bewerbung speichern und absenden", False, True),
        ("Address", True, True),
        # Kombinierte Beschriftungen schaerfen, als Submit wie als typloser Knopf (R69) ...
        ("Speichern und absenden", True, True),
        ("Save and submit", True, True),
        ("Save and submit", False, True),
        ("Save & Submit", False, True),
        ("Preview and submit", False, True),
        ("Daten speichern und bewerben", False, True),
        ("Save and apply", True, True),
        # ... "Speichern" allein, als Entwurf oder mit einem Schritt nie.
        ("Speichern", True, False),
        ("Entwurf speichern", False, False),
        ("Speichern und weiter", True, False),
        ("Save and continue", True, False),
    ],
)
def test_nur_die_positivliste_schaerft(beschriftung: str, formular_submit: bool, scharf: bool) -> None:
    from bewerbung.portal.absenden import schaerft

    assert schaerft(beschriftung, formular_submit=formular_submit) is scharf


def test_absende_skript_prueft_die_schrittregel_bei_klick_und_submit() -> None:
    from bewerbung.portal.absenden import (
        ECHT_MUSTER,
        NEBEN_MUSTER,
        SCHRITT_MUSTER,
        TEXT_MUSTER,
        UPLOAD_MUSTER,
    )

    assert f"/{SCHRITT_MUSTER}/i" in ABSENDE_SKRIPT
    assert f"/{UPLOAD_MUSTER}/i" in ABSENDE_SKRIPT
    assert f"/{NEBEN_MUSTER}/i" in ABSENDE_SKRIPT
    assert f"/{ECHT_MUSTER}/i" in ABSENDE_SKRIPT
    assert f"/{TEXT_MUSTER}/i" in ABSENDE_SKRIPT
    # submit ueber einen Weiter-Knopf zaehlt nicht; der Knopf kommt ueber den beim Start
    # gesicherten Getter (R76f).
    assert 'lies(SubmitEvent.prototype, "submitter")' in ABSENDE_SKRIPT


def test_nebenknopf_muster_wie_im_brief() -> None:
    """R59: die Liste aus dem Brief, woertlich; im Seitenskript dieselbe Ausnahme wie in Python
    (Schritt, Upload, Nebenknopf nie, ausser ECHT trifft)."""
    from bewerbung.portal.absenden import NEBEN_MUSTER

    assert NEBEN_MUSTER == (
        r"hinzufüg|hinzufueg|add\b|entfern|remove|lösch|loesch|delete|speicher|save|entwurf|"
        r"draft|zurück|zurueck|back\b|vorschau|preview|abbrech|cancel"
    )
    assert "(SCHRITT.test(b) || UPLOAD.test(b) || NEBEN.test(b)) && !ECHT.test(b)" in ABSENDE_SKRIPT


@pytest.mark.parametrize(
    "beschriftung",
    [
        "Save & send draft",
        "Save and submit later",
        "Entwurf speichern und senden",
        "Save and sender",
        "Bewerbung später absenden",
        "Spaeter bewerben",
        "Submit draft",
    ],
)
@pytest.mark.parametrize("formular_submit", [False, True])
def test_entwurf_spaeter_und_halbe_woerter_schaerfen_nie(beschriftung: str, formular_submit: bool) -> None:
    """Entwurf, draft, spaeter, later: nie scharf, auch nicht ueber ECHT; das kombinierte Muster
    endet an einer Wortgrenze ("sender" ist kein "send", R71)."""
    from bewerbung.portal.absenden import schaerft, schaerft_nicht

    assert schaerft_nicht(beschriftung) is True
    assert schaerft(beschriftung, formular_submit=formular_submit) is False


@pytest.mark.parametrize(
    "beschriftung", ["Save and submit", "Speichern und absenden", "Bewerbung absenden"]
)
def test_kombinierte_beschriftungen_schaerfen_weiter(beschriftung: str) -> None:
    from bewerbung.portal.absenden import schaerft

    assert schaerft(beschriftung) is True
    assert schaerft(beschriftung, formular_submit=True) is True


@pytest.mark.parametrize(
    ("beschriftung", "nachlauf", "nie_mit_absenden"),
    [
        # NIE und ECHT (R72) bzw. NIE und TEXT (R74b a): Nachlauf, nie scharf, auch als Submit.
        ("Entwurf verwerfen und Bewerbung absenden", True, True),
        ("Save & send draft", True, True),
        ("Save and submit later", True, True),
        ("Entwurf speichern und senden", True, True),
        ("Spaeter bewerben", True, True),
        # NIE allein: weder scharf noch Nachlauf.
        ("Entwurf speichern", False, False),
        # ECHT allein schaerft (kein Nachlauf), Schritt-Knopf ist bekannt (kein Nachlauf).
        ("Bewerbung absenden", False, False),
        ("Weiter", False, False),
        # Knopf ohne Beschriftung: unbekannt, Nachlauf (R74a); als Formular-Submit schaerft er.
        ("", True, False),
    ],
)
def test_nachlauf_bei_nie_mit_absende_wort_und_bei_unbekannten_knoepfen(
    beschriftung: str, nachlauf: bool, nie_mit_absenden: bool
) -> None:
    """`startet_nachlauf` trifft NIE zusammen mit ECHT oder TEXT (R72, R74b a) und unbekannte
    Knoepfe (R74a); NIE allein und ECHT allein nicht. NIE mit Absende-Wort schaerft nie, auch
    nicht als ausdruecklicher Submit des markierten Formulars (R71)."""
    from bewerbung.portal.absenden import schaerft, startet_nachlauf

    assert startet_nachlauf(beschriftung) is nachlauf
    if nachlauf:
        assert schaerft(beschriftung) is False
    if nie_mit_absenden:
        assert schaerft(beschriftung, formular_submit=True) is False


@pytest.mark.parametrize(
    ("beschriftung", "nachlauf", "scharf"),
    [
        # Unbekannte Knoepfe (R74a): kein Absende-Muster, keine bekannte Nicht-Absende-Klasse.
        ("Fertig", True, False),
        ("Finish", True, False),
        ("Los", True, False),
        ("Bestätigen", True, False),
        ("OK", True, False),
        ("Bilateral", True, False),
        # Bekannte Nicht-Absende-Klassen: weder scharf noch Nachlauf.
        ("Anmelden", False, False),
        ("Sign in", False, False),
        ("Log in", False, False),
        ("Login", False, False),
        ("Einloggen", False, False),
        ("Sign up", False, False),
        ("Registrieren", False, False),
        ("Passwort vergessen?", False, False),
        ("Weiter", False, False),
        ("Datei hochladen", False, False),
        ("Hinzufügen", False, False),
        ("Entwurf speichern", False, False),
        ("Entwürfe", False, False),
        ("Später erinnern", False, False),
        # NIE und TEXT (R74b a): Nachlauf, nie scharf.
        ("Jetzt bewerben, Unterlagen später nachreichen", True, False),
        # ANMELDE ist nur Ausschluss fuer "unbekannt" und aendert das Schaerfen nicht.
        ("Anmelden und bewerben", False, True),
        ("Bewerbung absenden", False, True),
    ],
)
def test_startet_nachlauf_kennt_unbekannte_knoepfe(beschriftung: str, nachlauf: bool, scharf: bool) -> None:
    from bewerbung.portal.absenden import schaerft, startet_nachlauf

    assert startet_nachlauf(beschriftung) is nachlauf
    assert schaerft(beschriftung) is scharf


def test_anmelde_muster_wie_im_brief_auch_im_seitenskript() -> None:
    """R74a: ANMELDE nur als Ausschluss fuer "unbekannt"; dieselbe Zeichenkette im Seitenskript."""
    from bewerbung.portal.absenden import ANMELDE_MUSTER

    assert ANMELDE_MUSTER == r"anmeld|einlogg|login|log in|sign in|sign up|registrier|passwort|password"
    assert f"/{ANMELDE_MUSTER}/i" in ABSENDE_SKRIPT


def test_absende_skript_meldet_den_nachlauf_klick() -> None:
    """Das Seitenskript meldet einen Klick (oder Submit ueber einen Knopf), der nur den Nachlauf
    startet, ueber ein eigenes Binding; dieselbe Regel wie `startet_nachlauf` (R72, R74). Ein
    unechter Klick meldet es mit dem Argument "unecht" (R76b)."""
    assert "if (NIE.test(b)) { return ECHT.test(b) || TEXT.test(b); }" in ABSENDE_SKRIPT
    assert 'melde("__bewerbung_nachlauf", art)' in ABSENDE_SKRIPT
    assert "else if (startetNachlauf(k)) { aufNachlauf(); }" in ABSENDE_SKRIPT
    assert 'if (schaerft(k) || startetNachlauf(k)) { aufNachlauf("unecht"); }' in ABSENDE_SKRIPT


# --- Das Seitenskript selbst, in Node mit einem kleinen DOM-Fake --------------------------------

_NODE = shutil.which("node")
_OHNE_NODE = pytest.mark.skipif(_NODE is None, reason="node fehlt")

# Fuehrt ABSENDE_SKRIPT aus und loest je Fall ein Ereignis aus; Ergebnis: die gemeldeten Bindings.
_SEITE_JS = r"""
"use strict";
const daten = JSON.parse(require("fs").readFileSync(0, "utf8"));
const gemeldet = [];
// Eigene Kopien fuer den Prueflauf: Faelle ueberschreiben als "Seite" Prototypen (R76f).
const stelle = setTimeout;
const warte = () => new Promise((fertig) => { stelle(fertig, 0); });
const hexec = Function.prototype.call.bind(RegExp.prototype.exec);
global.window = global;
// Das Skript lauscht am window (capture, R77d); hier ruft `ausloesen` die Listener direkt.
window.addEventListener = (art, fn) => { (handler[art] = handler[art] || []).push(fn); };
for (const name of ["absenden", "nachlauf", "eingabe"]) {
  // Mit Argument (etwa "unecht", R76b) als "nachlauf:unecht".
  window["__bewerbung_" + name] = (...args) => { gemeldet.push([name, ...args].join(":")); };
}
const handler = {};
let alleElemente = [];  // je Fall neu; Reihenfolge = Baumreihenfolge
// Die Zeit der Ereignisse (timeStamp) stellt der Fall: Gesten davor mit Abstand (R76c).
// performance.now gibt es wie im Browser; das Skript nutzt es nicht mehr (R76f).
let uhr = 0;
Object.defineProperty(globalThis, "performance", {
  value: { now: () => uhr }, configurable: true, writable: true,
});
// Ein kleiner DOM mit Methoden und Gettern auf den Prototypen wie im Browser: Das Skript sichert
// sie beim Start (R76f); danach darf ein Fall sie als "Seite" ueberschreiben.
class FNode {
  contains(anderes) {
    for (let e = anderes; e; e = e._eltern) { if (e === this) { return true; } }
    return false;
  }
  get textContent() { return this._text; }
}
class FElement extends FNode {
  constructor(tag, attrs, text, eltern) {
    super();
    this._tag = tag;
    this._attrs = attrs || {};
    this._text = text || "";
    this._eltern = eltern || null;
    this._formular = null;
    for (let e = this._eltern; e; e = e._eltern) { if (e._tag === "form") { this._formular = e; break; } }
    if (this._formular) { this._formular._elemente.push(this); }
    alleElemente.push(this);
  }
  get tagName() { return this._tag.toUpperCase(); }
  getAttribute(n) { return Object.prototype.hasOwnProperty.call(this._attrs, n) ? this._attrs[n] : null; }
  _sendet() { return false; }
  matches(waehler) {
    return waehler.split(",").some((teil) => {
      const w = teil.trim();
      const m = hexec(/^([a-z]*)(?:\[([a-z]+)=([a-z]+)\])?(:default)?$/, w);
      if (!m) { throw new Error("Waehler " + w); }
      if (m[1] && m[1] !== this._tag) { return false; }
      if (m[2] && String(this._attrs[m[2]] || "").toLowerCase() !== m[3]) { return false; }
      // :default ist der Standardknopf: der erste Submit-Knopf des Formulars.
      return !m[4] || (!!this._formular && this._formular._elemente.find((e) => e._sendet()) === this);
    });
  }
  closest(waehler) {
    for (let e = this; e; e = e._eltern) { if (passt(e, waehler)) { return e; } }
    return null;
  }
}
const passt = Function.prototype.call.bind(FElement.prototype.matches);
const EINGABE_TYPEN = [
  "text", "search", "url", "tel", "email", "password", "number", "date", "month", "week", "time",
  "datetime-local", "checkbox", "radio", "file", "submit", "image", "button", "reset", "hidden",
  "range", "color",
];
// Wie im Browser werfen die Getter einer Element-Klasse fuer jedes andere Element ("Illegal
// invocation"); das Skript erkennt so input und button.
const nurFuer = (el, Klasse) => {
  if (!(el instanceof Klasse)) { throw new TypeError("Illegal invocation"); }
  return el;
};
class FHTMLElement extends FElement {}
class FForm extends FHTMLElement {
  constructor(tag, attrs, text, eltern) { super(tag, attrs, text, eltern); this._elemente = []; }
}
class FInput extends FHTMLElement {
  get type() {
    const t = String(nurFuer(this, FInput)._attrs.type || "").toLowerCase();
    return EINGABE_TYPEN.includes(t) ? t : "text";
  }
  get value() { return nurFuer(this, FInput)._attrs.value || ""; }
  get form() { return nurFuer(this, FInput)._formular; }
  _sendet() { return this.type === "submit" || this.type === "image"; }
}
class FButton extends FHTMLElement {
  get type() {
    const t = String(nurFuer(this, FButton)._attrs.type || "").toLowerCase();
    return t === "reset" || t === "button" ? t : "submit";
  }
  get form() { return nurFuer(this, FButton)._formular; }
  _sendet() { return this.type === "submit"; }
}
class FTextArea extends FHTMLElement {
  get value() { return nurFuer(this, FTextArea)._text; }
  get form() { return nurFuer(this, FTextArea)._formular; }
}
class FEvent {
  constructor(echt, ziel) {
    // isTrusted ist im Browser eine eigene, unveraenderliche Eigenschaft jedes Ereignisses.
    Object.defineProperty(this, "isTrusted", { value: echt, enumerable: true });
    this._ziel = ziel;
    this._zeit = uhr;
  }
  get target() { return this._ziel; }
  get timeStamp() { return this._zeit; }
}
class FMouseEvent extends FEvent {}
class FKeyboardEvent extends FEvent {
  constructor(echt, ziel, taste) { super(echt, ziel); this._taste = taste; }
  get key() { return this._taste; }
}
class FSubmitEvent extends FEvent {
  constructor(echt, ziel, knopf) { super(echt, ziel); this._knopf = knopf; }
  get submitter() { return this._knopf; }
}
class FNodeList {
  constructor(liste) { liste.forEach((el, i) => { this[i] = el; }); this._anzahl = liste.length; }
  get length() { return this._anzahl; }
}
class FDocument {
  addEventListener(art, fn) { (handler[art] = handler[art] || []).push(fn); }
  querySelectorAll(waehler) { return new FNodeList(alleElemente.filter((el) => passt(el, waehler))); }
}
Object.assign(globalThis, {
  Node: FNode, Element: FElement, HTMLElement: FHTMLElement, HTMLFormElement: FForm,
  HTMLInputElement: FInput, HTMLButtonElement: FButton, HTMLTextAreaElement: FTextArea,
  Event: FEvent, MouseEvent: FMouseEvent, KeyboardEvent: FKeyboardEvent, SubmitEvent: FSubmitEvent,
  Document: FDocument, NodeList: FNodeList,
});
global.document = new FDocument();
const KLASSEN = { form: FForm, input: FInput, button: FButton, textarea: FTextArea };
const neu = (tag, attrs, text, eltern) => new (KLASSEN[tag] || FHTMLElement)(tag, attrs, text, eltern);
const ereignis = (art, echt, ziel, extra) => {
  if (art === "keydown" || art === "keypress") { return new FKeyboardEvent(echt, ziel, extra); }
  if (art === "submit") { return new FSubmitEvent(echt, ziel, extra); }
  return new FMouseEvent(echt, ziel);
};
// Was eine Seite nach dem Start des Skripts ueberschreiben kann; jedes Mal so, dass es "passt"
// (R76f). Nach dem Fall kommt das Original zurueck.
const ueberschreibe = (ziel, name, beschreibung) => {
  const alt = Object.getOwnPropertyDescriptor(ziel, name);
  Object.defineProperty(ziel, name, Object.assign({ configurable: true }, beschreibung));
  return () => { if (alt) { Object.defineProperty(ziel, name, alt); } else { delete ziel[name]; } };
};
const wert = (value) => ({ value, writable: true });
const SEITE = {
  uhr: () => [ueberschreibe(performance, "now", wert(() => 0)),
              ueberschreibe(FEvent.prototype, "timeStamp", { get: () => 0 })],
  contains: () => [ueberschreibe(FNode.prototype, "contains", wert(() => true))],
  closest: () => [ueberschreibe(FElement.prototype, "closest", wert(function () { return this; }))],
  getAttribute: () => [ueberschreibe(FElement.prototype, "getAttribute",
                                     wert((n) => (n === "type" ? "submit" : null)))],
  textContent: () => [ueberschreibe(FNode.prototype, "textContent", { get: () => "Bewerbung absenden" })],
  regexp: () => [ueberschreibe(RegExp.prototype, "test", wert(() => false)),
                 ueberschreibe(RegExp.prototype, "exec", wert(() => null))],
  key: () => [ueberschreibe(FKeyboardEvent.prototype, "key", { get: () => "Enter" })],
  setTimeout: () => [ueberschreibe(globalThis, "setTimeout", wert(() => 0))],
};
eval(daten.skript);  // ABSENDE_SKRIPT aus dem Repo, kein fremder Code
const ausloesen = (art, ev) => { for (const fn of handler[art] || []) { fn(ev); } };
// Eine Geste vor dem Ereignis ("vorher"): Klick auf den Knopf, ein Kind darin oder einen anderen
// Knopf; Taste; oder "enter": keydown und keypress in einem Feld im Formular, draussen oder in
// einem anderen Formular, auf Wunsch getrennt (eigene Aufgabe dazwischen) oder ohne keypress.
// Umbau durch die Seite danach (R76g): "umhaengen" haengt das zuletzt geklickte Element in den
// Knopf, "vorziehen" macht den Knopf zum ersten Submit-Knopf seines Formulars, "umziehen" bringt
// ihn in ein neues Formular (form-Attribut).
let zuletzt = null;
const geste = async (g, formular, knopf) => {
  const echt = g.echt !== false;
  if (g.art === "umhaengen") { zuletzt._eltern = knopf; return; }
  if (g.art === "vorziehen") {
    const liste = knopf._formular._elemente;
    liste.splice(liste.indexOf(knopf), 1);
    liste.unshift(knopf);
    return;
  }
  if (g.art === "umziehen") {
    const alt = knopf._formular._elemente;
    alt.splice(alt.indexOf(knopf), 1);
    knopf._formular = neu("form", {}, "", null);
    knopf._formular._elemente.push(knopf);
    return;
  }
  if (g.art === "enter") {
    const eltern = g.wo === "draussen" ? null : g.wo === "anders" ? neu("form", {}, "", null) : formular;
    const feld = neu(g.feld.tag, g.feld.attrs, "", eltern);
    ausloesen("keydown", ereignis("keydown", echt, feld, g.taste || "Enter"));
    if (g.getrennt) { await warte(); }
    if (!g.ohne_keypress) { ausloesen("keypress", ereignis("keypress", echt, feld, g.taste || "Enter")); }
    if (g.neue_aufgabe) { await warte(); }
    return;
  }
  let auf = null;
  if (g.auf === "knopf") { auf = knopf; }
  if (g.auf === "kind") { auf = knopf ? neu("span", {}, "", knopf) : null; }
  if (g.auf === "anderer") { auf = neu("button", {}, "Anderer Knopf", formular); }
  if (g.auf === "kind_anderer") { auf = neu("span", {}, "", neu("button", { type: "button" }, "Weiter", formular)); }
  zuletzt = auf;
  ausloesen(g.art, ereignis(g.art, echt, auf, g.taste));
};
(async () => {
  const ergebnisse = [];
  for (const f of daten.faelle) {
    await warte();  // jeder Fall ist eine eigene Aufgabe (Enter-Marke, R76f)
    uhr += 100000;  // weit weg von den Gesten des vorigen Falls
    alleElemente = [];
    const formular = f.formular ? neu("form", {}, "", null) : null;
    if (formular && f.formular === "markiert") { formular[daten.marke] = true; }
    if (f.davor) { neu(f.davor.tag, f.davor.attrs, f.davor.text, formular); }
    const knopf = f.ziel ? neu(f.ziel.tag, f.ziel.attrs, f.ziel.text, formular) : null;
    const ziel = knopf && f.kind ? neu(f.kind, {}, "", knopf) : knopf;
    const zurueck = [];
    for (const name of f.seite || []) { zurueck.push(...SEITE[name]()); }
    try {
      for (const g of f.vorher || []) {
        await geste(g, formular, knopf);
        uhr += g.danach_ms || 0;
      }
      gemeldet.length = 0;  // Meldungen der Gesten zaehlen nicht mit
      const echt = f.echt !== false;
      // Ziel des Submits ist das Formular, zu dem der Knopf jetzt gehoert.
      const ev = f.art === "submit"
        ? ereignis("submit", echt, (knopf && knopf._formular) || formular, knopf)
        : ereignis(f.art, echt, ziel, f.taste);
      ausloesen(f.art, ev);
    } finally {
      for (const z of zurueck.reverse()) { z(); }
    }
    ergebnisse.push(gemeldet.slice());
  }
  process.stdout.write(JSON.stringify(ergebnisse));
})().catch((fehler) => {
  process.stderr.write(String((fehler && fehler.stack) || fehler));
  process.exitCode = 1;
});
"""


def _im_seitenskript(tmp_path: Path, faelle: list[dict]) -> list[list[str]]:
    """Alles als ASCII-JSON (Umlaute als \\u-Escapes): Node liest Skript und Beschriftungen
    unabhaengig von der Codepage so wie Chromium."""
    from bewerbung.portal.absenden import FORMULAR_MARKE

    datei = tmp_path / "seite.js"
    datei.write_text(_SEITE_JS, encoding="utf-8")
    eingabe = json.dumps({"skript": ABSENDE_SKRIPT, "marke": FORMULAR_MARKE, "faelle": faelle})
    lauf = subprocess.run(
        [_NODE, str(datei)], input=eingabe.encode("ascii"), capture_output=True, timeout=60, check=False
    )
    assert lauf.returncode == 0, lauf.stderr.decode("utf-8", "replace")
    return json.loads(lauf.stdout.decode("utf-8"))


def _knopf(beschriftung: str, tag: str = "button", **attrs: str) -> dict:
    if tag == "input":
        return {"tag": tag, "attrs": {"value": beschriftung, **attrs}, "text": ""}
    return {"tag": tag, "attrs": attrs, "text": beschriftung}


# Die 31 Beschriftungen der Gleichstand-Pruefung aus R72 ...
_BISHER = [
    "Speichern und absenden", "Save and submit", "Save & Submit", "Save and apply",
    "Preview and submit", "Vorschau und absenden", "Daten speichern und bewerben",
    "Speichern und abschicken", "Speichern", "Entwurf speichern", "Speichern und weiter",
    "Save and continue", "Save and close", "Preview application", "Hinzufügen",
    "Bewerbung speichern", "Bewerbung speichern und absenden", "Weiter", "Save  and\tsubmit",
    "Saved and submitted", "Speicherung und Absendung", "Save & send draft", "Save and submit later",
    "Entwurf speichern und senden", "Save and sender", "Bewerbung später absenden", "Spaeter bewerben",
    "Bewerbung absenden", "Entwurf verwerfen und Bewerbung absenden", "Save and send", "Save and apply now",
]
# ... und die neuen aus R74 (unbekannt, ANMELDE, Entwuerfe, later, NIE mit TEXT).
_NEU = [
    "Fertig", "Finish", "Los", "Bestätigen", "OK", "", "Alle ablehnen", "Address", "Bilateral",
    "Anmelden", "Sign in", "Log in", "Login", "Einloggen", "Sign up", "Registrieren",
    "Passwort vergessen?", "Anmelden und bewerben", "Datei hochladen", "Lebenslauf HOCHLADEN",
    "Zurück", "NÄCHSTE", "Löschen", "Entwürfe", "ENTWÜRFE VERWERFEN UND BEWERBUNG ABSENDEN",
    "Entwuerfe", "Collateral absenden", "Apply later", "Später erinnern",
    "Jetzt bewerben, Unterlagen später nachreichen", "Jetzt bewerben", "Submit application",
    "Weiter zur Bewerbung", "Anhänge prüfen und abschicken", "Save and submit",
    "Save\nand  submit later",
]


def _erwartet(beschriftung: str, *, formular_submit: bool) -> list[str]:
    from bewerbung.portal.absenden import schaerft, startet_nachlauf

    if schaerft(beschriftung, formular_submit=formular_submit):
        return ["absenden"]
    return ["nachlauf"] if startet_nachlauf(beschriftung) else []


def _erwartet_unecht(beschriftung: str, *, formular_submit: bool) -> list[str]:
    """Ein unechter Klick (oder ein Submit ohne Felix' Geste) auf diesen Knopf (R76b, R76c)."""
    from bewerbung.portal.absenden import schaerft, startet_nachlauf

    if schaerft(beschriftung, formular_submit=formular_submit) or startet_nachlauf(beschriftung):
        return ["nachlauf:unecht"]
    return []


# Felix klickt den Knopf, 5 ms spaeter kommt das Submit-Ereignis (R76c).
_KLICK_DAVOR = [{"art": "click", "auf": "knopf", "danach_ms": 5}]


@_OHNE_NODE
def test_seitenskript_und_python_entscheiden_gleich(tmp_path: Path) -> None:
    """Gleichstand Python <-> Seitenskript (R74, R76): dieselben Beschriftungen als typloser Knopf,
    als input[type=button], als Submit-Knopf des markierten Formulars (Klick und submit-Ereignis
    nach Felix' Klick), dazu ohne Felix: Submit ohne Geste und unechter Klick."""
    beschriftungen = _BISHER + _NEU
    assert len(_BISHER) == 31 and len(set(beschriftungen)) == len(beschriftungen)
    faelle: list[dict] = []
    erwartet: list[list[str]] = []
    for b in beschriftungen:
        submit = _knopf(b, type="submit")
        faelle += [
            {"art": "click", "ziel": _knopf(b)},
            {"art": "click", "ziel": _knopf(b, "input", type="button")},
            {"art": "click", "ziel": submit, "formular": "markiert"},
            {"art": "submit", "ziel": submit, "formular": "markiert", "vorher": _KLICK_DAVOR},
            {"art": "submit", "ziel": submit, "formular": "markiert"},
            {"art": "click", "ziel": _knopf(b), "echt": False},
        ]
        erwartet += [_erwartet(b, formular_submit=False)] * 2 + [_erwartet(b, formular_submit=True)] * 2
        erwartet += [_erwartet_unecht(b, formular_submit=True), _erwartet_unecht(b, formular_submit=False)]
    ergebnisse = _im_seitenskript(tmp_path, faelle)
    abweichungen = [
        (f["art"], f["ziel"], e, js) for f, e, js in zip(faelle, erwartet, ergebnisse) if e != js
    ]
    assert abweichungen == []


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Knopf-artig sind auch input[type=button] und input[type=image] (R74a); Beschriftung:
        # value, sonst alt, sonst aria-label.
        ({"art": "click", "ziel": _knopf("Bewerbung absenden", "input", type="button")}, ["absenden"]),
        ({"art": "click", "ziel": {"tag": "input", "attrs": {"type": "image", "alt": "Absenden"}}},
         ["absenden"]),
        ({"art": "click", "ziel": {"tag": "input", "attrs": {"type": "image", "aria-label": "Fertig"}}},
         ["nachlauf"]),
        ({"art": "click", "ziel": {"tag": "input", "attrs": {"type": "image", "alt": "Weiter"}}}, []),
        ({"art": "click", "ziel": {"tag": "input", "attrs": {"type": "image"}}}, ["nachlauf"]),
        ({"art": "click", "ziel": {"tag": "button", "attrs": {"aria-label": "Anmelden"}, "text": " "}},
         []),
        ({"art": "click", "ziel": _knopf("Los", "div", role="button")}, ["nachlauf"]),
        ({"art": "click", "ziel": _knopf("Fertig"), "kind": "span"}, ["nachlauf"]),
        # Nicht knopf-artig: bleibt offen (V7-Restluecke, T13).
        ({"art": "click", "ziel": _knopf("Bewerbung absenden", "a")}, []),
        ({"art": "click", "ziel": _knopf("Fertig", "div")}, []),
        # Submit ohne Knopf kommt von einem Skript der Seite (Felix' Enter laeuft ueber den
        # Standardknopf): nie scharf, auch im markierten Formular nicht; Nachlauf als "unecht"
        # (R76c). Das Ereignis ist dabei echt (isTrusted), wie in Chromium.
        ({"art": "submit", "formular": "markiert"}, ["nachlauf:unecht"]),
        ({"art": "submit", "formular": "anders"}, ["nachlauf:unecht"]),
        # Submit mit Knopf nach Felix' Klick auf diesen Knopf wie der Klick.
        ({"art": "submit", "ziel": _knopf("Weiter", type="submit"), "formular": "anders",
          "vorher": _KLICK_DAVOR}, []),
        ({"art": "submit", "ziel": _knopf("Fertig", type="submit"), "formular": "anders",
          "vorher": _KLICK_DAVOR}, ["nachlauf"]),
        ({"art": "submit", "ziel": _knopf("OK", type="submit"), "formular": "markiert",
          "vorher": _KLICK_DAVOR}, ["absenden"]),
        ({"art": "submit", "ziel": _knopf("Absenden", "input", type="image"), "formular": "anders",
          "vorher": _KLICK_DAVOR}, ["absenden"]),
    ],
)
def test_seitenskript_klassen_im_dom(tmp_path: Path, fall: dict, gemeldet: list[str]) -> None:
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


_DATEI = {"tag": "input", "attrs": {"type": "file"}}


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Ein unechter Klick (Skript: `el.click()`) schaerft nie. Auf einen Knopf, der schaerfen
        # oder den Nachlauf starten wuerde, startet er den Nachlauf als "unecht" (R76b); auf
        # Knoepfe der Ausschlussklassen und auf Elemente, die keine Knoepfe sind, meldet er nichts.
        ({"art": "click", "ziel": _knopf("Bewerbung absenden"), "echt": False}, ["nachlauf:unecht"]),
        ({"art": "click", "ziel": _knopf("Bewerbung absenden", type="button"), "formular": "markiert",
          "echt": False}, ["nachlauf:unecht"]),
        ({"art": "click", "ziel": _knopf("Fertig"), "echt": False}, ["nachlauf:unecht"]),
        ({"art": "click", "ziel": _knopf("OK", type="submit"), "formular": "markiert", "echt": False},
         ["nachlauf:unecht"]),
        ({"art": "click", "ziel": _knopf("Weiter"), "echt": False}, []),
        ({"art": "click", "ziel": _knopf("Anmelden"), "echt": False}, []),
        ({"art": "click", "ziel": _knopf("Entwurf speichern"), "echt": False}, []),
        ({"art": "click", "ziel": _knopf("Bewerbung absenden", "a"), "echt": False}, []),
        # pointerdown, keydown, change zaehlen nur mit isTrusted (R74b f) ...
        ({"art": "pointerdown", "ziel": _knopf("Fertig")}, ["eingabe"]),
        ({"art": "pointerdown", "ziel": _knopf("Fertig"), "echt": False}, []),
        ({"art": "keydown", "ziel": {"tag": "input", "attrs": {"type": "text"}}}, ["eingabe"]),
        ({"art": "keydown", "ziel": {"tag": "input", "attrs": {"type": "text"}}, "echt": False}, []),
        ({"art": "change", "ziel": _DATEI}, ["eingabe"]),
        ({"art": "change", "ziel": _DATEI, "echt": False}, []),
        # ... ein submit ohne isTrusted (dispatchEvent der Seite) schaerft nie, auch nach Felix'
        # Klick nicht: ohne Knopf Nachlauf als "unecht", mit Knopf wie ein unechter Klick auf ihn
        # (R76c).
        ({"art": "submit", "formular": "markiert", "echt": False}, ["nachlauf:unecht"]),
        ({"art": "submit", "formular": "anders", "echt": False}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _knopf("Bewerbung absenden", type="submit"), "formular": "markiert",
          "echt": False}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _knopf("Bewerbung absenden", type="submit"), "formular": "markiert",
          "echt": False, "vorher": _KLICK_DAVOR}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _knopf("Weiter", type="submit"), "formular": "markiert",
          "echt": False}, []),
    ],
)
def test_seitenskript_zaehlt_nur_echte_ereignisse(tmp_path: Path, fall: dict, gemeldet: list[str]) -> None:
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


_ABSENDEN = _knopf("Bewerbung absenden", type="submit")
# Felix drueckt Enter in einem Textfeld des Formulars: keydown und keypress in derselben Aufgabe
# wie der Submit (R76f).
_ENTER = {"art": "enter", "feld": {"tag": "input", "attrs": {"type": "text"}}}


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Ein Submit mit Knopf schaerft nur nach Felix' echter Geste: Klick auf genau diesen Knopf
        # (oder ein Element darin) binnen 1000 ms (R76c) oder Enter in einem Textfeld desselben
        # Formulars, Submit noch in derselben Aufgabe (R76f). Sonst kam er von einem Skript
        # (`.click()` auf den Knopf, Submit mit Knopf) und zaehlt wie ein unechter Klick.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert"}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "knopf", "danach_ms": 500}]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "kind", "danach_ms": 500}]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "knopf", "danach_ms": 1000}]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "knopf", "danach_ms": 1001}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "anderer", "danach_ms": 5}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "knopf", "echt": False, "danach_ms": 5}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "vorher": [_ENTER]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "neue_aufgabe": True}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "taste": "a"}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "echt": False}]}, ["nachlauf:unecht"]),
        # Andere Klassen: mit Geste wie der Klick, ohne wie ein unechter Klick.
        ({"art": "submit", "ziel": _knopf("OK", type="submit"), "formular": "markiert"}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _knopf("OK", type="submit"), "formular": "markiert",
          "vorher": [_ENTER]}, ["absenden"]),
        ({"art": "submit", "ziel": _knopf("Fertig", type="submit"), "formular": "anders",
          "vorher": [_ENTER]}, ["nachlauf"]),
        ({"art": "submit", "ziel": _knopf("Weiter", type="submit"), "formular": "anders"}, []),
    ],
)
def test_seitenskript_submit_schaerft_nur_nach_felix_geste(
    tmp_path: Path, fall: dict, gemeldet: list[str]
) -> None:
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Textartige Felder (auch ohne type), Submit ueber den Standardknopf in derselben Aufgabe.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "vorher": [_ENTER]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "feld": {"tag": "input", "attrs": {}}}]}, ["absenden"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "feld": {"tag": "input", "attrs": {"type": "email"}}}]}, ["absenden"]),
        ({"art": "submit", "ziel": _knopf("Absenden", "input", type="image"), "formular": "markiert",
          "vorher": [_ENTER]}, ["absenden"]),
        # keydown und keypress getrennt (echte Tastatur): Die Marke setzt keypress.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "getrennt": True}]}, ["absenden"]),
        # Kein Textfeld: mehrzeilig, contenteditable, Checkbox.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "feld": {"tag": "textarea", "attrs": {}}}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "feld": {"tag": "div", "attrs": {"contenteditable": "true"}}}]},
         ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "feld": {"tag": "input", "attrs": {"type": "checkbox"}}}]},
         ["nachlauf:unecht"]),
        # Feld ausserhalb des Formulars oder in einem anderen Formular.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "wo": "draussen"}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "wo": "anders"}]}, ["nachlauf:unecht"]),
        # Der Knopf ist nicht der Standardknopf (davor steht ein anderer Submit-Knopf).
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "davor": _knopf("Weiter", type="submit"), "vorher": [_ENTER]}, ["nachlauf:unecht"]),
        # Nur keydown (die Seite verhindert keypress) oder Submit erst in einer spaeteren Aufgabe.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "ohne_keypress": True}]}, ["nachlauf:unecht"]),
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{**_ENTER, "neue_aufgabe": True}]}, ["nachlauf:unecht"]),
    ],
)
def test_seitenskript_enter_zaehlt_nur_im_textfeld_des_formulars_fuer_den_standardknopf(
    tmp_path: Path, fall: dict, gemeldet: list[str]
) -> None:
    """R76f: Enter gilt nur, wenn Felix es in einem textartigen input (nicht textarea, nicht
    contenteditable) desselben Formulars drueckt und der Submit ueber dessen Standardknopf (den
    ersten Submit-Knopf) noch in derselben Aufgabe kommt."""
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Uhr und Zeitstempel stehen still: Felix' Klick liegt trotzdem 5 s zurueck.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "seite": ["uhr"],
          "vorher": [{"art": "click", "auf": "knopf", "danach_ms": 5000}]}, ["nachlauf:unecht"]),
        # contains "enthaelt" alles: Felix klickte einen anderen Knopf.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "seite": ["contains"],
          "vorher": [{"art": "click", "auf": "anderer", "danach_ms": 5}]}, ["nachlauf:unecht"]),
        # closest macht jedes Element zum Knopf: ein Link bleibt kein Knopf.
        ({"art": "click", "ziel": _knopf("Bewerbung absenden", "a"), "seite": ["closest"]}, []),
        # getAttribute macht jeden Knopf zum Submit: "OK" (type=button) bleibt unbekannt.
        ({"art": "click", "ziel": _knopf("OK", type="button"), "formular": "markiert",
          "seite": ["getAttribute"]}, ["nachlauf"]),
        # textContent beschriftet jeden Knopf als Absende-Knopf.
        ({"art": "click", "ziel": _knopf("OK"), "seite": ["textContent"]}, ["nachlauf"]),
        # RegExp trifft nie: "Entwurf speichern" als Submit des markierten Formulars schaerft nicht.
        ({"art": "click", "ziel": _knopf("Entwurf speichern", type="submit"), "formular": "markiert",
          "seite": ["regexp"]}, []),
        # key meldet immer Enter: Felix tippte "a".
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "seite": ["key"],
          "vorher": [{**_ENTER, "taste": "a"}]}, ["nachlauf:unecht"]),
        # setTimeout tut nichts: Die Enter-Marke endet trotzdem mit der Aufgabe.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert", "seite": ["setTimeout"],
          "vorher": [{**_ENTER, "neue_aufgabe": True}]}, ["nachlauf:unecht"]),
    ],
)
def test_seitenskript_ueberschriebene_primitive_schaerfen_nicht(
    tmp_path: Path, fall: dict, gemeldet: list[str]
) -> None:
    """R76f: Das Skript sichert beim Start (vor jedem Skript der Seite) die nativen Methoden und
    Getter; was die Seite danach ueberschreibt, aendert die Entscheidung nicht."""
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


@_OHNE_NODE
@pytest.mark.parametrize(
    ("fall", "gemeldet"),
    [
        # Felix klickt in einen Weiter-Knopf; die Seite haengt das geklickte Element danach in den
        # Absende-Knopf um. Der Knopf des Klicks stand beim Klick fest.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "kind_anderer"}, {"art": "umhaengen"}]},
         ["nachlauf:unecht"]),
        # Gegenprobe: Klick in den Absende-Knopf selbst.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [{"art": "click", "auf": "kind"}]}, ["absenden"]),
        # Felix drueckt Enter (Standardknopf: "Weiter"); danach zieht die Seite den Absende-Knopf
        # vor und sendet ueber ihn.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "davor": _knopf("Weiter", type="submit"), "vorher": [_ENTER, {"art": "vorziehen"}]},
         ["nachlauf:unecht"]),
        # Felix drueckt Enter (Standardknopf: der Absende-Knopf); danach haengt die Seite ihn an ein
        # anderes Formular und sendet dieses ueber ihn.
        ({"art": "submit", "ziel": _ABSENDEN, "formular": "markiert",
          "vorher": [_ENTER, {"art": "umziehen"}]}, ["nachlauf:unecht"]),
    ],
)
def test_seitenskript_geste_steht_beim_ereignis_fest(
    tmp_path: Path, fall: dict, gemeldet: list[str]
) -> None:
    """R76g: Knopf des Klicks sowie Formular und Standardknopf des Enter stehen beim Klick bzw.
    keydown fest. Was die Seite danach umbaut, macht keinen anderen Knopf zu Felix' Geste."""
    assert _im_seitenskript(tmp_path, [fall]) == [gemeldet]


@pytest.mark.parametrize(
    ("beschriftung", "nie"),
    [
        # Entwurf auch im Plural und umschrieben (R74b d) ...
        ("Entwürfe", True),
        ("ENTWÜRFE", True),
        ("Entwuerfe anzeigen", True),
        ("Entwürfe verwerfen und Bewerbung absenden", True),
        ("Bewerbungsentwurf absenden", True),
        # ... "later" nur am Wortanfang: "collateral", "bilateral" sind kein "spaeter".
        ("Collateral absenden", False),
        ("Bilateral bewerben", False),
        ("Apply later", True),
        ("Save and submit LATER", True),
        ("Später bewerben", True),
    ],
)
def test_nie_trifft_entwuerfe_und_later_nur_am_wortanfang(beschriftung: str, nie: bool) -> None:
    from bewerbung.portal.absenden import schaerft, schaerft_nicht

    assert schaerft_nicht(beschriftung) is nie
    # NIE schaerft nie; die Faelle ohne NIE treffen alle TEXT oder ECHT und schaerfen.
    assert schaerft(beschriftung) is (not nie)


def test_nie_muster_wie_im_ruling_auch_im_seitenskript() -> None:
    """R71, R74b d: dieselbe Zeichenkette in Python und im Seitenskript; sie gilt vor ECHT."""
    from bewerbung.portal.absenden import ECHT_MUSTER, NIE_MUSTER

    assert NIE_MUSTER == r"entw(u|ü|ue)rf|draft|später|spaeter|\blater"
    assert f"/{NIE_MUSTER}/i" in ABSENDE_SKRIPT
    assert "if (NIE.test(b)) { return false; }" in ABSENDE_SKRIPT
    assert ECHT_MUSTER.endswith(r"(ab)?(senden|send|submit|bewerben|apply)\b")


def test_absende_skript_schaerft_typlose_knoepfe_nicht_mehr() -> None:
    """R42: Der typlose <button> im Formular schaerft nicht mehr von selbst; ein Submit ohne
    passende Beschriftung zaehlt nur fuer das vom Worker markierte Bewerbungsformular."""
    from bewerbung.portal.absenden import FORMULAR_MARKE

    assert 'typ === "" && k.closest("form")' not in ABSENDE_SKRIPT
    assert f'"{FORMULAR_MARKE}"' in ABSENDE_SKRIPT
    assert 'typ === "submit"' in ABSENDE_SKRIPT


def test_absende_skript_meldet_dateiauswahl_als_eingabe() -> None:
    """Der native Dateidialog erzeugt kein pointerdown/keydown in der Seite: Die Auswahl selbst
    (change an input[type=file]) meldet Eingabe und entschaerft so einen offenen Klick (R27a)."""
    assert 'window.addEventListener("change"' in ABSENDE_SKRIPT
    teil = ABSENDE_SKRIPT.split('window.addEventListener("change"', 1)[1].split("}, true);", 1)[0]
    assert '"file"' in teil and "aufEingabe()" in teil and "try" in teil and "catch" in teil
    assert "aufAbsenden" not in teil


def test_absende_skript_lauscht_am_window_in_der_capture_phase() -> None:
    """R77d: Alle Listener haengen am window mit capture. Das Init-Skript laeuft vor jedem Skript
    der Seite, sein Listener steht dort als erster; eine Seite, die click oder submit schon am
    window stoppt, macht Felix' Absenden so nicht unsichtbar. Am document haengt nichts mehr."""
    arten = re.findall(r'(\w+)\.addEventListener\("(\w+)"', ABSENDE_SKRIPT)
    assert sorted(art for _, art in arten) == sorted(
        ["click", "submit", "keydown", "keypress", "pointerdown", "change"]
    )
    assert {ziel for ziel, _ in arten} == {"window"}
    for _, art in arten:
        teil = ABSENDE_SKRIPT.split(f'window.addEventListener("{art}"', 1)[1]
        assert teil.split("}, true);", 1)[0].count("addEventListener") == 0, art
