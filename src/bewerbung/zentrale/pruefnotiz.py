"""Pruefnotiz, offene Fragen und Antworten (H2).

Hermes haengt an einen Entwurf eine Pruefnotiz: was er geprueft und geaendert
hat, woraus, und welche Fragen offen bleiben, weil das Profil sie nicht
beantwortet (`pruefnotiz.gesetzt`). Die Notiz gehoert zu genau diesem Entwurf
(`entwurf_sha256`): Kommt ein neuer Entwurf derselben Fassung, gilt die alte
Notiz nicht mehr (`pruefnotiz_fuer_fassung`).

Felix beantwortet die Fragen im Pult (`fakten.antwort`, je Bewerbung, Fassung
und Frage). Eine Antwort ist ein Fakt nur dieser einen Bewerbung
(`bewerbungsfakten`); sie erzeugt keine neue Fassung und aendert keinen Zustand.

Pruefen und Schreiben der Antworten laufen in einer Transaktion
(`datenbank.schreibtransaktion`, `BEGIN IMMEDIATE`): Entweder gelten alle Antworten eines Aufrufs
oder keine, und der Zustand der Bewerbung kann sich dazwischen nicht aendern.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from bewerbung.anschreiben import AnschreibenFehler, pruefe_zeichen
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_fuer_version
from bewerbung.zentrale.freigaben import AKTEUR_PRAEFIX
from bewerbung.zentrale.modelle import ApplicationStatus

PRUEFNOTIZ = "pruefnotiz.gesetzt"
ANTWORT = "fakten.antwort"
MAX_ANTWORT = 500

MAX_ZUSAMMENFASSUNG = 600
MAX_FRAGEN = 5
MAX_FRAGE = 300
# Schluessel -> (hoechstens Eintraege, hoechstens Zeichen je Eintrag)
_LISTEN = {"geprueft": (10, 200), "geaendert": (10, 200), "quellen": (5, 300)}
_SCHLUESSEL = frozenset({"zusammenfassung", "fragen", *_LISTEN})
# Tabulator und Zeilenumbruch sind hier Leerraum und werden zusammengefasst;
# jedes andere Steuer- oder Formatzeichen ist ein Fehler (`pruefe_zeichen`).
_UMBRUCH = str.maketrans({"\t": " ", "\n": " ", "\r": " "})
# Wie die Akteure der Pult-Entscheidungen: ein Name oder eine Adresse, nie
# Leerraum, Doppelpunkt oder Markup.
_VON = re.compile(r"[A-Za-z0-9_.@-]{1,60}")


class AntwortFehler(ValueError):
    """Die Antworten passen nicht zum Stand der Bewerbung. `code`:
    `fassung_veraltet` (nicht die Fassung, die auf die Unterlagenfreigabe
    wartet), `frage_unbekannt` (die Notiz dieser Fassung kennt die Frage nicht)
    oder `antwort_ungueltig` (leer, zu lang oder mit Steuerzeichen)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Frage:
    id: str
    frage: str


@dataclass(frozen=True)
class Pruefnotiz:
    """Was Hermes zu einem Entwurf festhaelt. Die IDs der Fragen (`f1` bis
    `f5`) vergibt `pruefnotiz_aus_eingabe`, nicht der Einreicher."""

    zusammenfassung: str
    geprueft: tuple[str, ...] = ()
    geaendert: tuple[str, ...] = ()
    quellen: tuple[str, ...] = ()
    fragen: tuple[Frage, ...] = ()

    def als_dict(self) -> dict[str, object]:
        return {
            "zusammenfassung": self.zusammenfassung,
            "geprueft": list(self.geprueft),
            "geaendert": list(self.geaendert),
            "quellen": list(self.quellen),
            "fragen": [{"id": frage.id, "frage": frage.frage} for frage in self.fragen],
        }


# --- Eingabe ---------------------------------------------------------------------------


