"""Worker-Ablauf (Task 8): Vorbereiten, Fenster, Absende-Ergebnis, Sitzungsende.

Kein Test startet einen Browser. Kontext und Seite sind Fakes, die jede
Anfrage durch die echte Sperre (`an_kontext_haengen`) schicken und alle
Aufrufe protokollieren. Ein Klick auf ein Absende-Element wirft immer.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bewerbung.portal import worker as worker_modul
from bewerbung.portal.absenden import ABSENDE_SKRIPT
from bewerbung.portal.portale import FELDER_SKRIPT
from bewerbung.portal.protokoll import (
    AuftragV1,
    BefehlV1,
    auftrag_schreiben,
    befehl_schreiben,
    meldungen_lesen,
    not_aus_spiegeln,
)
from bewerbung.portal.worker import (
    BALKEN_BOT,
    BALKEN_FELIX,
    BALKEN_FERTIG,
    BALKEN_SKRIPT,
    CHROMIUM_ARGS,
    ERFOLG_ZEIGEN_S,
    SITZUNG_RUHE_S,
    BrowserAbsturz,
    ChromiumFabrik,
    Worker,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.4 vertraulicher Lebenslauf-Inhalt"
HOST = "jobs.beispiel.de"
URL = f"https://{HOST}/stelle/42?ref=geheim"
LAUF_A = "pl-" + "A" * 24
LAUF_B = "pl-" + "B" * 24
GEHALT_FRAGE = "f-" + __import__("hashlib").sha256(b"gehalt").hexdigest()[:12]

FORMULAR_HTML = (
    "<html><body><form>"
    '<input id="vn" name="first_name"><input id="nn" name="last_name">'
    '<input id="em" type="email" name="email"><input id="cv" type="file" name="cv">'
    '<input id="gehalt" name="salary"><input id="agb" type="checkbox" name="privacy">'
    '<button type="submit">Bewerbung absenden</button>'
    "</form></body></html>"
)
OHNE_FORMULAR_HTML = "<html><body><p>Diese Stelle ist vergeben.</p></body></html>"


def _eintrag(feld_id, name, label, typ="text", autocomplete=""):
    return {
        "id": feld_id,
        "name": name,
        "label": label,
        "typ": typ,
        "pflicht": True,
        "optionen": [],
        "autocomplete": autocomplete,
        "sichtbar": True,
    }


EINTRAEGE = [
    _eintrag("vn", "first_name", "Vorname", autocomplete="given-name"),
    _eintrag("nn", "last_name", "Nachname", autocomplete="family-name"),
    _eintrag("em", "email", "E-Mail", typ="email"),
    _eintrag("cv", "cv", "Lebenslauf", typ="file"),
    _eintrag("gehalt", "salary", "Gehaltsvorstellung"),
    _eintrag("agb", "privacy", "Ich akzeptiere die Datenschutzerklärung", typ="checkbox"),
]

_ABSENDE_TEXT = re.compile(r"absend|bewerb|apply|submit|senden", re.I)


# --- Fakes -------------------------------------------------------------------------------------


class Welt:
    """Was die Fake-Seiten liefern, und das Protokoll aller Aufrufe."""

    def __init__(self) -> None:
        self.aufrufe: list[tuple] = []
        self.status: int = 200
        self.laden_fehler: str | None = None
        self.html = FORMULAR_HTML
        self.eintraege = EINTRAEGE
        self.upload_post = False
        self.knoepfe = ["Alle ablehnen", "Alle akzeptieren", "Bewerbung absenden", "Jetzt bewerben"]
        self.weitergeleitet: list[bytes | None] = []  # Inhalt jeder Anfrage, die continue_() bekam


class FakeAntwort:
    def __init__(self, status, content_type="text/html", inhalt=b"", anfrage=None):
        self.status = status
        self.headers = {"content-type": content_type}
        self._inhalt = inhalt
        self.request = anfrage

    def body(self):
        return self._inhalt


class FakeAnfrage:
    def __init__(self, methode, url, post_data=None):
        self.method = methode
        self.url = url
        self.post_data_buffer = post_data
        self.antwort = None
        self.route_ergebnis = None

    def response(self):
        return self.antwort


class FakeRoute:
    def __init__(self, welt, anfrage):
        self.welt = welt
        self.request = anfrage
        self.ergebnis = None

    def abort(self, *args, **kwargs):
        self.ergebnis = "abort"

    def continue_(self, **kwargs):
        self.ergebnis = "continue"
        self.welt.weitergeleitet.append(self.request.post_data_buffer)


class FakeKnopf:
    def __init__(self, welt, text):
        self.welt = welt
        self.text = text

    def inner_text(self):
        return self.text

    def click(self, **kwargs):
        if _ABSENDE_TEXT.search(self.text):
            raise AssertionError(f"Klick auf ein Absende-Element: {self.text}")
        self.welt.aufrufe.append(("klick", self.text))


class FakeLocator:
    def __init__(self, knoepfe):
        self._knoepfe = knoepfe

    def all(self):
        return self._knoepfe


class FakeSeite:
    def __init__(self, welt, kontext):
        self.welt = welt
        self.kontext = kontext
        self.url = "about:blank"
        self.geschlossen = False
        self.handler = defaultdict(list)

    def _log(self, *eintrag):
        self.welt.aufrufe.append(eintrag)

    def on(self, ereignis, handler):
        self.handler[ereignis].append(handler)

    def goto(self, url, **kwargs):
        self._log("goto", url)
        self.kontext.anfrage("GET", url)
        if self.welt.laden_fehler:
            raise RuntimeError(self.welt.laden_fehler)
        self.url = url
        return FakeAntwort(self.welt.status)

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        self._log("warten", ms)

    def content(self):
        return self.welt.html

    def evaluate(self, skript, arg=None):
        if skript == FELDER_SKRIPT:
            return [dict(e) for e in self.welt.eintraege]
        if skript == worker_modul._BALKEN_SETZEN:
            self._log("balken", arg)
            return None
        if skript == worker_modul._FORMULAR_MITTE:
            self._log("mitte")
            return True
        if skript == worker_modul._FORMULAR_RECHTECK:
            return {"x": 0, "y": 120, "width": 800, "height": 640}
        raise AssertionError(f"unerwartetes Skript: {skript[:80]}")

    def query_selector(self, waehler):
        treffer = re.fullmatch(r"\[id='(.+)'\]", waehler)
        if treffer and any(e["id"] == treffer.group(1) for e in self.welt.eintraege):
            return object()
        return None

    def fill(self, waehler, wert, **kwargs):
        self._log("fill", waehler, wert)

    def select_option(self, waehler, **kwargs):
        self._log("auswahl", waehler, kwargs)

    def set_input_files(self, waehler, dateien, **kwargs):
        self._log("dateien", waehler, str(dateien))
        if self.welt.upload_post:
            self.kontext.anfrage("POST", f"https://{HOST}/upload", post_data=Path(dateien).read_bytes())

    def screenshot(self, **kwargs):
        self._log("bild", bool(kwargs.get("full_page")))
        return PNG

    def get_by_role(self, rolle, **kwargs):
        return FakeLocator([FakeKnopf(self.welt, t) for t in self.welt.knoepfe])

    def click(self, waehler, **kwargs):
        if _ABSENDE_TEXT.search(waehler) or "type=submit" in waehler:
            raise AssertionError(f"page.click auf ein Absende-Element: {waehler}")
        self._log("seitenklick", waehler)

    def check(self, *args, **kwargs):
        raise AssertionError("Haekchen setzt nur Felix")

    def dispatch_event(self, *args, **kwargs):
        raise AssertionError("kein dispatch_event")

    def close(self, **kwargs):
        self.geschlossen = True
        self._log("schliessen")

    def is_closed(self):
        return self.geschlossen

    def felix_schliesst(self):
        self.geschlossen = True
        for handler in list(self.handler["close"]):
            handler(self)


class FakeKontext:
    def __init__(self, welt):
        self.welt = welt
        self.routen: list = []
        self.ws_routen: list = []
        self.skripte: list[str] = []
        self.bindings: dict = {}
        self.handler = defaultdict(list)
        self.seiten: list[FakeSeite] = []
        self.geschlossen = False

    # Playwright-Oberflaeche
    def route(self, muster, handler):
        self.routen.append(handler)

    def route_web_socket(self, muster, handler):
        self.ws_routen.append(handler)

    def add_init_script(self, script=None, **kwargs):
        self.skripte.append(script)

    def expose_binding(self, name, callback):
        assert name not in self.bindings, "Playwright erlaubt jedes Binding nur einmal je Kontext"
        self.bindings[name] = callback

    def on(self, ereignis, handler):
        self.handler[ereignis].append(handler)

    def new_page(self):
        seite = FakeSeite(self.welt, self)
        self.seiten.append(seite)
        return seite

    def close(self):
        self.geschlossen = True

    # Testhilfen
    def emit(self, ereignis, arg):
        for handler in list(self.handler[ereignis]):
            handler(arg)

    def anfrage(self, methode, url, post_data=None) -> FakeAnfrage:
        anfrage = FakeAnfrage(methode, url, post_data)
        self.emit("request", anfrage)
        route = FakeRoute(self.welt, anfrage)
        for handler in self.routen:
            handler(route)
        anfrage.route_ergebnis = route.ergebnis
        if route.ergebnis == "abort":
            self.emit("requestfailed", anfrage)
        return anfrage

    def antworten(self, anfrage, status, content_type="text/html", inhalt=b""):
        anfrage.antwort = FakeAntwort(status, content_type, inhalt, anfrage)
        self.emit("response", anfrage.antwort)
        self.emit("requestfinished", anfrage)

    def binding(self, name):
        offen = self.offene_seiten()
        return self.bindings[name]({"context": self, "page": offen[-1] if offen else None, "frame": None})

    def offene_seiten(self):
        return [s for s in self.seiten if not s.geschlossen]


class FakeFabrik:
    def __init__(self, welt):
        self.welt = welt
        self.kontexte: list[FakeKontext] = []

    def kontext(self):
        kontext = FakeKontext(self.welt)
        self.kontexte.append(kontext)
        return kontext


class Uhr:
    def __init__(self) -> None:
        self.t = 10_000.0

    def __call__(self) -> float:
        return self.t


class Umgebung:
    def __init__(self, tmp_path: Path) -> None:
        self.auftraege = tmp_path / "auftraege"
        self.meldungen = tmp_path / "meldungen"
        self.uhr = Uhr()
        self.welt = Welt()
        self.fabrik = FakeFabrik(self.welt)

    def worker(self) -> Worker:
        return Worker(
            auftraege=self.auftraege,
            meldungen=self.meldungen,
            fabrik=self.fabrik,
            interne_namen=frozenset({"sales-ui"}),
            uhr=self.uhr,
            jetzt=lambda: datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc),
        )

    def neustart(self) -> Worker:
        """Neuer Prozess: neuer Browser, dieselben Ordner."""
        self.welt = Welt()
        self.fabrik = FakeFabrik(self.welt)
        return self.worker()

    @property
    def kontext(self) -> FakeKontext:
        return self.fabrik.kontexte[-1]

    def auftrag(self, lauf_id: str = LAUF_A) -> AuftragV1:
        auftrag = AuftragV1(
            schema_version="1",
            lauf_id=lauf_id,
            application_id="app-1",
            artifact_version=1,
            firma="Beispiel GmbH",
            rolle="Entwickler",
            formular_url=URL,
            werte={"vorname": "Felix", "nachname": "Baumann", "email": "felix@example.org"},
            standardwerte={},
            dateien={
                "gesamt": "Felix_Baumann_Bewerbung.pdf",
                "anschreiben": "Anschreiben.pdf",
                "lebenslauf": "Lebenslauf.pdf",
            },
        )
        auftrag_schreiben(self.auftraege, auftrag, {n: PDF for n in auftrag.dateien.values()})
        return auftrag

    def befehl(self, lauf_id, nr, art, antworten=None, alter=None) -> None:
        befehl_schreiben(
            self.auftraege,
            BefehlV1(
                schema_version="1", lauf_id=lauf_id, nr=nr, art=art, antworten=antworten or {}
            ),
        )
        if alter is not None:
            pfad = self.auftraege / lauf_id / f"befehl-{nr}.json"
            os.utime(pfad, (alter, alter))

    def meldungen_von(self, lauf_id: str = LAUF_A):
        """Liest wie die Zentrale (bis zur ersten Luecke): (Meldung, nr, Bild)."""
        return meldungen_lesen(self.meldungen, lauf_id, 1)

    def arten(self, lauf_id: str = LAUF_A) -> list[str]:
        return [m.art for m, _, _ in self.meldungen_von(lauf_id)]

    def letzte(self, lauf_id: str = LAUF_A):
        return self.meldungen_von(lauf_id)[-1]


@pytest.fixture
def u(tmp_path: Path) -> Umgebung:
    return Umgebung(tmp_path)


def _index(aufrufe, art):
    return next(i for i, a in enumerate(aufrufe) if a[0] == art)


def _im_fenster(u: Umgebung, antworten=None) -> Worker:
    """Lauf A ist vorbereitet und im Fenster, Felix ist dran."""
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    u.befehl(LAUF_A, 1, "oeffnen", antworten=antworten or {GEHALT_FRAGE: "60000"})
    w.schritt()  # oeffnen
    assert u.arten() == ["vorbereitet", "im_fenster"]
    return w


def _felix_schickt_ab(u: Umgebung) -> FakeAnfrage:
    k = u.kontext
    k.binding("__bewerbung_eingabe")
    k.binding("__bewerbung_absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    assert anfrage.route_ergebnis == "continue"
    return anfrage


# --- Vorbereiten -------------------------------------------------------------------------------


def test_vorbereiten_meldet_feldtabelle_und_fragen_ohne_absenden(u):
    u.auftrag()
    w = u.worker()
    w.schritt()

    [(meldung, nr, bild)] = u.meldungen_von()
    assert (meldung.art, nr, meldung.bild, bild) == ("vorbereitet", 1, True, PNG)
    assert meldung.hindernis == "keins"
    zeilen = {z.feld: (z.wert, z.quelle) for z in meldung.feldtabelle}
    assert zeilen["Vorname"] == ("Felix", "profil")
    assert zeilen["E-Mail"] == ("felix@example.org", "profil")
    assert zeilen["Lebenslauf"] == ("Felix_Baumann_Bewerbung.pdf", "datei")
    assert zeilen["Ich akzeptiere die Datenschutzerklärung"] == ("", "leer")
    assert [(f.frage_id, f.art) for f in meldung.fragen] == [(GEHALT_FRAGE, "gehalt")]
    assert meldung.rest_nach_freigabe is False

    k = u.kontext
    aufrufe = u.welt.aufrufe
    # Die Sperre ist zu, und sie ist die einzige Route (R20).
    assert w.sperre.offen is False
    assert len(k.routen) == 1
    assert k.anfrage("POST", f"https://{HOST}/apply").route_ergebnis == "abort"
    assert ABSENDE_SKRIPT in k.skripte and BALKEN_SKRIPT in k.skripte
    assert {"__bewerbung_absenden", "__bewerbung_eingabe"} <= set(k.bindings)
    # Gefuellt wird nur der Plan, das AGB-Haekchen und das gesperrte Feld bleiben unberuehrt.
    assert ("fill", "[id='vn']", "Felix") in aufrufe
    assert ("fill", "[id='em']", "felix@example.org") in aufrufe
    pdf = str(u.auftraege / LAUF_A / "Felix_Baumann_Bewerbung.pdf")
    assert ("dateien", "[id='cv']", pdf) in aufrufe
    assert not any("agb" in str(a) or "gehalt" in str(a) for a in aufrufe)
    # Kein Klick ausser auf die Cookie-Ablehnung.
    assert [a for a in aufrufe if a[0] in ("klick", "seitenklick")] == [("klick", "Alle ablehnen")]
    # Fuellen, 5 s warten, Formular in die Mitte, Bild; Balken BOT.
    assert ("balken", BALKEN_BOT) in aufrufe
    assert _index(aufrufe, "fill") < aufrufe.index(("warten", 5000)) < _index(aufrufe, "mitte")
    assert _index(aufrufe, "mitte") < _index(aufrufe, "bild")
    assert all(s.geschlossen for s in k.seiten)
    assert not any(d and PDF in d for d in u.welt.weitergeleitet)

    w.schritt()  # nichts mehr zu tun
    assert u.arten() == ["vorbereitet"]


def test_vorbereiten_ohne_formular_meldet_selbst_bewerben(u):
    u.welt.html = OHNE_FORMULAR_HTML
    u.welt.eintraege = []
    u.auftrag()
    u.worker().schritt()

    [(meldung, _, bild)] = u.meldungen_von()
    assert (meldung.art, meldung.fehler, bild) == ("selbst_bewerben", "formular_nicht_gefunden", None)
    assert not any(a[0] in ("fill", "dateien") for a in u.welt.aufrufe)
    assert all(s.geschlossen for s in u.kontext.seiten)


@pytest.mark.parametrize(
    ("status", "laden_fehler", "fehler"),
    [
        (404, None, "http_404"),
        (410, None, "http_410"),
        (200, "net::ERR_NAME_NOT_RESOLVED at https://jobs.beispiel.de/stelle/42", "dns_fehler"),
    ],
)
def test_vorbereiten_404_meldet_offline(u, status, laden_fehler, fehler):
    u.welt.status = status
    u.welt.laden_fehler = laden_fehler
    u.auftrag()
    w = u.worker()
    w.schritt()

    [(meldung, _, _)] = u.meldungen_von()
    assert (meldung.art, meldung.fehler) == ("offline", fehler)
    assert not any(a[0] in ("fill", "dateien", "klick") for a in u.welt.aufrufe)
    w.schritt()
    assert u.arten() == ["offline"]  # kein zweiter Versuch


@pytest.mark.parametrize("status", [403, 429])
def test_vorbereiten_403_ohne_formular_meldet_sperre_beim_laden(u, status):
    u.welt.status = status
    u.welt.html = OHNE_FORMULAR_HTML
    u.auftrag()
    u.worker().schritt()

    [(meldung, _, _)] = u.meldungen_von()
    assert (meldung.art, meldung.fehler, meldung.status_code) == (
        "selbst_bewerben",
        "sperre_beim_laden",
        status,
    )
    assert not any(a[0] == "klick" for a in u.welt.aufrufe)  # kein zweiter Versuch, kein Cookie


def test_vorbereiten_403_mit_formular_fuellt_trotzdem(u):
    u.welt.status = 403
    u.auftrag()
    u.worker().schritt()
    assert u.arten() == ["vorbereitet"]


def test_upload_bei_dateiauswahl_wird_gesperrt_und_gemeldet(u):
    u.welt.upload_post = True
    u.auftrag()
    u.worker().schritt()

    [(meldung, _, _)] = u.meldungen_von()
    assert meldung.art == "vorbereitet"
    assert meldung.rest_nach_freigabe is True
    assert ("dateien", "[id='cv']", str(u.auftraege / LAUF_A / "Felix_Baumann_Bewerbung.pdf")) in (
        u.welt.aufrufe
    )
    # Der POST mit der Datei wurde abgebrochen, kein Datei-Inhalt erreichte continue_().
    assert not any(d and PDF in d for d in u.welt.weitergeleitet)


# --- Fenster -----------------------------------------------------------------------------------


def test_oeffnen_oeffnet_sperre_vor_dem_fuellen(u):
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    u.welt.aufrufe.clear()
    original = w.sperre.oeffnen

    def oeffnen_protokolliert():
        u.welt.aufrufe.append(("sperre.oeffnen",))
        original()

    w.sperre.oeffnen = oeffnen_protokolliert
    u.befehl(LAUF_A, 1, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    w.schritt()

    aufrufe = u.welt.aufrufe
    assert aufrufe.index(("sperre.oeffnen",)) < _index(aufrufe, "fill")
    assert ("fill", "[id='gehalt']", "60000") in aufrufe  # Felix' Antwort aus dem Befehl
    assert not any("agb" in str(a) for a in aufrufe)
    assert _index(aufrufe, "fill") < aufrufe.index(("balken", BALKEN_FELIX))
    assert w.sperre.offen is True
    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, bild) == ("im_fenster", 2, PNG)
    assert len(u.kontext.offene_seiten()) == 1  # die Seite bleibt fuer Felix offen


def test_oeffnen_ohne_formular_lehnt_ab_und_bleibt_gesperrt(u):
    u.auftrag()
    w = u.worker()
    w.schritt()
    u.welt.html = OHNE_FORMULAR_HTML
    u.welt.eintraege = []
    u.befehl(LAUF_A, 1, "oeffnen")
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "formular_nicht_gefunden")
    assert w.sperre.offen is False
    assert u.kontext.offene_seiten() == []


def test_absenden_erfolg_meldet_abgeschickt_und_sperrt(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    assert w.sperre.offen is False  # schon mit der Antwort zu, nicht erst im Schritt
    u.welt.aufrufe.clear()

    w.schritt()

    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, meldung.status_code, bild) == ("abgeschickt", 3, 201, PNG)
    assert ("warten", 2000) in u.welt.aufrufe
    assert u.welt.aufrufe.index(("warten", 2000)) < _index(u.welt.aufrufe, "bild")
    assert ("balken", BALKEN_FERTIG) in u.welt.aufrufe
    # Ein zweiter Klick schickt nichts.
    k.binding("__bewerbung_absenden")
    assert k.anfrage("POST", f"https://{HOST}/bewerbung/senden").route_ergebnis == "abort"
    assert w.sperre.erfolg is True

    u.uhr.t += ERFOLG_ZEIGEN_S - 1
    w.schritt()
    assert len(k.offene_seiten()) == 1
    u.uhr.t += 1
    w.schritt()
    assert k.offene_seiten() == []
    assert u.arten() == ["vorbereitet", "im_fenster", "abgeschickt"]


def test_fehlschlag_bleibt_offen_und_meldet_fehler(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_422", 422)
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    assert k.anfrage("POST", f"https://{HOST}/bewerbung/senden").route_ergebnis == "continue"

    # Endet die Sitzung, steht der letzte Fehlercode im sitzung_ende (R1).
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "http_422")
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


def test_fehlerliste_trotz_200_oeffnet_die_sperre_wieder(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 200, "application/json", b'{"errors": ["E-Mail fehlt"]}')
    assert w.sperre.offen is False  # vorsichtig zu, bis die Antwort bewertet ist
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "fehlerliste", 200)
    assert w.sperre.offen is True
    assert w.sperre.erfolg is False


def test_absende_anfrage_vor_dem_binding_wird_erkannt(u):
    """Playwright-Python ruft Bindings als Task auf, Anfrage-Ereignisse sofort. Kommen beide im
    selben Paket an, sieht der Worker die Absende-Anfrage vor dem Klick-Binding."""
    w = _im_fenster(u)
    k = u.kontext
    k.binding("__bewerbung_eingabe")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    assert anfrage.route_ergebnis == "continue"
    k.binding("__bewerbung_absenden")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    assert w.sperre.offen is True  # nachgezogene Anfragen sperren erst im Schritt

    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)
    assert w.sperre.erfolg is True


def test_klick_und_submit_ereignis_machen_nur_einmal_scharf(u):
    """Das Skript meldet einen Klick zweimal (click, submit). Ist die Anfrage schon zugeordnet,
    macht der zweite Aufruf nicht erneut scharf: Ein spaeterer POST zaehlt nicht als Absenden."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.binding("__bewerbung_absenden")  # click
    k.binding("__bewerbung_absenden")  # submit
    k.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"

    u.uhr.t += 5
    protokoll = k.anfrage("POST", f"https://{HOST}/protokoll", post_data=b"x=1")
    k.antworten(protokoll, 200, "application/json", b'{"ok": true}')
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    assert w.sperre.erfolg is False


