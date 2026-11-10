"""Feldbeschreiber aus einem HTML-Formular lesen.

Bewusst ohne Browser und ohne Netz: Was ein Formular verlangt, steht im
Markup. Diese Trennung haelt den groessten Teil der Portalarbeit testbar,
ohne Playwright zu starten.
"""

from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser

_EINGABE = {"input", "select", "textarea"}
_UEBERSPRINGEN = {"script", "style"}
_VERSTECKT = {"hidden", "submit", "button", "reset", "image"}


@dataclass(frozen=True)
class Feld:
    """Ein Formularfeld, so wie die Seite es beschreibt."""

    feld_id: str
    name: str
    label: str
    typ: str
    pflicht: bool
    optionen: tuple[str, ...]
    autocomplete: str = ""


class _FormularLeser(HTMLParser):
    def __init__(self, nur_in_form: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.felder: list[Feld] = []
        self.labels: dict[str, str] = {}
        self._label_fuer: str | None = None
        self._label_text: list[str] = []
        self._suppress = 0
        self._select: dict | None = None
        self._optionen: list[str] = []
        self._option_text: list[str] | None = None
        # Zaehlt die offenen <form>-Ebenen. Nur wenn er groesser als null ist,
        # steht das gerade gelesene Feld wirklich in einem Formular.
        self._nur_in_form = nur_in_form
        self._form_tiefe = 0

    # -- Beschriftungen ----------------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        werte = dict(attrs)
        if tag in _UEBERSPRINGEN:
            self._suppress += 1
            return
        if self._suppress:
            return
        if tag == "form":
            self._form_tiefe += 1
        elif tag == "label":
            self._label_fuer = werte.get("for")
            self._label_text = []
        elif tag == "input":
            typ = (werte.get("type") or "text").casefold()
            if typ in _VERSTECKT:
                return
            self._merke(werte, typ, ())
        elif tag == "textarea":
            self._merke(werte, "textarea", ())
        elif tag == "select":
            self._select = werte
            self._optionen = []
        elif tag == "option" and self._select is not None:
            self._option_text = []

    def handle_data(self, data: str) -> None:
        if self._suppress:
            return
        if self._option_text is not None:
            self._option_text.append(data)
        elif self._label_fuer is not None:
            self._label_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in _UEBERSPRINGEN and self._suppress:
            self._suppress -= 1
            return
        if self._suppress:
            return
        if tag == "form":
            self._form_tiefe = max(0, self._form_tiefe - 1)
        elif tag == "label" and self._label_fuer is not None:
            text = " ".join("".join(self._label_text).split())
            self.labels[self._label_fuer] = text.rstrip(" *").strip()
            self._label_fuer = None
        elif tag == "option" and self._option_text is not None:
            self._optionen.append(" ".join("".join(self._option_text).split()))
            self._option_text = None
        elif tag == "select" and self._select is not None:
            self._merke(self._select, "select", tuple(self._optionen))
            self._select = None
            self._optionen = []

    def _merke(self, werte: dict, typ: str, optionen: tuple[str, ...]) -> None:
        if self._nur_in_form and not self._form_tiefe:
            return
        feld_id = werte.get("id") or werte.get("name") or ""
        if not feld_id:
            return
        self.felder.append(
            Feld(
                feld_id=feld_id,
                name=werte.get("name") or "",
                label="",
                typ=typ,
                pflicht="required" in werte,
                optionen=optionen,
                autocomplete=(werte.get("autocomplete") or "").strip().casefold(),
            )
        )


def felder_aus_html(raw: str, *, nur_in_form: bool = False) -> list[Feld]:
    """Liest alle sichtbaren Eingabefelder samt Beschriftung.

    Versteckte Felder und Knoepfe bleiben draussen: Sie sind nichts, was ein
    Mensch ausfuellen wuerde, und wuerden die Zuordnung nur verrauschen.

    Mit ``nur_in_form=True`` zaehlen ausschliesslich Felder zwischen ``<form>``
    und ``</form>``. Wer entscheiden will, *ob* eine Seite ein Formular traegt,
    braucht diese Grenze: Ein loses ``<input name="resume">`` in einem Such-
    Widget ist kein Bewerbungsformular. Wer ein bereits gefundenes Formular
    ausfuellen will, nimmt die Voreinstellung und liest alles."""
    leser = _FormularLeser(nur_in_form=nur_in_form)
    leser.feed(raw)
    return [
        Feld(
            feld_id=f.feld_id,
            name=f.name,
            label=leser.labels.get(f.feld_id, ""),
            typ=f.typ,
            pflicht=f.pflicht,
            optionen=f.optionen,
            autocomplete=f.autocomplete,
        )
        for f in leser.felder
    ]