def _einzeilig(wert: object, name: str) -> str:
    """Der Text auf einer Zeile (Leerraum zusammengefasst, ohne Rand). ValueError
    bei einem Nicht-Text und bei Steuer- oder Formatzeichen."""
    if not isinstance(wert, str):
        raise ValueError(f"{name} muss ein Text sein")
    offen = wert.translate(_UMBRUCH)
    try:
        pruefe_zeichen(offen, name, mehrzeilig=False)
    except AnschreibenFehler as fehler:
        raise ValueError(str(fehler)) from None
    return " ".join(offen.split())


def _text(wert: object, name: str, *, hoechstens: int) -> str:
    text = _einzeilig(wert, name)
    if not text:
        raise ValueError(f"{name} darf nicht leer sein")
    if len(text) > hoechstens:
        raise ValueError(f"{name} ist länger als {hoechstens} Zeichen")
    return text


def _liste(wert: object, name: str, *, hoechstens: int, laenge: int) -> tuple[str, ...]:
    if not isinstance(wert, (list, tuple)):
        raise ValueError(f"{name} muss eine Liste sein")
    if len(wert) > hoechstens:
        raise ValueError(f"{name} darf höchstens {hoechstens} Einträge haben")
    return tuple(
        _text(eintrag, f"{name}[{stelle}]", hoechstens=laenge)
        for stelle, eintrag in enumerate(wert, start=1)
    )


def pruefnotiz_aus_eingabe(roh: object) -> Pruefnotiz:
    """Baut die Pruefnotiz aus der Eingabe des Agenten (ein JSON-Objekt).

    Erlaubt sind `zusammenfassung` (Pflicht, 1 bis 600 Zeichen), `geprueft` und
    `geaendert` (je hoechstens 10 Eintraege zu hoechstens 200 Zeichen),
    `quellen` (hoechstens 5 zu 300) und `fragen` (hoechstens 5 zu 1 bis 300).
    Jede Zeichenkette wird einzeilig (Leerraum zusammengefasst); Steuerzeichen,
    ein fremder Schluessel oder eine Grenzverletzung sind ein ValueError mit
    deutscher Meldung. Die Fragen bekommen die IDs `f1`, `f2`, ... in
    Reihenfolge."""
    if not isinstance(roh, dict):
        raise ValueError("Die Prüfnotiz muss ein Objekt sein")
    for schluessel in roh:
        if schluessel not in _SCHLUESSEL:
            raise ValueError(f"Unbekannter Schlüssel in der Prüfnotiz: {str(schluessel)[:40]!r}")
    if "zusammenfassung" not in roh:
        raise ValueError("Die Prüfnotiz braucht eine Zusammenfassung")
    zusammenfassung = _text(roh["zusammenfassung"], "zusammenfassung", hoechstens=MAX_ZUSAMMENFASSUNG)
    listen = {
        name: _liste(roh.get(name, ()), name, hoechstens=anzahl, laenge=laenge)
        for name, (anzahl, laenge) in _LISTEN.items()
    }
    fragen = tuple(
        Frage(f"f{stelle}", frage)
        for stelle, frage in enumerate(
            _liste(roh.get("fragen", ()), "fragen", hoechstens=MAX_FRAGEN, laenge=MAX_FRAGE),
            start=1,
        )
    )
    return Pruefnotiz(zusammenfassung, fragen=fragen, **listen)


def _von_pruefen(von: object) -> str:
    if not isinstance(von, str) or _VON.fullmatch(von) is None:
        raise ValueError("von darf nur Buchstaben, Ziffern und _ . @ - enthalten (1 bis 60 Zeichen)")
    return von


# --- Pruefnotiz --------------------------------------------------------------------------


