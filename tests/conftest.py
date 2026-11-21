"""Suite-weite Wachen."""

from __future__ import annotations

import pytest

from bewerbung.zentrale import anzeige_pruefung, impressum


@pytest.fixture(autouse=True)
def _anzeige_pruefung_ohne_netz(monkeypatch: pytest.MonkeyPatch) -> None:
    """`betrieb.schleife` baut `anzeige_pruefung.AnzeigeAbruf()`; ohne diese Wache fragte jeder
    CLI-Tick mit einer offenen Karte die Anzeige im Netz ab. Hier loest der Standard-Abruf nichts
    auf (die Pruefung ist `unklar`) und ruft nie ab. Tests, die den Schritt pruefen, reichen
    ihren eigenen `AnzeigeAbruf(aufloeser, abrufer)` durch."""
    echt = anzeige_pruefung.AnzeigeAbruf

    def verboten(url: str, host: str, ip: str) -> int:
        raise AssertionError("Anzeige-Abruf im Test ohne eigenen Abrufer")

    def ohne_netz(*args: object, **kwargs: object) -> object:
        if args or kwargs:
            return echt(*args, **kwargs)  # type: ignore[arg-type]
        return echt(aufloeser=lambda _host: [], abrufer=verboten)

    monkeypatch.setattr(anzeige_pruefung, "AnzeigeAbruf", ohne_netz)

    # Auch ein direkt importierter `AnzeigeAbruf` oder `AnzeigeAbruf(abrufer=...)` behaelt den
    # Standard-Aufloeser `_aufloesen`; der schlaegt `impressum._dns` zur Laufzeit nach.
    def kein_dns(host: str) -> list[str]:
        raise AssertionError("DNS im Test ohne eigenen Aufloeser")

    monkeypatch.setattr(impressum, "_dns", kein_dns)
