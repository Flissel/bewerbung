"""Austauschformat zwischen Zentrale und Portal-Worker.

Beide Seiten tauschen Daten ausschliesslich ueber zwei Verzeichnisse
(Volumes) aus: `portal-auftraege` (Zentrale schreibt, Worker liest) und
`portal-meldungen` (Worker schreibt, Zentrale liest). Dieses Modul ist die
einzige Definition des Formats. Es importiert weder die Zentrale noch
Playwright.

Alles, was der Worker schreibt, ist Fremddaten fuer die Zentrale: Vor dem
Parsen werden Groesse, Ordnername, Symlinks, Kennung in der Datei und der
PNG-Kopf geprueft. Abgelehnte Dateien werden nur mit Lauf-ID und einem
kurzen Code geloggt, nie mit Inhalten.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .zuordnung import SCHLUESSEL

_LOG = logging.getLogger(__name__)

Hindernis = Literal["keins", "captcha", "anmeldung", "bot_falle", "unbekannt"]
Quelle = Literal["profil", "standardwert", "keine_angabe", "antwort", "datei", "leer"]
FrageArt = Literal["gehalt", "eintritt", "arbeitserlaubnis", "sensibel"]
FundArt = Literal["formular", "system", "link"]
_ADRESSE_MAX = 2000

MELDUNG_MAX = 1024 * 1024  # eine gueltige Meldung mit 200 Zeilen passt; Befehle nutzen sie mit
AUFTRAG_MAX = 64 * 1024
BILD_MAX = 5 * 1024 * 1024
LAUF_ID = re.compile(r"pl-[A-Za-z0-9_-]{16,64}")
_BEFEHL_DATEI = re.compile(r"befehl-([1-9][0-9]{0,8})\.json")
_MELDUNG_DATEI = re.compile(r"meldung-([1-9][0-9]{0,8})\.json")
_PNG_KOPF = b"\x89PNG\r\n\x1a\n"
_ERLAUBTE_WERTE = SCHLUESSEL - {"lebenslauf", "anschreiben", "unbekannt"}
_NOT_AUS = "NOT_AUS"
# Im Meldungs-Verzeichnis (Wurzel): Der Worker lebt (R60). Die Zentrale liest es, unlesbar = alt.
LEBENSZEICHEN = "lebenszeichen.json"
_LEBENSZEICHEN_MAX = 1024

_Text200 = Annotated[str, Field(max_length=200)]
_Text2000 = Annotated[str, Field(max_length=2000)]


def formular_adresse_pruefen(url: object) -> str | None:
    """Adresse des Bewerbungsformulars ohne Fragment (der Query bleibt) oder None.

    Verlangt: str, woertlich klein `https://` vorn (wie der CHECK der Datenbank, sonst
    fiele die ganze Meldung beim Speichern weg), ein Host, weder Nutzer noch Passwort,
    kein Leer- oder Steuerzeichen, hoechstens 2000 Zeichen. Wirft nie und loggt nichts.
    """
    if not isinstance(url, str):
        return None
    adresse = url.split("#", 1)[0]
    if not adresse.startswith("https://") or len(adresse) > _ADRESSE_MAX:
        return None
    if any(z.isspace() or ord(z) < 32 or ord(z) == 127 for z in adresse):
        return None
    try:
        teile = urlsplit(adresse)
        _ = teile.port  # prueft den Port
    except ValueError:
        return None
    if teile.scheme != "https" or not teile.hostname or "@" in teile.netloc:
        return None
    return adresse


def _lauf_id_pruefen(wert: str) -> str:
    if not LAUF_ID.fullmatch(wert):
        raise ValueError("lauf_id hat ein ungueltiges Format")
    return wert


class _Basis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FeldZeileV1(_Basis):
    feld: str = Field(max_length=200)
    wert: str = Field(max_length=2000)
    quelle: Quelle
    hinweis: str | None = Field(default=None, max_length=200)


class FrageV1(_Basis):
    frage_id: str = Field(pattern=r"^[a-z0-9-]{3,40}$")
    feld: str = Field(max_length=200)
    art: FrageArt
    optionen: tuple[_Text200, ...] = Field(max_length=50)


class AuftragV1(_Basis):
    schema_version: Literal["1"]
    lauf_id: str
    application_id: str = Field(max_length=200)
    artifact_version: int
    firma: str = Field(max_length=200)
    rolle: str = Field(max_length=200)
    formular_url: str = Field(max_length=2000)
    werte: dict[str, _Text2000]
    standardwerte: dict[Literal["gehalt", "eintritt", "arbeitserlaubnis"], _Text2000]
    dateien: dict[
        Literal["gesamt", "anschreiben", "lebenslauf"],
        Literal["Felix_Baumann_Bewerbung.pdf", "Anschreiben.pdf", "Lebenslauf.pdf"],
    ]

    _lauf = field_validator("lauf_id")(_lauf_id_pruefen)

    @field_validator("formular_url")
    @classmethod
    def _nur_https(cls, wert: str) -> str:
        if not wert.startswith("https://"):
            raise ValueError("formular_url muss mit https:// beginnen")
        return wert

    @field_validator("werte")
    @classmethod
    def _werte_schluessel(cls, wert: dict[str, str]) -> dict[str, str]:
        if not set(wert) <= _ERLAUBTE_WERTE:
            raise ValueError("werte enthaelt unbekannte Schluessel")
        return wert


class BefehlV1(_Basis):
    schema_version: Literal["1"]
    lauf_id: str
    nr: int = Field(ge=1)
    art: Literal["oeffnen", "beenden", "selbst_oeffnen", "fuellen"]
    feldtabelle_sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    antworten: dict[Annotated[str, Field(max_length=40)], _Text2000]

    _lauf = field_validator("lauf_id")(_lauf_id_pruefen)


class MeldungV1(_Basis):
    schema_version: Literal["1"]
    lauf_id: str
    nr: int = Field(ge=1)
    art: Literal[
        "vorbereitet",
        "frage",
        "selbst_bewerben",
        "offline",
        "im_fenster",
        "abgelehnt",
        "fehlgeschlagen",
        "abgeschickt",
        "sitzung_ende",
        "gefuellt",
        "nicht_gefuellt",
    ]
    hindernis: Hindernis | None = None
    feldtabelle: tuple[FeldZeileV1, ...] = Field(default=(), max_length=200)
    fragen: tuple[FrageV1, ...] = Field(default=(), max_length=20)
    fehler: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,40}$")
    status_code: int | None = Field(default=None, ge=100, le=599)  # HTTP-Status
    rest_nach_freigabe: bool = False
    bild: bool = False
    formular_adresse: str | None = None
    formular_adresse_art: FundArt | None = None
    am: datetime

    _lauf = field_validator("lauf_id")(_lauf_id_pruefen)

    @model_validator(mode="after")
    def _formular_adresse_gueltig(self) -> "MeldungV1":
        if self.formular_adresse is None and self.formular_adresse_art is None:
            return self
        if self.formular_adresse is None or self.formular_adresse_art is None:
            raise ValueError("formular_adresse und formular_adresse_art nur zusammen")
        if self.art not in ("vorbereitet", "selbst_bewerben"):
            raise ValueError("formular_adresse nur bei vorbereitet oder selbst_bewerben")
        if self.formular_adresse != formular_adresse_pruefen(self.formular_adresse):
            raise ValueError("formular_adresse ungueltig")
        return self


_M = TypeVar("_M", AuftragV1, BefehlV1, MeldungV1)

# --- Schreiben --------------------------------------------------------------


def _ordner_anlegen(ordner: Path) -> None:
    ordner.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(ordner, 0o755)
    except OSError:  # Windows: kein Effekt
        pass


def _atomar_schreiben(pfad: Path, daten: bytes) -> None:
    """Temp-Datei im selben Ordner, dann `os.replace`: Leser sehen nie eine halbe Datei."""
    fd, tmp = tempfile.mkstemp(dir=pfad.parent, prefix=pfad.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(daten)
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, pfad)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def auftrag_schreiben(wurzel: Path, auftrag: AuftragV1, dateien: Mapping[str, bytes]) -> None:
    ordner = wurzel / auftrag.lauf_id
    _ordner_anlegen(ordner)
    for name, inhalt in dateien.items():
        if name not in auftrag.dateien.values():
            raise ValueError("unerwarteter Dateiname im Auftrag")
        _atomar_schreiben(ordner / name, inhalt)
    # auftrag.json zuletzt: Sobald sie da ist, liegen die PDFs schon bereit.
    _atomar_schreiben(ordner / "auftrag.json", auftrag.model_dump_json().encode("utf-8"))


def befehl_schreiben(wurzel: Path, befehl: BefehlV1) -> None:
    ordner = wurzel / befehl.lauf_id
    _ordner_anlegen(ordner)
    _atomar_schreiben(ordner / f"befehl-{befehl.nr}.json", befehl.model_dump_json().encode("utf-8"))


def not_aus_spiegeln(wurzel: Path, an: bool) -> None:
    pfad = wurzel / _NOT_AUS
    if an:
        _ordner_anlegen(wurzel)
        _atomar_schreiben(pfad, b"1")
    else:
        pfad.unlink(missing_ok=True)


def not_aus_gesetzt(wurzel: Path) -> bool:
    pfad = wurzel / _NOT_AUS
    return pfad.is_file() and not pfad.is_symlink()


def lebenszeichen_schreiben(wurzel: Path, um: datetime) -> None:
    """`<meldungen>/lebenszeichen.json` mit `{"um": <ISO-Zeit UTC>}`, atomar (R60)."""
    if um.tzinfo is None or um.utcoffset() is None:
        raise ValueError("Lebenszeichen braucht eine Zeitzone")
    wurzel.mkdir(parents=True, exist_ok=True)  # die Wurzel ist das Volume: Rechte bleiben, wie sie sind
    daten = {"um": um.astimezone(timezone.utc).isoformat()}
    _atomar_schreiben(wurzel / LEBENSZEICHEN, json.dumps(daten).encode("utf-8"))


def meldung_schreiben(wurzel: Path, meldung: MeldungV1, bild: bytes | None) -> None:
    if bild is not None and not meldung.bild:
        raise ValueError("Bild uebergeben, aber meldung.bild ist False")
    ordner = wurzel / meldung.lauf_id
    _ordner_anlegen(ordner)
    # Bild zuerst: Eine sichtbare Meldung mit bild=True hat ihr Bild schon.
    if bild is not None:
        _atomar_schreiben(ordner / f"bild-{meldung.nr}.png", bild)
    _atomar_schreiben(
        ordner / f"meldung-{meldung.nr}.json", meldung.model_dump_json().encode("utf-8")
    )


# --- Lesen ------------------------------------------------------------------


def _verworfen(lauf_id: str | None, code: str) -> None:
    _LOG.warning("protokoll: verworfen lauf_id=%s code=%s", lauf_id or "-", code)


def _lies(pfad: Path, grenze: int) -> bytes | str:
    """Gibt die Bytes zurueck oder einen Code (str); `fehlt` heisst: nicht vorhanden."""
    try:
        if pfad.is_symlink():
            return "symlink"
        if not pfad.is_file():
            return "fehlt"
        if pfad.stat().st_size > grenze:
            return "zu_gross"
        with open(pfad, "rb") as f:
            daten = f.read(grenze + 1)
    except OSError:
        return "lesefehler"
    return "zu_gross" if len(daten) > grenze else daten


def _lauf_ordner(wurzel: Path, lauf_id: str) -> Path | None:
    if not isinstance(lauf_id, str) or not LAUF_ID.fullmatch(lauf_id):
        _verworfen(None, "lauf_id_ungueltig")
        return None
    ordner = wurzel / lauf_id
    if ordner.is_symlink():
        _verworfen(lauf_id, "symlink")
        return None
    return ordner if ordner.is_dir() else None


def _parse(modell: type[_M], daten: bytes, lauf_id: str) -> _M | None:
    try:
        obj = modell.model_validate(json.loads(daten))
    except (ValueError, ValidationError):  # JSON- und Schemafehler; Inhalt wird nicht geloggt
        _verworfen(lauf_id, "ungueltig")
        return None
    if obj.lauf_id != lauf_id:
        _verworfen(lauf_id, "fremde_lauf_id")
        return None
    return obj


def auftraege_lesen(wurzel: Path) -> list[AuftragV1]:
    if not wurzel.is_dir():
        return []
    ergebnis: list[AuftragV1] = []
    for eintrag in sorted(wurzel.iterdir(), key=lambda p: p.name):
        if not LAUF_ID.fullmatch(eintrag.name) or eintrag.is_symlink() or not eintrag.is_dir():
            continue
        roh = _lies(eintrag / "auftrag.json", AUFTRAG_MAX)
        if roh == "fehlt":
            continue
        if isinstance(roh, str):
            _verworfen(eintrag.name, roh)
            continue
        auftrag = _parse(AuftragV1, roh, eintrag.name)
        if auftrag is not None:
            ergebnis.append(auftrag)
    return ergebnis


def befehle_lesen(wurzel: Path, lauf_id: str, ab_nr: int) -> list[BefehlV1]:
    ordner = _lauf_ordner(wurzel, lauf_id)
    if ordner is None:
        return []
    # Befehlsnummern vergibt die Datenbank; ein fehlgeschlagenes Schreiben laesst eine Luecke,
    # und spaetere Befehle duerfen dem Worker deshalb nicht verborgen bleiben.
    nummern: list[int] = []
    try:
        namen = [eintrag.name for eintrag in ordner.iterdir()]
    except OSError:
        _verworfen(lauf_id, "lesefehler")
        return []
    for name in namen:
        treffer = _BEFEHL_DATEI.fullmatch(name)
        if treffer is not None and int(treffer.group(1)) >= max(ab_nr, 1):
            nummern.append(int(treffer.group(1)))
    ergebnis: list[BefehlV1] = []
    for nr in sorted(nummern):
        roh = _lies(ordner / f"befehl-{nr}.json", MELDUNG_MAX)
        if isinstance(roh, str):
            if roh != "fehlt":
                _verworfen(lauf_id, roh)
            continue
        befehl = _parse(BefehlV1, roh, lauf_id)
        if befehl is not None and befehl.nr == nr:
            ergebnis.append(befehl)
    return ergebnis


def meldungen_lesen(
    wurzel: Path, lauf_id: str, ab_nr: int
) -> list[tuple[MeldungV1 | None, int, bytes | None]]:
    """Liest `meldung-<nr>.json` ab `ab_nr` bis zur ersten fehlenden Nummer.

    Jede vorhandene Nummer ergibt genau ein Tupel; ein Ausschuss wird als
    `(None, nr, None)` gemeldet und belegt seine Nummer.
    """
    ordner = _lauf_ordner(wurzel, lauf_id)
    if ordner is None:
        return []
    ergebnis: list[tuple[MeldungV1 | None, int, bytes | None]] = []
    nr = max(ab_nr, 1)
    while True:
        roh = _lies(ordner / f"meldung-{nr}.json", MELDUNG_MAX)
        if roh == "fehlt":
            return ergebnis
        meldung: MeldungV1 | None = None
        bild: bytes | None = None
        if isinstance(roh, str):
            _verworfen(lauf_id, roh)
        else:
            meldung = _parse(MeldungV1, roh, lauf_id)
            if meldung is not None and meldung.nr != nr:
                _verworfen(lauf_id, "falsche_nr")
                meldung = None
            if meldung is not None and meldung.bild:
                bild = _bild_lesen(ordner / f"bild-{nr}.png", lauf_id)
        ergebnis.append((meldung, nr, bild))
        nr += 1


MeldungsStand = Literal["keine", "neue", "wurzel_fehlt", "ordner_fehlt", "unlesbar"]


def meldungen_stand(wurzel: Path, lauf_id: str, nr: int) -> MeldungsStand:
    """Liegt fuer den Lauf eine Meldungsdatei mit einer Nummer ueber `nr` (R61)? Fuer das Pult:
    `nr` ist die zuletzt verarbeitete Meldung, eine hoehere hat der Tick noch nicht gewirkt.
    Liest nur Dateinamen, nie Inhalte. `keine` heisst sicher nichts; `neue` heisst eine liegt.
    Fail closed mit Ursache (R69): `wurzel_fehlt` (kein Meldungsverzeichnis), `ordner_fehlt`
    (der Ordner des Laufs fehlt, obwohl schon eine Meldung verarbeitet ist: nicht das Volume des
    Workers), `unlesbar` (anderer OSError). Wirft ValueError nur bei einer ungueltigen Lauf-ID."""
    if not LAUF_ID.fullmatch(lauf_id):
        raise ValueError("Lauf-ID ungueltig")
    try:
        if not wurzel.is_dir():
            return "wurzel_fehlt"
        with os.scandir(wurzel / lauf_id) as eintraege:
            for eintrag in eintraege:
                treffer = _MELDUNG_DATEI.fullmatch(eintrag.name)
                if treffer is not None and int(treffer.group(1)) > nr:
                    return "neue"
    except FileNotFoundError:
        return "ordner_fehlt" if nr > 0 else "keine"
    except OSError:
        return "unlesbar"
    return "keine"


def lebenszeichen_lesen(wurzel: Path) -> datetime | None:
    """Zeit des letzten Lebenszeichens (UTC) oder None: fehlt, Symlink, zu gross, kein JSON,
    keine Zeit mit Zeitzone. Wirft nie und loggt nichts; die Zentrale liest es je Takt (R60)."""
    roh = _lies(wurzel / LEBENSZEICHEN, _LEBENSZEICHEN_MAX)
    if isinstance(roh, str):
        return None
    try:
        daten = json.loads(roh)
        wert = daten.get("um") if isinstance(daten, dict) else None
        um = datetime.fromisoformat(wert) if isinstance(wert, str) else None
        if um is None or um.tzinfo is None or um.utcoffset() is None:
            return None
        return um.astimezone(timezone.utc)
    except (ValueError, OverflowError, RecursionError):  # auch UnicodeDecodeError
        return None


def auftrag_lesen(wurzel: Path, lauf_id: str) -> AuftragV1 | None:
    """Liest genau `<wurzel>/<lauf_id>/auftrag.json`. Fehlt sie, ist sie ein Symlink, zu gross,
    ungueltig oder traegt sie eine fremde Lauf-ID, gibt es None. Wirft nie."""
    try:
        ordner = _lauf_ordner(wurzel, lauf_id)
        if ordner is None:
            return None
        roh = _lies(ordner / "auftrag.json", AUFTRAG_MAX)
        if roh == "fehlt":
            return None
        if isinstance(roh, str):
            _verworfen(lauf_id, roh)
            return None
        return _parse(AuftragV1, roh, lauf_id)
    except (OSError, ValueError, RecursionError):
        return None


def _bild_lesen(pfad: Path, lauf_id: str) -> bytes | None:
    roh = _lies(pfad, BILD_MAX)
    if roh == "fehlt":
        return None
    if isinstance(roh, str):
        _verworfen(lauf_id, "bild_" + roh)
        return None
    if not roh.startswith(_PNG_KOPF):
        _verworfen(lauf_id, "bild_kein_png")
        return None
    return roh
