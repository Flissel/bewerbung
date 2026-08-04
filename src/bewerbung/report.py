from __future__ import annotations

from collections import Counter
from datetime import date

from .filter import Rejection
from .models import Job
from .sources import SourceError

# Diese Regel wird nicht gezaehlt, sondern jede abgelehnte Stelle einzeln mit
# Firma, Titel und Ablehnungsgrund aufgelistet (Abweichung vom urspruenglichen
# Auftrag, siehe report.py-Docstring-Kommentar bei weekly()).
_INDIVIDUAL_LISTING_RULES = {"max_required_years"}


def weekly(
    jobs: list[Job],
    rejected: list[tuple[Job, Rejection]],
    errors: list[SourceError],
    since: date,
    schon_bewertet: int = 0,
    nachfassen: list[dict] | None = None,
) -> str:
    """Wochenreport als Markdown-Text.

    Abweichung vom urspruenglichen Auftrag (angeordnet, nicht optional): Fuer die
    Regel `max_required_years` reicht eine reine Zaehlung nicht aus. Diese Regel
    kann strukturell nicht auflösen, wessen Erfahrung ein Satz wie "mit über 20
    Jahren Branchenerfahrung" meint — die Firma beschreibt sich selbst, oder es
    ist eine Anforderung an Bewerber:innen. An echten Daten wurde genau dieser
    Fehltreffer beobachtet; ein Teil davon ist unvermeidbar. Eine aussortierte
    Stelle sieht der Nutzer nie wieder, sie taucht in keiner Rangliste mehr auf —
    deshalb muss der unvermeidbare Rest wenigstens sichtbar bleiben. Für diese
    eine Regel wird daher jede abgelehnte Stelle einzeln aufgeführt (Firma, Titel,
    Grund), statt nur gezählt. Für alle anderen Regeln (z. B. eine Titel-
    Sperrliste) bleibt die reine Zählung, weil die Ablehnung dort eindeutig ist.
    """
    lines: list[str] = [f"# Stellen seit {since.isoformat()}", ""]

    if errors:
        # Der taegliche Task laeuft mehrfach; derselbe Ausfall steht dann
        # mehrfach identisch in der Fehlerdatei. Ungebuendelt fuellten am
        # 2026-08-04 achtundzwanzig Zeilen den Report, die sechs Ausfaelle
        # beschrieben. Gezaehlt wird, wie oft er auftrat — die Information geht
        # nicht verloren, sie steht nur einmal.
        gebuendelt = Counter(
            (error.source, error.profile, error.message) for error in errors
        )
        lines.append(f"## Quellen mit Fehlern ({len(gebuendelt)})")
        lines.append("")
        for (source, profile, message), anzahl in gebuendelt.most_common():
            wie_oft = f" ({anzahl}× aufgetreten)" if anzahl > 1 else ""
            lines.append(f"- **{source}** [{profile}]{wie_oft}: {message}")
        lines.append("")
        lines.append("Diese Quellen haben nichts geliefert. Das ist kein leeres Ergebnis, sondern ein Ausfall.")
        lines.append("")

    if nachfassen:
        # Faellige Nachfassungen standen bisher nur in der Anleitung. Wer den
        # Report liest, sah sie nicht — und eine Bewerbung ohne Nachfassen
        # verschwindet oft einfach.
        lines.append(f"## Nachfassen fällig ({len(nachfassen)})")
        lines.append("")
        for eintrag in nachfassen:
            firma = eintrag.get("firma") or "(Firma unbekannt)"
            rolle = eintrag.get("rolle") or "-"
            versendet = eintrag.get("versendet_am") or "?"
            lines.append(f"- **{firma}** — {rolle} · versendet {versendet}")
        lines.append("")

    lines.append(f"## Neue Treffer ({len(jobs)})")
    lines.append("")
    if schon_bewertet:
        # Nicht verschweigen, nur nicht wiederholen: sonst wirkt der Report
        # unvollstaendig und niemand weiss, wo die Stellen geblieben sind.
        lines.append(
            f"{schon_bewertet} weitere Stellen sind aus einem früheren Lauf "
            "schon bewertet und hier nicht noch einmal aufgeführt "
            "(`state/ranked.jsonl`)."
        )
        lines.append("")
    if not jobs:
        lines.append("Keine neuen Treffer.")
    else:
        for job in jobs:
            ort = job.location or ("Remote" if job.remote else "-")
            lines.append(f"- **{job.company or '(Firma unbekannt)'}** — {job.title} · {ort} · [{job.source}]({job.url})")
    lines.append("")

    lines.append(f"## Vorgefiltert ({len(rejected)})")
    lines.append("")
    if not rejected:
        lines.append("Nichts ausgefiltert.")
    else:
        individual = [(job, r) for job, r in rejected if r.rule in _INDIVIDUAL_LISTING_RULES]
        counted = [(job, r) for job, r in rejected if r.rule not in _INDIVIDUAL_LISTING_RULES]

        if counted:
            for rule, count in Counter(r.rule for _, r in counted).most_common():
                lines.append(f"- {rule}: {count}")

        for rule in sorted({r.rule for _, r in individual}):
            rule_jobs = [(job, r) for job, r in individual if r.rule == rule]
            if counted:
                lines.append("")
            lines.append(f"### {rule} — Einzelaufstellung ({len(rule_jobs)})")
            lines.append("")
            lines.append(
                "Diese Regel kann nicht zuverlässig auflösen, wessen Erfahrung "
                "gemeint ist. Damit eine aussortierte Stelle nicht spurlos "
                "verschwindet, wird hier jede einzeln aufgeführt statt nur gezählt."
            )
            lines.append("")
            for job, r in rule_jobs:
                lines.append(f"- **{job.company or '(Firma unbekannt)'}** — {job.title}: {r.detail}")
    lines.append("")
    return "\n".join(lines)
