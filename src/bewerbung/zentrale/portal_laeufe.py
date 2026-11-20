"""Portal-Lauf (Portal-Abgabe, Schema 11): der Zustand eines Formularlaufs je Bewerbung.

Ein Lauf durchlaeuft eine feste Zustandsmaschine (`UEBERGAENGE`). Jede Aenderung
laeuft in einer `BEGIN IMMEDIATE`-Transaktion mit Vergleich auf den erwarteten
Zustand (CAS) und schreibt genau ein Ereignis in `portal_ereignisse`. Ereignisse
tragen Lauf-ID, Art, Zustaende, Akteur und Zeit, nie Feldwerte. Hoechstens ein Lauf
je Bewerbung ist aktiv.

Akteure: `sales-ui:<von>` (Pult), `portal-worker` (Meldung), `zentrale` (Tick).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, TypeGuard, cast, get_args

from bewerbung.portal.protokoll import FeldZeileV1, FrageV1, Hindernis
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion

Zustand = Literal[
    "wartet_auf_worker",
    "frage_offen",
    "bereit",
    "selbst_bewerben",
    "offline",
    "fenster_angefragt",
    "im_fenster",
    "unklar",
    "abgeschickt",
    "verworfen",
]
Grund = Literal["unbekannt", "zustand_veraltet", "nicht_erlaubt", "schon_aktiv"]

ENDZUSTAENDE: frozenset[Zustand] = frozenset({"abgeschickt", "verworfen"})
UEBERGAENGE: Mapping[Zustand, frozenset[Zustand]] = {
    "wartet_auf_worker": frozenset(
        {"frage_offen", "bereit", "selbst_bewerben", "offline", "verworfen"}
    ),
    "frage_offen": frozenset({"bereit", "selbst_bewerben", "verworfen"}),
    # -> abgeschickt, unklar: spaete Meldung, nachdem das Fenster zurueckfiel (Ruling R45).
    # Kein Weg mehr ins Fenster: `fenster_angefragt` und `im_fenster` stehen nur noch in
    # Datenbanken von vor dem Ausrollen (Altlaeufe).
    "bereit": frozenset({"selbst_bewerben", "verworfen", "abgeschickt", "unklar"}),
    # -> unklar: Der Worker fuellt einen Lauf mit unklarem Absenden nie neu (Ruling R30a).
    # -> selbst_bewerben: Zurueck aus dem Selbst-Fenster (Modus `selbst`).
    "fenster_angefragt": frozenset(
        {"im_fenster", "bereit", "selbst_bewerben", "unklar", "verworfen"}
    ),
    "im_fenster": frozenset({"abgeschickt", "bereit", "selbst_bewerben", "unklar", "verworfen"}),
    "unklar": frozenset({"abgeschickt", "bereit", "selbst_bewerben", "verworfen"}),
    "selbst_bewerben": frozenset({"abgeschickt", "unklar", "verworfen"}),
    "offline": frozenset({"verworfen"}),
    "abgeschickt": frozenset(),
    "verworfen": frozenset(),
}

_ZUSTAENDE: frozenset[str] = frozenset(get_args(Zustand))
_SPALTEN = (
    "lauf_id, application_id, artifact_version, formular_url, zustand, hindernis, "
    "feldtabelle, feldtabelle_sha256, fragen, antworten, fehler, status_code, "
    "rest_nach_freigabe, am_pc, bild_version, letzte_meldung, letzter_befehl, "
    "freigabe_von, erstellt, geaendert, modus, fenster_phase, selbst_grund, fuell_fehler, "
    "formular_adresse, formular_adresse_art"
)
_SETZBAR = frozenset(
    {
        "formular_url",
        "hindernis",
        "feldtabelle",
        "fragen",
        "antworten",
        "fehler",
        "status_code",
        "rest_nach_freigabe",
        "am_pc",
        "bild_version",
        "letzte_meldung",
        "freigabe_von",
        "modus",
        "fenster_phase",
        "selbst_grund",
        "fuell_fehler",
        "formular_adresse",
        "formular_adresse_art",
    }
)
_AKTIV_INDEX = "portal_laeufe_ein_aktiver"
_FENSTER_ZUSTAENDE: frozenset[Zustand] = frozenset({"fenster_angefragt", "im_fenster"})
_SELBST_FENSTER_GRUND = "formular_nicht_gefunden"


class PortalLaufFehler(Exception):
    """Ein Lauf lehnt eine Aenderung ab. `grund` benennt, warum."""

    def __init__(self, grund: Grund, meldung: str = "") -> None:
        super().__init__(meldung or grund)
        self.grund: Grund = grund


@dataclass(frozen=True)
class PortalLauf:
    lauf_id: str
    application_id: str
    artifact_version: int
    formular_url: str
    zustand: Zustand
    hindernis: Hindernis | None
    feldtabelle: tuple[FeldZeileV1, ...]
    feldtabelle_sha256: str | None
    fragen: tuple[FrageV1, ...]
    antworten: Mapping[str, str]
    fehler: str | None
    status_code: int | None
    rest_nach_freigabe: bool
    am_pc: bool
    bild_version: int
    letzte_meldung: int
    letzter_befehl: int
    freigabe_von: str | None
    erstellt: str
    geaendert: str
    modus: Literal["formular", "selbst"]
    fenster_phase: Literal["seite", "fuellt", "gefuellt"] | None
    selbst_grund: str | None
    fuell_fehler: str | None
    formular_adresse: str | None
    formular_adresse_art: str | None


def rueckfall(lauf: PortalLauf) -> Zustand:
    """Zustand, in den ein Lauf nach dem Fenster oder einem Fehlschlag zurueckfaellt."""
    return "selbst_bewerben" if lauf.modus == "selbst" else "bereit"


def vor_dem_ausfuellen(lauf: PortalLauf) -> bool:
    """Ein Selbst-Lauf, den der Bot noch nicht gefuellt hat."""
    return lauf.modus == "selbst" and lauf.fenster_phase != "gefuellt"


def selbst_fenster_erlaubt(lauf: PortalLauf) -> bool:
    """Das Selbst-Fenster gibt es nur, wenn der Bot das Formular nicht gefunden hat."""
    return lauf.zustand == "selbst_bewerben" and lauf.selbst_grund == _SELBST_FENSTER_GRUND


def feldtabelle_sha256(zeilen: Sequence[FeldZeileV1], antworten: Mapping[str, str]) -> str:
    """Pruefsumme von Feldtabelle und Antworten: kanonisches JSON, Zeilen in
    Meldungsreihenfolge, Antworten nach Schluessel sortiert."""
    inhalt = {
        "zeilen": [zeile.model_dump(mode="json") for zeile in zeilen],
        "antworten": dict(sorted(antworten.items())),
    }
    text = json.dumps(inhalt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _zeit(jetzt: datetime) -> str:
    return jetzt.astimezone(timezone.utc).isoformat()


def _ist_zustand(wert: str) -> TypeGuard[Zustand]:
    return wert in _ZUSTAENDE


def _aus_zeile(zeile: sqlite3.Row) -> PortalLauf:
    zustand = zeile["zustand"]
    if not _ist_zustand(zustand):  # pragma: no cover - CHECK-Constraint verhindert das
        raise ValueError("unbekannter Zustand in portal_laeufe")
    return PortalLauf(
        lauf_id=zeile["lauf_id"],
        application_id=zeile["application_id"],
        artifact_version=zeile["artifact_version"],
        formular_url=zeile["formular_url"],
        zustand=zustand,
        hindernis=cast("Hindernis | None", zeile["hindernis"]),
        feldtabelle=tuple(FeldZeileV1.model_validate(z) for z in json.loads(zeile["feldtabelle"])),
        feldtabelle_sha256=zeile["feldtabelle_sha256"],
        fragen=tuple(FrageV1.model_validate(f) for f in json.loads(zeile["fragen"])),
        antworten=dict(json.loads(zeile["antworten"])),
        fehler=zeile["fehler"],
        status_code=zeile["status_code"],
        rest_nach_freigabe=bool(zeile["rest_nach_freigabe"]),
        am_pc=bool(zeile["am_pc"]),
        bild_version=zeile["bild_version"],
        letzte_meldung=zeile["letzte_meldung"],
        letzter_befehl=zeile["letzter_befehl"],
        freigabe_von=zeile["freigabe_von"],
        erstellt=zeile["erstellt"],
        geaendert=zeile["geaendert"],
        modus=cast('Literal["formular", "selbst"]', zeile["modus"]),
        fenster_phase=cast('Literal["seite", "fuellt", "gefuellt"] | None', zeile["fenster_phase"]),
        selbst_grund=zeile["selbst_grund"],
        fuell_fehler=zeile["fuell_fehler"],
        formular_adresse=zeile["formular_adresse"],
        formular_adresse_art=zeile["formular_adresse_art"],
    )


def _json_wert(wert: object) -> object:
    """Tupel/Listen von Modellen und Mappings werden JSON-Text, Bools Ganzzahlen."""

    def einfach(element: object) -> object:
        dump = getattr(element, "model_dump", None)
        return dump(mode="json") if callable(dump) else element

    if isinstance(wert, Mapping):
        return json.dumps(
            {str(k): einfach(v) for k, v in wert.items()},
            sort_keys=True,
            ensure_ascii=False,
        )
    if isinstance(wert, (tuple, list)):
        return json.dumps([einfach(e) for e in wert], ensure_ascii=False)
    if isinstance(wert, bool):
        return int(wert)
    return wert


def _felder_pruefen(felder: Mapping[str, object]) -> None:
    unbekannt = sorted(set(felder) - _SETZBAR)
    if unbekannt:
        raise ValueError("Feld nicht aenderbar: " + ", ".join(unbekannt))


def _lesen(verbindung: sqlite3.Connection, lauf_id: str) -> sqlite3.Row | None:
    zeile = verbindung.execute(
        f"SELECT {_SPALTEN} FROM portal_laeufe WHERE lauf_id = ?", (lauf_id,)
    ).fetchone()
    return cast("sqlite3.Row | None", zeile)


def lauf_anlegen(
    repository: ZentraleRepository,
    *,
    application_id: str,
    artifact_version: int,
    formular_url: str,
    jetzt: datetime,
) -> PortalLauf:
    lauf_id = "pl-" + secrets.token_urlsafe(18)
    zeit = _zeit(jetzt)
    try:
        with schreibtransaktion(repository) as verbindung:
            verbindung.execute(
                "INSERT INTO portal_laeufe(lauf_id, application_id, artifact_version, "
                "formular_url, zustand, erstellt, geaendert) "
                "VALUES (?, ?, ?, ?, 'wartet_auf_worker', ?, ?)",
                (lauf_id, application_id, artifact_version, formular_url, zeit, zeit),
            )
    except sqlite3.IntegrityError as fehler:
        if "application_id" in str(fehler) or _AKTIV_INDEX in str(fehler):
            raise PortalLaufFehler(
                "schon_aktiv", "fuer diese Bewerbung laeuft schon ein Portal-Lauf"
            ) from fehler
        raise
    lauf = lauf_lesen(repository, lauf_id)
    assert lauf is not None
    return lauf


def lauf_lesen(repository: ZentraleRepository, lauf_id: str) -> PortalLauf | None:
    zeile = _lesen(repository.connection, lauf_id)
    return None if zeile is None else _aus_zeile(zeile)


def aktiver_lauf(repository: ZentraleRepository, application_id: str) -> PortalLauf | None:
    zeile = repository.connection.execute(
        f"SELECT {_SPALTEN} FROM portal_laeufe WHERE application_id = ? "
        "AND zustand NOT IN ('abgeschickt', 'verworfen')",
        (application_id,),
    ).fetchone()
    return None if zeile is None else _aus_zeile(zeile)


def laeufe_im_zustand(repository: ZentraleRepository, *zustaende: Zustand) -> list[PortalLauf]:
    if not zustaende:
        return []
    platzhalter = ", ".join("?" for _ in zustaende)
    zeilen = repository.connection.execute(
        f"SELECT {_SPALTEN} FROM portal_laeufe WHERE zustand IN ({platzhalter}) "
        "ORDER BY erstellt, lauf_id",
        tuple(zustaende),
    ).fetchall()
    return [_aus_zeile(zeile) for zeile in zeilen]


def _schreiben_in_transaktion(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    erwartet: Collection[Zustand],
    nach: Zustand | None,
    akteur: str,
    jetzt: datetime,
    art: str,
    felder: Mapping[str, object],
) -> PortalLauf:
    """Schreibt in der offenen Transaktion des Aufrufers, ohne BEGIN und Commit.
    RuntimeError, wenn keine Transaktion offen ist."""
    verbindung = repository.connection
    if not verbindung.in_transaction:
        raise RuntimeError("Portal-Lauf-Schreiben braucht eine offene Transaktion")
    _felder_pruefen(felder)
    zeit = _zeit(jetzt)
    zeile = _lesen(verbindung, lauf_id)
    if zeile is None:
        raise PortalLaufFehler("unbekannt", "Portal-Lauf unbekannt")
    aktuell = cast(Zustand, zeile["zustand"])
    if aktuell not in erwartet:
        raise PortalLaufFehler("zustand_veraltet", "Portal-Lauf hat den Zustand gewechselt")
    ziel = aktuell if nach is None else nach
    if nach is not None and nach not in UEBERGAENGE[aktuell]:
        raise PortalLaufFehler("nicht_erlaubt", "Zustandswechsel nicht erlaubt")
    zuweisungen = ["zustand = ?", "geaendert = ?"]
    werte: list[object] = [ziel, zeit]
    if ziel not in _FENSTER_ZUSTAENDE:
        # Phase und Fuellfehler gehoeren nur zum offenen Fenster; Modus und Grund bleiben.
        for name in ("fenster_phase", "fuell_fehler"):
            if name not in felder:
                zuweisungen.append(f"{name} = NULL")
    for name, wert in felder.items():
        zuweisungen.append(f"{name} = ?")
        werte.append(_json_wert(wert))
    if "feldtabelle" in felder or "antworten" in felder:
        # Der Hash gehoert der Zeile, nicht dem Aufrufer: immer aus dem zusammengefuehrten Stand.
        alt = _aus_zeile(zeile)
        zeilen_neu = cast("Sequence[FeldZeileV1]", felder.get("feldtabelle", alt.feldtabelle))
        antworten_neu = cast("Mapping[str, str]", felder.get("antworten", alt.antworten))
        zuweisungen.append("feldtabelle_sha256 = ?")
        werte.append(feldtabelle_sha256(zeilen_neu, antworten_neu))
    werte.extend([lauf_id, aktuell])
    aenderung = verbindung.execute(
        f"UPDATE portal_laeufe SET {', '.join(zuweisungen)} "
        "WHERE lauf_id = ? AND zustand = ?",
        werte,
    )
    if aenderung.rowcount != 1:  # pragma: no cover - unter BEGIN IMMEDIATE nicht erreichbar
        raise PortalLaufFehler("zustand_veraltet", "Portal-Lauf hat den Zustand gewechselt")
    verbindung.execute(
        "INSERT INTO portal_ereignisse(lauf_id, art, von, nach, akteur, am) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (lauf_id, art, aktuell, ziel, akteur, zeit),
    )
    lauf = lauf_lesen(repository, lauf_id)
    assert lauf is not None
    return lauf


def _schreiben(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    erwartet: Collection[Zustand],
    nach: Zustand | None,
    akteur: str,
    jetzt: datetime,
    art: str,
    felder: Mapping[str, object],
) -> PortalLauf:
    with schreibtransaktion(repository):
        return _schreiben_in_transaktion(
            repository,
            lauf_id,
            erwartet=erwartet,
            nach=nach,
            akteur=akteur,
            jetzt=jetzt,
            art=art,
            felder=felder,
        )


def uebergang_in_transaktion(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    von: Zustand | Collection[Zustand],
    nach: Zustand,
    akteur: str,
    jetzt: datetime,
    art: str,
    **felder: object,
) -> PortalLauf:
    """Wie `uebergang`, aber in der offenen Transaktion des Aufrufers (ohne BEGIN
    und Commit). RuntimeError, wenn keine Transaktion offen ist."""
    erwartet: Collection[Zustand] = (frozenset({von}) if isinstance(von, str) else von)
    return _schreiben_in_transaktion(
        repository,
        lauf_id,
        erwartet=erwartet,
        nach=nach,
        akteur=akteur,
        jetzt=jetzt,
        art=art,
        felder=felder,
    )


def uebergang(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    von: Zustand | Collection[Zustand],
    nach: Zustand,
    akteur: str,
    jetzt: datetime,
    art: str,
    **felder: object,
) -> PortalLauf:
    erwartet: Collection[Zustand] = (frozenset({von}) if isinstance(von, str) else von)
    return _schreiben(
        repository,
        lauf_id,
        erwartet=erwartet,
        nach=nach,
        akteur=akteur,
        jetzt=jetzt,
        art=art,
        felder=felder,
    )


def aktualisieren(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    zustand: Zustand,
    akteur: str,
    jetzt: datetime,
    art: str,
    **felder: object,
) -> PortalLauf:
    return _schreiben(
        repository,
        lauf_id,
        erwartet=frozenset({zustand}),
        nach=None,
        akteur=akteur,
        jetzt=jetzt,
        art=art,
        felder=felder,
    )


def befehl_nummer(repository: ZentraleRepository, lauf_id: str) -> int:
    """Erhoeht `letzter_befehl` atomar und gibt die neue Nummer zurueck."""
    with schreibtransaktion(repository) as verbindung:
        zeile = verbindung.execute(
            "UPDATE portal_laeufe SET letzter_befehl = letzter_befehl + 1 "
            "WHERE lauf_id = ? RETURNING letzter_befehl",
            (lauf_id,),
        ).fetchone()
        if zeile is None:
            raise PortalLaufFehler("unbekannt", "Portal-Lauf unbekannt")
        return int(zeile[0])