def test_fruehere_anfrage_vor_dem_klick_zaehlt_nicht_als_absenden(u):
    w = _im_fenster(u)
    k = u.kontext
    entwurf = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(entwurf, 200, "application/json", b'{"ok": true}')
    u.uhr.t += 1
    k.binding("__bewerbung_absenden")
    w.schritt()
    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    # Die Erkennung bleibt scharf: Die eigentliche Absende-Anfrage zaehlt.
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_ruhe_nach_15_minuten_beendet_sitzung(u):
    w = _im_fenster(u)
    k = u.kontext
    u.uhr.t += 800
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 800
    w.schritt()
    assert u.arten()[-1] == "im_fenster"

    u.uhr.t += SITZUNG_RUHE_S + 1 - 800  # 901 s seit der letzten Eingabe
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "ruhe")
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


def test_fenster_zu_beendet_sitzung(u):
    w = _im_fenster(u)
    u.kontext.offene_seiten()[0].felix_schliesst()
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert w.sperre.offen is False


def test_auftrag_weg_beendet_sitzung_als_verworfen(u):
    w = _im_fenster(u)
    shutil.rmtree(u.auftraege / LAUF_A)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "verworfen")
    assert u.kontext.offene_seiten() == []


def test_nach_erfolg_bleibt_gesperrt_auch_nach_neustart(u):
    w = _im_fenster(u)
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 200, "text/html", b"<h1>Danke</h1>")
    w.schritt()
    assert u.arten()[-1] == "abgeschickt"

    neu = u.neustart()
    u.befehl(LAUF_A, 2, "oeffnen")
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "schon_abgeschickt")
    assert neu.sperre.offen is False
    assert u.fabrik.kontexte == []  # kein Browser, keine Seite fuer diesen Lauf
    neu.schritt()
    assert u.arten()[-1] == "abgelehnt"  # der Befehl ist erledigt


