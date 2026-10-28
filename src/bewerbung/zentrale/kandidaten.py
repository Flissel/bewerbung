"""Kandidatendateien des Job-Scrapers lesen (H2).

Der Job-Scraper (`deploy/bot/job-scraper`) legt je Lauf eine Datei
`scraper-daten/kandidaten/<JJJJMMTT>T<HHMMSS>Z.jsonl` an, eine Stelle je Zeile.
Der Container `agent` sieht den Ordner nur lesend. Dieses Modul liest ihn,
ohne etwas zu veraendern; die Anzeige kommt von hier und nie von Hermes.

Was nicht stimmt, wird uebersprungen und gezaehlt, nicht geraten: eine Zeile
ohne Adresse, Firma, Titel oder Anzeigentext ist keine Kandidatin (der Scraper
setzt `jd_text` auf `null`, wenn er keinen Text fand). Ebenso eine Zeile, die
`aufnahme.Kandidat` nie annehmen wuerde (Titel oder Anzeige zu lang, Firma ohne
erkennbaren Namen): Sie wird gar nicht erst angeboten, statt spaeter bei der
Bewertung zu scheitern.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from bewerbung.zentrale.aufnahme import (
    _MAX_ROLLE,
    MAX_ANZEIGE_ZEICHEN,
    _firmenschluessel,
    job_id_fuer,
)

_LOG = logging.getLogger(__name__)

# Der Stempel steht fuer den Lauf des Scrapers; andere Namen im Ordner sind fremd.
_DATEINAME = re.compile(r"(\d{4})(\d{2})(\d{2})T\d{6}Z\.jsonl", re.ASCII)


@dataclass(frozen=True)
class KandidatenZeile:
    """Eine Stelle aus einer Kandidatendatei. `kandidat_id` ist die `job_id` der
    Zentrale (`job_id_fuer(url)`), unter der sie spaeter Job, Ranking und
    Bewerbung bekommt. Fremdtext sind alle Felder ausser `kandidat_id`."""

    kandidat_id: str
    url: str
    firma: str
    titel: str
    ort: str
    quelle: str
    vermittler: bool | None
    gefunden_am: str
    jd_text: str


def _dateien(ordner: Path, fruehestens: date) -> list[Path]:
    """Die Kandidatendateien ab `fruehestens`, neueste zuerst. Ein Ordner, der fehlt oder
    sich nicht lesen laesst, ist ein `OSError` (`lesen` meldet ihn)."""
    eintraege = list(ordner.iterdir())
    treffer: list[Path] = []
    for eintrag in eintraege:
        passt = _DATEINAME.fullmatch(eintrag.name)
        if passt is None:
            continue
        try:
            tag = date(int(passt.group(1)), int(passt.group(2)), int(passt.group(3)))
        except ValueError:
            continue
        if tag >= fruehestens and eintrag.is_file():
            treffer.append(eintrag)
    # Die Namen sind Zeitstempel: absteigend sortiert ist die neueste Datei vorn.
    return sorted(treffer, key=lambda pfad: pfad.name, reverse=True)


def _text(roh: dict[str, object], name: str) -> str:
    wert = roh.get(name)
    return wert if isinstance(wert, str) else ""


def _zeile(roh: dict[str, object]) -> KandidatenZeile | None:
    """Die Kandidatin, oder None, wenn ein Pflichtfeld fehlt."""
    url = _text(roh, "url").strip()
    firma = _text(roh, "firma").strip()
    titel = _text(roh, "titel").strip()
    jd_text = _text(roh, "jd_text")
    if not url.startswith(("https://", "http://")) or not firma or not titel or not jd_text.strip():
        return None
    try:
        kandidat_id = job_id_fuer(url)
    except ValueError:
        return None
    vermittler = roh.get("vermittler")
    return KandidatenZeile(
        kandidat_id=kandidat_id,
        url=url,
        firma=firma,
        titel=titel,
        ort=_text(roh, "ort").strip(),
        quelle=_text(roh, "quelle").strip(),
        vermittler=vermittler if isinstance(vermittler, bool) else None,
        gefunden_am=_text(roh, "gefunden_am").strip(),
        jd_text=jd_text,
    )


def _brauchbar(zeile: KandidatenZeile) -> bool:
    """Ob `aufnahme.Kandidat` die Stelle annehmen wuerde - dieselben Grenzen."""
    return (
        len(zeile.titel) <= _MAX_ROLLE
        and bool(_firmenschluessel(zeile.firma))
        and len(zeile.jd_text) <= MAX_ANZEIGE_ZEICHEN
    )


def lesen(
    ordner: Path, *, heute: date, tage: int = 14
) -> tuple[list[KandidatenZeile], dict[str, int]]:
    """Die Kandidaten der letzten `tage` Tage, neueste Datei zuerst.

    Gelesen werden nur Dateien nach dem Muster des Scrapers, deren Datum
    mindestens `heute - tage` ist. Unlesbare Zeilen (kein JSON-Objekt) werden
    uebersprungen und nirgends gezaehlt. Die Zaehler:

    - `gelesen`: Zeilen, die ein JSON-Objekt waren;
    - `ohne_pflichtfelder`: davon ohne gueltige `url` (http/https), `firma`,
      `titel` oder `jd_text`;
    - `unbrauchbar`: davon mit allen Pflichtfeldern, aber so, dass `Kandidat` sie
      abwiese (Titel ueber 300 Zeichen, Anzeige ueber 50 000, Firma ohne
      erkennbaren Namen). Eine solche neuere Zeile verdraengt keine brauchbare
      aeltere Fassung derselben Stelle;
    - `doppelt`: davon eine Stelle, die schon aus einer neueren Datei (oder
      weiter oben in derselben) vorliegt. Die erste Fundstelle gewinnt, also die
      neueste.

    Ein fehlender oder unlesbarer Ordner sieht sonst aus wie "keine neuen Stellen".
    Darum steht er im Protokoll (Pfad und Fehlertyp, nie Inhalt) und im Zaehler
    `ordner_unlesbar: 1`; eine einzelne Datei, die sich nicht lesen laesst, zaehlt in
    `datei_unlesbar`. Beide Zaehler gibt es nur, wenn so etwas vorkam.
    """
    zaehler = {"gelesen": 0, "ohne_pflichtfelder": 0, "unbrauchbar": 0, "doppelt": 0}
    zeilen: list[KandidatenZeile] = []
    gesehen: set[str] = set()
    try:
        dateien = _dateien(ordner, heute - timedelta(days=tage))
    except OSError as fehler:
        _LOG.warning("Kandidatenordner nicht lesbar: %s (%s)", ordner, type(fehler).__name__)
        zaehler["ordner_unlesbar"] = 1
        dateien = []
    for datei in dateien:
        try:
            # Zeilen nur an "\n" trennen: JSON-Text darf U+2028 und Verwandte
            # enthalten, die str.splitlines() mitten im Wert zerschneiden wuerde.
            inhalt = datei.read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError as fehler:
            _LOG.warning("Kandidatendatei nicht lesbar: %s (%s)", datei, type(fehler).__name__)
            zaehler["datei_unlesbar"] = zaehler.get("datei_unlesbar", 0) + 1
            continue
        for text in inhalt:
            try:
                roh = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if not isinstance(roh, dict):
                continue
            zaehler["gelesen"] += 1
            zeile = _zeile(roh)
            if zeile is None:
                zaehler["ohne_pflichtfelder"] += 1
            elif not _brauchbar(zeile):
                zaehler["unbrauchbar"] += 1
            elif zeile.kandidat_id in gesehen:
                zaehler["doppelt"] += 1
            else:
                gesehen.add(zeile.kandidat_id)
                zeilen.append(zeile)
    return zeilen, zaehler
