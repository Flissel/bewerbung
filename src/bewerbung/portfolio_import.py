"""Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier (portfolio-data.json).

Das Dossier misst, statt zu übernehmen (je Zahl Quelle und Befehl). Trotzdem
landet alles nur als Entwurf: bestaetigt: false, darf_ins_anschreiben: false,
rolle/status: offen. Welche Zählweise gilt und was in Bewerbungen darf,
entscheidet Felix. Vorhandene Dateien werden nie überschrieben — was er
bestätigt hat, bleibt.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from bewerbung.portfolio import OFFEN, Projekt, zu_text


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "-", name.casefold()).strip("-")


def _messwerte(metrics: list[dict] | None) -> tuple[str, ...]:
    return tuple(f"{m['value']} — {m['label_en']}" for m in metrics or [])


def _quellen(metrics: list[dict] | None) -> str:
    return "\n".join(f"- {m['label_en']}: `{m['source']}`" for m in metrics or [])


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


def projekte_aus_dossier(daten: dict, *, stand: str) -> list[Projekt]:
    quelle = f"Portfolio-Dossier (portfolio-data.json), Stand {stand}"
    projekte: list[Projekt] = []
    gesehen: set[str] = set()

    def aufnehmen(projekt: Projekt) -> None:
        if projekt.slug not in gesehen:
            gesehen.add(projekt.slug)
            projekte.append(projekt)

    for p in daten.get("projects", []):
        links = p.get("links", [])
        aufnehmen(_entwurf(
            slug=p["slug"], name=p["name"], quelle=quelle,
            technik=p.get("stack", []), ergebnis=_messwerte(p.get("metrics")),
            belege=[l["url"] for l in links if l.get("public")],
            nicht_behaupten=p.get("do_not_claim", []),
            abschnitte={
                "Problem": p.get("description_en", ""),
                "Was gebaut wurde": _punkte(p.get("highlights_en", [])),
                "Architektur laut Dossier": p.get("architecture_en", ""),
                "Rolle laut Dossier": p.get("role_en", ""),
                "Status laut Dossier": p.get("status", ""),
                "Zeitraum": p.get("period", ""),
                "Lizenz": p.get("license", ""),
                "Nicht öffentliche Links (nicht verlinken)": _punkte(
                    l["url"] for l in links if not l.get("public")
                ),
                "Quellen der Messwerte": _quellen(p.get("metrics")),
            },
        ))

    for s in daten.get("secondary_projects", []):
        aufnehmen(_entwurf(
            slug=_slug(s["name"]), name=s["name"], quelle=quelle,
            ergebnis=_messwerte(s.get("metrics")),
            belege=[s["url"]] if s.get("public") and s.get("url") else [],
            nicht_behaupten=s.get("do_not_claim", []),
            abschnitte={
                "Problem": s.get("tagline_en", ""),
                "Was gebaut wurde": "",
                "Status laut Dossier": s.get("status", ""),
                "Zeitraum": s.get("period", ""),
                "Quellen der Messwerte": _quellen(s.get("metrics")),
            },
        ))

    for r in (daten.get("extra") or {}).get("top_public_repos", []):
        aufnehmen(_entwurf(
            slug=_slug(r["name"]), name=r["name"], quelle=quelle,
            technik=[r["language"]] if r.get("language") else [],
            ergebnis=(f"{r['commits']} — Commits", f"{r['contributors']} — Mitwirkende", f"{r['stars']} — Sterne"),
            belege=[r["url"]] if r.get("url") else [],
            abschnitte={
                "Problem": r.get("why_en", ""),
                "Was gebaut wurde": "",
                "Lizenz": r.get("license") or "",
                "Letzter Push": r.get("last_push") or "",
            },
        ))
    return projekte


def importiere(dossier: Path, ziel: Path, *, stand: str) -> tuple[list[Path], list[Path]]:
    daten = json.loads(dossier.read_text(encoding="utf-8"))
    ziel.mkdir(parents=True, exist_ok=True)
    geschrieben: list[Path] = []
    uebersprungen: list[Path] = []
    for projekt in projekte_aus_dossier(daten, stand=stand):
        pfad = ziel / f"{projekt.slug}.md"
        if pfad.exists():
            uebersprungen.append(pfad)
            continue
        pfad.write_text(zu_text(projekt), encoding="utf-8", newline="\n")
        geschrieben.append(pfad)
    return geschrieben, uebersprungen