def pruefnotiz_setzen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    entwurf_sha256: str,
    notiz: Pruefnotiz,
    von: str = "hermes",
) -> None:
    """Haelt die Pruefnotiz zu einem Entwurf fest: `pruefnotiz.gesetzt` mit
    {entwurf_sha256, notiz} und Akteur `von`. Mehrere Notizen zu einem Entwurf
    sind erlaubt, die juengste gilt. KeyError fuer eine unbekannte Bewerbung."""
    if not isinstance(notiz, Pruefnotiz):
        raise TypeError("notiz muss eine Pruefnotiz sein")
    if not isinstance(entwurf_sha256, str) or not entwurf_sha256.strip():
        raise ValueError("entwurf_sha256 fehlt")
    akteur = _von_pruefen(von)
    with schreibtransaktion(repository):
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        repository._insert_event(
            application_id,
            bewerbung.run_id,
            PRUEFNOTIZ,
            akteur,
            {"entwurf_sha256": entwurf_sha256, "notiz": notiz.als_dict()},
            _utc_now(),
        )


def _notiz_lesen(wert: object) -> Pruefnotiz | None:
    """Die gespeicherte Notiz, oder None, wenn die Form nicht stimmt."""
    if not isinstance(wert, dict):
        return None

    def texte(name: str) -> tuple[str, ...] | None:
        eintraege = wert.get(name)
        if not isinstance(eintraege, list) or not all(isinstance(e, str) for e in eintraege):
            return None
        return tuple(eintraege)

    zusammenfassung = wert.get("zusammenfassung")
    geprueft, geaendert, quellen = texte("geprueft"), texte("geaendert"), texte("quellen")
    rohe_fragen = wert.get("fragen")
    if (
        not isinstance(zusammenfassung, str)
        or geprueft is None
        or geaendert is None
        or quellen is None
        or not isinstance(rohe_fragen, list)
    ):
        return None
    fragen: list[Frage] = []
    for roh in rohe_fragen:
        if (
            not isinstance(roh, dict)
            or not isinstance(roh.get("id"), str)
            or not isinstance(roh.get("frage"), str)
        ):
            return None
        fragen.append(Frage(roh["id"], roh["frage"]))
    return Pruefnotiz(zusammenfassung, geprueft, geaendert, quellen, tuple(fragen))


def pruefnotiz_mit_zeit(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> tuple[Pruefnotiz, str] | None:
    """Die juengste Pruefnotiz zum Entwurf dieser Fassung (der Entwurf, den
    `entwurf_fuer_version` liefert) und der Zeitpunkt, zu dem sie gesetzt wurde
    (`created_at` des Ereignisses, UTC-ISO), sonst None: ohne Entwurf, ohne Notiz
    oder wenn die Notiz an einem anderen, aelteren Entwurf haengt. Eine unlesbare
    Notiz wird uebergangen."""
    entwurf = entwurf_fuer_version(repository, application_id, fassung)
    if entwurf is None:
        return None
    zeilen = repository.connection.execute(
        """
        SELECT payload_json, created_at FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, PRUEFNOTIZ),
    ).fetchall()
    for zeile in zeilen:
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        if not isinstance(nutzlast, dict) or nutzlast.get("entwurf_sha256") != entwurf.sha256:
            continue
        notiz = _notiz_lesen(nutzlast.get("notiz"))
        if notiz is not None:
            return notiz, zeile["created_at"]
    return None


def pruefnotiz_fuer_fassung(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> Pruefnotiz | None:
    """Die juengste Pruefnotiz zum Entwurf dieser Fassung (der Entwurf, den
    `entwurf_fuer_version` liefert), sonst None: ohne Entwurf, ohne Notiz oder
    wenn die Notiz an einem anderen, aelteren Entwurf haengt. Eine unlesbare
    Notiz wird uebergangen."""
    gefunden = pruefnotiz_mit_zeit(repository, application_id, fassung)
    return None if gefunden is None else gefunden[0]


# --- Antworten -----------------------------------------------------------------------------


def _antwort_lesen(payload_json: str, am: str) -> dict[str, Any] | None:
    try:
        nutzlast = json.loads(payload_json)
    except ValueError:
        return None
    if not isinstance(nutzlast, dict):
        return None
    fassung = nutzlast.get("fassung")
    felder = {name: nutzlast.get(name) for name in ("frage_id", "frage", "antwort", "von")}
    if type(fassung) is not int or not all(isinstance(wert, str) for wert in felder.values()):
        return None
    return {"fassung": fassung, **felder, "am": am}


def antworten(repository: ZentraleRepository, application_id: str) -> list[dict[str, Any]]:
    """Die Antworten einer Bewerbung: je (Fassung, Frage) nur die neueste, als
    {fassung, frage_id, frage, antwort, von, am}, nach Fassung und Frage
    geordnet. `am` ist der Zeitpunkt des Ereignisses. Unlesbare Ereignisse
    zaehlen nicht."""
    zeilen = repository.connection.execute(
        """
        SELECT payload_json, created_at FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, ANTWORT),
    ).fetchall()
    neueste: dict[tuple[int, str], dict[str, Any]] = {}
    for zeile in zeilen:
        eintrag = _antwort_lesen(zeile["payload_json"], zeile["created_at"])
        if eintrag is not None:
            neueste.setdefault((eintrag["fassung"], eintrag["frage_id"]), eintrag)
    reihenfolge = sorted(neueste, key=lambda schluessel: (schluessel[0], len(schluessel[1]), schluessel[1]))
    return [neueste[schluessel] for schluessel in reihenfolge]


