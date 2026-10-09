"""Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier (portfolio-data.json).

Das Dossier misst, statt zu übernehmen (je Zahl Quelle und Befehl). Trotzdem
landet alles nur als Entwurf: bestaetigt: false, darf_ins_anschreiben: false,
rolle/status: offen. Welche Zählweise gilt und was in Bewerbungen darf,
entscheidet Felix. Vorhandene Dateien werden nie überschrieben — was er
bestätigt hat, bleibt. Alle Entwürfe werden vor dem ersten Schreiben geprüft;
ist einer fehlerhaft, entsteht keine Datei.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from bewerbung.portfolio import OFFEN, PortfolioError, Projekt, aus_text, zu_text

_SLUG = re.compile(r"[a-z0-9_][a-z0-9_-]*")
_Metrik = tuple[str, str, str]  # (Wert, Bezeichnung, Quelle)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "-", name.casefold()).strip("-")


def _text(wert: Any, wo: str) -> str:
    """Freitext: fehlt (None) heisst leer, alles andere muss Text sein."""
    if wert is None:
        return ""
    if not isinstance(wert, str):
        raise PortfolioError(f"{wo} muss Text sein, nicht {wert!r}")
    return wert


def _texte(wert: Any, wo: str) -> tuple[str, ...]:
    """Liste aus Text. Nicht-Text-Eintraege werden abgelehnt, nicht umgewandelt."""
    if wert is None:
        return ()
    if not isinstance(wert, list):
        raise PortfolioError(f"{wo} muss eine Liste sein")
    for i, eintrag in enumerate(wert):
        if not isinstance(eintrag, str):
            raise PortfolioError(f"{wo}[{i}] muss Text sein, nicht {eintrag!r}")
    return tuple(wert)


def _objekte(wert: Any, wo: str) -> list[dict]:
    if wert is None:
        return []
    if not isinstance(wert, list) or not all(isinstance(e, dict) for e in wert):
        raise PortfolioError(f"{wo} muss eine Liste von Objekten sein")
    return wert


def _objekt(wert: Any, wo: str) -> dict:
    if wert is None:
        return {}
    if not isinstance(wert, dict):
        raise PortfolioError(f"{wo} muss ein Objekt sein")
    return wert


def _zahl_oder_text(wert: Any, wo: str) -> str:
    if isinstance(wert, bool) or not isinstance(wert, (str, int, float)):
        raise PortfolioError(f"{wo} muss Text oder Zahl sein, nicht {wert!r}")
    return str(wert)


def _gueltige_url(wert: Any) -> bool:
    return isinstance(wert, str) and bool(wert.strip())


def _url(wert: Any, wo: str) -> str:
    if not _gueltige_url(wert):
        raise PortfolioError(f"{wo} hat keine gültige URL")
    return wert


def _metriken(wert: Any) -> list[_Metrik]:
    """Messwerte ohne Wert entfallen, statt 'None' in die Entwürfe zu schreiben."""
    metriken: list[_Metrik] = []
    for m in _objekte(wert, "metrics"):
        if m.get("value") is None:
            continue
        metriken.append((
            _zahl_oder_text(m["value"], "metrics.value"),
            _text(m.get("label_en"), "metrics.label_en"),
            _text(m.get("source"), "metrics.source"),
        ))
    return metriken


def _messwerte(metriken: list[_Metrik]) -> tuple[str, ...]:
    return tuple(f"{wert} — {label}" for wert, label, _ in metriken)


def _quellen(metriken: list[_Metrik]) -> str:
    return "\n".join(f"- {label}: `{quelle}`" for _, label, quelle in metriken)


def _punkte(zeilen: Iterable[str]) -> str:
    return "\n".join(f"- {z}" for z in zeilen)


def _entwurf(*, slug: str, name: str, quelle: str, technik=(), ergebnis=(), belege=(),
             nicht_behaupten=(), abschnitte: dict[str, str]) -> Projekt:
    return Projekt(
        slug=slug, name=name, bestaetigt=False, darf_ins_anschreiben=False,
        rolle=OFFEN, status=OFFEN, technik=tuple(technik), ergebnis=tuple(ergebnis),
        belege=tuple(belege), quelle=quelle, nicht_behaupten=tuple(nicht_behaupten),
        abschnitte=abschnitte,
    )


def _primaer(p: dict, quelle: str) -> Projekt:
    metriken = _metriken(p.get("metrics"))
    belege: list[str] = []
    nicht_oeffentlich: list[str] = []
    for link in _objekte(p.get("links"), "links"):
        if link.get("public") is True:
            label = _text(link.get("label"), "links.label")
            belege.append(_url(link.get("url"), f"öffentlicher Link '{label}'"))
        elif _gueltige_url(link.get("url")):
            nicht_oeffentlich.append(link["url"])
    return _entwurf(
        slug=_text(p.get("slug"), "slug"), name=_text(p.get("name"), "name"), quelle=quelle,
        technik=_texte(p.get("stack"), "stack"), ergebnis=_messwerte(metriken),
        belege=belege, nicht_behaupten=_texte(p.get("do_not_claim"), "do_not_claim"),
        abschnitte={
            "Problem": _text(p.get("description_en"), "description_en"),
            "Was gebaut wurde": _punkte(_texte(p.get("highlights_en"), "highlights_en")),
            "Architektur laut Dossier": _text(p.get("architecture_en"), "architecture_en"),
            "Rolle laut Dossier": _text(p.get("role_en"), "role_en"),
            "Status laut Dossier": _text(p.get("status"), "status"),
            "Zeitraum": _text(p.get("period"), "period"),
            "Lizenz": _text(p.get("license"), "license"),
            "Nicht öffentliche Links (nicht verlinken)": _punkte(nicht_oeffentlich),
            "Quellen der Messwerte": _quellen(metriken),
        },
    )


def _sekundaer(s: dict, quelle: str) -> Projekt:
    name = _text(s.get("name"), "name")
    metriken = _metriken(s.get("metrics"))
    belege = [_url(s.get("url"), "öffentliches Projekt")] if s.get("public") is True else []
    return _entwurf(
        slug=_slug(name), name=name, quelle=quelle,
        ergebnis=_messwerte(metriken), belege=belege,
        nicht_behaupten=_texte(s.get("do_not_claim"), "do_not_claim"),
        abschnitte={
            "Problem": _text(s.get("tagline_en"), "tagline_en"),
            "Was gebaut wurde": "",
            "Status laut Dossier": _text(s.get("status"), "status"),
            "Zeitraum": _text(s.get("period"), "period"),
            "Quellen der Messwerte": _quellen(metriken),
        },
    )


def _repo_messwerte(r: dict) -> tuple[str, ...]:
    werte: list[str] = []
    for schluessel, label in (("commits", "Commits"), ("contributors", "Mitwirkende"), ("stars", "Sterne")):
        if r.get(schluessel) is not None:
            werte.append(f"{_zahl_oder_text(r[schluessel], schluessel)} — {label}")
    return tuple(werte)


def _repo(r: dict, quelle: str) -> Projekt:
    name = _text(r.get("name"), "name")
    sprache = _text(r.get("language"), "language")
    return _entwurf(
        slug=_slug(name), name=name, quelle=quelle,
        technik=[sprache] if sprache else [],
        ergebnis=_repo_messwerte(r),
        belege=[_url(r.get("url"), "Repo")],
        abschnitte={
            "Problem": _text(r.get("why_en"), "why_en"),
            "Was gebaut wurde": "",
            "Lizenz": _text(r.get("license"), "license"),
            "Letzter Push": _text(r.get("last_push"), "last_push"),
        },
    )


def _eintrag(roh: dict, baue: Callable[[dict, str], Projekt], quelle: str) -> Projekt:
    try:
        return baue(roh, quelle)
    except PortfolioError as exc:
        anzeige = roh.get("name") or roh.get("slug") or "?"
        raise PortfolioError(f"Dossier-Eintrag '{anzeige}': {exc}") from exc


def projekte_aus_dossier(daten: dict, *, stand: str) -> list[Projekt]:
    if not isinstance(daten, dict):
        raise PortfolioError("Dossier muss ein JSON-Objekt sein")
    quelle = f"Portfolio-Dossier (portfolio-data.json), Stand {stand}"
    projekte: list[Projekt] = []
    gesehen: set[str] = set()

    def aufnehmen(projekt: Projekt) -> None:
        if projekt.slug not in gesehen:
            gesehen.add(projekt.slug)
            projekte.append(projekt)

    for p in _objekte(daten.get("projects"), "projects"):
        aufnehmen(_eintrag(p, _primaer, quelle))
    for s in _objekte(daten.get("secondary_projects"), "secondary_projects"):
        aufnehmen(_eintrag(s, _sekundaer, quelle))
    extra = _objekt(daten.get("extra"), "extra")
    for r in _objekte(extra.get("top_public_repos"), "top_public_repos"):
        aufnehmen(_eintrag(r, _repo, quelle))
    return projekte


def _pruefe(projekt: Projekt) -> None:
    """Ein Entwurf braucht einen gültigen Dateinamen und muss den Reader bestehen."""
    anzeige = projekt.name or projekt.slug or "?"
    if not _SLUG.fullmatch(projekt.slug):
        raise PortfolioError(
            f"Dossier-Eintrag '{anzeige}': slug '{projekt.slug}' ist kein gültiger "
            "Dateiname (erlaubt: a-z, 0-9, _ und -)"
        )
    try:
        aus_text(zu_text(projekt))
    except PortfolioError as exc:
        raise PortfolioError(f"Dossier-Eintrag '{anzeige}': {exc}") from exc


def importiere(dossier: Path, ziel: Path, *, stand: str) -> tuple[list[Path], list[Path]]:
    try:
        text = dossier.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PortfolioError(f"{dossier.name}: keine UTF-8-Datei") from exc
    projekte = projekte_aus_dossier(json.loads(text), stand=stand)
    for projekt in projekte:
        _pruefe(projekt)
    ziel.mkdir(parents=True, exist_ok=True)
    geschrieben: list[Path] = []
    uebersprungen: list[Path] = []
    for projekt in projekte:
        pfad = ziel / f"{projekt.slug}.md"
        try:
            with pfad.open("x", encoding="utf-8", newline="\n") as datei:
                datei.write(zu_text(projekt))
        except FileExistsError:
            uebersprungen.append(pfad)
            continue
        geschrieben.append(pfad)
    return geschrieben, uebersprungen
