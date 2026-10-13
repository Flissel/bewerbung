"""Faktenpruefung eines Anschreibens — duenne Kommandozeile.

    uv run python scripts/pruefe_anschreiben.py <ordner>
    uv run python scripts/pruefe_anschreiben.py <anschreiben.txt> <stelle.txt>

Die Logik liegt seit Meilenstein 3 in src/bewerbung/pruefung.py; die
Zentrale ruft dieselbe Pruefung vor jeder Freigabe-Anfrage auf.
Exit 1, solange etwas MUSS-Belegtes oder eine verbotene Formulierung offen ist.
"""

from bewerbung.pruefung import main

if __name__ == "__main__":
    raise SystemExit(main())
