"""Portfolio-Projekte als Dateien in profil/portfolio/.

Jede Datei hat einen YAML-Kopf zwischen zwei '---'-Zeilen und darunter
Abschnitte mit '## Überschrift'. Nur Projekte mit bestaetigt: true UND
darf_ins_anschreiben: true fliessen in Anschreiben, Faktencheck und cv.md
(siehe fakten.py, cv_export.py). Entwürfe aus dem Dossier-Import stehen auf
bestaetigt: false, rolle/status: offen — bestätigen darf nur Felix.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from bewerbung.profil import ProfileError

ROLLEN = ("allein", "team", "angeleitet")
STATUS = ("produktiv", "prototyp", "abgebrochen")
OFFEN = "offen"
PFLICHT_ABSCHNITTE = ("Problem", "Was gebaut wurde")
_PFLICHT_KOPF = (
    "slug", "name", "bestaetigt", "darf_ins_anschreiben", "rolle", "status",
    "technik", "ergebnis", "belege", "quelle",
)
_KOPF = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
_ABSCHNITT = re.compile(r"^## (.+?)[ \t]*$", re.M)


class PortfolioError(ProfileError):
    """Eine Projektdatei ist unvollständig oder falsch aufgebaut.

    Gehört zur Fehlerfamilie von profil.ProfileError, damit Aufrufer von
    fakten.korpus() und fakten.verbotene_formulierungen() nur eine
    Ausnahme fangen müssen."""


@dataclass(frozen=True)
class Projekt:
    slug: str
    name: str
    bestaetigt: bool
    darf_ins_anschreiben: bool
    rolle: str
    status: str
    technik: tuple[str, ...]
    ergebnis: tuple[str, ...]
    belege: tuple[str, ...]
    quelle: str
    nicht_behaupten: tuple[str, ...] = ()
    verbotene_formulierungen: tuple[str, ...] = ()
    abschnitte: dict[str, str] = field(default_factory=dict)


def _text(kopf: dict, key: str) -> str:
    wert = kopf[key]
    if not isinstance(wert, str) or not wert.strip():
        raise PortfolioError(f"{key} muss ein nicht leerer Text sein")
    return wert


def _liste(kopf: dict, key: str) -> tuple[str, ...]:
    wert = kopf.get(key)
    if wert is None:
        return ()
    if not isinstance(wert, list):
        raise PortfolioError(f"{key} muss eine Liste sein")
    for i, eintrag in enumerate(wert):
        if not isinstance(eintrag, str):
            raise PortfolioError(f"{key}[{i}] muss Text sein — Wert in Anführungszeichen setzen")
    return tuple(wert)


def _wahrheitswert(kopf: dict, key: str) -> bool:
    # Ein String wie "ja" waere in Python wahr — als Bestätigung darf er
    # trotzdem nicht durchgehen. Nur echtes YAML true/false zählt.
    wert = kopf[key]
    if not isinstance(wert, bool):
        raise PortfolioError(f"{key} muss true oder false sein, nicht {wert!r}")
    return wert


def _auswahl(kopf: dict, key: str, erlaubt: tuple[str, ...]) -> str:
    # Gross-/Kleinschreibung ist egal ("Prototyp"), gespeichert wird die
    # kanonische Kleinschreibung.
    roh = str(kopf[key])
    wert = roh.strip().casefold()
    moegliche = (*erlaubt, OFFEN)
    if wert not in moegliche:
        raise PortfolioError(f"{key} unbekannt: {roh} — erlaubt: {', '.join(moegliche)}")
    return wert


def _abschnitte(text: str) -> dict[str, str]:
    teile = _ABSCHNITT.split(text)
    # teile = [vorspann, titel1, inhalt1, titel2, inhalt2, ...]
    return {teile[i].strip(): teile[i + 1].strip() for i in range(1, len(teile) - 1, 2)}


def aus_text(text: str) -> Projekt:
    text = text.replace("\r\n", "\n").removeprefix("\ufeff")
    treffer = _KOPF.match(text)
    if not treffer:
        raise PortfolioError("YAML-Kopf zwischen zwei '---'-Zeilen fehlt")
    try:
        kopf = yaml.safe_load(treffer.group(1)) or {}
    except yaml.YAMLError as exc:
        raise PortfolioError(f"YAML-Kopf nicht lesbar: {getattr(exc, 'problem', None) or exc}") from exc
    if not isinstance(kopf, dict):
        raise PortfolioError("YAML-Kopf muss eine Zuordnung sein")
    for key in _PFLICHT_KOPF:
        if key not in kopf:
            raise PortfolioError(f"Feld fehlt: {key}")
    rolle = _auswahl(kopf, "rolle", ROLLEN)
    status = _auswahl(kopf, "status", STATUS)
    abschnitte = _abschnitte(treffer.group(2))
    projekt = Projekt(
        slug=_text(kopf, "slug"),
        name=_text(kopf, "name"),
        bestaetigt=_wahrheitswert(kopf, "bestaetigt"),
        darf_ins_anschreiben=_wahrheitswert(kopf, "darf_ins_anschreiben"),
        rolle=rolle,
        status=status,
        technik=_liste(kopf, "technik"),
        ergebnis=_liste(kopf, "ergebnis"),
        belege=_liste(kopf, "belege"),
        quelle=_text(kopf, "quelle"),
        nicht_behaupten=_liste(kopf, "nicht_behaupten"),
        verbotene_formulierungen=_liste(kopf, "verbotene_formulierungen"),
        abschnitte=abschnitte,
    )
    if projekt.bestaetigt:
        if OFFEN in (projekt.rolle, projekt.status):
            raise PortfolioError("bestaetigt: true verlangt rolle und status ohne 'offen'")
        for titel in PFLICHT_ABSCHNITTE:
            if not abschnitte.get(titel):
                raise PortfolioError(f"bestaetigt: true verlangt den Abschnitt '## {titel}'")
    return projekt


def zu_text(projekt: Projekt) -> str:
    kopf = {
        "slug": projekt.slug,
        "name": projekt.name,
        "bestaetigt": projekt.bestaetigt,
        "darf_ins_anschreiben": projekt.darf_ins_anschreiben,
        "rolle": projekt.rolle,
        "status": projekt.status,
        "technik": list(projekt.technik),
        "ergebnis": list(projekt.ergebnis),
        "belege": list(projekt.belege),
        "nicht_behaupten": list(projekt.nicht_behaupten),
        "verbotene_formulierungen": list(projekt.verbotene_formulierungen),
        "quelle": projekt.quelle,
    }
    teile = ["---", yaml.safe_dump(kopf, allow_unicode=True, sort_keys=False, width=100).rstrip(), "---", ""]
    for titel, inhalt in projekt.abschnitte.items():
        teile += [f"## {titel}", "", inhalt, ""]
    return "\n".join(teile)


def lies_projekt(pfad: Path) -> Projekt:
    try:
        text = pfad.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PortfolioError(f"{pfad.name}: keine UTF-8-Datei — bitte als UTF-8 speichern") from exc
    try:
        return aus_text(text)
    except PortfolioError as exc:
        raise PortfolioError(f"{pfad.name}: {exc}") from exc


def lade_portfolio(ordner: Path) -> list[Projekt]:
    if not ordner.is_dir():
        return []
    projekte: dict[str, tuple[Projekt, str]] = {}
    for pfad in sorted(ordner.glob("*.md")):
        projekt = lies_projekt(pfad)
        if projekt.slug in projekte:
            raise PortfolioError(
                f"slug doppelt: {projekt.slug} ({projekte[projekt.slug][1]}, {pfad.name})"
            )
        projekte[projekt.slug] = (projekt, pfad.name)
    return [projekte[slug][0] for slug in sorted(projekte)]
