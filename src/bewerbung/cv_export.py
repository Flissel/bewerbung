"""cv.md für career-ops aus profil/ erzeugen — nie von Hand pflegen.

Quellen: profil/master.yaml (Kontakt, Position, Kurzprofil, Stationen,
weitere Tätigkeiten, Ausbildung, Kenntnisse, Sprachen) und die bestätigten
Projekte aus profil/portfolio/ mit darf_ins_anschreiben: true. Adresse,
Geburtsdatum und andere Kontaktfelder ausser Ort, E-Mail, Telefon, GitHub und
LinkedIn stehen nicht im Ergebnis.
"""
from __future__ import annotations

import re

from bewerbung.portfolio import Projekt

KOPF_HINWEIS = (
    "<!-- Erzeugt von `bewerbung cv-export` aus profil/. Nicht von Hand ändern"
    " — Änderungen gehören nach profil/. -->"
)


class CvExportError(Exception):
    """Aus dem Profil lässt sich kein vollständiges cv.md erzeugen."""


def _eintrag(wert: object, pfad: str) -> dict:
    # Ein Listeneintrag wie "sprachen: [Deutsch]" ist Text statt Felder und
    # würde sonst mit einem AttributeError (Traceback) abbrechen.
    if not isinstance(wert, dict):
        raise CvExportError(f"{pfad} muss ein Eintrag mit Feldern sein")
    return wert


def _pflicht(eintrag: dict, key: str, pfad: str) -> str:
    wert = _eintrag(eintrag, pfad).get(key)
    if not wert:
        raise CvExportError(f"{pfad}.{key} fehlt")
    return str(wert)


def _ort(adresse: str) -> str:
    # Nur der Ort bis zum Komma/Zeilenende: "Musterstr. 5, 80331 München" und
    # "80331 München, Musterstr. 5" ergeben beide "München", nie die Strasse.
    treffer = re.search(r"\b\d{5}\s+([^,\n]+?)\s*(?:,|\n|$)", adresse or "")
    return treffer.group(1) if treffer else ""


def _zeitraum(von, bis) -> str:
    if von and bis:
        return f"{von} – {bis}"
    if von:
        return f"seit {von}"
    return ""


def _kopf(master: dict) -> list[str]:
    kontakt = master.get("kontakt") or {}
    zeilen = [f"# Lebenslauf — {_pflicht(kontakt, 'name', 'kontakt')}", "", KOPF_HINWEIS, ""]
    if ort := _ort(kontakt.get("adresse") or ""):
        zeilen.append(f"**Ort:** {ort}")
    zeilen.append(f"**E-Mail:** {_pflicht(kontakt, 'email', 'kontakt')}")
    zeilen.append(f"**Telefon:** {_pflicht(kontakt, 'telefon', 'kontakt')}")
    if kontakt.get("github"):
        zeilen.append(f"**GitHub:** {kontakt['github']}")
    if kontakt.get("linkedin"):
        zeilen.append(f"**LinkedIn:** {kontakt['linkedin']}")
    if master.get("position"):
        zeilen.append(f"**Position:** {master['position']}")
    zeilen.append("")
    if master.get("kurzprofil"):
        zeilen += ["## Kurzprofil", "", str(master["kurzprofil"]).strip(), ""]
    return zeilen


def _projekte(projekte: list[Projekt]) -> list[str]:
    zeilen = ["## Projekte", ""]
    for p in projekte:
        zeilen.append(f"### {p.name}")
        zeilen.append(f"*Status: {p.status}; Rolle: {p.rolle}.*")
        if p.belege:
            zeilen.append(p.belege[0])
        zeilen.append("")
        if gebaut := p.abschnitte.get("Was gebaut wurde", "").strip():
            zeilen += [gebaut, ""]
        zeilen += [f"- {e}" for e in p.ergebnis]
        if p.technik:
            zeilen.append(f"- Technik: {', '.join(p.technik)}")
        zeilen.append("")
    return zeilen


def _berufserfahrung(master: dict) -> list[str]:
    zeilen = ["## Berufserfahrung", ""]
    for i, eintrag in enumerate(master.get("stationen", [])):
        pfad = f"stationen[{i}]"
        s = _eintrag(eintrag, pfad)
        ort = f" — {s['ort']}" if s.get("ort") else ""
        zeilen.append(f"### {_pflicht(s, 'firma', pfad)}{ort}")
        zeilen.append(f"**{_pflicht(s, 'rolle', pfad)}** · {_zeitraum(_pflicht(s, 'von', pfad), s.get('bis'))}")
        zeilen.append("")
        zeilen += [f"- {a}" for a in s.get("aufgaben") or []]
        zeilen.append("")
    for i, eintrag in enumerate(master.get("weitere_taetigkeiten") or []):
        pfad = f"weitere_taetigkeiten[{i}]"
        t = _eintrag(eintrag, pfad)
        if t.get("im_lebenslauf") is False:
            continue
        zeilen.append(f"### {_pflicht(t, 'rolle', pfad)}")
        details = "; ".join(str(t[k]) for k in ("art", "orte", "dauer_je_einsatz") if t.get(k))
        if details:
            zeilen.append(f"*{details}*")
        zeilen.append("")
    return zeilen


def _ausbildung(master: dict) -> list[str]:
    zeilen = ["## Ausbildung", ""]
    for i, eintrag in enumerate(master.get("ausbildung", [])):
        pfad = f"ausbildung[{i}]"
        a = _eintrag(eintrag, pfad)
        teile = [f"**{_pflicht(a, 'titel', pfad)}** — {_pflicht(a, 'institution', pfad)}",
                 _zeitraum(a.get("von"), a.get("bis")),
                 a.get("abschluss") or "ohne Abschluss"]
        zeile = "- " + " · ".join(t for t in teile if t)
        if a.get("hinweis"):
            zeile += f" ({a['hinweis']})"
        zeilen.append(zeile)
    zeilen.append("")
    return zeilen


def _sprachen(master: dict) -> list[str]:
    zeilen = []
    for i, eintrag in enumerate(master.get("sprachen", [])):
        pfad = f"sprachen[{i}]"
        s = _eintrag(eintrag, pfad)
        zeilen.append(f"- {_pflicht(s, 'sprache', pfad)}: {_pflicht(s, 'niveau', pfad)}")
    return zeilen


def cv_markdown(master: dict, projekte: list[Projekt]) -> str:
    sichtbar = [p for p in projekte if p.bestaetigt and p.darf_ins_anschreiben]
    if not sichtbar:
        raise CvExportError(
            "Keine bestätigten Projekte mit darf_ins_anschreiben: true — erst profil/portfolio/ bestätigen"
        )
    zeilen = _kopf(master) + _projekte(sichtbar) + _berufserfahrung(master) + _ausbildung(master)
    zeilen += ["## Kenntnisse", "", ", ".join(str(s) for s in master.get("skills", [])), "", "## Sprachen", ""]
    zeilen += _sprachen(master)
    return "\n".join(zeilen) + "\n"
