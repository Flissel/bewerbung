"""Worker-Ablauf (Task 8): Vorbereiten, Fenster, Absende-Ergebnis, Sitzungsende.

Kein Test startet einen Browser. Kontext und Seite sind Fakes, die jede
Anfrage durch die echte Sperre (`an_kontext_haengen`) schicken und alle
Aufrufe protokollieren. Ein Klick auf ein Absende-Element wirft immer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bewerbung.portal import worker as worker_modul
from bewerbung.portal.absenden import ABSENDE_SKRIPT, FORMULAR_MARKIEREN, SAMMEL_S, SCHARF_S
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
    BALKEN_SELBST,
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
        self.uploads: list = []  # die Upload-Anfragen der Seite (bei upload_post)
        self.datei_eingabe: str | None = None  # "vor"/"nach" dem Upload: change meldet Eingabe
        self.knoepfe = ["Alle ablehnen", "Alle akzeptieren", "Bewerbung absenden", "Jetzt bewerben"]
        self.weitergeleitet: list[bytes | None] = []  # Inhalt jeder Anfrage, die continue_() bekam
        self.absturz_beim_laden = False  # der Browser stirbt bei jedem goto
        self.beim_warten = None  # Rueckruf(ms) waehrend wait_for_timeout: Felix handelt
        self.beim_felder_lesen = None  # Rueckruf beim Lesen der Felder (darf werfen)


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
        self.kontext.anfrage("GET", url)
        if self.welt.laden_fehler:
            raise RuntimeError(self.welt.laden_fehler)
        self.url = url
        return FakeAntwort(self.welt.status)

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def wait_for_timeout(self, ms):
        self._log("warten", ms)
        if self.welt.beim_warten is not None:
            self.welt.beim_warten(ms)

    def content(self):
        return self.welt.html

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


class KaputterRahmen:
    """Ein Rahmen, dessen Eltern sich nicht lesen lassen (etwa schon abgeloest)."""

    @property
    def parent_frame(self):
        raise RuntimeError("Frame was detached")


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


def _index(aufrufe, art):
    return next(i for i, a in enumerate(aufrufe) if a[0] == art)


def _im_fenster(u: Umgebung, antworten=None, formular_url: str = URL) -> Worker:
    """Lauf A ist vorbereitet und im Fenster, Felix ist dran."""
    u.auftrag(formular_url=formular_url)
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


def _ruhe(u: Umgebung) -> None:
    """Nach der letzten Anfrage der Absende-Gruppe vergeht das Sammelfenster (R42)."""
    u.uhr.t += SAMMEL_S + 0.1


def _zum_oeffnen(u: Umgebung) -> Worker:
    """Lauf A ist vorbereitet, der Befehl `oeffnen` liegt bereit, der naechste Takt fuellt."""
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    u.befehl(LAUF_A, 1, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    return w


def _klickt_beim_fuellen(
    u: Umgebung, beschriftung: str = "Bewerbung absenden", unterrahmen: bool = False,
    fremd: bool = False,
) -> None:
    """Felix klickt beim Fuellen auf Absenden; die Pruefung im Browser haelt den Klick auf
    (Pflichtfeld noch leer): keine Anfrage. Eine Sekunde spaeter fuellt der Bot weiter.
    `fremd`: der Klick kommt aus einer anderen Seite (Popup), die danach zugeht."""
    geklickt: list[bool] = []

    def klickt():
        if not geklickt:
            geklickt.append(True)
            andere = u.kontext.new_page() if fremd else None
            u.kontext.klick(beschriftung, unterrahmen=unterrahmen)
            if andere is not None:
                andere.geschlossen = True
            u.uhr.t += 1.0

    u.welt.beim_felder_lesen = klickt


def _zustand(u: Umgebung, lauf_id: str = LAUF_A) -> dict:
    pfad = u.meldungen / lauf_id / "zustand.json"
    return json.loads(pfad.read_text(encoding="utf-8")) if pfad.exists() else {}


def _beenden_ist_unklar(u: Umgebung, w: Worker, nr: int = 2) -> None:
    """Felix beendet das Fenster im Pult: Die Sitzung endet als `absenden_unklar` (R28)."""
    u.befehl(LAUF_A, nr, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absenden_unklar")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["erfolg"] is False


def _startet_nicht(u: Umgebung) -> tuple[Worker, StartFehlerFabrik]:
    """Neuer Prozess, dessen Browser nicht startet."""
    u.welt = Welt()
    fabrik = StartFehlerFabrik(u.welt)
    u.fabrik = fabrik
    return u.worker(), fabrik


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


def test_name_mit_interner_adresse_bleibt_im_fenster_gesperrt(u):
    """Die Sperre des Workers loest Namen auf (R46): Ein oeffentlicher Name fuer eine interne
    Adresse bleibt gesperrt, auch fuer GET und nach der Freigabe."""
    u.dns["10.0.0.1.nip.io"] = ["10.0.0.1"]
    w = _im_fenster(u)
    assert w.sperre.offen is True
    k = u.kontext
    assert k.anfrage("GET", "https://10.0.0.1.nip.io/admin").route_ergebnis == "abort"
    assert k.anfrage("POST", "https://10.0.0.1.nip.io/x", post_data=b"x").route_ergebnis == "abort"
    assert k.anfrage("GET", f"https://{HOST}/stelle/42").route_ergebnis == "continue"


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
    assert w.sperre.offen is True  # zu erst, wenn der Schritt den Erfolg bewertet (R23)
    w.schritt()
    assert w.sperre.offen is True  # vor der Ruhe im Sammelfenster faellt keine Entscheidung (R42)
    assert u.arten()[-1] == "im_fenster"
    u.welt.aufrufe.clear()
    _ruhe(u)

    w.schritt()

    assert w.sperre.offen is False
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


def test_abgeschickt_loggt_art_laenge_und_pfad_der_antwort_nie_den_inhalt(u, caplog):
    """Plan Task 13 Schritt 7 (Abnahme 13.11.2026): Fuer einen Testfall aus der echten
    Absende-Antwort fehlten Content-Type und Laenge im Log, dort stand nur der Status. Beim
    Abschicken stehen jetzt Status, Content-Type, Laenge des Inhalts, Methode und Pfad der
    Anfrage auf INFO; nie der Inhalt, nie die Query."""
    caplog.set_level(logging.INFO, logger=worker_modul.__name__)
    w = _im_fenster(u)
    k = u.kontext
    k.binding("__bewerbung_eingabe")
    k.binding("__bewerbung_absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/api/bewerbung/senden?sitzung=geheim", post_data=b"x=1")
    assert anfrage.route_ergebnis == "continue"
    inhalt = b'{"ok": true, "name": "Felix Baumann", "mail": "felix@example.org"}'
    k.antworten(anfrage, 201, "application/json; charset=utf-8", inhalt)
    _ruhe(u)

    w.schritt()

    assert u.arten()[-1] == "abgeschickt"
    zeilen = [r.getMessage() for r in caplog.records if "Absende-Antwort" in r.getMessage()]
    assert zeilen == [
        f"Worker: Absende-Antwort von Lauf {LAUF_A}: Status 201, application/json; charset=utf-8,"
        f" {len(inhalt)} Bytes, POST /api/bewerbung/senden"
    ]
    assert all(r.levelno == logging.INFO for r in caplog.records if "Absende-Antwort" in r.getMessage())
    for geheim in ("Felix", "felix@example.org", "geheim", '"ok"'):
        assert geheim not in caplog.text, geheim


def test_fehlschlag_bleibt_offen_und_meldet_fehler(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_422", 422)
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    # Die Sperre laesst Felix' naechsten Versuch durch. Als Probe ein Beacon: Ein gewoehnlicher
    # POST an den Formular-Host ohne Klick setzte nach dem Fehlschlag die Marke (R76d), die Sperre
    # unterscheidet die Ressourcentypen nicht.
    probe = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", resource_type="ping")
    assert probe.route_ergebnis == "continue"

    # Endet die Sitzung, steht der letzte Fehlercode im sitzung_ende (R1).
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "http_422")
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


def test_fehlerliste_trotz_200_laesst_die_sperre_offen(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 200, "application/json", b'{"errors": ["E-Mail fehlt"]}')
    assert w.sperre.offen is True  # kein vorzeitiges Sperren (R23)
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "fehlerliste", 200)
    assert w.sperre.offen is True
    assert w.sperre.erfolg is False


def test_absenden_aus_mehreren_anfragen_wird_nicht_vor_dem_schritt_gesperrt(u):
    """Erst die Bewerbung anlegen (201), dann die Anhaenge: Beide muessen raus (R23)."""
    w = _im_fenster(u)
    k = u.kontext
    anlegen = _felix_schickt_ab(u)
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')
    anhaenge = k.anfrage("POST", f"https://{HOST}/bewerbung/7/anhaenge", post_data=b"pdf")
    assert anhaenge.route_ergebnis == "continue"
    k.antworten(anhaenge, 201, "application/json", b'{"ok": true}')
    _ruhe(u)

    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)
    assert w.sperre.offen is False


def test_absende_klick_ohne_anfrage_macht_spaetere_uploads_nicht_zum_absenden(u):
    """Die Pruefung im Browser haelt den Klick auf (keine Anfrage). 5 s spaeter waehlt Felix eine
    Datei, die Seite laedt sie per POST hoch: Das ist kein Absenden (R24a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 5
    k.binding("__bewerbung_eingabe")  # pointerdown auf die Dateiauswahl
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    assert upload.route_ergebnis == "continue"
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    assert w.sperre.offen is True
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    # Der naechste echte Klick zaehlt.
    k.klick("Bewerbung absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_weiter_knopf_im_mehrschritt_formular_ist_kein_absenden(u):
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Weiter")
    schritt_2 = k.anfrage("POST", f"https://{HOST}/bewerbung/schritt-2", post_data=b"x=1")
    k.antworten(schritt_2, 200, "text/html", b"<form><h2>Schritt 2</h2></form>")
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    k.klick("Bewerbung absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_upload_knopf_ist_kein_absenden(u):
    """"Bewerbungsunterlagen hochladen" trifft das alte Absende-Muster (bewerb), oeffnet aber nur
    den Dateidialog. Die Auswahl kommt sofort, der Upload danach: kein Absenden (R27a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbungsunterlagen hochladen")
    k.datei_gewaehlt()
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    assert upload.route_ergebnis == "continue"
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    u.uhr.t += 5
    k.klick("Bewerbung absenden")  # schaerft weiterhin
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_oeffnen_markiert_das_bewerbungsformular_vor_der_uebergabe(u):
    """Nur der ausdrueckliche Submit des erkannten Formulars schaerft ohne Absende-Beschriftung:
    Der Worker markiert das Formular der gefuellten Felder, bevor Felix dran ist (R42)."""
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    assert not any(a[0] == "formular_markiert" for a in u.welt.aufrufe)  # nur im Fenster
    u.befehl(LAUF_A, 1, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    w.schritt()

    aufrufe = u.welt.aufrufe
    i = _index(aufrufe, "formular_markiert")
    assert set(aufrufe[i][1]) == {"vn", "nn", "em", "cv", "gehalt"}  # gefuellt; das AGB-Haekchen nie
    assert max(j for j, a in enumerate(aufrufe) if a[0] == "fill") < i < aufrufe.index(("balken", BALKEN_FELIX))


def test_hinzufuegen_knopf_im_formular_ist_kein_absenden(u):
    """Ein typloser <button> "Hinzufügen" im Formular (etwa eine weitere Sprache) schaerft nicht
    mehr: Der POST an den Formular-Host danach ist kein Absenden (R42)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Hinzufügen")
    zeile = k.anfrage("POST", f"https://{HOST}/bewerbung/sprachen", post_data=b"x=1")
    k.antworten(zeile, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    # Der Submit-Knopf des erkannten Formulars schaerft auch ohne Absende-Beschriftung.
    k.klick("OK", formular_submit=True)
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


@pytest.mark.parametrize("beschriftung", ["Hinzufügen", "Entwurf speichern"])
def test_nebenknopf_mit_type_submit_im_formular_ist_kein_absenden(u, beschriftung):
    """Servergerenderte Formulare (Umantis): "Hinzufügen" oder "Entwurf speichern" sind Submit-
    Knoepfe des markierten Formulars, der POST danach antwortet 200 mit HTML. Das ist kein
    Absenden (R59)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick(beschriftung, formular_submit=True)
    zeile = k.anfrage("POST", f"https://{HOST}/bewerbung/formular", post_data=b"x=1")
    k.antworten(zeile, 200, "text/html", b"<form><p>Neue Zeile</p></form>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    assert _zustand(u)["absendung_offen"] is False

    # Ein Submit, dessen Beschriftung selbst absendet, schaerft trotzdem (ECHT_MUSTER).
    k.klick("Bewerbung speichern und absenden", formular_submit=True)
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/formular", post_data=b"x=2")
    k.antworten(anfrage, 200, "text/html", b"<h1>Danke</h1>")
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 200)


def test_upload_erfolg_dann_bewerbung_fehlschlag_ist_fehlgeschlagen(u):
    """Nach dem Absende-Klick laedt die Seite erst den Lebenslauf hoch (200), dann scheitert die
    Bewerbung selbst (422): nie `abgeschickt`, die Meldung nennt den Fehlschlag (R42). Die Gruppe
    ist gemischt: Die Marke bleibt, die Sitzung endet `absenden_unklar` (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 422, "application/json", b'{"errors": ["E-Mail fehlt"]}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_422", 422)
    assert "abgeschickt" not in u.arten()
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_im_sammelfenster_fehlschlag_dann_erfolg_ist_nicht_abgeschickt(u):
    """Zwei Anfragen binnen SAMMEL_S an denselben Host: erst 422, dann 200 (Autosave, Telemetrie,
    GraphQL-Autocomplete). Vor der Ruhe faellt keine Entscheidung, Ruhe zaehlt ab der letzten
    Anfrage (R42); die gemischte Gruppe ist nie `abgeschickt`, die Marke bleibt (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    erste = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(erste, 422, "application/json", b'{"errors": ["x"]}')
    u.uhr.t += SAMMEL_S - 0.5
    w.schritt()
    assert u.arten()[-1] == "im_fenster"  # das Fenster sammelt noch
    zweite = k.anfrage("POST", f"https://{HOST}/graphql", post_data=b"x=2")
    k.antworten(zweite, 200, "application/json", b'{"data": {}}')
    u.uhr.t += SAMMEL_S - 0.5
    w.schritt()
    assert u.arten()[-1] == "im_fenster"  # Ruhe zaehlt ab der letzten Anfrage
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_422", 422)
    assert "abgeschickt" not in u.arten()
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_doppelklick_201_dann_409_haelt_die_marke(u):
    """Doppelklick: Die erste Anfrage legt die Bewerbung an (201), die zweite wird als Duplikat
    abgelehnt (409), beide in einer Gruppe. Nie `abgeschickt`, aber auch nicht `bereit`: Die
    Meldung nennt den letzten Fehlschlag, die Marke bleibt, die Sitzung endet `absenden_unklar`
    (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    erste = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.klick("Bewerbung absenden")  # zweiter Klick, die erste Antwort steht noch aus
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(erste, 201, "application/json", b'{"id": 7}')
    k.antworten(zweite, 409, "application/json", b'{"error": "schon beworben"}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_409", 409)
    assert _zustand(u)["absendung_offen"] is True
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    _beenden_ist_unklar(u, w)


def test_erfolg_dann_abgebrochene_anfrage_haelt_die_marke(u):
    """Nach dem Erfolg bricht eine weitere Anfrage der Gruppe ab (Tracking-POST beim
    Seitenwechsel): Das letzte Mitglied ist abgebrochen, nie `abgeschickt`; Meldung
    `fehlgeschlagen` mit `abgebrochen`, die Marke bleibt (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    nachlauf = k.anfrage("POST", f"https://{HOST}/tracking", post_data=b"x=1")
    k.abbrechen(nachlauf)
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "abgebrochen")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_abgebrochene_anfrage_vor_dem_fehlschlag_haelt_die_marke(u):
    """Doppelklick auf ein natives Formular: Der Browser bricht die erste Navigation ab (die
    Bewerbung kam vielleicht schon an), die zweite wird abgelehnt (409). Ein abgebrochenes
    Mitglied macht die Gruppe nie rein fehlgeschlagen: Die Marke bleibt (R58, Leitregel)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    erste = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.abbrechen(erste)
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(zweite, 409, "text/html", b"<p>Schon beworben</p>")
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_409", 409)
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_felix_eingabe_nach_fehlschlag_schliesst_die_gruppe(u):
    """Nach dem Fehlschlag korrigiert Felix ein Feld (Eingabe); die Seite schickt danach einen
    POST an denselben Host (Autocomplete, 200). Ohne neues Schaerfen gehoert er nicht mehr zur
    Gruppe: kein `abgeschickt`, die Gruppe ist rein fehlgeschlagen (R58). Der POST kommt nach
    dem sichtbaren Fehlschlag und ist vom Neusenden des Portals nicht zu unterscheiden: Er setzt
    die Marke, das Ende ist `absenden_unklar` (R76d, ab dem Schliessen der Gruppe: R77a)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "application/json", b'{"errors": ["E-Mail fehlt"]}')
    u.uhr.t += 0.5
    k.binding("__bewerbung_eingabe")  # Felix tippt
    u.uhr.t += 0.5
    nachlauf = k.anfrage("POST", f"https://{HOST}/graphql", post_data=b"q=1")
    k.antworten(nachlauf, 200, "application/json", b'{"data": {}}')
    _ruhe(u)
    w.schritt()
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("fehlgeschlagen", "http_422", 422)
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_felix_eingabe_nach_erfolg_laesst_spaeteren_fehlschlag_zaehlen(u):
    """Erst eine erfolgreiche Anfrage (Bewerbung angelegt), dann bewegt Felix etwas, dann
    scheitert der abschliessende POST. Eine Eingabe schliesst nur eine Gruppe mit erkennbarem
    Fehlschlag; sonst kippte das ein falsches `abgeschickt` (Leitregel): gemischt, Marke bleibt."""
    w = _im_fenster(u)
    k = u.kontext
    anlegen = _felix_schickt_ab(u)
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')
    u.uhr.t += 0.2
    k.binding("__bewerbung_eingabe")
    abschluss = k.anfrage("POST", f"https://{HOST}/bewerbung/7/abschliessen", post_data=b"x=1")
    k.antworten(abschluss, 422, "application/json", b'{"errors": ["x"]}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_422")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True


@pytest.mark.parametrize("art", ["ping", "beacon"])
def test_beacon_nach_erfolg_aendert_nichts(u, art):
    """sendBeacon (Playwright: Ressourcentyp `ping`) gehoert nie zu einer Absende-Gruppe: Ein
    abgelehnter Beacon nach dem Erfolg aendert nichts (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    beacon = k.anfrage("POST", f"https://{HOST}/statistik", post_data=b"x=1", resource_type=art)
    k.antworten(beacon, 404, "text/plain", b"")
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_gemischte_gruppe_dann_reine_erfolgsgruppe_ist_abgeschickt(u):
    """Nach einer gemischten Gruppe korrigiert Felix und schickt erneut ab; die neue Gruppe ist
    rein erfolgreich: `abgeschickt` wie bisher (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 422, "application/json", b'{"errors": ["x"]}')
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    assert _zustand(u)["absendung_offen"] is True

    u.uhr.t += 5
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)
    assert _zustand(u)["absendung_offen"] is False
    assert _zustand(u)["erfolg"] is True


def test_reiner_fehlschlag_nach_gemischter_gruppe_loescht_die_marke_nicht(u):
    """Nach einer gemischten Gruppe (vielleicht raus) scheitert ein zweiter Versuch rein (409
    Duplikat): Die Marke der gemischten Gruppe bleibt, die Sitzung endet `absenden_unklar`; sonst
    ginge der Lauf ueber `bereit` in eine zweite Bewerbung (R58)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    erste = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(erste, 201, "application/json", b'{"id": 7}')
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(zweite, 409, "application/json", b'{"error": "duplikat"}')
    _ruhe(u)
    w.schritt()
    u.uhr.t += 5
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 409, "application/json", b'{"error": "duplikat"}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-2:] == ["fehlgeschlagen", "fehlgeschlagen"]
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_offene_anfrage_haelt_das_sammelfenster_offen(u):
    """Solange eine Anfrage der Gruppe laeuft (langer Upload), schliesst die Ruhe sie nicht."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    u.uhr.t += 10 * SAMMEL_S
    w.schritt()
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    u.uhr.t += 0.5
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 500, "text/html", b"")
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_500")


def test_navigation_des_hauptrahmens_beendet_das_sammelfenster(u):
    """Laedt der Hauptrahmen ein neues Dokument, ist die Gruppe zu und wird sofort bewertet; eine
    Anfrage der neuen Seite gehoert nicht mehr dazu. Ein Unterrahmen zaehlt nicht (R42, R62)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    erste = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(erste, 201, "application/json", b'{"ok": true}')
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    seite.navigiert(hauptrahmen=False)  # etwa ein Werbe-iframe
    k.antworten(zweite, 422, "text/html", b"<p>Fehler</p>")
    seite.navigiert()
    danach = k.anfrage("POST", f"https://{HOST}/statistik", post_data=b"x=1")
    k.antworten(danach, 200, "application/json", b'{"ok": true}')
    w.schritt()  # ohne Ruhe

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_422")
    assert "abgeschickt" not in u.arten()


def test_adresswechsel_ohne_neues_dokument_schliesst_die_gruppe_nicht(u):
    """Eine Einzelseiten-App legt die Bewerbung an (201), wechselt per pushState oder Hash die
    Adresse und schliesst sie dann ab, was scheitert (422). Kein neues Dokument, also bleibt die
    Gruppe offen: gemischt, nie `abgeschickt`, die Marke bleibt (R62, R58)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    anlegen = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')
    seite.navigiert(neues_dokument=False)  # framenavigated, aber kein domcontentloaded
    abschluss = k.anfrage("POST", f"https://{HOST}/bewerbung/7/abschliessen", post_data=b"x=1")
    k.antworten(abschluss, 422, "application/json", b'{"errors": ["x"]}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_422")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True


def _normales_ende(u: Umgebung, w: Worker) -> None:
    """Felix beendet das Fenster im Pult: Ohne Marke endet die Sitzung nicht unklar."""
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert meldung.art == "sitzung_ende" and meldung.fehler != "absenden_unklar"
    assert _zustand(u)["absendung_offen"] is False


def test_adresswechsel_nach_scharfem_klick_ohne_anfrage_entschaerft(u):
    """Der Klick schaerft, die Einzelseiten-App wechselt per pushState die Route und schickt im
    selben Takt per POST 200 an den Formular-Host; `framenavigated` kommt vor dem `request`. Der
    Adresswechsel entschaerft (R68), aber die Anfrage im Nachlauf setzt die Marke: kein
    `abgeschickt`, und das Ende ist `absenden_unklar`, nie `bereit` (R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(neues_dokument=False)  # framenavigated des Hauptrahmens, kein domcontentloaded
    u.uhr.t += 1.0
    schritt = k.anfrage("POST", f"https://{HOST}/graphql", post_data=b"q=schritt2")
    k.antworten(schritt, 200, "application/json", b'{"data": {}}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"  # keine Meldung, keine Gruppe
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_nachlauf_nach_neuem_dokument_setzt_die_marke(u):
    """Der Klick schaerft, der Hauptrahmen laedt ein neues Dokument, danach geht ein POST 200 an
    den Formular-Host: Das kann das Absenden zum Klick sein. Marke, Ende `absenden_unklar`
    (R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert()  # framenavigated und domcontentloaded
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_neues_dokument_allein_entschaerft_und_startet_den_nachlauf(u):
    """Der Nachlauf-Zweig von `_bei_dokument` fuer sich: Der Klick schaerft, keine Anfrage, der
    Hauptrahmen meldet ein neues Dokument (ohne dass `framenavigated` den Klick schon
    entschaerft hat). Der POST 200 an den Formular-Host danach binnen SCHARF_S gehoert zu keiner
    Gruppe und setzt die Marke; das Ende ist `absenden_unklar` (R70, R74b c)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(adresswechsel=False)  # nur domcontentloaded
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_eingabe_beendet_den_nachlauf(u):
    """Nach dem Adresswechsel gibt Felix etwas ein: Er bearbeitet wieder, ein POST danach setzt
    aus dem Nachlauf keine Marke (R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(neues_dokument=False)
    u.uhr.t += 1.0
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


def test_nachlauf_endet_scharf_s_nach_dem_klick(u):
    """Der Nachlauf reicht bis SCHARF_S nach dem schaerfenden Klick; ein POST danach setzt keine
    Marke (R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(neues_dokument=False)
    u.uhr.t += SCHARF_S + 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


@pytest.mark.parametrize("art", ["ping", "beacon"])
def test_beacon_im_nachlauf_setzt_keine_marke(u, art):
    """sendBeacon beim Seitenwechsel ist nie Absenden, auch nicht im Nachlauf (R58, R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert()
    k.anfrage("POST", f"https://{HOST}/statistik", post_data=b"x=1", resource_type=art)
    _ruhe(u)
    w.schritt()

    _normales_ende(u, w)


def test_entwurf_verwerfen_und_absenden_startet_den_nachlauf(u):
    """"Entwurf verwerfen und Bewerbung absenden" trifft NIE und ECHT: nie scharf, aber der Klick
    startet den Nachlauf. Der POST 200 an den Formular-Host danach setzt die Marke: nie
    `abgeschickt`, das Ende ist `absenden_unklar` (R72)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Entwurf verwerfen und Bewerbung absenden", formular_submit=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_entwurf_speichern_allein_startet_keinen_nachlauf(u):
    """NIE ohne ECHT ("Entwurf speichern"): weder scharf noch Nachlauf, der POST danach setzt
    keine Marke (R72, unveraendert)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Entwurf speichern", formular_submit=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


def test_nachlauf_klick_im_selben_paket_wie_die_anfrage_setzt_die_marke(u):
    """Der POST kam kurz vor dem Nachlauf-Binding an (selbes Paket): Er zaehlt wie beim
    Schaerfen mit (R26.3, R72)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.klick("Entwurf verwerfen und Bewerbung absenden")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


@pytest.mark.parametrize(
    "beschriftung", ["Fertig", "Bestätigen", "Jetzt bewerben, Unterlagen später nachreichen"]
)
def test_unbekannter_knopf_startet_den_nachlauf(u, beschriftung):
    """Felix sendet ueber einen Knopf, dessen Beschriftung kein Muster trifft ("Fertig",
    "Bestätigen" im eigenen Dialog des Portals), oder ueber NIE mit TEXT: nie scharf, aber der
    Klick startet den Nachlauf. Der POST 200 an den Formular-Host danach setzt die Marke: kein
    `abgeschickt`, das Ende ist `absenden_unklar` statt `bereit` (R74a, R74b a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick(beschriftung)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_eingabe_nach_unbekanntem_knopf_beendet_den_nachlauf(u):
    """Nach dem unbekannten Knopf gibt Felix etwas ein: Er bearbeitet wieder, der POST danach
    setzt keine Marke (Nachlauf endet wie R70)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Fertig")
    u.uhr.t += 1.0
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


@pytest.mark.parametrize("beschriftung", ["Anmelden", "Weiter", "Datei hochladen", "Entwürfe"])
def test_bekannte_nicht_absende_knoepfe_starten_keinen_nachlauf(u, beschriftung):
    """Anmelde-, Schritt-, Upload- und Entwurfsknoepfe sind keine unbekannten Knoepfe: Der POST
    danach setzt keine Marke (R74a, R74b d)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick(beschriftung)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/schritt", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


@pytest.mark.parametrize("beschriftung", ["Entwurf verwerfen und Bewerbung absenden", "Fertig"])
def test_nachlauf_klick_beim_fuellen_ist_zweifel(u, beschriftung):
    """Ein Nachlauf-Klick beim Fuellen (NIE+ECHT oder unbekannter Knopf) zaehlt wie ein
    Absende-Klick beim Fuellen: Zweifel, die Autosave-Anfrage danach setzt die Marke (R28, R72,
    R74a)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u, beschriftung)
    entwurf = []

    def autosave(ms):
        if ms == 5000 and not entwurf:
            u.uhr.t += 2.0
            entwurf.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1"))
            u.kontext.antworten(entwurf[0], 200, "application/json", b'{"ok": true}')

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen
    w.schritt()

    assert entwurf and u.arten() == ["vorbereitet", "im_fenster"]
    _beenden_ist_unklar(u, w)


ARBEITNOW_URL = "https://www.arbeitnow.com/jobs/companies/beispiel/entwickler-42"
ARBEITNOW_SENDEN = "https://www.arbeitnow.com/api/entwickler-42/send_application"


def test_arbeitnow_endpunkt_ohne_klick_setzt_die_marke(u):
    """arbeitnow: Felix sendet ueber ein Element, das kein Knopf ist (<a> oder <div> mit Skript,
    die offene V7-Restluecke); kein Klick ist scharf, keiner startet den Nachlauf. Der POST an den
    bekannten Endpunkt `send_application` setzt die Marke: nie `abgeschickt`, das Ende ist
    `absenden_unklar` (R72)."""
    w = _im_fenster(u, formular_url=ARBEITNOW_URL)
    k = u.kontext
    k.binding("__bewerbung_eingabe")  # pointerdown; der Klick selbst meldet nichts
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", ARBEITNOW_SENDEN, post_data=b"x=1")
    assert anfrage.route_ergebnis == "continue"
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_arbeitnow_endpunkt_mit_scharfem_klick_wie_bisher(u):
    """Mit scharfem Klick bleibt alles wie bisher: Gruppe, reiner Erfolg, `abgeschickt` (R42)."""
    w = _im_fenster(u, formular_url=ARBEITNOW_URL)
    k = u.kontext
    k.klick("Bewerbung absenden")
    anfrage = k.anfrage("POST", ARBEITNOW_SENDEN, post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 200)


def test_arbeitnow_endpunkt_im_selben_paket_vor_dem_klick_wie_bisher(u):
    """Der POST an den Endpunkt kommt im selben Paket kurz vor dem Klick-Binding: Er wird wie
    bisher nachgezogen (R26.3) und entscheidet als reiner Erfolg `abgeschickt` (R42, R72)."""
    w = _im_fenster(u, formular_url=ARBEITNOW_URL)
    k = u.kontext
    anfrage = k.anfrage("POST", ARBEITNOW_SENDEN, post_data=b"x=1")
    k.klick("Bewerbung absenden")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_arbeitnow_andere_anfrage_ohne_klick_setzt_keine_marke(u):
    """Nur der Endpunkt zaehlt: Ein Upload an arbeitnow ohne Klick setzt keine Marke (R72)."""
    w = _im_fenster(u, formular_url=ARBEITNOW_URL)
    k = u.kontext
    anfrage = k.anfrage("POST", "https://www.arbeitnow.com/api/entwickler-42/upload", post_data=b"pdf")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    _normales_ende(u, w)


def test_endpunkt_pfad_bei_anderen_portalen_setzt_keine_marke(u):
    """Fuer andere Portale gibt es den Endpunkt-Weg nicht (V7 im Plan, T13): ohne Klick keine
    Marke, auch wenn der Pfad wie bei arbeitnow aussieht (R72)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = k.anfrage("POST", f"https://{HOST}/api/entwickler-42/send_application", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    _normales_ende(u, w)


def test_neuer_klick_beendet_den_nachlauf_und_schaerft(u):
    """Nach dem Adresswechsel klickt Felix noch einmal Absenden: Der Klick schaerft wie immer,
    die Anfrage gehoert zu seiner Gruppe und wird bewertet (R70)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(neues_dokument=False)
    u.uhr.t += 5.0
    k.klick("Bewerbung absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_adresswechsel_im_unterrahmen_entschaerft_nicht(u):
    """Nur der Hauptrahmen entschaerft: Ein iframe (Captcha, Werbung) wechselt seine Adresse, die
    Absende-Anfrage danach zaehlt (R68)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    seite.navigiert(hauptrahmen=False, neues_dokument=False)
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_eingabe_aus_unterrahmen_macht_den_scharfen_klick_zum_nachlauf(u):
    """Felix klickt Absenden, das Portal zeigt ein Captcha im iframe; Felix loest es (Eingabe im
    Unterrahmen), dann sendet das Portal selbst. Ob die Anfrage danach das Absenden ist oder ein
    Upload im iframe, ist nicht zu unterscheiden: Die Eingabe wandelt den Klick ohne zugeordnete
    Anfrage in einen Nachlauf, die Anfrage setzt die Marke, nie `abgeschickt` (R76a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 5.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_upload_im_unterrahmen_nach_aufgehaltenem_klick_ist_nie_abgeschickt(u):
    """Ablauf aus dem Review: Felix klickt Absenden, die Pruefung im Browser haelt den Klick auf
    (keine Anfrage). Er waehlt in einem Upload-Widget im iframe eine Datei, das Widget laedt sie
    per POST 201 an den Formular-Host. Das ist kein Absenden: Marke, nie `abgeschickt` (R76a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 3.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)  # Dateiauswahl im Widget
    u.uhr.t += 2.0
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(upload, 201, "application/json", b'{"id": 7}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_langes_captcha_im_unterrahmen_haelt_den_nachlauf(u):
    """Das Captcha dauert laenger als SCHARF_S: Der Nachlauf zaehlt ab der Eingabe im iframe, und
    jede weitere Eingabe dort haelt ihn offen. Das Portal sendet erst danach: Marke (R76a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 55.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)  # Captcha erscheint, Felix beginnt
    u.uhr.t += 55.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)  # neues Bild, Felix klickt weiter
    u.uhr.t += 40.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def _captcha_nach_dem_klick(u: Umgebung, herkunft: str) -> None:
    """Felix klickt Absenden, die Pruefung haelt den Klick auf (keine Anfrage); ein Captcha
    erscheint im iframe oder in einem Popup des Portals, Felix gibt dort etwas ein (R76a, R77b)."""
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 3.0
    if herkunft == "fremd":
        k.new_page()
    k.binding("__bewerbung_eingabe", unterrahmen=herkunft == "unterrahmen")


@pytest.mark.parametrize("herkunft", ["unterrahmen", "fremd"])
def test_captcha_nachlauf_laeuft_nicht_nach_scharf_s_ab(u, herkunft):
    """Das Captcha dauert: Zwischen Felix' Eingabe im iframe (oder Popup) und dem Absende-POST des
    Portals liegen mehr als SCHARF_S. Der so entstandene Nachlauf laeuft nicht ab: Marke, Ende
    `absenden_unklar`, nie `bereit` (R77c)."""
    w = _im_fenster(u)
    k = u.kontext
    _captcha_nach_dem_klick(u, herkunft)
    u.uhr.t += SCHARF_S + 30
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_captcha_pause_zwischen_zwei_eingaben_laenger_als_scharf_s_haelt_den_nachlauf(u):
    """Ablauf aus dem Nachreview: Klick, Captcha-Eingabe im iframe, dann laenger als SCHARF_S
    nichts, dann wieder eine Eingabe im iframe, und das Portal sendet. Marke (R77c)."""
    w = _im_fenster(u)
    k = u.kontext
    _captcha_nach_dem_klick(u, "unterrahmen")
    u.uhr.t += SCHARF_S + 5.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    _beenden_ist_unklar(u, w)


def test_captcha_nachlauf_ueberdauert_den_bestaetigen_klick_im_iframe(u):
    """Felix bestaetigt im iframe ("Bestätigen" startet als unbekannter Knopf einen Nachlauf), das
    Captcha stellt eine neue Aufgabe, er braucht laenger als SCHARF_S. Der Klick im iframe gehoert
    zum selben Captcha: Der Nachlauf bleibt ohne Ablauf, der spaete POST setzt die Marke (R77c)."""
    w = _im_fenster(u)
    k = u.kontext
    _captcha_nach_dem_klick(u, "unterrahmen")
    u.uhr.t += 10.0
    k.klick("Bestätigen", unterrahmen=True)
    u.uhr.t += SCHARF_S + 30
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    _beenden_ist_unklar(u, w)


def test_captcha_nachlauf_ueberdauert_ein_neues_dokument_ohne_felix(u):
    """Nach dem Captcha laedt das Portal selbst die Seite neu (neues Dokument im Hauptrahmen, ohne
    Felix' Eingabe) und sendet erst spaeter. Ein neues Dokument beendet keinen Nachlauf (wie
    bisher): Marke, nie `bereit` (R77c)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    _captcha_nach_dem_klick(u, "unterrahmen")
    u.uhr.t += 5.0
    seite.navigiert()
    u.uhr.t += SCHARF_S + 30
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    _beenden_ist_unklar(u, w)


def test_captcha_nachlauf_endet_mit_felix_eingabe_im_hauptrahmen(u):
    """Gegentest zu R77c: Nach dem Captcha bearbeitet Felix wieder das Formular (Eingabe im
    Hauptrahmen). Der Nachlauf ist beendet; ein POST ohne neuen Klick bleibt Kandidat."""
    w = _im_fenster(u)
    k = u.kontext
    _captcha_nach_dem_klick(u, "unterrahmen")
    u.uhr.t += SCHARF_S + 30
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    _normales_ende(u, w)


def test_captcha_nachlauf_endet_mit_einem_neuen_scharfen_klick(u):
    """Gegentest zu R77c: Nach dem Captcha klickt Felix noch einmal Absenden. Der Klick schaerft
    wie immer, seine Anfrage wird bewertet: `abgeschickt`."""
    w = _im_fenster(u)
    k = u.kontext
    _captcha_nach_dem_klick(u, "unterrahmen")
    u.uhr.t += SCHARF_S + 30
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


@pytest.mark.parametrize("klick", ["unbekannt", "nie_echt", "unecht", "unterrahmen"])
def test_andere_nachlaeufe_enden_weiter_nach_scharf_s(u, klick):
    """Gegenprobe zu R77c: Nur der Nachlauf aus einer Eingabe im iframe oder Popup laeuft nicht ab.
    Unbekannter Knopf, NIE mit ECHT, Skript-Klick und Klick im iframe behalten SCHARF_S (R70, R72,
    R76b, R76d)."""
    w = _im_fenster(u)
    k = u.kontext
    if klick == "unbekannt":
        k.klick("Fertig")
    elif klick == "nie_echt":
        k.klick("Entwurf verwerfen und Bewerbung absenden", formular_submit=True)
    elif klick == "unecht":
        k.skript_klick("Bewerbung absenden")
    else:
        k.klick("Bewerbung absenden", unterrahmen=True)
    u.uhr.t += SCHARF_S + 30
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is False


def test_eingabe_im_hauptrahmen_entschaerft_den_klick_weiter(u):
    """Gegenstueck: Eine Eingabe im Hauptrahmen nach _NACHZUEGLER_S entschaerft den Klick wie
    bisher, der POST danach ist kein Absenden (R24)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 5.0
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert "abgeschickt" not in u.arten()


def test_eingabe_aus_unterrahmen_beendet_den_nachlauf_nicht(u):
    """Nach einem unbekannten Knopf loest Felix ein Captcha im iframe: Der Nachlauf laeuft weiter,
    der POST danach setzt die Marke (R74b e)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Fertig")
    u.uhr.t += 5.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_eingabe_aus_unterrahmen_schliesst_die_gruppe_nicht(u):
    """Nach dem Fehlschlag bewegt Felix etwas in einem iframe; die Anfrage danach gehoert noch zur
    Gruppe (keine Eingabe im Formular): gemischt, die Marke bleibt (R58, R74b e)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "application/json", b'{"errors": ["Captcha fehlt"]}')
    u.uhr.t += 0.5
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += 0.5
    danach = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=2")
    k.antworten(danach, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_eingabe_aus_unterrahmen_beendet_den_zweifel_nicht(u):
    """Den Zweifel aus der Fuellzeit beendet nur Felix' Eingabe im Formular, nicht eine im iframe:
    Der POST danach setzt die Marke (R28, R74b e)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)
    w.schritt()  # oeffnen
    k = u.kontext
    u.uhr.t += 5
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    anfrage = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    w.schritt()

    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


@pytest.mark.parametrize("beschriftung", ["Bewerbung absenden", "Fertig"])
def test_klick_aus_unterrahmen_schaerft_nie_und_startet_den_nachlauf(u, beschriftung):
    """Nur das Bewerbungsformular im Hauptrahmen schaerft: Ein Klick in einem iframe (Zahlung,
    Anmeldung, Captcha "Verify") schaerft nie. Er kann aber das Absenden ausloesen (das Portal
    sendet nach dem Captcha selbst): Er startet ab jetzt den Nachlauf, der POST danach setzt die
    Marke, nie `abgeschickt` (R76d). Das Init-Skript laeuft auch in Unterrahmen, darum prueft der
    Worker die Quelle des Bindings."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick(beschriftung, unterrahmen=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_captcha_klick_im_unterrahmen_nach_scharf_s_setzt_die_marke(u):
    """Felix klickt Absenden, die Pruefung haelt den Klick auf (keine Anfrage). Erst nach mehr als
    SCHARF_S bestaetigt er ein Captcha im iframe, das Portal sendet selbst: Der Klick im
    Unterrahmen startet den Nachlauf ab jetzt, der POST setzt die Marke (R76d)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += SCHARF_S + 5.0
    k.klick("Bestätigen", unterrahmen=True)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_klick_aus_unterrahmen_nach_fehlschlag_ohne_ergebnis_endet_unklar(u):
    """Nach `fehlgeschlagen` klickt Felix in einem iframe (Captcha "Verify"), keine Anfrage folgt.
    Der Klick zaehlt wie ein Absende-Klick fuer `nachgeklickt`: Ende `absenden_unklar`, nicht der
    alte Fehler (R48, R76d)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "text/html", b"<p>Captcha fehlt</p>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    u.uhr.t += 5
    k.klick("Bestätigen", unterrahmen=True)
    u.uhr.t += 1
    _beenden_ist_unklar(u, w)


def _fehlschlag_422(u: Umgebung, w: Worker) -> None:
    """Felix schickt ab, das Portal antwortet 422; die Gruppe ruht und ist bewertet."""
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 422, "application/json", b'{"errors": ["Captcha fehlt"]}')
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"


def test_nach_fehlschlag_setzt_anfrage_an_den_formular_host_ohne_klick_die_marke(u):
    """Nach dem 422 loest Felix ein Captcha im iframe (nur Eingabe im Unterrahmen), das Portal
    sendet selbst ohne Klick: Nach einem Fehlschlag setzt jede Nicht-GET-Anfrage an den
    Formular-Host ohne scharfe Gruppe die Marke, das Ende ist `absenden_unklar` (R76d)."""
    w = _im_fenster(u)
    k = u.kontext
    _fehlschlag_422(u, w)
    u.uhr.t += 5
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += SCHARF_S + 1
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=2")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_nach_fehlschlag_setzt_ein_beacon_keine_marke(u):
    """Beacons (Telemetrie) nach dem Fehlschlag sind nie ein Absenden (R58, R76d): Ende mit dem
    alten Fehler."""
    w = _im_fenster(u)
    k = u.kontext
    _fehlschlag_422(u, w)
    u.uhr.t += 5
    k.anfrage("POST", f"https://{HOST}/telemetrie", post_data=b"x", resource_type="ping")
    u.uhr.t += 1
    _normales_ende(u, w)


def test_nach_fehlschlag_bleibt_erneutes_reines_absenden_abgeschickt(u):
    """Nach dem 422 korrigiert Felix, ein Autosave geht an den Formular-Host (Marke), dann schickt
    er neu ab und bekommt 200: Eine reine Erfolgsgruppe bleibt `abgeschickt` (R58, R76d)."""
    w = _im_fenster(u)
    k = u.kontext
    _fehlschlag_422(u, w)
    u.uhr.t += 5
    k.binding("__bewerbung_eingabe")
    autosave = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=2")
    k.antworten(autosave, 200, "application/json", b'{"ok": true}')
    u.uhr.t += 5
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 200)


def test_nach_fehlschlag_zaehlt_die_marke_ab_der_ruhe_vor_dem_takt(u):
    """Ablauf aus dem Nachreview: 422, Felix loest das Captcha im iframe, die Ruhe ist erreicht,
    aber noch kein Takt hat die Gruppe bewertet. Das Portal sendet selbst neu (POST 201): Die
    Anfrage schliesst die ruhende Gruppe mit sichtbarem Fehlschlag, ab da gilt die Regel nach
    einem Fehlschlag. Marke, nie `bereit` (R77a)."""
    w = _im_fenster(u)
    k = u.kontext
    erste = _felix_schickt_ab(u)
    k.antworten(erste, 422, "application/json", b'{"errors": ["Captcha fehlt"]}')
    u.uhr.t += 1.0
    k.binding("__bewerbung_eingabe", unterrahmen=True)  # Captcha
    u.uhr.t += SAMMEL_S  # Ruhe erreicht, der Takt kommt erst danach
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=2")
    k.antworten(zweite, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()  # bewertet erst jetzt die 422-Gruppe

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_nach_fehlschlag_zaehlt_die_marke_ab_felix_eingabe_im_selben_takt(u):
    """Ablauf aus dem Nachreview: 422, Felix klickt ins Formular (die Eingabe im Hauptrahmen
    schliesst die Gruppe mit sichtbarem Fehlschlag), das Portal sendet im selben Takt neu, ohne
    Absende-Klick. Marke, nie `bereit` (R77a)."""
    w = _im_fenster(u)
    k = u.kontext
    erste = _felix_schickt_ab(u)
    k.antworten(erste, 422, "application/json", b'{"errors": ["Captcha fehlt"]}')
    u.uhr.t += 0.5
    k.binding("__bewerbung_eingabe")
    u.uhr.t += 0.3
    zweite = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=2")
    k.antworten(zweite, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_nach_erfolg_im_selben_takt_setzt_eine_anfrage_keine_marke(u, caplog):
    """Gegenprobe zu R77a: Die geschlossene Gruppe hatte Erfolg (201), kein sichtbarer Fehlschlag.
    Ein Autosave danach gehoert nicht zur Regel nach einem Fehlschlag: keine Marke, `abgeschickt`
    (R58)."""
    caplog.set_level(logging.WARNING)
    w = _im_fenster(u)
    k = u.kontext
    erste = _felix_schickt_ab(u)
    k.antworten(erste, 201, "application/json", b'{"ok": true}')
    u.uhr.t += SAMMEL_S + 0.5
    autosave = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=2")
    k.antworten(autosave, 200, "application/json", b'{"ok": true}')
    assert "Fehlschlag ohne scharfen Klick" not in caplog.text
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_klick_aus_unterrahmen_beim_fuellen_ist_zweifel(u):
    """Vor der Uebergabe bleibt jeder Absende-Klick Zweifel, auch aus einem iframe: Er kann nur
    `unklar` bewirken, nie `abgeschickt` (R28, Leitregel)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u, unterrahmen=True)
    entwurf = []

    def autosave(ms):
        if ms == 5000 and not entwurf:
            entwurf.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1"))

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen

    assert entwurf and u.arten() == ["vorbereitet", "im_fenster"]
    _beenden_ist_unklar(u, w)


@pytest.mark.parametrize(
    "quelle",
    [None, {}, {"page": None, "frame": None}, "kaputt"],
    ids=["ohne_quelle", "leer", "ohne_seite_und_rahmen", "rahmen_wirft"],
)
def test_klick_ohne_lesbare_quelle_schaerft_nie_und_startet_den_nachlauf(u, quelle):
    """Laesst sich die Quelle eines Bindings nicht lesen (fehlt, Ausnahme), gilt sie wie ein
    Unterrahmen: Ein Absende-Klick daraus schaerft nie und startet den Nachlauf (R76e)."""
    w = _im_fenster(u)
    k = u.kontext
    if quelle == "kaputt":
        quelle = {"context": k, "page": k.offene_seiten()[-1], "frame": KaputterRahmen()}
    k.binding("__bewerbung_absenden", quelle=quelle)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_eingabe_ohne_lesbare_quelle_wandelt_den_klick_in_einen_nachlauf(u):
    """Eine Eingabe ohne lesbare Quelle zaehlt wie eine aus einem Unterrahmen (R76e, R76a)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 5.0
    k.binding("__bewerbung_eingabe", quelle=None)
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_absenden_im_popup_nach_der_uebergabe_endet_nie_bereit(u):
    """Das Portal oeffnet den letzten Schritt in einem neuen Fenster (target=_blank, eine andere
    Seite als die der Sitzung). Felix klickt dort Absenden, POST 201 an den Formular-Host. Eine
    fremde Seite zaehlt wie ein Unterrahmen: Der Klick schaerft nie, startet aber den Nachlauf;
    die Anfrage setzt die Marke, Ende `absenden_unklar`, nie `bereit` (R77b, statt R76e)."""
    w = _im_fenster(u)
    k = u.kontext
    k.new_page()
    k.klick("Bewerbung absenden")  # kommt aus der zuletzt geoeffneten, also der anderen Seite
    u.uhr.t += 0.5
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_upload_im_popup_nach_aufgehaltenem_klick_ist_nie_abgeschickt(u):
    """Ablauf aus dem Nachreview: Felix klickt Absenden im Hauptrahmen, die Pruefung haelt den
    Klick auf (keine Anfrage). Er waehlt in einem Upload-Fenster des Portals (eigene Seite) eine
    Datei, das Fenster laedt sie per POST 201 an den Formular-Host. Die Eingabe dort wandelt den
    scharfen Klick in einen Nachlauf wie eine im iframe: Marke, nie `abgeschickt` (R77b, R76a;
    vorher hielt R76e hier ein falsches `abgeschickt` fest)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Bewerbung absenden")
    u.uhr.t += 5.0
    k.new_page()
    k.binding("__bewerbung_eingabe")  # aus der anderen Seite
    u.uhr.t += 2.0
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(upload, 201, "application/json", b'{"id": 7}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_klick_aus_einer_anderen_seite_beim_fuellen_ist_zweifel(u):
    """Vor der Uebergabe weckt ein Klick in einer anderen Seite Zweifel wie einer im iframe: Der
    Autosave danach setzt die Marke, Ende `absenden_unklar` (R77b, R28; statt R76e)."""
    w = _zum_oeffnen(u)
    entwurf = []

    def andere_seite_und_autosave():
        if not entwurf:
            k = u.kontext
            andere = k.new_page()
            k.klick("Bewerbung absenden")  # aus der anderen Seite
            andere.geschlossen = True
            entwurf.append(k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1"))

    u.welt.beim_felder_lesen = andere_seite_und_autosave
    w.schritt()  # oeffnen

    assert entwurf and u.arten() == ["vorbereitet", "im_fenster"]
    _beenden_ist_unklar(u, w)


def test_klick_im_popup_nach_fehlschlag_ohne_ergebnis_endet_unklar(u):
    """Nach `fehlgeschlagen` klickt Felix in einem Popup des Portals, keine Anfrage folgt. Der
    Klick zaehlt wie einer im iframe fuer `nachgeklickt`: Ende `absenden_unklar`, nicht der alte
    Fehler (R48, R77b)."""
    w = _im_fenster(u)
    k = u.kontext
    _fehlschlag_422(u, w)
    u.uhr.t += 5
    k.new_page()
    k.klick("Bestätigen")
    u.uhr.t += 1
    _beenden_ist_unklar(u, w)


def test_eingabe_im_popup_haelt_die_sitzung_offen(u):
    """Felix arbeitet laenger in einem Popup des Portals (Upload, Anmeldung): Seine Eingaben dort
    frischen die Ruhe auf wie Eingaben im iframe, die Sitzung endet nicht `ruhe` (R77b)."""
    w = _im_fenster(u)
    k = u.kontext
    k.new_page()
    u.uhr.t += 800
    k.binding("__bewerbung_eingabe")  # aus dem Popup
    u.uhr.t += 800
    w.schritt()
    assert u.arten()[-1] == "im_fenster"

    u.uhr.t += SITZUNG_RUHE_S + 1 - 800  # 901 s seit der letzten Eingabe
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "ruhe")


@pytest.mark.parametrize(
    ("klick", "anlass"),
    [
        ({"beschriftung": "Bewerbung absenden"}, "Absende-Klick"),
        ({"beschriftung": "Fertig"}, "Nachlauf-Klick"),
        ({"beschriftung": "Bewerbung absenden", "unterrahmen": True}, "Unterrahmen-Klick"),
        ({"beschriftung": "Bewerbung absenden", "fremd": True}, "Fremdseiten-Klick"),
    ],
)
def test_zweifel_beim_fuellen_nennt_den_anlass_im_log(u, caplog, klick, anlass):
    """Das Log zum Klick vor der Uebergabe nennt den Anlass, nie die Beschriftung (R76e)."""
    caplog.set_level(logging.WARNING)
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u, **klick)
    w.schritt()  # oeffnen

    zweifel = [r.getMessage() for r in caplog.records if "vor der Uebergabe" in r.getMessage()]
    assert zweifel == [f"Worker: {anlass} in Lauf {LAUF_A} vor der Uebergabe"]
    assert klick["beschriftung"] not in caplog.text


def test_adresswechsel_bei_offener_gruppe_schliesst_sie_nicht(u):
    """Die Gruppe ist offen (die Anfrage laeuft noch), die App wechselt per Hash/pushState die
    Adresse. Das schliesst die Gruppe nicht und entschaerft nichts: Der Fehlschlag danach gehoert
    dazu, die Gruppe ist gemischt, nie `abgeschickt`, die Marke bleibt (R68, R58)."""
    w = _im_fenster(u)
    k = u.kontext
    seite = k.offene_seiten()[-1]
    k.klick("Bewerbung absenden")
    anlegen = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    seite.navigiert(neues_dokument=False)  # waehrend die Anfrage laeuft
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')
    seite.navigiert(neues_dokument=False)  # nach der Antwort
    abschluss = k.anfrage("POST", f"https://{HOST}/bewerbung/7/abschliessen", post_data=b"x=1")
    k.antworten(abschluss, 409, "application/json", b'{"errors": ["doppelt"]}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_409")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True


def test_waehrend_einer_dns_pruefung_schliesst_keine_gruppe(u):
    """Die Sperre loest einen neuen Namen auf, der Routen-Handler wartet (R46). Ein Takt in dieser
    Zeit sieht keine Ruhe, auch wenn die Uhr weiterlaeuft; die Anfrage, die waehrenddessen auflief,
    gehoert danach noch zur Gruppe (R62)."""
    w = _im_fenster(u)
    k = u.kontext
    anlegen = _felix_schickt_ab(u)
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')
    waehrenddessen = []

    def langsam(host):
        if host == "cdn.beispiel.net":
            u.uhr.t += 3 * SAMMEL_S
            w.schritt()
            waehrenddessen.append(u.arten()[-1])

    u.beim_aufloesen = langsam
    k.anfrage("GET", "https://cdn.beispiel.net/app.js")
    u.beim_aufloesen = None
    abschluss = k.anfrage("POST", f"https://{HOST}/bewerbung/7/abschliessen", post_data=b"x=1")
    k.antworten(abschluss, 422, "application/json", b'{"errors": ["x"]}')
    _ruhe(u)
    w.schritt()

    assert waehrenddessen == ["im_fenster"]
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_422")
    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True


def test_ruhe_zaehlt_erst_ab_dem_ende_der_dns_pruefung(u):
    """Waehrend die Sperre 4 s auf DNS wartet, laufen keine Ereignisse; was in der Zeit geschah,
    kommt danach an. Die Ruhe der Gruppe zaehlt darum erst ab dem Ende der Pruefung: Der
    abschliessende POST gehoert noch dazu (R62)."""
    w = _im_fenster(u)
    k = u.kontext
    anlegen = _felix_schickt_ab(u)
    k.antworten(anlegen, 201, "application/json", b'{"id": 7}')

    def langsam(host):
        if host == "cdn.beispiel.net":
            u.uhr.t += 2 * SAMMEL_S

    u.beim_aufloesen = langsam
    k.anfrage("GET", "https://cdn.beispiel.net/app.js")
    u.beim_aufloesen = None
    abschluss = k.anfrage("POST", f"https://{HOST}/bewerbung/7/abschliessen", post_data=b"x=1")
    k.antworten(abschluss, 422, "application/json", b'{"errors": ["x"]}')
    _ruhe(u)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("fehlgeschlagen", "http_422")
    assert "abgeschickt" not in u.arten()


def test_formular_host_bleibt_fuer_die_sitzung_aufgeloest(u):
    """Bei der Uebergabe haelt die Sperre die Aufloesung des Formular-Hosts fuer die ganze Sitzung
    fest: Eine Stunde spaeter scheitert Felix' Absenden nicht an einem DNS-Ausfall (R62). Neu
    aufgeloest wird trotzdem, nur der Fehlschlag faellt auf das Festgehaltene zurueck (R69)."""
    w = _im_fenster(u)
    k = u.kontext
    gefragt = []
    u.beim_aufloesen = gefragt.append
    u.dns[HOST] = []  # der Name loest sich nicht mehr auf
    u.uhr.t += 3600
    anfrage = _felix_schickt_ab(u)
    assert HOST in gefragt
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_formular_host_der_spaeter_intern_aufloest_wird_gesperrt(u):
    """Loest der festgehaltene Formular-Host nach Ablauf des Merkens intern auf (DNS-Rebinding),
    bricht die Sperre ab: kein `abgeschickt`, die Marke bleibt (R69, R58)."""
    w = _im_fenster(u)
    k = u.kontext
    u.dns[HOST] = ["10.0.0.1"]
    u.uhr.t += 3600
    k.binding("__bewerbung_eingabe")
    k.binding("__bewerbung_absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    assert anfrage.route_ergebnis == "abort"
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True


def test_navigation_ohne_anfrage_entschaerft_den_klick(u):
    """Fuehrt der Klick nur zu einer Navigation (etwa "Jetzt bewerben" auf die Formularseite),
    ist ein spaeterer Upload kein Absenden (R42)."""
    w = _im_fenster(u)
    k = u.kontext
    k.klick("Jetzt bewerben")
    k.offene_seiten()[-1].navigiert()
    u.uhr.t += 5
    upload = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(upload, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "im_fenster"
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)


def test_klick_ohne_ergebnis_nach_fehlschlag_endet_unklar(u):
    """Nach `fehlgeschlagen` klickt Felix noch einmal Absenden, eine Anfrage wird nicht erkannt
    (fremder Host, verpasst). Die Sitzung endet `absenden_unklar`, nicht mit dem alten Fehler,
    sonst fuehrt der Weg ueber `bereit` zu einer zweiten Bewerbung (R48)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    u.uhr.t += 5
    k.klick("Bewerbung absenden")
    u.uhr.t += 1
    _beenden_ist_unklar(u, w)


def test_nachlauf_klick_ohne_ergebnis_nach_fehlschlag_endet_unklar(u):
    """Nach `fehlgeschlagen` klickt Felix einen Knopf, der den Nachlauf startet ("Fertig"), und
    keine Anfrage folgt. Er zaehlt wie ein Absende-Klick: Die Sitzung endet `absenden_unklar`,
    nicht mit dem alten Fehler (R48, R74b f)."""
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    u.uhr.t += 5
    k.klick("Fertig")
    u.uhr.t += 1
    _beenden_ist_unklar(u, w)


def test_nachlauf_ohne_eingabe_beendet_den_zweifel_nicht(u):
    """Felix klickte beim Fuellen auf Absenden (Zweifel). Nach der Uebergabe sendet das Portal
    selbst per Skript (Submit ohne Felix' Geste: nur `__bewerbung_nachlauf("unecht")`, keine
    Eingabe). Das ist nicht Felix: Der Zweifel bleibt, auch nach dem Nachlauf setzt Nicht-GET an
    den Formular-Host die Marke (R28, R74b f, R76c)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)
    w.schritt()  # oeffnen
    assert _zustand(u)["absendung_offen"] is False
    k = u.kontext
    k.binding("__bewerbung_nachlauf", "unecht")
    u.uhr.t += SCHARF_S + 1
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_skript_klick_nach_der_uebergabe_startet_den_nachlauf(u):
    """Felix klickt auf ein `<div>` "Absenden", das Portal klickt per Skript den versteckten
    `<button type=button>Bewerbung absenden</button>` (kein echtes Ereignis). Das schaerft nie,
    startet aber den Nachlauf: Der POST setzt die Marke, nie `bereit` (R76b)."""
    w = _im_fenster(u)
    k = u.kontext
    k.binding("__bewerbung_eingabe")  # pointerdown auf das <div>
    k.skript_klick("Bewerbung absenden")
    u.uhr.t += 1.0
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert "abgeschickt" not in u.arten()
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_skript_klick_beim_fuellen_ist_kein_zweifel(u):
    """Ein Skript-Klick des Portals waehrend der Bot fuellt ist nicht Felix: kein Zweifel, der
    Autosave danach setzt keine Marke (R76b)."""
    w = _zum_oeffnen(u)
    entwurf = []

    def skript_und_autosave():
        if not entwurf:
            u.kontext.skript_klick("Bewerbung absenden")
            entwurf.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1"))

    u.welt.beim_felder_lesen = skript_und_autosave
    w.schritt()  # oeffnen

    assert entwurf and u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    _normales_ende(u, w)


def test_skript_klick_nach_fehlschlag_ohne_ergebnis_endet_unklar(u):
    """Nach `fehlgeschlagen` klickt das Portal per Skript einen Absende-Knopf, keine Anfrage folgt:
    Er zaehlt wie ein Nachlauf-Klick fuer `nachgeklickt`, Ende `absenden_unklar` (R48, R76b)."""
    w = _im_fenster(u)
    k = u.kontext
    _fehlschlag_422(u, w)
    u.uhr.t += 5
    k.skript_klick("Bewerbung absenden")
    u.uhr.t += 1
    _beenden_ist_unklar(u, w)


def test_klick_mit_neuem_fehlschlag_endet_mit_dem_fehler(u):
    """Endet auch der zweite Klick erkannt mit einem Fehler, ist nichts offen: Der Fehler steht
    im Sitzungsende (R1, R48)."""
    w = _im_fenster(u)
    k = u.kontext
    for status in (422, 500):
        anfrage = _felix_schickt_ab(u)
        k.antworten(anfrage, status, "text/html", b"<p>Fehler</p>")
        _ruhe(u)
        w.schritt()
        assert u.arten()[-1] == "fehlgeschlagen"
        u.uhr.t += 5
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "http_500")


def test_anfrage_kurz_vor_der_uebergabe_mit_klick_danach_setzt_die_marke(u):
    """Die Anfrage kam noch in der Fuellzeit, das Klick-Binding (als Task) erst nach der
    Uebergabe, binnen _NACHZUEGLER_S: Vielleicht war es Felix' Absenden. Nicht zugeordnet und nie
    bewertet, aber die Marke steht; das Sitzungsende ist unklar (R48, T8 M1)."""
    w = _zum_oeffnen(u)
    gesendet = []

    def sendet(ms):
        if ms == 5000 and not gesendet:
            gesendet.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1"))

    u.welt.beim_warten = sendet
    w.schritt()  # oeffnen
    assert gesendet and u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    u.kontext.binding("__bewerbung_absenden")  # gleich nach der Uebergabe
    u.kontext.antworten(gesendet[0], 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_anfrage_kurz_vor_der_uebergabe_mit_nachlauf_klick_danach_setzt_die_marke(u):
    """Wie beim Absende-Klick (R48): Die Anfrage kam noch in der Fuellzeit, das Nachlauf-Binding
    (etwa ein unbekannter Knopf) erst nach der Uebergabe, binnen _NACHZUEGLER_S. Vielleicht war
    es Felix' Absenden: Marke, das Ende ist unklar (R74b b)."""
    w = _zum_oeffnen(u)
    gesendet = []

    def sendet(ms):
        if ms == 5000 and not gesendet:
            gesendet.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1"))

    u.welt.beim_warten = sendet
    w.schritt()  # oeffnen
    assert gesendet and u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    u.kontext.binding("__bewerbung_nachlauf")  # gleich nach der Uebergabe
    u.kontext.antworten(gesendet[0], 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_alte_anfrage_vor_der_uebergabe_mit_nachlauf_klick_setzt_keine_marke(u):
    """Liegt die Anfrage aus der Fuellzeit laenger als _NACHZUEGLER_S vor dem Nachlauf-Klick,
    zaehlt sie nicht: keine Marke, normales Ende (R48, R74b b)."""
    w = _zum_oeffnen(u)

    def autosave(ms):
        if ms == 5000:
            u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen
    u.uhr.t += 1
    u.kontext.binding("__bewerbung_nachlauf")
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert _zustand(u)["absendung_offen"] is False


def test_alte_anfrage_vor_der_uebergabe_setzt_keine_marke(u):
    """Liegt die Anfrage aus der Fuellzeit laenger als _NACHZUEGLER_S vor dem Klick, zaehlt sie
    nicht: keine Marke, der Klick schaerft wie sonst (R48)."""
    w = _zum_oeffnen(u)

    def autosave(ms):
        if ms == 5000:
            u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen
    u.uhr.t += 1
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_beantwortete_anfrage_kurz_vor_dem_klick_wird_nicht_nachgezogen(u):
    """Ein Autosave ist 30 ms vor dem Klick schon beantwortet: Er lag nicht im selben Paket wie
    der Klick. Bewertet wird die echte Absende-Anfrage danach (R26.3)."""
    w = _im_fenster(u)
    k = u.kontext
    entwurf = k.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")
    k.antworten(entwurf, 200, "application/json", b'{"ok": true}')
    u.uhr.t += 0.03
    k.binding("__bewerbung_absenden")
    anfrage = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_absenden_waehrend_des_fuellens_macht_den_lauf_unklar(u):
    """Vor der Uebergabe schaerft kein Klick: Die Anfragen des Bots (Upload, Autosave) sind vom
    Absenden nicht zu unterscheiden. Der Klick weckt nur Zweifel; die naechste Nicht-GET-Anfrage
    an den Formular-Host setzt die Marke. Nichts wird als `abgeschickt` bewertet, das
    Sitzungsende lautet `absenden_unklar` (R28)."""
    w = _zum_oeffnen(u)
    geschickt = []

    def felix_schickt_ab(ms):
        if ms == 5000 and not geschickt:
            geschickt.append(_felix_schickt_ab(u))
            u.kontext.antworten(geschickt[0], 201, "application/json", b'{"ok": true}')

    u.welt.beim_warten = felix_schickt_ab
    w.schritt()  # oeffnen
    assert geschickt and u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is True

    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]  # nichts bewertet
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    _beenden_ist_unklar(u, w)


@pytest.mark.parametrize("eingabe", ["vor", "nach"])
def test_upload_des_bots_nach_blockiertem_klick_ist_kein_absenden(u, eingabe):
    """Felix' Klick beim Fuellen bleibt ohne Anfrage. Danach setzt der Bot den Lebenslauf, die
    Seite laedt ihn per POST hoch; das change-Ereignis meldet Eingabe vor oder nach der Anfrage.
    Das ist kein `abgeschickt` (Reviewer-Repro 1, R28)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)
    u.welt.upload_post = True
    u.welt.datei_eingabe = eingabe

    w.schritt()  # oeffnen

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert u.welt.uploads and all(a.route_ergebnis == "continue" for a in u.welt.uploads)
    for upload in u.welt.uploads:
        u.kontext.antworten(upload, 200, "application/json", b'{"ok": true}')
    w.schritt()
    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    assert _zustand(u)["absendung_offen"] is True
    _beenden_ist_unklar(u, w)


def test_autosave_nach_blockiertem_klick_ist_kein_absenden(u):
    """Felix' Klick beim Fuellen bleibt ohne Anfrage; in den 5 s danach speichert die Seite die
    vom Bot gefuellten Felder per POST (Autosave). Das ist kein `abgeschickt` (Repro 2, R28)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)
    entwurf = []

    def autosave(ms):
        if ms == 5000 and not entwurf:
            u.uhr.t += 2.0
            entwurf.append(u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1"))
            u.kontext.antworten(entwurf[0], 200, "application/json", b'{"ok": true}')

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen
    w.schritt()
    w.schritt()

    assert entwurf and u.arten() == ["vorbereitet", "im_fenster"]
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    _beenden_ist_unklar(u, w)


def test_klick_beim_fuellen_ohne_anfrage_setzt_nichts(u):
    """Folgt dem Klick beim Fuellen keine Nicht-GET-Anfrage, bleibt die Marke aus und die
    Uebergabe laeuft normal; ab dann schaerft ein Klick wie bisher (R28)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)

    w.schritt()  # oeffnen

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    u.uhr.t += 5
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


@pytest.mark.parametrize("felix_zuerst", [False, True])
def test_zweifel_endet_erst_mit_felix_eingabe_nach_der_uebergabe(u, felix_zuerst):
    """Fiel der Klick in den letzten Playwright-Aufruf vor der Uebergabe, kann sein
    Anfrage-Ereignis erst danach ankommen. Bis Felix nach der Uebergabe selbst etwas tut, setzt
    eine Nicht-GET-Anfrage an den Formular-Host darum noch die Marke; danach nicht mehr (R28)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)
    w.schritt()  # oeffnen
    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    k = u.kontext
    if felix_zuerst:
        u.uhr.t += 5
        k.datei_gewaehlt()  # Felix waehlt eine Datei, die Seite laedt sie hoch
    anfrage = k.anfrage("POST", f"https://{HOST}/upload", post_data=b"pdf")
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    w.schritt()

    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is not felix_zuerst
    if not felix_zuerst:
        _beenden_ist_unklar(u, w)
        return
    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")


def test_marke_aus_dem_fuellen_bleibt_nach_fehlgeschlagenem_absenden(u):
    """Ein spaeteres gescheitertes Absenden loescht die Marke aus dem Fuellen nicht: Nach einem
    Absturz wird der Lauf nicht neu gefuellt (R28: nie neu fuellen)."""
    w = _zum_oeffnen(u)
    _klickt_beim_fuellen(u)

    def autosave(ms):
        if ms == 5000:
            u.kontext.anfrage("POST", f"https://{HOST}/bewerbung/entwurf", post_data=b"x=1")

    u.welt.beim_warten = autosave
    w.schritt()  # oeffnen
    u.uhr.t += 5
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    assert _zustand(u)["absendung_offen"] is True
    u.kontext.emit("close", u.kontext)
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []


def _fuellen_bricht(u: Umgebung, felix_schickt_vorher_ab: bool) -> list:
    """Beim Fuellen im Fenster bricht das Lesen der Felder ab (etwa "Execution context was
    destroyed", weil die Seite navigiert). Auf Wunsch hat Felix kurz davor abgeschickt."""
    geschickt: list = []

    def bricht():
        if felix_schickt_vorher_ab and not geschickt:
            geschickt.append(_felix_schickt_ab(u))
        raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

    u.welt.beim_felder_lesen = bricht
    return geschickt


def test_fuellfehler_nach_felix_absenden_uebergibt_trotzdem(u):
    """Hat Felix beim Fuellen abgeschickt (Marke gesetzt), lehnt der Worker nach einem
    Fuellfehler nicht ab und schliesst die Seite nicht: Felix sieht, was passiert ist (R27b).
    Bewertet wird das Absenden aus dem Fuellen nie; das Sitzungsende ist unklar (R28)."""
    w = _zum_oeffnen(u)
    geschickt = _fuellen_bricht(u, felix_schickt_vorher_ab=True)
    u.welt.aufrufe.clear()

    w.schritt()  # oeffnen

    assert geschickt
    assert u.arten() == ["vorbereitet", "im_fenster"]
    assert ("balken", BALKEN_FELIX) in u.welt.aufrufe
    assert len(u.kontext.offene_seiten()) == 1
    assert w.sperre.offen is True
    u.kontext.antworten(geschickt[0], 201, "application/json", b'{"ok": true}')
    w.schritt()
    assert u.arten() == ["vorbereitet", "im_fenster"]
    _beenden_ist_unklar(u, w)


def test_fuellfehler_ohne_absenden_lehnt_ab(u):
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    u.befehl(LAUF_A, 1, "oeffnen")
    _fuellen_bricht(u, felix_schickt_vorher_ab=False)

    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "oeffnen_fehlgeschlagen")
    assert w.sperre.offen is False
    assert u.kontext.offene_seiten() == []


def test_not_aus_bewertet_ergebnisse_bei_geschlossener_sperre_ohne_warten(u):
    w = _im_fenster(u)
    k = u.kontext
    anfrage = _felix_schickt_ab(u)
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    offen_beim_bewerten = []
    inhalt = anfrage.antwort.body
    anfrage.antwort.body = lambda: (offen_beim_bewerten.append(w.sperre.offen), inhalt())[1]
    u.welt.aufrufe.clear()
    not_aus_spiegeln(u.auftraege, True)

    w.schritt()

    assert u.arten()[-1] == "abgeschickt"  # das Ergebnis geht nicht verloren
    assert offen_beim_bewerten == [False]  # erst zu, dann bewerten (R26.2)
    assert ("warten", 2000) not in u.welt.aufrufe
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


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
    assert w.sperre.offen is True  # gesperrt wird erst im Schritt (R23)
    _ruhe(u)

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
    _ruhe(u)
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
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_sitzungsende_mit_offenem_absenden_ist_unklar(u):
    """Endet die Sitzung, waehrend Felix' Absende-Anfrage noch keine Antwort hat, steht die Marke:
    `absenden_unklar`, nicht der Grund des Endes (R28)."""
    w = _im_fenster(u)
    _felix_schickt_ab(u)  # noch keine Antwort
    _beenden_ist_unklar(u, w)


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


def test_skript_klicks_der_seite_halten_die_sitzung_nicht_offen(u):
    """Die Seite klickt per Skript in jedem Takt einen Absende-Knopf (`nachlauf("unecht")`), Felix
    tut nichts. Nur echte Ereignisse halten die Ruhe offen: Nach SITZUNG_RUHE_S endet die Sitzung
    mit `ruhe` (R77e)."""
    w = _im_fenster(u)
    k = u.kontext
    for _ in range(10):
        u.uhr.t += 100
        k.skript_klick("Bewerbung absenden")
        w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "ruhe")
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
    _ruhe(u)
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
    _ruhe(u)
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


def _seite_tot_beim_warten(u: Umgebung) -> None:
    """Der Browser ist weg, ohne dass `close` des Kontexts oder `crash` der Seite ankam (Abnahme
    13.11.2026: alle Chrome-Prozesse per kill beendet). Jeder Playwright-Aufruf der Seite wirft."""

    def tot(ms):
        raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_warten = tot


def test_tote_seite_beim_warten_ist_ein_absturz(u, monkeypatch):
    """Ohne Ereignis blieb die Sitzung mit totem Browser `im_fenster`, bis SITZUNG_RUHE_S ablief
    (Felix saehe ein leeres Fenster). Wirft das Warten auf der Seite, gilt das als Absturz: Der
    naechste Schritt startet neu, und der Lauf wird wieder gefuellt (§8)."""
    monkeypatch.setattr(worker_modul.time, "sleep", lambda s: None)
    w = _im_fenster(u)
    _seite_tot_beim_warten(u)

    w.warten(1.0)
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()
    meldung, nr, _ = u.letzte()
    assert (meldung.art, nr) == ("im_fenster", 3)
    assert len(u.kontext.offene_seiten()) == 1


def test_fenster_zu_waehrend_des_wartens_ist_kein_absturz(u, monkeypatch):
    """Gegenprobe: Felix schliesst den Reiter, waehrend der Worker auf der Seite wartet. Playwright
    meldet `close` der Seite vor dem Fehler des Wartens; die Sitzung endet `beendet`, ohne Neustart
    und ohne neues Fuellen."""
    monkeypatch.setattr(worker_modul.time, "sleep", lambda s: None)
    w = _im_fenster(u)
    seite = u.kontext.offene_seiten()[0]

    def felix_schliesst(ms):
        seite.felix_schliesst()
        raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_warten = felix_schliesst
    w.warten(1.0)
    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert len(u.fabrik.kontexte) == 1  # kein neuer Browser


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


def test_absturz_beim_oeffnen_gibt_nach_drei_versuchen_auf(u):
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    u.befehl(LAUF_A, 1, "oeffnen")
    w = _stuerzt_zweimal_ab(u, w)

    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "browser_absturz")
    assert u.fabrik.kontexte == []
    w.schritt()  # der Befehl ist erledigt
    assert u.arten() == ["vorbereitet", "abgelehnt"]


def test_absturz_beim_neu_fuellen_gibt_nach_drei_versuchen_auf(u):
    """Die Fensterphase zaehlt das erste Oeffnen mit (`im_fenster` setzt nicht zurueck, R27c):
    Oeffnen (1), neues Fuellen stuerzt ab (2), der dritte Anlauf meldet statt zu fuellen."""
    _im_fenster(u)
    w = u.neustart()
    u.welt.absturz_beim_laden = True
    with pytest.raises(TargetClosedError):
        w.schritt()
    w = u.neustart()

    w.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "browser_absturz")
    assert u.fabrik.kontexte == []
    w.schritt()
    assert u.arten() == ["vorbereitet", "im_fenster", "sitzung_ende"]


def test_absturz_im_fenster_beendet_die_sitzung_nach_drei_versuchen(u):
    """Die Seite laedt, stuerzt aber jedes Mal nach `im_fenster` ab. Ohne Grenze fuellte der
    Worker endlos neu, weil jede `im_fenster`-Meldung den Zaehler zuruecksetzte (R27c)."""
    w = _im_fenster(u)  # Anlauf 1
    for _ in range(2):
        u.kontext.emit("close", u.kontext)  # Absturz im Fenster
        with pytest.raises(BrowserAbsturz):
            w.schritt()
        w = u.neustart()
        w.schritt()  # Anlauf 2 fuellt neu; Anlauf 3 meldet statt zu fuellen
        if u.arten()[-1] == "sitzung_ende":
            break

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "browser_absturz")
    assert u.arten() == ["vorbereitet", "im_fenster", "im_fenster", "sitzung_ende"]
    assert u.fabrik.kontexte == []  # kein Browser fuer den aufgegebenen Anlauf
    w.schritt()
    assert u.arten()[-1] == "sitzung_ende"  # kein weiteres Fuellen
    assert u.fabrik.kontexte == []


def test_erfolg_ohne_meldung_wird_nach_dem_start_nachgemeldet(u):
    """Absturz zwischen `erfolg` speichern und der Meldung `abgeschickt` (R26.4a)."""
    _im_fenster(u)
    pfad = u.meldungen / LAUF_A / "zustand.json"
    zustand = json.loads(pfad.read_text(encoding="utf-8"))
    zustand["erfolg"] = True
    pfad.write_text(json.dumps(zustand), encoding="utf-8")

    neu = u.neustart()
    neu.schritt()

    meldung, _, bild = u.letzte()
    assert (meldung.art, meldung.status_code, meldung.bild, bild) == ("abgeschickt", None, False, None)
    assert u.fabrik.kontexte == []  # nie neu gefuellt
    neu.schritt()
    assert u.arten() == ["vorbereitet", "im_fenster", "abgeschickt"]


def test_absturz_nach_erkanntem_absenden_fuellt_nicht_neu(u):
    """Die Absende-Anfrage ist zugeordnet, ihr Ergebnis fehlt: Neu fuellen koennte eine zweite
    Bewerbung ausloesen. Die Sitzung endet als `absturz_beim_absenden` (R26.4b)."""
    w = _im_fenster(u)
    _felix_schickt_ab(u)  # noch keine Antwort
    u.kontext.emit("close", u.kontext)
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []
    neu.schritt()
    assert u.arten()[-1] == "sitzung_ende"


def test_absturz_nach_fehlgeschlagenem_absenden_fuellt_neu(u):
    w = _im_fenster(u)
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 422, "text/html", b"<p>Fehler</p>")
    _ruhe(u)
    w.schritt()
    assert u.arten()[-1] == "fehlgeschlagen"
    u.kontext.emit("close", u.kontext)
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()

    assert u.arten()[-1] == "im_fenster"
    assert neu.sperre.offen is True


@pytest.mark.parametrize("danach", ["oeffnen", "beenden"])
def test_marke_verhindert_neues_fuellen_nach_absturz_vor_der_uebergabe(u, danach):
    """Felix schickt beim Fuellen ab (Marke), dann stirbt der Browser vor `im_fenster`. Der
    Befehl `oeffnen` ist noch offen (oder Felix beendet im Pult); der neue Prozess fuellt nicht,
    meldet `sitzung_ende` mit `absturz_beim_absenden` und erledigt den Befehl (R30b)."""
    w = _zum_oeffnen(u)

    def absenden_dann_absturz(ms):
        if ms == 5000:
            _felix_schickt_ab(u)
            raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_warten = absenden_dann_absturz
    with pytest.raises(TargetClosedError):
        w.schritt()
    assert u.arten() == ["vorbereitet"]
    assert _zustand(u)["absendung_offen"] is True
    assert _zustand(u)["marke_befehl"] == 1  # die Marke gehoert zum Befehl, der sie setzte (R44)
    if danach == "beenden":
        u.befehl(LAUF_A, 2, "beenden")

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []  # kein Browser, kein Fuellen
    assert _zustand(u)["absendung_offen"] is True  # die Marke bleibt
    neu.schritt()
    assert u.arten() == ["vorbereitet", "sitzung_ende"]  # der Befehl ist erledigt


def _marke_beim_fuellen_dann_absturz(u: Umgebung) -> None:
    """Felix schickt beim Fuellen von `oeffnen` 1 ab (Marke), dann stirbt der Browser."""
    w = _zum_oeffnen(u)

    def absenden_dann_absturz(ms):
        if ms == 5000:
            _felix_schickt_ab(u)
            raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_warten = absenden_dann_absturz
    with pytest.raises(TargetClosedError):
        w.schritt()
    assert _zustand(u)["absendung_offen"] is True


def test_neueres_oeffnen_nach_nicht_raus_fuellt_wieder(u):
    """Die Wiederholung von `oeffnen` 1 nach dem Absturz bleibt gesperrt und meldet das unklare
    Absenden. Sagt Felix im Pult "nicht raus" und fordert das Fenster neu an (`oeffnen` 2), gilt die
    Marke nicht mehr: Der Worker fuellt wieder (R44, R31)."""
    _marke_beim_fuellen_dann_absturz(u)
    neu = u.neustart()
    neu.schritt()  # Wiederholung von `oeffnen` 1: gesperrt
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []

    u.befehl(LAUF_A, 2, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu.schritt()

    assert u.arten() == ["vorbereitet", "sitzung_ende", "im_fenster"]
    assert ("fill", "[id='gehalt']", "60000") in u.welt.aufrufe
    assert _zustand(u)["absendung_offen"] is False


def test_neueres_oeffnen_ohne_gemeldete_marke_bleibt_gesperrt(u):
    """Die Marke wurde noch nie gemeldet (der Worker war weg; die Zentrale setzte das Fenster
    nach der Zeitgrenze zurueck, Felix forderte neu an). Auch ein neueres `oeffnen` fuellt dann
    nicht, sondern meldet das unklare Absenden zuerst; erst das naechste fuellt (R44, R45)."""
    _marke_beim_fuellen_dann_absturz(u)
    u.befehl(LAUF_A, 2, "beenden")  # Zeitgrenze der Zentrale
    u.befehl(LAUF_A, 3, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []
    u.befehl(LAUF_A, 4, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu.schritt()
    assert u.arten()[-1] == "im_fenster"


def test_kaputter_zustand_ohne_erfolg_fuellt_nicht_neu(u):
    """Ist zustand.json unlesbar und kein `abgeschickt` da, laesst sich ein offenes Absenden nicht
    ausschliessen: Der abgeleitete Zustand setzt die Marke, nichts wird neu gefuellt (R30c)."""
    _im_fenster(u)
    (u.meldungen / LAUF_A / "zustand.json").write_bytes(b"{kaputt")

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []
    assert _zustand(u)["absendung_offen"] is True
    assert _zustand(u)["marke_befehl"] == 1  # der Abgleich setzt die Marke auf den letzten Befehl

    # Ein neueres `oeffnen` (Felix entschied im Pult) fuellt wieder (R44).
    u.befehl(LAUF_A, 2, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu.schritt()
    assert u.arten()[-1] == "im_fenster"


def test_kaputter_zustand_beantwortet_offenes_oeffnen(u):
    """Ist zustand.json unlesbar, waehrend ein `oeffnen` noch offen ist, gilt es nicht still als
    erledigt (sonst haenge der Lauf in der Zentrale in `fenster_angefragt`): Der Worker antwortet
    `abgelehnt` mit `zustand_unlesbar`, ohne Browser (R45). Die abgeleitete Marke gilt damit nicht
    als gemeldet, denn `abgelehnt` macht den Lauf nicht `unklar` (R63): Das naechste `oeffnen`
    fuellt nicht, sondern meldet das unklare Absenden; erst ein `oeffnen` danach fuellt (R44)."""
    _zum_oeffnen(u)
    (u.meldungen / LAUF_A / "zustand.json").write_bytes(b"{kaputt")

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "zustand_unlesbar")
    assert u.fabrik.kontexte == []
    assert (_zustand(u)["absendung_offen"], _zustand(u)["marke_gemeldet"]) == (True, False)
    neu.schritt()
    assert u.arten() == ["vorbereitet", "abgelehnt"]  # einmal, der Befehl ist erledigt

    u.befehl(LAUF_A, 2, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")
    assert u.fabrik.kontexte == []
    assert _zustand(u)["marke_gemeldet"] is True

    u.befehl(LAUF_A, 3, "oeffnen", antworten={GEHALT_FRAGE: "60000"})
    neu.schritt()
    assert u.arten()[-1] == "im_fenster"


def test_kaputter_zustand_ohne_offenes_oeffnen_gilt_als_gemeldet(u):
    """Ohne offenes `oeffnen` bleibt der Abgleich wie bisher: Die abgeleitete Marke gilt als
    gemeldet, ein neueres `oeffnen` fuellt (R30c, R44)."""
    _im_fenster(u)
    u.befehl(LAUF_A, 2, "beenden")
    w2 = u.neustart()
    (u.meldungen / LAUF_A / "zustand.json").write_bytes(b"{kaputt")
    w2.schritt()
    assert (_zustand(u)["absendung_offen"], _zustand(u)["marke_gemeldet"]) == (True, True)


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


@pytest.mark.parametrize("phase", ["oeffnen", "neu_fuellen"])
def test_browser_start_scheitert_beim_oeffnen_laesst_den_befehl_offen(u, phase):
    """Auch im Fenster zaehlt ein gescheiterter Start nicht, und der Befehl bleibt offen (R29)."""
    if phase == "oeffnen":
        _zum_oeffnen(u)
        vorher = ["vorbereitet"]
    else:
        _im_fenster(u)  # dann stirbt der Prozess; der neue fuellt den Lauf neu
        vorher = ["vorbereitet", "im_fenster"]
    versuche = _zustand(u)["versuche"]
    w, fabrik = _startet_nicht(u)

    for _ in range(5):
        w.schritt()

    assert fabrik.fehlstarts == 5
    assert u.arten() == vorher
    assert _zustand(u)["versuche"] == versuche
    assert _zustand(u)["letzter_befehl"] == (0 if phase == "oeffnen" else 1)
    fabrik.kaputt = False
    w.schritt()
    assert u.arten() == [*vorher, "im_fenster"]
    assert ("fill", "[id='gehalt']", "60000") in u.welt.aufrufe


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


def test_lebenszeichen_auch_im_fenster_und_beim_not_aus(u):
    w = _im_fenster(u)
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


# --- Selbst-Fenster ----------------------------------------------------------------------------

CAPTCHA_HTML = (
    '<html><body><div class="cf-turnstile" data-sitekey="0x4AAAAAAA"></div>'
    "<p>Bitte bestätigen Sie, dass Sie ein Mensch sind.</p></body></html>"
)
_FUELL_AUFRUFE = ("fill", "auswahl", "dateien", "mitte", "formular_markiert")


def _selbst_bewerben(u: Umgebung) -> Worker:
    """Lauf A steht hinter einem CAPTCHA: Das Vorbereiten fand kein Formular (`selbst_bewerben`)."""
    u.welt.html = CAPTCHA_HTML
    u.welt.eintraege = []
    u.auftrag()
    w = u.worker()
    w.schritt()  # vorbereiten
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler, meldung.hindernis) == (
        "selbst_bewerben",
        "formular_nicht_gefunden",
        "captcha",
    )
    u.welt.aufrufe.clear()
    return w


def _selbst_im_fenster(u: Umgebung, formular: bool = False, antworten=None) -> Worker:
    """Felix fordert das Selbst-Fenster an (`selbst_oeffnen`), der naechste Takt oeffnet es.
    `formular`: Diesmal steht das Formular gleich da (etwa ohne CAPTCHA)."""
    w = _selbst_bewerben(u)
    if formular:
        u.welt.html = FORMULAR_HTML
        u.welt.eintraege = EINTRAEGE
    u.befehl(LAUF_A, 1, "selbst_oeffnen", antworten=antworten)
    w.schritt()
    return w


def test_selbst_oeffnen_hinter_captcha_uebergibt_ohne_erkennung(u):
    """Steht das Formular weiter hinter dem CAPTCHA, fuellt der Bot nichts: Er laedt, lehnt die
    Cookies ab, oeffnet die Sperre (CAPTCHA und Anmeldung brauchen Nicht-GET) und uebergibt mit
    BALKEN_SELBST, ohne Absende-Erkennung (Nachtrag §2)."""
    w = _selbst_im_fenster(u)

    assert u.arten() == ["selbst_bewerben", "im_fenster"]
    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, bild, meldung.feldtabelle) == ("im_fenster", 2, PNG, ())
    aufrufe = u.welt.aufrufe
    assert [a for a in aufrufe if a[0] == "goto"] == [("goto", URL)]
    assert [a for a in aufrufe if a[0] in ("klick", "seitenklick")] == [("klick", "Alle ablehnen")]
    assert not any(a[0] in _FUELL_AUFRUFE for a in aufrufe)
    assert [a for a in aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_SELBST)
    k = u.kontext
    assert k.binding("__bewerbung_balken_holen") == BALKEN_SELBST  # auch nach einer Navigation
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    # Die offene Sperre laesst CAPTCHA und Anmeldung durch (bei geschlossener braeche sie ab).
    captcha = k.anfrage("POST", "https://www.google.com/recaptcha/api2/userverify", post_data=b"x")
    anmeldung = k.anfrage("POST", f"https://{HOST}/login", post_data=b"x")
    assert (captcha.route_ergebnis, anmeldung.route_ergebnis) == ("continue", "continue")
    assert _zustand(u)["letzter_befehl"] == 1

    w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster"]  # das Fenster bleibt, nichts Neues


def test_selbst_oeffnen_mit_formular_fuellt_sofort(u):
    """Steht das Formular diesmal gleich da, fuellt der Bot wie im gewoehnlichen Fenster (mit
    Felix' Antworten aus dem Befehl) und uebergibt mit Absende-Erkennung: `im_fenster`, dann
    `gefuellt` mit Feldtabelle und Bild."""
    w = _selbst_im_fenster(u, formular=True, antworten={GEHALT_FRAGE: "60000"})

    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, bild) == ("gefuellt", 3, PNG)
    zeilen = {z.feld: (z.wert, z.quelle) for z in meldung.feldtabelle}
    assert zeilen["Vorname"] == ("Felix", "profil")
    assert zeilen["Lebenslauf"] == ("Felix_Baumann_Bewerbung.pdf", "datei")
    assert zeilen["Ich akzeptiere die Datenschutzerklärung"] == ("", "leer")
    aufrufe = u.welt.aufrufe
    assert ("fill", "[id='gehalt']", "60000") in aufrufe
    pdf = str(u.auftraege / LAUF_A / "Felix_Baumann_Bewerbung.pdf")
    assert ("dateien", "[id='cv']", pdf) in aufrufe
    assert not any("agb" in str(a) for a in aufrufe)
    assert _index(aufrufe, "fill") < _index(aufrufe, "formular_markiert")
    assert [a for a in aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_FELIX)
    assert w.sperre.offen is True

    # Die Erkennung ist an wie im gewoehnlichen Fenster: Felix' Absenden wird erkannt.
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_selbst_oeffnen_fuellfehler_nach_felix_absenden_meldet_gefuellt_ohne_feldtabelle(u):
    """Wie im gewoehnlichen Fenster (R27b): Schickte Felix beim sofortigen Fuellen ab (Marke) und
    bricht das Fuellen dann, bleibt das Fenster offen. Der Bot hat begonnen, darum folgt
    `gefuellt` (ohne Feldtabelle), und das Ende ist unklar (R28)."""
    w = _selbst_bewerben(u)
    u.welt.html = FORMULAR_HTML
    u.welt.eintraege = EINTRAEGE
    geschickt = _fuellen_bricht(u, felix_schickt_vorher_ab=True)
    u.befehl(LAUF_A, 1, "selbst_oeffnen")

    w.schritt()

    assert geschickt
    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    meldung, _, _ = u.letzte()
    assert meldung.feldtabelle == ()
    assert [a for a in u.welt.aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_FELIX)
    assert w.sperre.offen is True
    assert len(u.kontext.offene_seiten()) == 1
    _beenden_ist_unklar(u, w)


@pytest.mark.parametrize(
    ("status", "laden_fehler", "fehler"),
    [
        (403, None, "sperre_beim_laden"),
        (429, None, "sperre_beim_laden"),
        (404, None, "http_404"),
        (410, None, "http_410"),
        (200, "net::ERR_NAME_NOT_RESOLVED at https://jobs.beispiel.de/stelle/42", "dns_fehler"),
    ],
)
def test_selbst_oeffnen_403_lehnt_ab_sperre_bleibt_zu(u, status, laden_fehler, fehler):
    """Sperre beim Laden, Anzeige weg oder Name unaufloesbar: kein Fenster, kein zweiter Versuch
    mit anderen Mitteln (Spec §8). Die Fehlerfelder gehen wie beim gewoehnlichen Fenster als
    `abgelehnt` an die Zentrale, die Sperre bleibt zu."""
    w = _selbst_bewerben(u)
    u.welt.status = status
    u.welt.laden_fehler = laden_fehler
    u.befehl(LAUF_A, 1, "selbst_oeffnen")
    w.schritt()

    meldung, _, _ = u.letzte()
    status_code = None if laden_fehler else status
    assert (meldung.art, meldung.fehler, meldung.status_code) == ("abgelehnt", fehler, status_code)
    assert w.sperre.offen is False
    assert u.kontext.offene_seiten() == []
    aufrufe = u.welt.aufrufe
    assert [a for a in aufrufe if a[0] == "goto"] == [("goto", URL)]
    assert not any(a[0] in ("klick", "balken", *_FUELL_AUFRUFE) for a in aufrufe)
    w.schritt()
    assert u.arten() == ["selbst_bewerben", "abgelehnt"]


def test_selbst_phase_wertet_klicks_nicht_als_absenden(u):
    """Review Focus 2: Beim Loesen von CAPTCHA und Anmeldung klickt Felix "Verify" (im iframe),
    "Anmelden" und "Bestätigen" (unbekannt); Nicht-GET-Anfragen gehen an den Seiten-Host und
    kommen an. Ohne Erkennung ist nichts davon Absenden, auch ein Klick auf "Bewerbung absenden"
    nicht: keine Marke, kein `abgeschickt`, das Ende meldet `beendet` (nicht `absenden_unklar`).
    Was Felix hier selbst abschickt, meldet er in der Karte ("Habe ich selbst abgeschickt")."""
    w = _selbst_im_fenster(u)
    k = u.kontext

    k.klick("Verify", unterrahmen=True)
    pruefung = k.anfrage("POST", "https://www.google.com/recaptcha/api2/userverify", post_data=b"x")
    k.klick("Anmelden")
    anmeldung = k.anfrage("POST", f"https://{HOST}/login", post_data=b"x")
    k.klick("Bestätigen")
    weiter = k.anfrage("POST", f"https://{HOST}/weiter", post_data=b"x")
    for anfrage in (pruefung, anmeldung, weiter):
        assert anfrage.route_ergebnis == "continue"
        k.antworten(anfrage, 200, "application/json", b'{"ok": true}')
    w.schritt()
    absenden = _felix_schickt_ab(u)
    k.antworten(absenden, 201, "application/json", b'{"ok": true}')
    for _ in range(3):
        _ruhe(u)
        w.schritt()

    assert u.arten() == ["selbst_bewerben", "im_fenster"]
    assert _zustand(u)["absendung_offen"] is False
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    u.befehl(LAUF_A, 2, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert _zustand(u)["absendung_offen"] is False
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


def test_selbst_phase_ruhe_beendet_nach_15_min_mit_ruhe(u):
    """Ohne Erkennung laeuft nur die Ruhe-Uhr: Felix' Eingabe (auch im CAPTCHA-iframe) haelt das
    Fenster offen; SITZUNG_RUHE_S ohne Eingabe beendet die Sitzung mit `ruhe`."""
    w = _selbst_im_fenster(u)
    k = u.kontext
    u.uhr.t += 800
    k.binding("__bewerbung_eingabe", unterrahmen=True)
    u.uhr.t += 800
    w.schritt()
    assert u.arten()[-1] == "im_fenster"

    u.uhr.t += SITZUNG_RUHE_S + 1 - 800  # 901 s seit der letzten Eingabe
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "ruhe")
    assert w.sperre.offen is False
    assert k.offene_seiten() == []


@pytest.mark.parametrize(
    ("phase", "fehler"),
    [
        ("seite", "browser_absturz"),
        ("gefuellt", "browser_absturz"),
        ("abgesendet", "absturz_beim_absenden"),
    ],
)
def test_absturz_in_selbst_sitzung_oeffnet_nie_neu(u, phase, fehler):
    """Review Focus 4: Stuerzt der Browser in einer Selbst-Sitzung ab, vor oder nach dem
    Fuellen, oeffnet und fuellt der neue Prozess nichts neu (das gewoehnliche Neu-Fuellen
    stuende wieder vor dem CAPTCHA): `sitzung_ende` mit `browser_absturz`, bei offener
    Absende-Marke `absturz_beim_absenden`."""
    w = _selbst_im_fenster(u, formular=phase != "seite")
    if phase == "abgesendet":
        _felix_schickt_ab(u)  # noch keine Antwort
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()
    vorher = u.arten()
    assert vorher[-1] == ("im_fenster" if phase == "seite" else "gefuellt")

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", fehler)
    assert u.fabrik.kontexte == []  # kein Browser: nichts neu geoeffnet oder gefuellt
    neu.schritt()
    neu.schritt()
    assert u.arten() == [*vorher, "sitzung_ende"]
    assert u.fabrik.kontexte == []


@pytest.mark.parametrize("zwischen", [(), ("beenden",)], ids=["direkt", "nach_worker_weg"])
def test_absturz_in_selbst_sitzung_mit_neuerem_oeffnen_meldet_kein_altes_ende(u, zwischen):
    """Nach dem Absturz fiel die Zentrale schon zurueck (etwa `worker_weg`, der `beenden`
    schreibt) und Felix forderte das Selbst-Fenster neu an: Ein spaetes `sitzung_ende` mit
    `browser_absturz` fuer die alte Sitzung schoebe die neue Anforderung zurueck. Der Neustart
    meldet es nicht; der neue Befehl oeffnet normal."""
    w = _selbst_im_fenster(u)
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster"]
    nr = 1
    for art in (*zwischen, "selbst_oeffnen"):
        nr += 1
        u.befehl(LAUF_A, nr, art)
    neu = u.neustart()
    u.welt.html = CAPTCHA_HTML  # das CAPTCHA steht wieder vor dem Formular
    u.welt.eintraege = []

    neu.schritt()

    assert u.arten() == ["selbst_bewerben", "im_fenster", "im_fenster"]
    assert all(m.art != "sitzung_ende" for m, _, _ in u.meldungen_von())
    assert len(u.kontext.offene_seiten()) == 1
    assert neu.sperre.offen is True
    assert _zustand(u)["letzter_befehl"] == nr


def test_absturz_beim_absenden_in_selbst_sitzung_meldet_trotz_neuerem_oeffnen(u):
    """Gegenprobe: Steht die Absende-Marke, bleibt `sitzung_ende` mit `absturz_beim_absenden`
    Pflicht, auch wenn schon ein neueres `selbst_oeffnen` liegt (R30a)."""
    w = _selbst_im_fenster(u, formular=True)
    _felix_schickt_ab(u)  # noch keine Antwort
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()
    vorher = len(u.arten())
    u.befehl(LAUF_A, 2, "selbst_oeffnen")
    neu = u.neustart()

    neu.schritt()

    meldung, _, _ = u.meldungen_von()[vorher]
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "absturz_beim_absenden")


def test_fuellen_ohne_sitzung_oeffnet_nichts(u):
    """Review Focus 4: Ein `fuellen` ohne laufende Sitzung (etwa nach Absturz oder Ende) oeffnet
    keine Seite und startet keinen Browser: `sitzung_ende` mit `keine_sitzung`, erledigt."""
    _selbst_bewerben(u)
    neu = u.neustart()
    u.befehl(LAUF_A, 1, "fuellen")

    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "keine_sitzung")
    assert u.fabrik.kontexte == []
    assert _zustand(u)["letzter_befehl"] == 1
    neu.schritt()
    assert u.arten() == ["selbst_bewerben", "sitzung_ende"]
    assert u.fabrik.kontexte == []


def test_kaputter_zustand_beantwortet_offenes_selbst_oeffnen(u):
    """Wie ein offenes `oeffnen` (R45): Ist zustand.json unlesbar, waehrend `selbst_oeffnen` noch
    offen ist, antwortet der Worker `abgelehnt` mit `zustand_unlesbar`, ohne Browser; sonst
    hinge der Lauf in der Zentrale in `fenster_angefragt`."""
    _selbst_bewerben(u)
    u.befehl(LAUF_A, 1, "selbst_oeffnen")
    (u.meldungen / LAUF_A / "zustand.json").write_bytes(b"{kaputt")

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("abgelehnt", "zustand_unlesbar")
    assert u.fabrik.kontexte == []
    neu.schritt()
    assert u.arten() == ["selbst_bewerben", "abgelehnt"]


def test_absturz_mit_neuerem_selbst_oeffnen_oeffnet_das_selbst_fenster(u):
    """Stuerzt ein gewoehnliches Fenster ab und liegt fuer denselben Lauf schon ein neueres
    `selbst_oeffnen`, nimmt der Neustart es als Selbst-Fenster (ohne Erkennung, BALKEN_SELBST),
    nie als gewoehnliches Fenster (das endete vor dem CAPTCHA mit `formular_nicht_gefunden`)."""
    w = _im_fenster(u)
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()
    u.befehl(LAUF_A, 2, "selbst_oeffnen")
    neu = u.neustart()
    u.welt.html = CAPTCHA_HTML
    u.welt.eintraege = []

    neu.schritt()

    meldung, nr, _ = u.letzte()
    assert (meldung.art, meldung.fehler, nr) == ("im_fenster", None, 3)
    aufrufe = u.welt.aufrufe
    assert not any(a[0] in _FUELL_AUFRUFE for a in aufrufe)
    assert [a for a in aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_SELBST)
    assert neu.sperre.offen is True
    assert len(u.kontext.offene_seiten()) == 1
    assert _zustand(u)["letzter_befehl"] == 2


# --- Selbst-Fenster: Jetzt ausfuellen ----------------------------------------------------------

FORMULAR_HOST = "bewerbung.portal-beispiel.de"
CAPTCHA_MIT_LINK_HTML = (
    '<html><body><div class="cf-turnstile" data-sitekey="0x4AAAAAAA"></div>'
    '<a href="https://karriere.beispiel.de/bewerben">Jetzt bewerben</a></body></html>'
)


def _hindernis_geloest(u: Umgebung, url: str | None = None) -> None:
    """Felix hat CAPTCHA oder Anmeldung geloest: Im Fenster steht das Formular, auf Wunsch unter
    einer anderen Adresse (etwa nach der Anmeldung auf dem Bewerbungs-Host)."""
    u.welt.html = FORMULAR_HTML
    u.welt.eintraege = EINTRAEGE
    if url is not None:
        u.kontext.offene_seiten()[0].url = url
    u.welt.aufrufe.clear()


def _jetzt_ausfuellen(u: Umgebung, w: Worker, nr: int = 2) -> None:
    """Felix klickt in der Karte "Jetzt ausfuellen": Die Zentrale legt `fuellen` ab (ohne
    Antworten), der naechste Takt fuellt in der laufenden Sitzung."""
    u.befehl(LAUF_A, nr, "fuellen")
    w.schritt()


def test_jetzt_ausfuellen_fuellt_und_uebergibt(u, monkeypatch):
    """Nachtrag §4 Schritt 4: Nach dem Hindernis sucht der Bot das Formular auf der aktuellen
    Seite, schaltet die Erkennung fuer deren Host ein, fuellt (Text, Lebenslauf aus dem
    Auftragsordner; gesperrte Felder nur mit Standardwert, AGB nie), markiert und uebergibt mit
    "Du bist dran": `gefuellt` mit Feldtabelle und Bild. Kein Laden, kein Cookie-Klick, kein
    neuer Lauf der Sperre. Danach wird Felix' Absenden an den Formular-Host erkannt."""
    w = _selbst_im_fenster(u)
    monkeypatch.setattr(w.sperre, "neuer_lauf", lambda: pytest.fail("neuer_lauf mitten in der Sitzung"))
    _hindernis_geloest(u, url=f"https://{FORMULAR_HOST}/bewerben/42")

    _jetzt_ausfuellen(u, w)

    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    meldung, nr, bild = u.letzte()
    assert (meldung.art, nr, meldung.fehler, bild) == ("gefuellt", 3, None, PNG)
    zeilen = {z.feld: (z.wert, z.quelle) for z in meldung.feldtabelle}
    assert zeilen["Vorname"] == ("Felix", "profil")
    assert zeilen["Lebenslauf"] == ("Felix_Baumann_Bewerbung.pdf", "datei")
    assert zeilen["Ich akzeptiere die Datenschutzerklärung"] == ("", "leer")
    aufrufe = u.welt.aufrufe
    assert ("fill", "[id='vn']", "Felix") in aufrufe
    pdf = str(u.auftraege / LAUF_A / "Felix_Baumann_Bewerbung.pdf")
    assert ("dateien", "[id='cv']", pdf) in aufrufe
    assert not any("agb" in str(a) or "gehalt" in str(a) for a in aufrufe)
    assert not any(a[0] in ("goto", "klick", "seitenklick") for a in aufrufe)
    assert [a[1] for a in aufrufe if a[0] == "balken"] == [BALKEN_BOT, BALKEN_FELIX]
    assert aufrufe.index(("balken", BALKEN_BOT)) < _index(aufrufe, "fill")
    assert _index(aufrufe, "fill") < aufrufe.index(("warten", 5000)) < _index(aufrufe, "formular_markiert")
    assert _index(aufrufe, "formular_markiert") < aufrufe.index(("balken", BALKEN_FELIX))
    k = u.kontext
    assert k.binding("__bewerbung_balken_holen") == BALKEN_FELIX
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    assert _zustand(u)["letzter_befehl"] == 2
    w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]

    # Felix schickt auf dem Formular-Host ab: erkannt wie im gewoehnlichen Fenster.
    k.binding("__bewerbung_eingabe")
    k.binding("__bewerbung_absenden")
    anfrage = k.anfrage("POST", f"https://{FORMULAR_HOST}/bewerbung/senden", post_data=b"x=1")
    assert anfrage.route_ergebnis == "continue"
    k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_fuellen_nach_klick_in_selbst_phase_ist_kein_absenden(u):
    """Review Focus 3: In der Selbst-Phase klickt Felix "Bewerbung absenden", seine Anfrage geht an
    den Formular-Host; gleich danach "Jetzt ausfuellen". Der Bot setzt den Lebenslauf, die Seite
    laedt ihn per POST an den Formular-Host hoch, beide Antworten sind 201. Weder der Klick noch
    die Anfrage von vor der Bot-Phase gelangen in die neue Erkennung: kein `abgeschickt`, keine
    Marke, das Ende meldet `beendet`."""
    w = _selbst_im_fenster(u)
    k = u.kontext
    _hindernis_geloest(u)
    k.klick("Bewerbung absenden", formular_submit=True)
    vorher = k.anfrage("POST", f"https://{HOST}/bewerbung/senden", post_data=b"x=1")
    assert vorher.route_ergebnis == "continue"
    u.welt.upload_post = True
    u.welt.datei_eingabe = "nach"

    _jetzt_ausfuellen(u, w)

    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    assert u.welt.uploads and all(a.route_ergebnis == "continue" for a in u.welt.uploads)
    for anfrage in (vorher, *u.welt.uploads):
        k.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    for _ in range(3):
        _ruhe(u)
        w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    assert _zustand(u)["absendung_offen"] is False
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)

    u.befehl(LAUF_A, 3, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")
    assert _zustand(u)["absendung_offen"] is False


def test_felix_klickt_waehrend_des_fuellens_macht_zweifel(u):
    """Wie beim gewoehnlichen Fuellen (R26.1, R28): Klickt Felix waehrend der Bot-Phase auf
    Absenden, geht der Klick nicht verloren. Er weckt Zweifel, die Nicht-GET-Anfrage an den
    Formular-Host setzt die Marke (zum Befehl `fuellen`). Bewertet wird nichts, das Ende ist
    `absenden_unklar`."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)
    geschickt = []

    def felix_schickt_ab(ms):
        if ms == 5000 and not geschickt:
            geschickt.append(_felix_schickt_ab(u))
            u.kontext.antworten(geschickt[0], 201, "application/json", b'{"ok": true}')

    u.welt.beim_warten = felix_schickt_ab
    _jetzt_ausfuellen(u, w)

    assert geschickt and u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    z = _zustand(u)
    assert (z["absendung_offen"], z["marke_befehl"]) == (True, 2)

    w.schritt()

    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]  # nichts bewertet
    assert (w.sperre.offen, w.sperre.erfolg) == (True, False)
    _beenden_ist_unklar(u, w, nr=3)


def test_fuellen_ohne_formular_meldet_nicht_gefuellt_und_bleibt_offen(u):
    """Steht Felix noch nicht beim Formular, fuellt der Bot nichts: hoechstens ein Sprung ueber den
    Bewerbungslink, dann `nicht_gefuellt` mit `formular_nicht_gefunden` und zurueck in die
    Selbst-Phase (BALKEN_SELBST, Sperre und Seite offen, keine Erkennung). Felix klickt weiter
    und versucht es noch einmal."""
    w = _selbst_im_fenster(u)
    u.welt.html = CAPTCHA_MIT_LINK_HTML
    u.welt.aufrufe.clear()

    _jetzt_ausfuellen(u, w)

    meldung, nr, _ = u.letzte()
    assert (meldung.art, meldung.fehler, nr) == ("nicht_gefuellt", "formular_nicht_gefunden", 3)
    aufrufe = u.welt.aufrufe
    assert [a for a in aufrufe if a[0] == "goto"] == [("goto", "https://karriere.beispiel.de/bewerben")]
    assert not any(a[0] in ("klick", "seitenklick", *_FUELL_AUFRUFE) for a in aufrufe)
    assert [a[1] for a in aufrufe if a[0] == "balken"] == [BALKEN_BOT, BALKEN_SELBST]
    k = u.kontext
    assert k.binding("__bewerbung_balken_holen") == BALKEN_SELBST
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    assert _zustand(u)["letzter_befehl"] == 2
    # Ohne Erkennung zaehlt ein Absenden in der Selbst-Phase weiter nicht.
    absenden = _felix_schickt_ab(u)
    k.antworten(absenden, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster", "nicht_gefuellt"]
    assert _zustand(u)["absendung_offen"] is False

    _hindernis_geloest(u)
    _jetzt_ausfuellen(u, w, nr=3)
    assert u.arten() == ["selbst_bewerben", "im_fenster", "nicht_gefuellt", "gefuellt"]


def test_zweites_fuellen_meldet_schon_gefuellt(u):
    """Je Sitzung fuellt der Bot hoechstens einmal erfolgreich (Nachtrag §4 Schritt 4), danach
    ruehrt er die Seite nicht mehr an (§13 Nr. 9): Ein zweites `fuellen` meldet nur
    `nicht_gefuellt` mit `schon_gefuellt`. Die Erkennung bleibt an."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)
    _jetzt_ausfuellen(u, w)
    assert u.arten()[-1] == "gefuellt"
    u.welt.aufrufe.clear()

    _jetzt_ausfuellen(u, w, nr=3)

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", "schon_gefuellt")
    assert u.welt.aufrufe == []
    assert _zustand(u)["letzter_befehl"] == 3
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


def test_fuellfehler_setzt_zurueck_auf_selbst_phase(u):
    """Bricht das Fuellen (etwa weil die Seite navigiert), ohne dass Felix abgeschickt haben
    koennte: `nicht_gefuellt` mit `fuellen_fehlgeschlagen`, zurueck in die Selbst-Phase (keine
    Erkennung, BALKEN_SELBST, Sperre und Seite offen). Ein neues "Jetzt ausfuellen" fuellt."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)
    _fuellen_bricht(u, felix_schickt_vorher_ab=False)

    _jetzt_ausfuellen(u, w)

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", "fuellen_fehlgeschlagen")
    assert [a for a in u.welt.aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_SELBST)
    k = u.kontext
    assert k.binding("__bewerbung_balken_holen") == BALKEN_SELBST
    assert w.sperre.offen is True
    assert len(k.offene_seiten()) == 1
    # Ohne Erkennung zaehlt ein Absenden in der Selbst-Phase wieder nicht.
    absenden = _felix_schickt_ab(u)
    k.antworten(absenden, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    assert u.arten() == ["selbst_bewerben", "im_fenster", "nicht_gefuellt"]
    assert _zustand(u)["absendung_offen"] is False

    u.welt.beim_felder_lesen = None
    _jetzt_ausfuellen(u, w, nr=3)
    assert u.arten() == ["selbst_bewerben", "im_fenster", "nicht_gefuellt", "gefuellt"]


def test_zweifel_aus_gescheitertem_fuellen_gilt_nicht_beim_naechsten(u):
    """Klickte Felix beim gescheiterten Fuellen auf Absenden (ohne Anfrage, nur Zweifel), gehoert
    der Klick zu der alten Bot-Phase: Beim naechsten "Jetzt ausfuellen" setzt der Upload des Bots
    an den Formular-Host keine Marke, das Ende meldet `beendet`."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)

    def klickt_und_bricht():
        u.kontext.klick("Bewerbung absenden")
        raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

    u.welt.beim_felder_lesen = klickt_und_bricht
    _jetzt_ausfuellen(u, w)
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", "fuellen_fehlgeschlagen")

    u.welt.beim_felder_lesen = None
    u.welt.upload_post = True
    _jetzt_ausfuellen(u, w, nr=3)

    assert u.arten() == ["selbst_bewerben", "im_fenster", "nicht_gefuellt", "gefuellt"]
    assert u.welt.uploads and all(a.route_ergebnis == "continue" for a in u.welt.uploads)
    assert _zustand(u)["absendung_offen"] is False
    u.befehl(LAUF_A, 4, "beenden")
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", "beendet")


def test_jetzt_ausfuellen_fuellfehler_nach_felix_absenden_meldet_gefuellt_ohne_feldtabelle(u):
    """Wie R27b: Schickte Felix beim Fuellen ab (Marke) und bricht das Fuellen dann, faellt die
    Sitzung nicht in die Selbst-Phase zurueck: `gefuellt` ohne Feldtabelle, Balken "Du bist
    dran", kein weiteres Fuellen, das Ende ist unklar (R28)."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)
    geschickt = _fuellen_bricht(u, felix_schickt_vorher_ab=True)

    _jetzt_ausfuellen(u, w)

    assert geschickt
    assert u.arten() == ["selbst_bewerben", "im_fenster", "gefuellt"]
    meldung, _, bild = u.letzte()
    assert (meldung.feldtabelle, bild) == ((), PNG)
    assert [a for a in u.welt.aufrufe if a[0] == "balken"][-1] == ("balken", BALKEN_FELIX)
    assert w.sperre.offen is True
    assert len(u.kontext.offene_seiten()) == 1
    _jetzt_ausfuellen(u, w, nr=3)
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", "schon_gefuellt")
    _beenden_ist_unklar(u, w, nr=4)


def test_fuellen_in_formular_sitzung_meldet_keine_selbst_sitzung(u):
    """`fuellen` gilt nur im Selbst-Fenster. Im gewoehnlichen Fenster ruehrt der Bot die Seite nach
    der Uebergabe nicht mehr an: `nicht_gefuellt` mit `keine_selbst_sitzung`, kein zweites
    `im_fenster`; die Erkennung laeuft weiter."""
    w = _im_fenster(u)
    u.welt.aufrufe.clear()

    _jetzt_ausfuellen(u, w)

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", "keine_selbst_sitzung")
    assert u.arten() == ["vorbereitet", "im_fenster", "nicht_gefuellt"]
    assert u.welt.aufrufe == []
    assert _zustand(u)["letzter_befehl"] == 2
    anfrage = _felix_schickt_ab(u)
    u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
    _ruhe(u)
    w.schritt()
    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.status_code) == ("abgeschickt", 201)


@pytest.mark.parametrize(
    ("fall", "fehler"), [("abgeschickt", "schon_abgeschickt"), ("marke", "absenden_offen")]
)
def test_fuellen_nach_erfolg_oder_bei_offener_marke_fuellt_nicht(u, fall, fehler):
    """Ohne Seitenzugriff abgelehnt: nach dem Erfolg (`schon_abgeschickt`) und bei offener
    Absende-Marke im Zustand (`absenden_offen`; etwa aus einem unlesbaren zustand.json
    abgeleitet, im Zweifel gesperrt)."""
    w = _selbst_im_fenster(u, formular=fall == "abgeschickt")
    if fall == "abgeschickt":
        anfrage = _felix_schickt_ab(u)
        u.kontext.antworten(anfrage, 201, "application/json", b'{"ok": true}')
        _ruhe(u)
        w.schritt()
        assert u.arten()[-1] == "abgeschickt"
    else:
        pfad = u.meldungen / LAUF_A / "zustand.json"
        zustand = json.loads(pfad.read_text(encoding="utf-8"))
        pfad.write_text(json.dumps({**zustand, "absendung_offen": True}), encoding="utf-8")
        _hindernis_geloest(u)
    u.welt.aufrufe.clear()

    _jetzt_ausfuellen(u, w)

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("nicht_gefuellt", fehler)
    assert u.welt.aufrufe == []
    assert _zustand(u)["letzter_befehl"] == 2


@pytest.mark.parametrize(
    ("phase", "fehler"),
    [
        ("nicht_gefuellt", "browser_absturz"),
        ("gefuellt", "browser_absturz"),
        ("abgesendet", "absturz_beim_absenden"),
    ],
)
def test_absturz_nach_jetzt_ausfuellen_oeffnet_und_fuellt_nie_neu(u, phase, fehler):
    """Nachtrag §4 Schritt 6, ein Absturz oeffnet und fuellt nie von selbst neu, auch wenn der
    letzte Befehl `fuellen` war (danach `nicht_gefuellt` oder `gefuellt`): `sitzung_ende` mit
    `browser_absturz`, bei offener Absende-Marke `absturz_beim_absenden`. Die neue Welt hat ein
    Formular: Ein Neu-Fuellen waere sichtbar."""
    w = _selbst_im_fenster(u)
    if phase != "nicht_gefuellt":
        _hindernis_geloest(u)
    _jetzt_ausfuellen(u, w)
    if phase == "abgesendet":
        _felix_schickt_ab(u)  # noch keine Antwort
    vorher = u.arten()
    assert vorher[-1] == ("nicht_gefuellt" if phase == "nicht_gefuellt" else "gefuellt")
    assert _zustand(u)["letzter_befehl"] == 2
    u.kontext.emit("close", u.kontext)  # der Browser ist weg
    with pytest.raises(BrowserAbsturz):
        w.schritt()

    neu = u.neustart()
    neu.schritt()

    meldung, _, _ = u.letzte()
    assert (meldung.art, meldung.fehler) == ("sitzung_ende", fehler)
    assert u.fabrik.kontexte == []  # kein Browser: nichts neu geoeffnet oder gefuellt
    neu.schritt()
    neu.schritt()
    assert u.arten() == [*vorher, "sitzung_ende"]
    assert u.fabrik.kontexte == []


def test_absturz_beim_jetzt_ausfuellen_fuellt_nie_neu(u):
    """Stirbt der Browser mitten im Fuellen, wirft der Worker weiter (Neustart), `fuellen` bleibt
    unerledigt. Der neue Prozess oeffnet und fuellt nichts neu (Nachtrag §4 Schritt 6): Die
    Sitzung endet mit `browser_absturz`, das offene `fuellen` findet keine Sitzung."""
    w = _selbst_im_fenster(u)
    _hindernis_geloest(u)

    def browser_weg():
        raise TargetClosedError("Target page, context or browser has been closed")

    u.welt.beim_felder_lesen = browser_weg
    with pytest.raises(TargetClosedError):
        _jetzt_ausfuellen(u, w)
    assert u.arten() == ["selbst_bewerben", "im_fenster"]
    assert _zustand(u)["letzter_befehl"] == 1

    neu = u.neustart()
    neu.schritt()

    ende = [(m.art, m.fehler) for m, _, _ in u.meldungen_von()[2:]]
    assert ende == [("sitzung_ende", "browser_absturz"), ("sitzung_ende", "keine_sitzung")]
    assert u.fabrik.kontexte == []  # kein Browser: nichts neu geoeffnet oder gefuellt
    assert _zustand(u)["letzter_befehl"] == 2
    neu.schritt()
    assert len(u.arten()) == 4
    assert u.fabrik.kontexte == []
