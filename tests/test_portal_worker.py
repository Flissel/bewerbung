"""Worker-Ablauf: Formular nur lesen, Not-Aus, alte Fensterbefehle, Neustart.

Kein Test startet einen Browser. Kontext und Seite sind Fakes, die jede
Anfrage durch die echte Sperre (`an_kontext_haengen`) schicken und alle
Aufrufe protokollieren. Ein Klick auf ein Absende-Element wirft immer.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bewerbung.portal import worker as worker_modul
from bewerbung.portal.absenden import FORMULAR_MARKIEREN
from bewerbung.portal.portale import FELDER_SKRIPT
from bewerbung.portal.protokoll import (
    AuftragV1,
    BefehlV1,
    MeldungV1,
    auftrag_schreiben,
    befehl_schreiben,
    meldung_schreiben,
    meldungen_lesen,
    not_aus_spiegeln,
)
from bewerbung.portal.worker import (
    CHROMIUM_ARGS,
    ChromiumFabrik,
    Worker,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.4 vertraulicher Lebenslauf-Inhalt"
HOST = "jobs.beispiel.de"
URL = f"https://{HOST}/stelle/42?ref=geheim"
URL_APPLY = f"https://{HOST}/stelle/42/apply"
ASHBY = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=jobs.beispiel.de"
APPLY_LINK = '<a href="/stelle/42/apply" title="Apply for Data Engineer"><button>›</button></a>'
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
        self.weiterleitungen: dict[str, str] = {}  # Adresse -> Ziel (Redirect, auch mehrstufig)
        self.seiten: dict[str, str] = {}  # HTML je Adresse, sonst `html`
        self.eintraege = EINTRAEGE
        self.upload_post = False
        self.uploads: list = []  # die Upload-Anfragen der Seite (bei upload_post)
        self.datei_eingabe: str | None = None  # "vor"/"nach" dem Upload: change meldet Eingabe
        self.knoepfe = ["Alle ablehnen", "Alle akzeptieren", "Bewerbung absenden", "Jetzt bewerben"]
        self.weitergeleitet: list[bytes | None] = []  # Inhalt jeder Anfrage, die continue_() bekam
        self.absturz_beim_laden = False  # der Browser stirbt bei jedem goto
        self.beim_warten = None  # Rueckruf(ms) waehrend wait_for_timeout: Felix handelt
        self.beim_felder_lesen = None  # Rueckruf beim Lesen der Felder (darf werfen)
        self.lesefehler: dict[str, BaseException] = {}  # Adresse -> Ausnahme von content()


class TargetClosedError(Exception):
    """Wie Playwrights Fehler, wenn Browser oder Seite weg sind (der Worker prueft den Namen)."""


class FakeAntwort:
    def __init__(self, status, content_type="text/html", inhalt=b"", anfrage=None):
        self.status = status
        self.headers = {"content-type": content_type}
        self._inhalt = inhalt
        self.request = anfrage

    def body(self):
        return self._inhalt


class FakeAnfrage:
    def __init__(self, methode, url, post_data=None, resource_type="fetch"):
        self.method = methode
        self.url = url
        self.post_data_buffer = post_data
        self.resource_type = resource_type  # Playwright: sendBeacon heisst "ping"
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
        if self.welt.absturz_beim_laden:
            raise TargetClosedError("Target page, context or browser has been closed")
        ziel = url
        self.kontext.anfrage("GET", ziel)
        while ziel in self.welt.weiterleitungen:  # jede Station geht durch die Sperre
            ziel = self.welt.weiterleitungen[ziel]
            self.kontext.anfrage("GET", ziel)
        if self.welt.laden_fehler:
            raise RuntimeError(self.welt.laden_fehler)
        self.url = ziel
        return FakeAntwort(self.welt.status)

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        self._log("warten", ms)
        if self.welt.beim_warten is not None:
            self.welt.beim_warten(ms)

    def content(self):
        if self.url in self.welt.lesefehler:
            raise self.welt.lesefehler[self.url]
        return self.welt.seiten.get(self.url, self.welt.html)

    def evaluate(self, skript, arg=None):
        if skript == FELDER_SKRIPT:
            if self.welt.beim_felder_lesen is not None:
                self.welt.beim_felder_lesen()
            return [dict(e) for e in self.welt.eintraege]
        if skript == worker_modul._BALKEN_SETZEN:
            self._log("balken", arg)
            return None
        if skript == worker_modul._FORMULAR_MITTE:
            self._log("mitte")
            return True
        if skript == worker_modul._FORMULAR_RECHTECK:
            return {"x": 0, "y": 120, "width": 800, "height": 640}
        if skript == FORMULAR_MARKIEREN:
            self._log("formular_markiert", sorted(arg))
            return 1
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
        if self.welt.datei_eingabe == "vor":
            self.kontext.datei_gewaehlt()
        if self.welt.upload_post:
            self.welt.uploads.append(
                self.kontext.anfrage("POST", f"https://{HOST}/upload", post_data=Path(dateien).read_bytes())
            )
        if self.welt.datei_eingabe == "nach":
            self.kontext.datei_gewaehlt()  # das Binding kommt als Task nach dem Anfrage-Ereignis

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

    def navigiert(self, hauptrahmen=True, neues_dokument=True, adresswechsel=True):
        """Ein Rahmen der Seite navigiert (Playwright: `framenavigated` mit dem Frame, auch fuer
        pushState, replaceState und Hash-Wechsel). Laedt der Hauptrahmen ein neues Dokument,
        folgt `domcontentloaded` der Seite; die anderen Faelle laden keins. `adresswechsel=False`:
        nur `domcontentloaded`, ohne `framenavigated` davor (prueft `_bei_dokument` allein)."""
        rahmen = FakeRahmen(None if hauptrahmen else FakeRahmen(None))
        for handler in list(self.handler["framenavigated"] if adresswechsel else []):
            handler(rahmen)
        if hauptrahmen and neues_dokument:
            for handler in list(self.handler["domcontentloaded"]):
                handler(self)


class FakeRahmen:
    def __init__(self, eltern):
        self.parent_frame = eltern


_EIGENE_QUELLE = object()  # FakeKontext.binding: die Quelle aus offener Seite und Rahmen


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

    def anfrage(self, methode, url, post_data=None, resource_type="fetch") -> FakeAnfrage:
        anfrage = FakeAnfrage(methode, url, post_data, resource_type)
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

    def abbrechen(self, anfrage):
        """Die Anfrage bricht ab (etwa beim Seitenwechsel): Playwright meldet `requestfailed`."""
        self.emit("requestfailed", anfrage)

    def binding(self, name, *args, unterrahmen=False, quelle=_EIGENE_QUELLE):
        """Das Seitenskript ruft ein Binding; Playwright gibt als erstes Argument die Quelle mit
        Seite und Rahmen, danach die Argumente aus der Seite. Die Seite ist die zuletzt geoeffnete.
        `unterrahmen`: aus einem iframe (Captcha, Zahlung, Anmeldung). `quelle`: eine andere
        (etwa unlesbare) Quelle statt der echten."""
        if quelle is _EIGENE_QUELLE:
            offen = self.offene_seiten()
            rahmen = FakeRahmen(FakeRahmen(None)) if unterrahmen else FakeRahmen(None)
            quelle = {"context": self, "page": offen[-1] if offen else None, "frame": rahmen}
        return self.bindings[name](quelle, *args)

    def klick(self, beschriftung, formular_submit=False, unterrahmen=False):
        """Felix klickt einen Knopf: pointerdown meldet Eingabe, der Klick meldet Absenden, wenn
        die Positivliste aus ABSENDE_SKRIPT ihn nimmt (R42; Schritt, Upload nie: R24, R27a).
        `formular_submit`: ein type=submit-Knopf des markierten Bewerbungsformulars. Startet der
        Knopf den Nachlauf (NIE mit ECHT oder TEXT, unbekannter Knopf), meldet das Skript ihn,
        falls das Binding da ist (R72, R74). `unterrahmen`: der Knopf liegt in einem iframe."""
        from bewerbung.portal.absenden import schaerft, startet_nachlauf

        self.binding("__bewerbung_eingabe", unterrahmen=unterrahmen)
        if schaerft(beschriftung, formular_submit=formular_submit):
            self.binding("__bewerbung_absenden", unterrahmen=unterrahmen)
        elif startet_nachlauf(beschriftung) and "__bewerbung_nachlauf" in self.bindings:
            self.binding("__bewerbung_nachlauf", unterrahmen=unterrahmen)

    def skript_klick(self, beschriftung, formular_submit=False):
        """Das Portal klickt per Skript (`el.click()`, kein echtes Ereignis), etwa nach einem
        Klick auf ein `<div>`: kein pointerdown. Wuerde der Knopf schaerfen oder den Nachlauf
        starten, meldet das Skript `__bewerbung_nachlauf("unecht")`; Knoepfe der
        Ausschlussklassen melden nichts (R76b)."""
        from bewerbung.portal.absenden import schaerft, startet_nachlauf

        if schaerft(beschriftung, formular_submit=formular_submit) or startet_nachlauf(beschriftung):
            self.binding("__bewerbung_nachlauf", "unecht")

    def datei_gewaehlt(self):
        """Felix waehlt im nativen Dialog eine Datei: change an input[type=file] meldet Eingabe."""
        self.binding("__bewerbung_eingabe")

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


class StartFehlerFabrik(FakeFabrik):
    """Der Browser startet nicht (etwa Profil gesperrt oder kein Bildschirm), bis `kaputt` aus ist."""

    def __init__(self, welt):
        super().__init__(welt)
        self.kaputt = True
        self.fehlstarts = 0

    def kontext(self):
        if self.kaputt:
            self.fehlstarts += 1
            raise RuntimeError("Browser startet nicht")
        return super().kontext()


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
        # Fake-DNS fuer die Sperre (R46): jeder Name oeffentlich, ausser hier eingetragen.
        self.dns: dict[str, list[str]] = {}
        self.beim_aufloesen = None  # Haken: laeuft, waehrend der Routen-Handler wartet (R62)

    def aufloesen(self, host: str) -> list[str]:
        if self.beim_aufloesen is not None:
            self.beim_aufloesen(host)
        return self.dns.get(host, ["93.184.216.34"])

    def worker(self) -> Worker:
        return Worker(
            auftraege=self.auftraege,
            meldungen=self.meldungen,
            fabrik=self.fabrik,
            interne_namen=frozenset({"sales-ui"}),
            uhr=self.uhr,
            jetzt=lambda: datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc),
            aufloeser=self.aufloesen,
        )

    def neustart(self) -> Worker:
        """Neuer Prozess: neuer Browser, dieselben Ordner."""
        self.welt = Welt()
        self.fabrik = FakeFabrik(self.welt)
        return self.worker()

    @property
    def kontext(self) -> FakeKontext:
        return self.fabrik.kontexte[-1]

    def auftrag(self, lauf_id: str = LAUF_A, formular_url: str = URL) -> AuftragV1:
        auftrag = AuftragV1(
            schema_version="1",
            lauf_id=lauf_id,
            application_id="app-1",
            artifact_version=1,
            firma="Beispiel GmbH",
            rolle="Entwickler",
            formular_url=formular_url,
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
def u(tmp_path: Path, monkeypatch) -> Umgebung:
    from bewerbung.portal import sperre

    def verboten(host):
        raise AssertionError(f"echtes DNS im Test: {host}")

    monkeypatch.setattr(sperre, "_system_aufloeser", verboten)
    return Umgebung(tmp_path)


def _zustand(u: Umgebung, lauf_id: str = LAUF_A) -> dict:
    pfad = u.meldungen / lauf_id / "zustand.json"
    return json.loads(pfad.read_text(encoding="utf-8")) if pfad.exists() else {}


def _startet_nicht(u: Umgebung) -> tuple[Worker, StartFehlerFabrik]:
    """Neuer Prozess, dessen Browser nicht startet."""
    u.welt = Welt()
    fabrik = StartFehlerFabrik(u.welt)
    u.fabrik = fabrik
    return u.worker(), fabrik


# --- Vorbereiten -------------------------------------------------------------------------------


def test_vorbereiten_liest_nur(u):
    u.auftrag()
    w = u.worker()
    w.schritt()
    [(meldung, nr, bild)] = u.meldungen_von()
    assert (meldung.art, nr, meldung.bild, bild) == ("vorbereitet", 1, False, None)
    assert (meldung.formular_adresse, meldung.formular_adresse_art) == (URL, "formular")
    zeilen = {z.feld: (z.wert, z.quelle) for z in meldung.feldtabelle}
    assert zeilen["Vorname"] == ("Felix", "profil")
    assert zeilen["Lebenslauf"] == ("Felix_Baumann_Bewerbung.pdf", "datei")
    assert [(f.frage_id, f.art) for f in meldung.fragen] == [(GEHALT_FRAGE, "gehalt")]
    aufrufe = u.welt.aufrufe
    assert not any(a[0] in ("fill", "dateien", "auswahl", "seitenklick", "bild", "mitte") for a in aufrufe)
    assert [a for a in aufrufe if a[0] == "klick"] == [("klick", "Alle ablehnen")]
    assert ("warten", 5000) not in aufrufe
    assert w.sperre.offen is False and len(u.kontext.routen) == 1
    assert all(s.geschlossen for s in u.kontext.seiten)


def test_vorbereiten_bjak_form_meldet_ashby_ohne_formular(u, caplog):
    caplog.set_level(logging.INFO)
    u.welt.html = APPLY_LINK
    u.welt.eintraege = []
    u.welt.weiterleitungen = {URL_APPLY: ASHBY}
    u.welt.seiten = {ASHBY: '<div id="root"></div>'}
    u.auftrag()
    u.worker().schritt()
    [(m, _, _)] = u.meldungen_von()
    assert (m.art, m.fehler) == ("selbst_bewerben", "formular_nicht_gefunden")
    assert (m.formular_adresse, m.formular_adresse_art) == (ASHBY, "system")
    assert not any(a[0] in ("fill", "dateien", "auswahl", "seitenklick") for a in u.welt.aufrufe)
    assert "jobs.ashbyhq.com" in caplog.text
    assert "utm_source" not in caplog.text and "/application" not in caplog.text


def test_vorbereiten_ziel_navigiert_noch_behaelt_die_adresse(u):
    """Eine JS-Weiterleitung auf dem Ziel: Weder HTML noch Felder lassen sich lesen, die Adresse
    nach dem Sprung bleibt trotzdem (Art aus dem Host), das Hindernis ist unbekannt."""
    u.welt.html = APPLY_LINK
    u.welt.eintraege = []
    u.welt.weiterleitungen = {URL_APPLY: ASHBY}
    u.welt.lesefehler = {ASHBY: RuntimeError("Page.content: page is navigating")}

    def navigiert() -> None:
        raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

    u.welt.beim_felder_lesen = navigiert
    u.auftrag()
    u.worker().schritt()
    [(m, _, _)] = u.meldungen_von()
    assert (m.art, m.fehler, m.hindernis) == ("selbst_bewerben", "formular_nicht_gefunden", "unbekannt")
    assert (m.formular_adresse, m.formular_adresse_art) == (ASHBY, "system")


def test_vorbereiten_ziel_browser_tot_beim_lesen_ohne_meldung(u):
    u.welt.html = APPLY_LINK
    u.welt.eintraege = []
    u.welt.weiterleitungen = {URL_APPLY: ASHBY}
    u.welt.seiten = {ASHBY: '<div id="root"></div>'}

    def tot() -> None:
        raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_felder_lesen = tot
    u.auftrag()
    with pytest.raises(TargetClosedError):  # Neustart, dann ein neuer Versuch
        u.worker().schritt()
    assert u.meldungen_von() == []


@pytest.mark.parametrize(
    ("status", "laden_fehler", "art", "fehler"),
    [
        (404, None, "offline", "http_404"),
        (200, "net::ERR_CONNECTION_REFUSED at https://jobs.beispiel.de/stelle/42", "selbst_bewerben",
         "laden_fehlgeschlagen"),
    ],
    ids=["404", "kein_dns"],
)
def test_vorbereiten_ladefehler_ohne_adresse(u, status, laden_fehler, art, fehler):
    u.welt.status = status
    u.welt.laden_fehler = laden_fehler
    u.auftrag()
    u.worker().schritt()
    [(meldung, _, _)] = u.meldungen_von()
    assert (meldung.art, meldung.fehler) == (art, fehler)
    assert (meldung.formular_adresse, meldung.formular_adresse_art) == (None, None)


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


def test_vorbereiten_403_mit_formular_liest_trotzdem(u):
    u.welt.status = 403
    u.auftrag()
    u.worker().schritt()
    assert u.arten() == ["vorbereitet"]


def _stuerzt_zweimal_ab(u: Umgebung, w: Worker) -> Worker:
    """Zwei Takte, in denen der Browser beim Laden stirbt; danach ein neuer Worker (wie main)."""
    for _ in range(2):
        u.welt.absturz_beim_laden = True
        with pytest.raises(TargetClosedError):
            w.schritt()
        w = u.neustart()
    u.welt.absturz_beim_laden = True
    return w


def test_absturz_beim_vorbereiten_gibt_nach_drei_versuchen_auf(u):
    u.auftrag(LAUF_A)
    u.auftrag(LAUF_B)
    w = _stuerzt_zweimal_ab(u, u.worker())

    w.schritt()  # dritter Takt: Meldung statt neuem Versuch

    meldung, _, _ = u.letzte(LAUF_A)
    assert (meldung.art, meldung.fehler) == ("selbst_bewerben", "browser_absturz")
    assert u.fabrik.kontexte == []
    u.welt.absturz_beim_laden = False
    w.schritt()
    assert u.arten(LAUF_B) == ["vorbereitet"]
    assert u.arten(LAUF_A) == ["selbst_bewerben"]


def test_browser_start_scheitert_beim_vorbereiten_zaehlt_nicht(u):
    """Startet der Browser nicht, aendert sich am Lauf nichts: keine Meldung, kein Anlauf
    gezaehlt; der naechste Takt versucht es wieder (R29)."""
    u.auftrag()
    w, fabrik = _startet_nicht(u)

    for _ in range(5):
        w.schritt()

    assert fabrik.fehlstarts == 5
    assert u.arten() == []
    assert _zustand(u).get("versuche", 0) == 0
    assert _zustand(u).get("vorbereitet", False) is False
    fabrik.kaputt = False
    w.schritt()
    assert u.arten() == ["vorbereitet"]


def test_halb_eingerichteter_kontext_wird_geschlossen_und_nie_benutzt(u, monkeypatch):
    """Scheitert das Einrichten (Sperre, Skripte, Bindings), wird der Kontext geschlossen, damit
    das Profil frei wird, und nie ohne Sperre benutzt; der naechste Takt startet neu (R29)."""
    u.auftrag()
    w = u.worker()
    einrichten = FakeKontext.expose_binding

    def scheitert_beim_ersten(self, name, callback):
        if len(u.fabrik.kontexte) == 1:
            raise RuntimeError("Binding nicht angelegt")
        return einrichten(self, name, callback)

    monkeypatch.setattr(FakeKontext, "expose_binding", scheitert_beim_ersten)
    w.schritt()
    erster = u.fabrik.kontexte[0]
    assert u.arten() == [] and _zustand(u).get("versuche", 0) == 0
    assert erster.geschlossen and erster.seiten == []

    w.schritt()

    assert u.arten() == ["vorbereitet"]
    assert len(u.fabrik.kontexte) == 2


def test_worker_quelltext_klickt_und_sendet_nie():
    quelle = Path(worker_modul.__file__).read_text(encoding="utf-8")
    for verboten in ("sende_ab", ".click(", "requestSubmit", ".submit(", "dispatchEvent", ".check("):
        assert verboten not in quelle, verboten


def test_worker_schreibt_lebenszeichen_hoechstens_alle_30_s(u):
    """Jeder Takt schreibt `lebenszeichen.json` ins Meldungs-Verzeichnis, hoechstens alle 30 s,
    auch ohne Auftrag (R60)."""
    w = u.worker()
    pfad = u.meldungen / "lebenszeichen.json"
    w.schritt()
    assert json.loads(pfad.read_bytes()) == {"um": "2026-11-10T12:00:00+00:00"}
    pfad.unlink()
    u.uhr.t += 29
    w.schritt()
    assert not pfad.exists()
    u.uhr.t += 1
    w.schritt()
    assert pfad.exists()


def test_lebenszeichen_fehler_haelt_den_takt_nicht_an(u, monkeypatch, caplog):
    """Laesst sich das Lebenszeichen nicht schreiben, laeuft der Takt weiter; gewarnt wird einmal,
    ohne Stacktrace (R60)."""

    def kaputt(*_werte):
        raise PermissionError("nein")

    monkeypatch.setattr(worker_modul, "lebenszeichen_schreiben", kaputt)
    u.auftrag()
    w = u.worker()
    w.schritt()
    assert u.arten() == ["vorbereitet"]
    for _ in range(3):
        u.uhr.t += 31
        w.schritt()
    warnungen = [r for r in caplog.records if "Lebenszeichen" in r.getMessage()]
    assert len(warnungen) == 1
    assert warnungen[0].exc_info is None and "PermissionError" in warnungen[0].getMessage()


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


# --- Not-Aus, alte Fensterbefehle, Neustart ----------------------------------------------------


def _gotos(u: Umgebung) -> int:
    return sum(a[0] == "goto" for a in u.welt.aufrufe)


def test_not_aus_haelt_das_lesen_nicht_an(u):
    not_aus_spiegeln(u.auftraege, True)
    u.auftrag()
    u.worker().schritt()
    assert u.arten() == ["vorbereitet"]


@pytest.mark.parametrize("art", ["oeffnen", "selbst_oeffnen"])
def test_alter_fensterbefehl_wird_abgelehnt_ohne_browser(u, art):
    u.auftrag()
    w = u.worker()
    w.schritt()
    vorher = _gotos(u)
    u.befehl(LAUF_A, 1, art, antworten={GEHALT_FRAGE: "60000"})
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "fenster_entfernt")
    assert _gotos(u) == vorher and w._sitzung is None
    w.schritt()
    assert u.arten() == ["vorbereitet", "abgelehnt"]  # erledigt, nicht wiederholt


def test_alter_fuellbefehl_ist_sitzung_ende_keine_sitzung(u):
    u.auftrag()
    w = u.worker()
    w.schritt()
    vorher = _gotos(u)
    u.befehl(LAUF_A, 1, "fuellen")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "keine_sitzung")
    assert _gotos(u) == vorher
    w.schritt()
    assert u.arten() == ["vorbereitet", "sitzung_ende"]


def test_beenden_ohne_sitzung_wie_bisher(u):
    u.auftrag()
    w = u.worker()
    w.schritt()
    u.befehl(LAUF_A, 1, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    w.schritt()
    assert u.arten() == ["vorbereitet", "sitzung_ende"]


def test_neustart_nach_fenster_oeffnet_nicht_neu(u):
    # Stand vor dem Ausrollen: oeffnen beantwortet, vorbereitet (1) und im_fenster (2) gemeldet.
    u.auftrag()
    u.befehl(LAUF_A, 1, "oeffnen")
    am = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    for nr, art in ((1, "vorbereitet"), (2, "im_fenster")):
        meldung_schreiben(
            u.meldungen,
            MeldungV1(schema_version="1", lauf_id=LAUF_A, nr=nr, art=art, bild=False, am=am),
            None,
        )
    (u.meldungen / LAUF_A / "zustand.json").write_text(
        json.dumps({"vorbereitet": True, "letzter_befehl": 1, "erfolg": False, "naechste_meldung": 3}),
        encoding="utf-8",
    )
    w = u.worker()
    w.schritt()
    meldung, nr, _ = u.letzte()
    assert (meldung.art, meldung.fehler, nr) == ("sitzung_ende", "browser_absturz", 3)
    assert _gotos(u) == 0 and u.fabrik.kontexte == []


def test_erfolg_ohne_meldung_wird_nach_dem_start_nachgemeldet(u):
    """Absturz zwischen `erfolg` speichern und der Meldung `abgeschickt` (R26.4a)."""
    u.auftrag()
    u.worker().schritt()
    pfad = u.meldungen / LAUF_A / "zustand.json"
    zustand = json.loads(pfad.read_text(encoding="utf-8"))
    zustand["erfolg"] = True
    pfad.write_text(json.dumps(zustand), encoding="utf-8")

    neu = u.neustart()
    neu.schritt()

    meldung, _, bild = u.letzte()
    assert (meldung.art, meldung.status_code, meldung.bild, bild) == ("abgeschickt", None, False, None)
    assert u.fabrik.kontexte == []
    neu.schritt()
    assert u.arten() == ["vorbereitet", "abgeschickt"]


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
    assert [(m.art, nr) for m, nr, _ in u.meldungen_von()] == [("vorbereitet", 1), ("abgelehnt", 2)]


def test_lebenszeichen_auch_beim_not_aus(u):
    u.auftrag()
    w = u.worker()
    w.schritt()
    pfad = u.meldungen / "lebenszeichen.json"
    pfad.unlink()
    u.uhr.t += 30
    w.schritt()
    assert pfad.exists()
    pfad.unlink()
    not_aus_spiegeln(u.auftraege, True)
    u.uhr.t += 30
    w.schritt()
    assert pfad.exists()


def test_logs_ohne_werte_und_query(u, caplog):
    caplog.set_level(logging.DEBUG)
    u.auftrag()
    u.worker().schritt()
    text = caplog.text
    assert HOST in text
    for geheim in ("Felix", "felix@example.org", "60000", "geheim", "Lebenslauf-Inhalt"):
        assert geheim not in text, geheim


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