def _antwort_pruefen(antwort: object) -> str:
    """Die Antwort ohne Randleerraum, oder `antwort_ungueltig`."""
    if not isinstance(antwort, str):
        raise AntwortFehler("antwort_ungueltig")
    text = antwort.strip()
    if not 1 <= len(text) <= MAX_ANTWORT:
        raise AntwortFehler("antwort_ungueltig")
    try:
        pruefe_zeichen(text, "antwort", mehrzeilig=False)
    except AnschreibenFehler:
        raise AntwortFehler("antwort_ungueltig") from None
    return text


def antworten_erfassen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    fassung: int,
    antworten: list[tuple[str, str]],
    von: str,
) -> int:
    """Haelt Felix' Antworten auf die offenen Fragen einer Fassung fest: je
    Antwort ein Ereignis `fakten.antwort` {fassung, frage_id, frage, antwort,
    von} mit Akteur `sales-ui:<von>`. Liefert die Zahl der Antworten.

    Geprueft wird zuerst, alles unter derselben Schreibsperre:
      - die Bewerbung wartet auf die Unterlagenfreigabe und `fassung` ist ihre
        aktuelle, sonst `AntwortFehler("fassung_veraltet")`;
      - jede `frage_id` steht in der Pruefnotiz dieser Fassung, sonst
        `frage_unbekannt`;
      - jede Antwort hat nach `strip` 1 bis MAX_ANTWORT Zeichen und kein
        Steuerzeichen, sonst `antwort_ungueltig`.
    Erst dann werden alle Ereignisse geschrieben, in einer Transaktion. Eine
    unbekannte Bewerbung ist ein KeyError. Die Antwort aendert keinen Zustand."""
    akteur = f"{AKTEUR_PRAEFIX}{_von_pruefen(von)}"
    paare = list(antworten)
    with schreibtransaktion(repository):
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if (
            bewerbung.status is not ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            or type(fassung) is not int
            or fassung != bewerbung.artifact_version
        ):
            raise AntwortFehler("fassung_veraltet")
        notiz = pruefnotiz_fuer_fassung(repository, application_id, fassung)
        fragen = {} if notiz is None else {frage.id: frage.frage for frage in notiz.fragen}
        for frage_id, _ in paare:
            if not isinstance(frage_id, str) or frage_id not in fragen:
                raise AntwortFehler("frage_unbekannt")
        gepruefte = [(frage_id, _antwort_pruefen(antwort)) for frage_id, antwort in paare]
        stempel = _utc_now()
        for frage_id, text in gepruefte:
            repository._insert_event(
                application_id,
                bewerbung.run_id,
                ANTWORT,
                akteur,
                {
                    "fassung": fassung,
                    "frage_id": frage_id,
                    "frage": fragen[frage_id],
                    "antwort": text,
                    "von": von,
                },
                stempel,
            )
    return len(gepruefte)