def test_kaputter_zustand_oeffnet_abgeschickten_lauf_nie(u):
    w = _im_fenster(u)
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 200, "text/html", b"<h1>Danke</h1>")
    w.schritt()
    (u.meldungen / LAUF_A / "zustand.json").write_bytes(b"{kaputt")

    neu = u.neustart()
    neu.schritt()  # leitet den Zustand aus den eigenen Dateien ab und schreibt ihn neu
    assert u.arten()[-1] == "abgeschickt"
    u.befehl(LAUF_A, 2, "oeffnen")
    neu.schritt()

    meldung, nr, _ = u.letzte()
    assert (meldung.art, meldung.fehler, nr) == ("abgelehnt", "schon_abgeschickt", 4)
    assert u.fabrik.kontexte == []


def test_absturz_oeffnet_lauf_ohne_erfolg_neu(u):
    w = _im_fenster(u)
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()

    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, bild) == ("im_fenster", 3, PNG)
    assert ("fill", "[id='gehalt']", "60000") in u.welt.aufrufe  # wieder mit Felix' Antwort
    assert neu.sperre.offen is True
    assert len(u.kontext.offene_seiten()) == 1


def test_absturz_und_neues_fuellen_scheitert_beendet_die_sitzung(u):
    """`abgelehnt` gilt in der Zentrale nur vor dem Fenster; nach einem Absturz steht der Lauf
    dort schon im Fenster und bliebe haengen. Darum endet die Sitzung."""
    _im_fenster(u)
    neu = u.neustart()
    u.welt.status = 404
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "http_404")
    assert neu.sperre.offen is False
    assert u.kontext.offene_seiten() == []


