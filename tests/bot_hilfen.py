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
