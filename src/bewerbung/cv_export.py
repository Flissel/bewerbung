"""cv.md für career-ops aus profil/ erzeugen — nie von Hand pflegen.

Quellen: profil/master.yaml (Kontakt, Position, Kurzprofil, Stationen,
weitere Tätigkeiten, Ausbildung, Kenntnisse, Sprachen) und die bestätigten
Projekte aus profil/portfolio/ mit darf_ins_anschreiben: true. Adresse,
Geburtsdatum und andere Kontaktfelder ausser Ort, E-Mail, Telefon und GitHub
stehen nicht im Ergebnis.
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


def _ort(adresse: str) -> str:
    treffer = re.search(r"\b\d{5}\s+(.+?)\s*$", adresse or "")
    return treffer.group(1) if treffer else ""


def _zeitraum(von, bis) -> str:
    if von and bis:
        return f"{von} – {bis}"
    if von:
        return f"seit {von}"
    return ""


def _kopf(master: dict) -> list[str]:
    kontakt = master["kontakt"]
    zeilen = [f"# Lebenslauf — {kontakt['name']}", "", KOPF_HINWEIS, ""]
    if ort := _ort(kontakt.get("adresse", "")):
        zeilen.append(f"**Ort:** {ort}")
    zeilen.append(f"**E-Mail:** {kontakt['email']}")
    zeilen.append(f"**Telefon:** {kontakt['telefon']}")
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
    for s in master.get("stationen", []):
        ort = f" — {s['ort']}" if s.get("ort") else ""
        zeilen.append(f"### {s['firma']}{ort}")
        zeilen.append(f"**{s['rolle']}** · {_zeitraum(s['von'], s.get('bis'))}")
        zeilen.append("")
        zeilen += [f"- {a}" for a in s.get("aufgaben") or []]
        zeilen.append("")
    for t in master.get("weitere_taetigkeiten") or []:
        if t.get("im_lebenslauf") is False:
            continue
        zeilen.append(f"### {t['rolle']}")
        details = "; ".join(str(t[k]) for k in ("art", "orte", "dauer_je_einsatz") if t.get(k))
        if details:
            zeilen.append(f"*{details}*")
        zeilen.append("")
    return zeilen


def _ausbildung(master: dict) -> list[str]:
    zeilen = ["## Ausbildung", ""]
    for a in master.get("ausbildung", []):
        teile = [f"**{a['titel']}** — {a['institution']}", _zeitraum(a.get("von"), a.get("bis")),
                 a.get("abschluss") or "ohne Abschluss"]
        zeile = "- " + " · ".join(t for t in teile if t)
        if a.get("hinweis"):
            zeile += f" ({a['hinweis']})"
        zeilen.append(zeile)
    zeilen.append("")
    return zeilen


def cv_markdown(master: dict, projekte: list[Projekt]) -> str:
    sichtbar = [p for p in projekte if p.bestaetigt and p.darf_ins_anschreiben]
    if not sichtbar:
        raise CvExportError(
            "Keine bestätigten Projekte mit darf_ins_anschreiben: true — erst profil/portfolio/ bestätigen"
        )
    zeilen = _kopf(master) + _projekte(sichtbar) + _berufserfahrung(master) + _ausbildung(master)
    zeilen += ["## Kenntnisse", "", ", ".join(str(s) for s in master.get("skills", [])), "", "## Sprachen", ""]
    zeilen += [f"- {s['sprache']}: {s['niveau']}" for s in master.get("sprachen", [])]
    return "\n".join(zeilen) + "\n"
