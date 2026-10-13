"""Gemeinsame Bausteine fuer die Tests von Meilenstein 3 (Bewerbungs-Bot).

Alle Personendaten hier sind erfunden. Das echte profil/ und die echte
Lebenslauf-Vorlage sind gitignored und kommen in keinem Test vor. Spaetere
Tasks haengen ihre Bausteine unten an.
"""

from __future__ import annotations

from pathlib import Path

PROFIL_YAML = """\
kontakt:
  name: Erika Muster
  email: erika@example.org
  telefon: "0170 0000000"
  adresse: Musterweg 2, 80331 München
  geburtsdatum: "1990-01-01"
position: Automation | Python
ausbildung:
  - abschluss: Mechatronikerin
stationen:
  - rolle: Entwicklerin
    firma: Beispiel AG
    von: "2020-01"
projekte:
  - name: Agentenplattform
skills: [Python, Automatisierung]
sprachen: [Deutsch]
zeugnisse: [Abschlusszeugnis]
stimme: sachlich
"""


def profil_anlegen(verzeichnis: Path) -> Path:
    verzeichnis.mkdir(parents=True, exist_ok=True)
    pfad = verzeichnis / "master.yaml"
    pfad.write_text(PROFIL_YAML, encoding="utf-8")
    return pfad


# --- Stelle -> Bewerbung (Task 5) ---------------------------------------------

from bewerbung.zentrale.aufnahme import Kandidat, nimm_auf  # noqa: E402
from bewerbung.zentrale.datenbank import ZentraleRepository  # noqa: E402

ANZEIGE = (
    "Automation Engineer (m/w/d) gesucht: Python, Automatisierung, KI-Tools. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def kandidat(**werte: object) -> Kandidat:
    daten: dict[str, object] = {
        "url": "https://jobs.example.test/stelle/1",
        "firma": "Beispiel GmbH",
        "rolle": "Automation Engineer (m/w/d)",
        "ort": "München",
        "score": 4.2,
        "report": "reports/001-beispiel.md",
        "kanal": "email",
        "anzeigentext": ANZEIGE,
    }
    daten.update(werte)
    return Kandidat(**daten)  # type: ignore[arg-type]


def neue_bewerbung(repository: ZentraleRepository, **werte: object) -> str:
    ergebnis = nimm_auf(repository, kandidat(**werte))
    assert ergebnis.application_id is not None, ergebnis
    return ergebnis.application_id


# --- Entwuerfe (Task 7) ------------------------------------------------------------

from bewerbung.anschreiben import Brief  # noqa: E402

KORPUS = frozenset({"python", "automatisierung", "agenten", "12", "erika", "muster"})
# Zahl + Stamm des Folgeworts, wie fakten.zahl_kontexte sie liefert: "12 Agenten" ist belegt.
ZAHL_KONTEXTE = frozenset({("12", "agent")})
VERBOTEN = ("leidenschaftlich", " CTO")
BRIEF = Brief(
    empfaenger=("Beispiel GmbH", "Musterstraße 1", "80331 München"),
    datum="München, 09.10.2026",
    betreff="Bewerbung als Automation Engineer (m/w/d)",
    anrede="Sehr geehrte Damen und Herren,",
    gruss="Mit freundlichen Grüßen",
)
TEXT_GUT = (
    "Mit Python habe ich 12 Agenten für die Automatisierung gebaut.\n\n"
    "> **Python** im Alltag\n"
    "> Automatisierung mit Augenmaß\n\n"
    "Ich freue mich auf ein Gespräch."
)
TEXT_ZWEI = TEXT_GUT.replace("Gespräch", "Kennenlernen")
TEXT_ERFUNDEN = "Mit Python habe ich 400 Agenten gebaut."
