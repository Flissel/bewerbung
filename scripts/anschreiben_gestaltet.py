"""Anschreiben im Design des Lebenslaufs bauen — duenne Kommandozeile.

    uv run python scripts/anschreiben_gestaltet.py <bewerbungsordner>
    uv run python scripts/anschreiben_gestaltet.py <ordner> --brief brief.json --ausgabe out.pdf

Die Logik (Markup, brief.json, Vorlage, Eine-Seite-Pruefung) liegt seit
Meilenstein 3 in src/bewerbung/anschreiben.py, damit die Zentrale sie im
Container ohne dieses Skript nutzt. Abweichende Briefbasis:
BEWERBUNG_BRIEF_VORLAGE (sonst BEWERBUNG_LEBENSLAUF_VORLAGE).
"""

from bewerbung.anschreiben import main

if __name__ == "__main__":
    raise SystemExit(main())