def test_not_aus_verhindert_vorbereiten_und_beendet_sitzung(u):
    u.auftrag()
    not_aus_spiegeln(u.auftraege, True)
    w = u.worker()
    w.schritt()
    assert u.arten() == []
    assert u.fabrik.kontexte == []

    not_aus_spiegeln(u.auftraege, False)
    w.schritt()  # vorbereiten
    u.befehl(LAUF_A, 1, "oeffnen")
    w.schritt()  # Fenster
    assert w.sperre.offen is True

    not_aus_spiegeln(u.auftraege, True)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "not_aus")
    assert w.sperre.offen is False
    assert u.kontext.offene_seiten() == []

    u.auftrag(LAUF_B)
    u.befehl(LAUF_A, 2, "oeffnen")
    w.schritt()
    assert u.arten(LAUF_B) == []
    assert u.arten()[-1] == "sitzung_ende"


def test_nur_ein_lauf_im_fenster(u):
    u.auftrag(LAUF_A)
    u.auftrag(LAUF_B)
    u.befehl(LAUF_B, 1, "oeffnen", alter=2_000_000_000)
    u.befehl(LAUF_A, 1, "oeffnen", alter=1_000_000_000)  # aelter: zuerst
    w = u.worker()

    w.schritt()
    assert u.arten(LAUF_A) == ["im_fenster"]
    w.schritt()
    w.schritt()
    assert u.arten(LAUF_B) == []
    assert len(u.kontext.offene_seiten()) == 1

    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    assert u.arten(LAUF_A) == ["im_fenster", "sitzung_ende"]
    assert u.arten(LAUF_B) == []
    w.schritt()
    assert u.arten(LAUF_B) == ["im_fenster"]
    assert len(u.kontext.offene_seiten()) == 1


