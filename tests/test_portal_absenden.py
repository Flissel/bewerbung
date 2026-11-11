"""Absende-Erkennung: Anfrage erkennen, Antwort bewerten."""
from __future__ import annotations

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
    assert "ev.submitter" in ABSENDE_SKRIPT  # submit ueber einen Weiter-Knopf zaehlt nicht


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
    ("beschriftung", "nachlauf"),
    [
        ("Entwurf verwerfen und Bewerbung absenden", True),
        ("Save & send draft", True),
        ("Save and submit later", True),
        ("Entwurf speichern und senden", True),
        ("Entwurf speichern", False),
        ("Spaeter bewerben", False),
        ("Bewerbung absenden", False),
        ("Weiter", False),
        ("", False),
    ],
)
def test_nur_nachlauf_wenn_nie_und_echt_treffen(beschriftung: str, nachlauf: bool) -> None:
    """NIE und ECHT zugleich: nie scharf, aber der Klick startet den Nachlauf (R72). NIE allein
    (oder ECHT allein) nicht."""
    from bewerbung.portal.absenden import nur_nachlauf, schaerft

    assert nur_nachlauf(beschriftung) is nachlauf
    if nachlauf:
        assert schaerft(beschriftung) is False
        assert schaerft(beschriftung, formular_submit=True) is False


def test_absende_skript_meldet_den_nachlauf_klick() -> None:
    """Das Seitenskript meldet einen Klick (oder Submit ueber einen Knopf), der nur den Nachlauf
    startet, ueber ein eigenes Binding; dieselbe Regel wie `nur_nachlauf` (R72)."""
    assert "NIE.test(b) && ECHT.test(b)" in ABSENDE_SKRIPT
    assert 'melde("__bewerbung_nachlauf")' in ABSENDE_SKRIPT
    assert "else if (nurNachlauf(k)) { aufNachlauf(); }" in ABSENDE_SKRIPT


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
    assert 'document.addEventListener("change"' in ABSENDE_SKRIPT
    teil = ABSENDE_SKRIPT.split('document.addEventListener("change"', 1)[1].split("}, true);", 1)[0]
    assert '"file"' in teil and "aufEingabe()" in teil and "try" in teil and "catch" in teil
    assert "aufAbsenden" not in teil