def test_beenden_hebt_offenes_oeffnen_auf(u):
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    seiten = len(u.kontext.seiten)
    u.befehl(LAUF_A, 1, "oeffnen")
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert len(u.kontext.seiten) == seiten  # es oeffnete sich kein Fenster
    w.schritt()
    assert u.arten() == ["vorbereitet", "sitzung_ende"]


def test_worker_klickt_nie_absenden(u):
    w = _im_fenster(u)
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 302)
    w.schritt()
    u.uhr.t += ERFOLG_ZEIGEN_S
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster", "abgeschickt"]
    geklickt = [a for a in u.welt.aufrufe if a[0] in ("klick", "seitenklick")]
    assert geklickt and all(a == ("klick", "Alle ablehnen") for a in geklickt)


def test_worker_quelltext_klickt_und_sendet_nie():
    quelle = Path(worker_modul.__file__).read_text(encoding="utf-8")
    for verboten in ("sende_ab", ".click(", "requestSubmit", ".submit(", "dispatchEvent", ".check("):
        assert verboten not in quelle, verboten


def test_meldungsnummern_lueckenlos_ohne_ueberschreiben(u):
    u.auftrag()
    w = u.worker()
    w.schritt()  # Meldung 1
    # Absturz zwischen Meldung und Zustand: Der Zustand kennt Meldung 1 noch nicht.
    (u.meldungen / LAUF_A / "zustand.json").write_text(
        '{"vorbereitet": true, "letzter_befehl": 0, "erfolg": false, "naechste_meldung": 1}',
        encoding="utf-8",
    )
    u.befehl(LAUF_A, 1, "oeffnen")
    w.schritt()
    assert [(m.art, nr) for m, nr, _ in u.meldungen_von()] == [("vorbereitet", 1), ("im_fenster", 2)]


def test_logs_ohne_werte_und_query(u, caplog):
    caplog.set_level(logging.DEBUG)
    w = _im_fenster(u)
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 422)
    w.schritt()
    text = caplog.text
    for geheim in ("Felix", "felix@example.org", "60000", "geheim", "Lebenslauf-Inhalt"):
        assert geheim not in text, geheim


def test_chromium_fabrik_blockiert_service_worker(tmp_path):
    aufrufe = []

    class Chromium:
        def launch_persistent_context(self, profil, **kwargs):
            aufrufe.append((profil, kwargs))
            return "kontext"

    assert ChromiumFabrik(Chromium(), tmp_path / "profil").kontext() == "kontext"
    [(profil, kwargs)] = aufrufe
    assert profil == str(tmp_path / "profil")
    assert kwargs == {
        "headless": False,
        "no_viewport": True,
        "locale": "de-DE",
        "args": list(CHROMIUM_ARGS),
        "service_workers": "block",
    }
