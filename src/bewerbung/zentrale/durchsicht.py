"""Durchsicht: jede Fassung geht einmal an eine zweite Person (Task 24,
Erweiterung vom 14.10.2026), und erst nach ihrem GO an den Nutzer (M4 Teil 1).

Fuer jede Fassung eines Anschreibens, deren Unterlagen-Freigabe-Mail an den
Nutzer zugestellt oder bis zum GO zurueckgehalten wurde (Ereignis
`benachrichtigung.zugestellt` bzw. `benachrichtigung.zurueckgehalten`, Stufe
`documents`), schickt die Zentrale eine Mail "Zur Durchsicht" an die fest
konfigurierte Pruefadresse (BENACHRICHTIGUNG_DURCHSICHT_AN,
Benachrichtiger.durchsicht_senden). Archivierte Bewerbungen bekommen keine
(blockierte schon: die Durchsicht bewertet den Entwurf, nicht den Versand).
Sie traegt ein ZIP mit allem, was die Zentrale zur Bewerbung hat:

  Anschreiben.pdf     die an die Fassung gebundenen Bytes (Pfad unter der
                      Artefaktwurzel, sha256 wie in der Datenbank)
  Lebenslauf.pdf      aus BEWERBUNG_LEBENSLAUF_VORLAGE gerendert; scheitert
                      das, fehlt die Datei und der Steckbrief nennt den Typ
  Stellenanzeige.txt  der vollstaendige Anzeigentext (jobs.description)
  Anschreiben.txt     der eingereichte Entwurf dieser Fassung als Text
  Steckbrief.txt      Eckdaten, Bewertung, Pruefhinweise, Datum

Der Mailtext traegt die Kennung der Bewerbung (`Kennung: <application_id>`;
Antworten der zweiten Person lassen sich darueber zuordnen) und ab Fassung 2
den Block "Was ist neu gegenueber Fassung N-1" (aenderungen.was_ist_neu: die
Briefangaben und die Saetze, die sich gegenueber der Vorfassung geaendert
haben). Fehlt der Entwurf einer der beiden Fassungen oder scheitert der
Vergleich, steht dort, dass er nicht verfuegbar ist; die Mail geht trotzdem raus.
Die Dateien im ZIP bleiben dieselben fuenf.

Keine Freigabe-Links, keine Tokens: Diese Bausteine bekommen nie
ApprovalEnvelopes oder Tokens, nur Repository, Pfade und Zeiten. Freigeben
kann weiterhin nur der Nutzer ueber seine eigene Freigabe-Mail.

Ereignisse `durchsicht.zugestellt` / `durchsicht.fehlgeschlagen` mit
`artifact_version`, ein Grund nur als fester Code (`zu_gross`,
`unterlage_fehlt`, ...) oder Typname — nie Text, Token oder Adresse.
Fehlgeschlagen: in spaeteren Ticks erneut, mit derselben Wartezeit wie die
Nachzustellung (15 min bis 16 h), solange keine neuere Fassung existiert.
Endgueltig fuer diese Fassung (kein automatischer neuer Versuch) sind
`unterlage_fehlt` (Anschreiben-PDF weicht vom Beleg ab, liegt ausserhalb der
Artefaktwurzel oder ist nicht gebunden), `zu_gross` und `inhalt_gesperrt`
(Betreff, Text oder eine Textdatei im ZIP — auch die fremde Stellenanzeige —
hat die Form eines Freigabe-Links, siehe benachrichtigung.InhaltGesperrt);
von Hand bleibt `bewerbung durchsicht-senden`. Der Befehl prueft dasselbe und
verweigert eine gesperrte Fassung ebenfalls.

Zustellung mindestens einmal, nicht hoechstens einmal: Die Mail geht vor dem
Ereignis raus. Scheitert danach das Schreiben von `durchsicht.zugestellt`
(Datenbank gesperrt, Prozess beendet), gilt die Fassung als nicht
zugestellt, und ein spaeterer Tick schickt die Durchsicht ein weiteres Mal.

GO (M4 Teil 1, Task 5): Mit Pruefadresse haelt der Tick die Freigabe-Mail der
Unterlagen zurueck, bis fuer genau diese Fassung `durchsicht.go` vorliegt
(`go_erfassen`, CLI `bewerbung durchsicht-go`). Kein neuer Zustand: "wartet auf
Durchsicht" ist `wartet_auf_unterlagenfreigabe` mit einem
`benachrichtigung.zurueckgehalten` als letztem Zustellereignis. Nach dem GO
widerruft die Nachzustellung die nie versandten Tokens und stellt die Mail mit
frischen zu. Ein GO fuer eine aeltere Fassung wird abgelehnt.

Sichtbarkeit (Final-Review I1): `bewerbung durchsicht-offen`
(zurueckgehaltene_fassungen) listet jede Fassung, deren Freigabe-Mail auf das
GO wartet, mit dem Stand ihrer Durchsicht-Mail. Scheitert die Durchsicht
endgueltig, sieht die Pruefende die Fassung nie — die Tick-Zeile nennt das
einmal mit festem Grund und HINWEIS_ENDGUELTIG (Durchsichtbilanz.endgueltig).

Ohne Pruefadresse (Variable leer) tut dieses Modul nichts; die Freigabe-Mail
geht sofort.
"""

from __future__ import annotations

import io
import json
import logging
import re
import tempfile
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

from bewerbung import anschreiben, render
from bewerbung.zentrale import aenderungen, entwuerfe, zustellung
from bewerbung.zentrale.benachrichtigung import (
    Anhang,
    Benachrichtiger,
    InhaltGesperrt,
    betreff_mit_fassung,
)
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.modelle import ApplicationStatus

ZUGESTELLT = "durchsicht.zugestellt"
FEHLGESCHLAGEN = "durchsicht.fehlgeschlagen"
GO = "durchsicht.go"
_QUELLE_MAX = 100
_ENTSCHEIDUNG = {"approve": "Freigeben", "revise": "Überarbeiten", "reject": "Ablehnen"}
# Groesser geht die Mail nicht raus; zuerst faellt der Lebenslauf weg.
MAX_ZIP_BYTES = 20 * 1024 * 1024
ZU_GROSS = "zu_gross"
UNTERLAGE_FEHLT = "unterlage_fehlt"
# Die Mail truege einen Freigabe-Link (benachrichtigung.InhaltGesperrt). Der
# Inhalt der Fassung aendert sich nicht von allein: ein Wiederholen und jedes
# neue Rendern des Lebenslaufs waeren umsonst.
INHALT_GESPERRT = "inhalt_gesperrt"
# Gruende, nach denen diese Fassung nicht automatisch neu versucht wird.
ENDGUELTIG = frozenset({UNTERLAGE_FEHLT, ZU_GROSS, INHALT_GESPERRT})
_ARCHIVIERT = ApplicationStatus.ARCHIVIERT.value
# "Bericht <pfad>" in der Begruendung des Rankings (aufnahme._begruendung).
_BERICHT = re.compile(r"Bericht (.+?)(?= · |$)")
NUR_FELIX = "Freigeben kann nur Felix über seine eigene Freigabe-Mail."
LEBENSLAUF_PDF = "Lebenslauf.pdf"
_DATEIEN = {
    "Anschreiben.pdf": "das Anschreiben dieser Fassung, wie es zur Freigabe vorliegt",
    LEBENSLAUF_PDF: "der Lebenslauf",
    "Stellenanzeige.txt": "der vollständige Anzeigentext",
    "Anschreiben.txt": "der Brief als Text (Empfänger, Datum, Betreff, Anrede, Text, Gruß)",
    "Steckbrief.txt": "Eckdaten, Bewertung, Prüfhinweise",
}
_ALS_ZEILENUMBRUCH = frozenset({"Zl", "Zp"})
_UMLAUTE = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
)
_NICHT_ALNUM = re.compile(r"[^A-Za-z0-9]+")
_FIRMA_KURZ = 40
_LOG = logging.getLogger(__name__)

LebenslaufQuelle = Callable[[], tuple[bytes | None, str | None]]


class DurchsichtFehler(Exception):
    """Die Durchsicht wurde nicht gebaut; `grund` ist ein fester Code."""

    def __init__(self, grund: str) -> None:
        super().__init__(grund)
        self.grund = grund


class DurchsichtNichtMoeglich(Exception):
    """Fuer den Betreiberbefehl: Fassung oder Einrichtung passen nicht. Der
    Text nennt Bewerbung und Fassung, nie eine Adresse."""


@dataclass(frozen=True)
class Durchsicht:
    betreff: str
    text: str
    anhang: Anhang
    # Warum Lebenslauf.pdf fehlt (Typname oder "zu_gross"); None, wenn er beiliegt.
    ohne_lebenslauf: str | None


@dataclass(frozen=True)
class Durchsichtbilanz:
    zugestellt: int = 0
    fehlgeschlagen: int = 0
    # (application_id, Fassung, Grund) jeder Durchsicht, die in diesem Durchlauf
    # endgueltig scheiterte (ENDGUELTIG): die Pruefende sieht diese Fassung nie
    # und gibt kein GO — die Tick-Zeile nennt sie (Final-Review I1).
    endgueltig: tuple[tuple[str, int, str], ...] = ()


# Fester Hinweis der Tick-Zeile zu einer endgueltig gescheiterten Durchsicht.
HINWEIS_ENDGUELTIG = (
    "Durchsicht endgueltig gescheitert: die Pruefende sieht diese Fassung nicht, "
    "die Freigabe-Mail wartet. Unterlagen pruefen und `bewerbung durchsicht-senden`, "
    "oder ohne Durchsicht `bewerbung durchsicht-go`; Ueberblick: `bewerbung durchsicht-offen`."
)
# Stand der Durchsicht-Mail einer zurueckgehaltenen Fassung (zurueckgehaltene_fassungen).
STAND_ZUGESTELLT = "zugestellt"
STAND_FEHLGESCHLAGEN = "fehlgeschlagen"
STAND_ENDGUELTIG = "endgueltig"
STAND_AUSSTEHEND = "ausstehend"


@dataclass(frozen=True)
class ZurueckgehalteneFassung:
    """Eine Unterlagen-Fassung, deren Freigabe-Mail auf das GO wartet, mit dem
    Stand ihrer Durchsicht-Mail. Texte einzeilig und entschaerft; `grund` ist
    ein fester Code oder Typname."""

    application_id: str
    firma: str
    rolle: str
    fassung: int
    seit: datetime | None
    durchsicht: str
    grund: str | None = None
    versuche: int = 0
    zugestellt_am: datetime | None = None


# --- Texte ---------------------------------------------------------------------------


def _mehrzeilig(wert: object) -> str:
    """Mehrzeiliger Text aus Datenbank oder Anzeige fuer die Dateien im ZIP.

    Wie zustellung._anzeigetext: einzelne Surrogate werden U+FFFD,
    Formatzeichen fallen weg. Anders: Zeilen bleiben ("\\r\\n", "\\r" und
    Zeilen-/Absatztrenner werden "\\n"), Tabulatoren bleiben, alle anderen
    Steuerzeichen fallen weg, Adressen bleiben stehen (die Dateien tragen
    keine Freigabe-Links)."""
    text = "" if wert is None else str(wert)
    teile: list[str] = []
    for zeichen in text.replace("\r\n", "\n").replace("\r", "\n"):
        if zeichen in "\n\t":
            teile.append(zeichen)
            continue
        kategorie = unicodedata.category(zeichen)
        if kategorie == "Cs":
            teile.append(zustellung._ERSATZZEICHEN)
        elif kategorie in _ALS_ZEILENUMBRUCH:
            teile.append("\n")
        elif kategorie not in ("Cc", "Cf"):
            teile.append(zeichen)
    return "".join(teile)


def _anzeige_link(wert: object) -> str:
    """Die URL der Anzeige als echter Link, wenn sie eine http(s)-Adresse aus
    druckbarem ASCII ohne Leerraum ist; sonst entschaerft wie jeder Wert."""
    text = "" if wert is None else str(wert).strip()
    try:
        teile = urlsplit(text)
    except ValueError:
        return zustellung._anzeigetext(text) or "–"
    if (
        text.isascii()
        and text.isprintable()
        and " " not in text
        and teile.scheme in ("http", "https")
        and teile.netloc
    ):
        return text
    return zustellung._anzeigetext(text) or "–"


def zip_name(firma: object, fassung: int) -> str:
    """`Bewerbung_<Firma-kurz>_Fassung<N>.zip`, nur ASCII-Buchstaben, Ziffern
    und Bindestriche — kein Zeilenumbruch, kein Pfad, keine Kopfzeile."""
    text = unicodedata.normalize("NFKD", ("" if firma is None else str(firma)).translate(_UMLAUTE))
    ascii_text = text.encode("ascii", "ignore").decode("ascii")
    kurz = _NICHT_ALNUM.sub("-", ascii_text).strip("-")[:_FIRMA_KURZ].strip("-")
    return f"Bewerbung_{kurz or 'Firma'}_Fassung{int(fassung)}.zip"


def _letzter_sonntag(jahr: int, monat: int) -> datetime:
    """01:00 UTC am letzten Sonntag im Maerz bzw. Oktober (beide 31 Tage)."""
    tag = datetime(jahr, monat, 31, 1, 0, tzinfo=timezone.utc)
    return tag - timedelta(days=(tag.weekday() + 1) % 7)


def berliner_zeit(zeit: datetime) -> datetime:
    """Europe/Berlin ohne Zonendatenbank: Windows hat keine, und tzdata waere
    eine neue Abhaengigkeit. MEZ (+1), MESZ (+2) vom letzten Sonntag im Maerz
    01:00 UTC bis zum letzten Sonntag im Oktober 01:00 UTC (EU-Regel)."""
    utc = zeit.astimezone(timezone.utc)
    sommer = _letzter_sonntag(utc.year, 3) <= utc < _letzter_sonntag(utc.year, 10)
    return utc.astimezone(timezone(timedelta(hours=2 if sommer else 1)))


# --- Lebenslauf ----------------------------------------------------------------------


def lebenslauf_rendern(vorlage: Path) -> bytes:
    """Rendert die Lebenslauf-Vorlage in ein temporaeres Verzeichnis."""
    with tempfile.TemporaryDirectory(prefix="durchsicht-") as ordner:
        ziel = Path(ordner) / LEBENSLAUF_PDF
        render.docx_to_pdf(Path(vorlage), ziel)
        return ziel.read_bytes()


class _Lebenslauf:
    """Rendert hoechstens einmal je Durchlauf (Tick oder Befehl); ein Fehler
    bleibt als Typname stehen und laesst die Mail ohne Lebenslauf gehen."""

    def __init__(self, vorlage: Path) -> None:
        self._vorlage = vorlage
        self._ergebnis: tuple[bytes | None, str | None] | None = None

    def holen(self) -> tuple[bytes | None, str | None]:
        if self._ergebnis is None:
            try:
                self._ergebnis = (lebenslauf_rendern(self._vorlage), None)
            except Exception as fehler:  # noqa: BLE001 - nur der Typname zaehlt
                art = type(fehler).__name__
                _LOG.warning("Lebenslauf fuer die Durchsicht nicht gerendert (%s)", art)
                self._ergebnis = (None, art)
        return self._ergebnis


# --- Paket ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Angaben:
    """Einzeilige, bereinigte Werte aus Datenbank und Ranking."""

    kennung: str
    firma: str
    rolle: str
    ort: str
    link: str
    kanal: str
    score: str
    bewertung: str
    status: str


def _ohne_berichtspfad(bewertung: str) -> str:
    """Aus "Bericht <pfad>" wird "Bericht <dateiname>": kein lokaler Pfad
    (Windows oder POSIX) geht an die Pruefadresse."""

    def nur_name(treffer: re.Match[str]) -> str:
        pfad = treffer.group(1)
        return f"Bericht {PureWindowsPath(pfad).name or pfad}"

    return _BERICHT.sub(nur_name, bewertung)


def _angaben(application_id: str, kopf) -> _Angaben:
    fit = kopf["fit"]
    score = (
        "–"
        if fit is None
        else f"{fit / 20:.1f}".replace(".", ",") + f" / 5 (Fit {fit} von 100)"
    )
    return _Angaben(
        kennung=zustellung._anzeigetext(application_id),
        firma=zustellung._anzeigetext(kopf["company"]),
        rolle=zustellung._anzeigetext(kopf["role"]),
        ort=zustellung._anzeigetext(kopf["location"]) or "–",
        link=_anzeige_link(kopf["url"]),
        kanal=zustellung._anzeigetext(zustellung._KANAL.get(kopf["channel"], kopf["channel"])),
        score=score,
        bewertung=_ohne_berichtspfad(zustellung._anzeigetext(kopf["reason"])) or "–",
        status=zustellung._anzeigetext(kopf["status"]),
    )


def _steckbrief(
    angaben: _Angaben,
    fassung: int,
    hinweise: tuple[str, ...] | None,
    dateien: list[str],
    ohne_lebenslauf: str | None,
    jetzt: datetime,
) -> str:
    utc = jetzt.astimezone(timezone.utc)
    berlin = berliner_zeit(jetzt)
    zeilen = [
        "Steckbrief zur Durchsicht",
        "",
        f"Firma:          {angaben.firma}",
        f"Stelle:         {angaben.rolle}",
        f"Ort:            {angaben.ort}",
        f"Anzeige:        {angaben.link}",
        f"Versandweg:     {angaben.kanal}",
        f"Score:          {angaben.score}",
        f"Bewertung:      {angaben.bewertung}",
        f"Fassung:        {fassung}",
        f"Status:         {angaben.status}",
        f"Bewerbung:      {angaben.kennung}",
        f"Datum:          {utc:%d.%m.%Y %H:%M} UTC / {berlin:%d.%m.%Y %H:%M} Berlin",
        "",
        "Prüfhinweise:",
    ]
    if hinweise is None:
        zeilen.append("  nicht lesbar")
    elif not hinweise:
        zeilen.append("  keine")
    else:
        zeilen.extend(f"  - {hinweis}" for hinweis in hinweise)
    zeilen += ["", "Im ZIP:"]
    zeilen.extend(f"  - {name}" for name in dateien)
    if ohne_lebenslauf is not None:
        zeilen.append(f"  {LEBENSLAUF_PDF} fehlt ({ohne_lebenslauf})")
    zeilen += ["", NUR_FELIX]
    return "\n".join(zeilen) + "\n"


def _anschreiben_text(entwurf: entwuerfe.Entwurf | None) -> str:
    if entwurf is None:
        return (
            "Der eingereichte Entwurf dieser Fassung ist nicht lesbar; "
            "maßgeblich ist Anschreiben.pdf.\n"
        )
    return _mehrzeilig(
        entwuerfe.brieftext(anschreiben.klartext(entwurf.anschreiben), entwurf.brief)
    )


def _zip(dateien: dict[str, bytes], jetzt: datetime) -> bytes:
    zeitstempel = berliner_zeit(jetzt).timetuple()[:6]
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", compression=zipfile.ZIP_DEFLATED) as archiv:
        for name, inhalt in dateien.items():
            eintrag = zipfile.ZipInfo(name, date_time=zeitstempel)
            eintrag.compress_type = zipfile.ZIP_DEFLATED
            eintrag.external_attr = 0o644 << 16
            archiv.writestr(eintrag, inhalt)
    return puffer.getvalue()


def _was_neu(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    entwurf: entwuerfe.Entwurf | None,
) -> list[str] | None:
    """Die Zeilen fuer "Was ist neu" oder None, wenn es nichts zu vergleichen
    gibt: Fassung 1 hat keine Vorfassung; fehlt oder bricht einer der beiden
    Entwuerfe, steht in der Mail "nicht verfuegbar" (siehe _mailtext)."""
    if artifact_version < 2 or entwurf is None:
        return None
    try:
        vorher = entwuerfe.entwurf_fuer_version(repository, application_id, artifact_version - 1)
        if vorher is None:
            return None
        return aenderungen.was_ist_neu(vorher, entwurf)
    except Exception:  # noqa: BLE001 - ein kaputter Vergleich haelt die Durchsicht nicht auf
        return None


def _mailtext(
    angaben: _Angaben,
    fassung: int,
    name: str,
    dateien: list[str],
    ohne_lebenslauf: str | None,
    was_neu: list[str] | None,
    application_id: str,
) -> tuple[str, str]:
    zeilen = [
        f"Zur Durchsicht: Bewerbung bei {angaben.firma} (Fassung {fassung})",
        "",
        f"Firma:    {angaben.firma}",
        f"Stelle:   {angaben.rolle}",
        f"Anzeige:  {angaben.link}",
        # Antworten der zweiten Person werden ueber diese Zeile zugeordnet: Wortlaut
        # und Schreibweise ("Kennung: " + application_id) nicht aendern.
        f"Kennung: {zustellung._anzeigetext(application_id)}",
        "",
    ]
    if fassung >= 2:
        zeilen.append(f"Was ist neu gegenüber Fassung {fassung - 1}:")
        if was_neu is None:
            zeilen.append(f"  (Vergleich mit Fassung {fassung - 1} nicht verfügbar)")
        else:
            # Wie jeder Wert im Rumpf: einzeilig, Adressen entschaerft.
            zeilen.extend(f"  {zustellung._anzeigetext(zeile)}" for zeile in was_neu)
        zeilen.append("")
    zeilen.append(f"Im Anhang ({name}):")
    zeilen.extend(f"  - {datei}: {_DATEIEN[datei]}" for datei in dateien)
    if ohne_lebenslauf is not None:
        zeilen.append(f"  - {LEBENSLAUF_PDF} fehlt diesmal ({ohne_lebenslauf})")
    zeilen += [
        "",
        NUR_FELIX,
        "",
        "Diese Nachricht kommt von der Bewerbungszentrale.",
    ]
    betreff = betreff_mit_fassung(f"Zur Durchsicht: {angaben.firma} – {angaben.rolle}", fassung)
    return betreff, "\n".join(zeilen) + "\n"


def durchsicht_bauen(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    *,
    artifact_root: Path,
    lebenslauf: LebenslaufQuelle,
    jetzt: datetime,
) -> Durchsicht:
    """Betreff, Text und ZIP der Durchsicht-Mail einer Fassung. Wirft
    DurchsichtFehler mit festem Code, wenn sie nicht gebaut werden kann."""
    try:
        wurzel = Path(artifact_root).resolve(strict=True)
    except (OSError, ValueError):
        raise DurchsichtFehler("unterlage_nicht_erreichbar") from None
    kopf = repository.connection.execute(
        """
        SELECT a.company, a.role, a.channel, a.status, j.location, j.url,
               j.description, r.fit, r.reason
        FROM applications AS a
        LEFT JOIN jobs AS j ON j.job_id = a.job_id
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        WHERE a.application_id = ?
        """,
        (application_id,),
    ).fetchone()
    if kopf is None:
        raise DurchsichtFehler("bewerbung_fehlt")
    try:
        pdf = zustellung._anschreiben(repository, application_id, artifact_version, wurzel)
    except zustellung.UnterlageFehlt:
        raise DurchsichtFehler(UNTERLAGE_FEHLT) from None
    except zustellung.UnterlageNichtErreichbar:
        raise DurchsichtFehler("unterlage_nicht_erreichbar") from None
    hinweise: tuple[str, ...] | None
    try:
        hinweise = tuple(
            text
            for text in (
                zustellung._anzeigetext(hinweis)
                for hinweis in zustellung._pruefhinweise(
                    repository, application_id, artifact_version, wurzel
                )
            )
            if text
        )
    except Exception:  # noqa: BLE001 - Pruefhinweise nur, sofern lesbar
        hinweise = None
    try:
        entwurf = entwuerfe.entwurf_fuer_version(repository, application_id, artifact_version)
    except Exception:  # noqa: BLE001 - ein kaputter Entwurf haelt die Durchsicht nicht auf
        entwurf = None
    angaben = _angaben(application_id, kopf)
    anzeige = _mehrzeilig(kopf["description"])
    feste = {
        "Stellenanzeige.txt": anzeige if anzeige.strip() else "(Kein Anzeigentext gespeichert.)\n",
        "Anschreiben.txt": _anschreiben_text(entwurf),
    }

    def packen(cv: bytes | None, ohne: str | None) -> tuple[bytes, list[str]]:
        dateien: dict[str, bytes] = {"Anschreiben.pdf": pdf.inhalt}
        if cv is not None:
            dateien[LEBENSLAUF_PDF] = cv
        for name, text in feste.items():
            dateien[name] = text.encode("utf-8")
        namen = [*dateien, "Steckbrief.txt"]
        dateien["Steckbrief.txt"] = _steckbrief(
            angaben, artifact_version, hinweise, namen, ohne, jetzt
        ).encode("utf-8")
        return _zip(dateien, jetzt), namen

    cv, ohne_lebenslauf = lebenslauf()
    paket, namen = packen(cv, ohne_lebenslauf)
    if len(paket) > MAX_ZIP_BYTES and cv is not None:
        ohne_lebenslauf = ZU_GROSS
        paket, namen = packen(None, ohne_lebenslauf)
    if len(paket) > MAX_ZIP_BYTES:
        raise DurchsichtFehler(ZU_GROSS)
    name = zip_name(angaben.firma, artifact_version)
    betreff, text = _mailtext(
        angaben,
        artifact_version,
        name,
        namen,
        ohne_lebenslauf,
        _was_neu(repository, application_id, artifact_version, entwurf),
        application_id,
    )
    return Durchsicht(betreff, text, Anhang(name, paket, untertyp="zip"), ohne_lebenslauf)


# --- Zustellung ----------------------------------------------------------------------


def _eine_zustellen(
    repository: ZentraleRepository,
    benachrichtiger: Benachrichtiger,
    application_id: str,
    artifact_version: int,
    *,
    artifact_root: Path,
    lebenslauf: LebenslaufQuelle,
    jetzt: datetime,
) -> tuple[str, dict[str, object]]:
    """Ereignistyp und Angaben fuer genau eine Durchsicht; wirft nie (ausser
    BaseException). Gruende sind feste Codes oder Typnamen: der Text einer
    Ausnahme kann die Pruefadresse tragen (Antwort des Mailservers)."""
    try:
        paket = durchsicht_bauen(
            repository,
            application_id,
            artifact_version,
            artifact_root=artifact_root,
            lebenslauf=lebenslauf,
            jetzt=jetzt,
        )
    except DurchsichtFehler as fehler:
        return FEHLGESCHLAGEN, {"artifact_version": artifact_version, "grund": fehler.grund}
    except Exception as fehler:  # noqa: BLE001 - etwa ein nicht dekodierbarer Datenbankwert
        return FEHLGESCHLAGEN, {
            "artifact_version": artifact_version,
            "grund": type(fehler).__name__,
        }
    try:
        benachrichtiger.durchsicht_senden(paket.betreff, paket.text, (paket.anhang,))
    except InhaltGesperrt:
        # Fester Code statt Typname (und endgueltig, siehe ENDGUELTIG); der Text
        # der Ausnahme bliebe ohnehin aussen vor.
        return FEHLGESCHLAGEN, {"artifact_version": artifact_version, "grund": INHALT_GESPERRT}
    except Exception as fehler:  # noqa: BLE001 - nur der Typname, nie Text oder Adresse
        return FEHLGESCHLAGEN, {
            "artifact_version": artifact_version,
            "grund": type(fehler).__name__,
        }
    angaben: dict[str, object] = {"artifact_version": artifact_version}
    if paket.ohne_lebenslauf is not None:
        angaben["ohne_lebenslauf"] = paket.ohne_lebenslauf
    return ZUGESTELLT, angaben


def _festhalten(
    repository: ZentraleRepository,
    application_id: str,
    run_id: str,
    ereignis: str,
    angaben: dict[str, object],
    *,
    actor: str = "control-plane",
) -> None:
    """Wie zustellung._festhalten: scheitert das Ereignis, wird nur die Art
    geloggt und die naechste Durchsicht folgt."""
    try:
        repository.append_event(application_id, run_id, ereignis, actor, angaben)
    except Exception as fehler:  # noqa: BLE001 - die uebrigen Durchsichten gehen vor
        art = type(fehler).__name__
    else:
        return
    _LOG.warning(
        "Durchsicht-Ereignis %s fuer %s nicht gespeichert (%s)", ereignis, application_id, art
    )


@dataclass
class _Stand:
    run_id: str
    version: int
    angefragt: bool = False
    erledigt: bool = False
    endgueltig: bool = False
    fehlschlaege: int = 0
    letzter: datetime | None = None


def _nutzlast(roh: object) -> dict[str, object]:
    try:
        nutzlast = json.loads(str(roh))
    except ValueError:
        return {}
    return nutzlast if isinstance(nutzlast, dict) else {}


def faellige_durchsichten(
    repository: ZentraleRepository,
    *,
    jetzt: datetime,
    nach: timedelta = zustellung.NACHZUSTELLEN_NACH,
) -> tuple[tuple[str, str, int], ...]:
    """(application_id, run_id, Fassung) jeder nicht archivierten Bewerbung,
    deren aktuelle Fassung per Freigabe-Mail (Stufe documents) zugestellt oder
    bis zum GO zurueckgehalten wurde, noch keine zugestellte Durchsicht hat,
    nicht endgueltig gescheitert ist (ENDGUELTIG) und deren Wartezeit nach
    Fehlschlaegen um ist. Aeltere Fassungen zaehlen nicht: eine neuere beendet
    die Wiederholung."""
    if not isinstance(jetzt, datetime) or jetzt.utcoffset() is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    zeilen = repository.connection.execute(
        """
        SELECT e.application_id, e.event_type, e.payload_json, e.created_at,
               a.run_id, a.artifact_version AS aktuell
        FROM events AS e
        JOIN applications AS a ON a.application_id = e.application_id
        WHERE e.event_type IN (?, ?, ?, ?) AND a.status <> ?
        ORDER BY e.event_id
        """,
        (
            zustellung.ZUGESTELLT,
            zustellung.ZURUECKGEHALTEN,
            ZUGESTELLT,
            FEHLGESCHLAGEN,
            _ARCHIVIERT,
        ),
    ).fetchall()
    stand: dict[str, _Stand] = {}
    for zeile in zeilen:
        nutzlast = _nutzlast(zeile["payload_json"])
        version = nutzlast.get("artifact_version")
        if type(version) is not int or version != zeile["aktuell"]:
            continue
        eintrag = stand.setdefault(zeile["application_id"], _Stand(zeile["run_id"], version))
        typ = zeile["event_type"]
        if typ in (zustellung.ZUGESTELLT, zustellung.ZURUECKGEHALTEN):
            eintrag.angefragt = eintrag.angefragt or nutzlast.get("stage") == "documents"
        elif typ == ZUGESTELLT:
            eintrag.erledigt = True
        else:
            grund = nutzlast.get("grund")
            eintrag.endgueltig = eintrag.endgueltig or (
                isinstance(grund, str) and grund in ENDGUELTIG
            )
            eintrag.fehlschlaege += 1
            eintrag.letzter = zustellung._zeitpunkt(zeile["created_at"]) or eintrag.letzter
    return tuple(
        (application_id, eintrag.run_id, eintrag.version)
        for application_id, eintrag in stand.items()
        if eintrag.angefragt
        and not eintrag.erledigt
        and not eintrag.endgueltig
        and zustellung.naechster_versuch_faellig(
            eintrag.fehlschlaege, eintrag.letzter, jetzt=jetzt, nach=nach
        )
    )


def durchsichten_zustellen(
    repository: ZentraleRepository,
    benachrichtiger: Benachrichtiger,
    *,
    artifact_root: Path,
    jetzt: datetime,
    nach: timedelta = zustellung.NACHZUSTELLEN_NACH,
    lebenslauf_vorlage: Path | None = None,
) -> Durchsichtbilanz:
    """Im Tick nach der Zustellung: jede faellige Durchsicht ein Versuch
    (Zustellung mindestens einmal, siehe Modultext).
    Ohne Pruefadresse nichts (keine Mail, kein Ereignis)."""
    if not benachrichtiger.durchsicht_eingerichtet:
        return Durchsichtbilanz()
    faellig = faellige_durchsichten(repository, jetzt=jetzt, nach=nach)
    if not faellig:
        return Durchsichtbilanz()
    lebenslauf = _Lebenslauf(lebenslauf_vorlage or anschreiben.vorlage_pfad())
    zugestellt = fehlgeschlagen = 0
    endgueltig: list[tuple[str, int, str]] = []
    for application_id, run_id, version in faellig:
        ereignis, angaben = _eine_zustellen(
            repository,
            benachrichtiger,
            application_id,
            version,
            artifact_root=artifact_root,
            lebenslauf=lebenslauf.holen,
            jetzt=jetzt,
        )
        if ereignis == ZUGESTELLT:
            zugestellt += 1
        else:
            fehlgeschlagen += 1
            grund = angaben.get("grund")
            if isinstance(grund, str) and grund in ENDGUELTIG:
                endgueltig.append((application_id, version, grund))
        _festhalten(repository, application_id, run_id, ereignis, angaben)
    return Durchsichtbilanz(zugestellt, fehlgeschlagen, tuple(endgueltig))


def manuell_senden(
    repository: ZentraleRepository,
    benachrichtiger: Benachrichtiger,
    application_id: str,
    *,
    artifact_root: Path,
    fassung: int | None = None,
    lebenslauf_vorlage: Path | None = None,
    jetzt: datetime | None = None,
) -> tuple[int, str | None]:
    """Betreiberbefehl `bewerbung durchsicht-senden`: sendet (erneut) fuer die
    aktuelle oder angegebene Fassung, gleich ob schon eine zugestellt wurde.
    Liefert (Fassung, Grund); Grund None heisst zugestellt — dann steht
    `durchsicht.zugestellt` mit `manuell: true` im Protokoll. KeyError fuer
    eine unbekannte Bewerbung."""
    if not benachrichtiger.durchsicht_eingerichtet:
        raise DurchsichtNichtMoeglich(
            "Durchsicht ist nicht eingerichtet: BENACHRICHTIGUNG_DURCHSICHT_AN ist leer"
        )
    zeile = repository.connection.execute(
        "SELECT run_id, artifact_version FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    if zeile is None:
        raise KeyError(application_id)
    aktuell = zeile["artifact_version"]
    version = aktuell if fassung is None else fassung
    if not 1 <= version <= aktuell:
        raise DurchsichtNichtMoeglich(
            f"Fassung {version} gibt es fuer {application_id} nicht (aktuell: Fassung {aktuell})"
        )
    ereignis, angaben = _eine_zustellen(
        repository,
        benachrichtiger,
        application_id,
        version,
        artifact_root=artifact_root,
        lebenslauf=_Lebenslauf(lebenslauf_vorlage or anschreiben.vorlage_pfad()).holen,
        jetzt=jetzt or datetime.now(timezone.utc),
    )
    if ereignis != ZUGESTELLT:
        return version, str(angaben.get("grund"))
    _festhalten(
        repository,
        application_id,
        zeile["run_id"],
        ZUGESTELLT,
        {**angaben, "manuell": True},
        actor="operator",
    )
    return version, None


# --- GO der Pruefenden (M4 Teil 1, Task 5) -------------------------------------------


def go_liegt_vor(repository: ZentraleRepository, application_id: str, artifact_version: int) -> bool:
    """Ob fuer genau diese Fassung ein `durchsicht.go` im Protokoll steht. Die
    Fassung steigt je Bewerbung nur an, die Nummer allein ist eindeutig."""
    for (roh,) in repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = ?",
        (application_id, GO),
    ):
        version = _nutzlast(roh).get("artifact_version")
        if type(version) is int and version == artifact_version:
            return True
    return False


def freigabe_wartet_auf_durchsicht(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    *,
    durchsicht_aktiv: bool = False,
) -> bool:
    """Ob die Unterlagen-Freigabe dieser Fassung auf das GO wartet. Nie, wenn
    fuer genau diese Fassung `durchsicht.go` vorliegt. Sonst ja, wenn ihr
    letztes Zustellereignis (Stufe documents) ZURUECKGEHALTEN ist.

    Mit `durchsicht_aktiv` (Pruefadresse eingerichtet) auch dann, wenn ihre
    Freigabe-Mail nie zugestellt wurde (kein ZUGESTELLT der Stufe documents
    fuer diese Fassung): Zwischen dem Ausstellen im Tick und dem Ereignis
    ZURUECKGEHALTEN gibt es kein Halte-Ereignis, und nach einem Absturz oder
    einem nicht gespeicherten Ereignis bleibt es aus — im Zweifel wartet die
    Fassung (fail closed). Eine schon zugestellte Fassung (vor dem GO-Tor
    ausgestellt) bleibt ohne GO entscheidbar.

    Die eine Stelle, die "wartet auf Durchsicht" bestimmt — fuer
    `zurueckgehaltene_fassungen` (ohne `durchsicht_aktiv`) und das Pult
    (freigaben.entscheiden_ohne_token, Pult-Karten). Nur lesend."""
    if go_liegt_vor(repository, application_id, artifact_version):
        return False
    ereignisse = zustellung._zustellereignisse(repository, application_id)
    if zustellung._zuletzt_zurueckgehalten(ereignisse, "documents", artifact_version):
        return True
    return durchsicht_aktiv and not any(
        typ == zustellung.ZUGESTELLT
        and nutzlast.get("stage") == "documents"
        and nutzlast.get("artifact_version") == artifact_version
        for typ, nutzlast, _zeit in ereignisse
    )


def _entscheidung(
    repository: ZentraleRepository, application_id: str, run_id: str, artifact_version: int
) -> str | None:
    """Die zuletzt verbrauchte Entscheidung ("approve", "revise", "reject") ueber
    die Unterlagen dieser Fassung, sonst None."""
    zeile = repository.connection.execute(
        """
        SELECT approved_decision FROM approvals
        WHERE application_id = ? AND run_id = ? AND stage = 'documents'
          AND artifact_version = ? AND consumed_at IS NOT NULL
        ORDER BY consumed_at DESC
        LIMIT 1
        """,
        (application_id, run_id, artifact_version),
    ).fetchone()
    return None if zeile is None else str(zeile["approved_decision"])


def go_erfassen(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    *,
    quelle: str,
    actor: str = "operator",
) -> bool:
    """Haelt das GO der Pruefenden fuer eine Fassung fest: `durchsicht.go` mit
    {"artifact_version": N, "quelle": quelle}. Der naechste Tick stellt dann die
    zurueckgehaltene Freigabe-Mail dieser Fassung mit frischen Tokens zu.

    Nur fuer eine Bewerbung in `wartet_auf_unterlagenfreigabe`, nur fuer ihre
    aktuelle Fassung und nur, solange ueber sie nicht entschieden ist (etwa
    Ueberarbeiten eingereiht) — sonst ValueError mit Grund; ein GO fuer eine
    aeltere Fassung bewirkt also nie eine Freigabe-Mail fuer die neue.
    KeyError fuer eine unbekannte Bewerbung. Liegt das GO fuer diese Fassung
    schon vor, schreibt es nichts und gibt False zurueck. Pruefen und Schreiben
    laufen unter einer Schreibsperre."""
    if type(artifact_version) is not int:
        raise ValueError("Fassung muss eine ganze Zahl sein.")
    if not isinstance(quelle, str) or not quelle.strip() or len(quelle) > _QUELLE_MAX:
        raise ValueError(f"Quelle des GO fehlt oder ist länger als {_QUELLE_MAX} Zeichen.")
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("GO erfassen braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if bewerbung.status is not ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE:
            raise ValueError(
                f"Bewerbung ist im Zustand '{bewerbung.status.value}'; ein GO gilt nur für "
                "eine Bewerbung, die auf die Unterlagenfreigabe wartet."
            )
        if artifact_version != bewerbung.artifact_version:
            raise ValueError(
                f"GO für Fassung {artifact_version} abgelehnt: aktuell ist Fassung "
                f"{bewerbung.artifact_version}."
            )
        if go_liegt_vor(repository, application_id, artifact_version):
            verbindung.rollback()
            return False
        entschieden = _entscheidung(repository, application_id, bewerbung.run_id, artifact_version)
        if entschieden is not None:
            wort = _ENTSCHEIDUNG.get(entschieden, "entschieden")
            raise ValueError(
                f"GO für Fassung {artifact_version} abgelehnt: über diese Fassung ist "
                f"schon entschieden ({wort})."
            )
        repository._insert_event(
            application_id,
            bewerbung.run_id,
            GO,
            actor,
            {"artifact_version": artifact_version, "quelle": quelle},
            _utc_now(),
        )
        verbindung.commit()
        return True
    except BaseException:
        verbindung.rollback()
        raise


# --- Zurueckgehaltene Freigabe-Mails (Final-Review I1) --------------------------------


def _seit_zurueckgehalten(
    ereignisse: list[tuple[str, dict[str, object], datetime | None]], version: int
) -> datetime | None:
    """Beginn der letzten Folge von ZURUECKGEHALTEN (Stufe documents, diese
    Fassung) am Ende ihrer Zustellereignisse."""
    seit: datetime | None = None
    for typ, nutzlast, zeit in ereignisse:
        if nutzlast.get("stage") != "documents" or nutzlast.get("artifact_version") != version:
            continue
        if typ != zustellung.ZURUECKGEHALTEN:
            seit = None
        elif seit is None:
            seit = zeit
    return seit


def _durchsicht_stand(
    repository: ZentraleRepository, application_id: str, version: int
) -> tuple[str, str | None, int, datetime | None]:
    """(Stand, Grund, Fehlversuche, erste Zustellung) der Durchsicht-Mail dieser
    Fassung: zugestellt vor endgueltig vor fehlgeschlagen vor ausstehend."""
    zugestellt_am: datetime | None = None
    versuche = 0
    letzter_grund: str | None = None
    endgueltig: str | None = None
    for zeile in repository.connection.execute(
        """
        SELECT event_type, payload_json, created_at FROM events
        WHERE application_id = ? AND event_type IN (?, ?)
        ORDER BY event_id
        """,
        (application_id, ZUGESTELLT, FEHLGESCHLAGEN),
    ):
        nutzlast = _nutzlast(zeile["payload_json"])
        fassung = nutzlast.get("artifact_version")
        if type(fassung) is not int or fassung != version:
            continue
        if zeile["event_type"] == ZUGESTELLT:
            zugestellt_am = zugestellt_am or zustellung._zeitpunkt(zeile["created_at"])
            continue
        versuche += 1
        grund = nutzlast.get("grund")
        letzter_grund = zustellung._anzeigetext(grund) if isinstance(grund, str) else None
        if isinstance(grund, str) and grund in ENDGUELTIG and endgueltig is None:
            endgueltig = grund
    if zugestellt_am is not None:
        return STAND_ZUGESTELLT, None, versuche, zugestellt_am
    if endgueltig is not None:
        return STAND_ENDGUELTIG, endgueltig, versuche, None
    if versuche:
        return STAND_FEHLGESCHLAGEN, letzter_grund, versuche, None
    return STAND_AUSSTEHEND, None, 0, None


def zurueckgehaltene_fassungen(
    repository: ZentraleRepository,
) -> tuple[ZurueckgehalteneFassung, ...]:
    """Jede Bewerbung in `wartet_auf_unterlagenfreigabe`, deren aktuelle Fassung
    auf das GO wartet: letztes Zustellereignis der Unterlagen ist
    ZURUECKGEHALTEN, kein `durchsicht.go`, noch nicht entschieden (sonst nimmt
    `durchsicht-go` sie nicht mehr an). Dazu der Stand ihrer Durchsicht-Mail.
    Nur lesend — fuer `bewerbung durchsicht-offen`."""
    zeilen = repository.connection.execute(
        """
        SELECT application_id, run_id, company, role, artifact_version FROM applications
        WHERE status = ?
        ORDER BY updated_at, application_id
        """,
        (ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE.value,),
    ).fetchall()
    gefunden: list[ZurueckgehalteneFassung] = []
    for zeile in zeilen:
        application_id = zeile["application_id"]
        version = zeile["artifact_version"]
        if (
            not freigabe_wartet_auf_durchsicht(repository, application_id, version)
            or _entscheidung(repository, application_id, zeile["run_id"], version) is not None
        ):
            continue
        ereignisse = zustellung._zustellereignisse(repository, application_id)
        stand, grund, versuche, zugestellt_am = _durchsicht_stand(
            repository, application_id, version
        )
        gefunden.append(
            ZurueckgehalteneFassung(
                application_id=application_id,
                firma=zustellung._anzeigetext(zeile["company"]),
                rolle=zustellung._anzeigetext(zeile["role"]),
                fassung=version,
                seit=_seit_zurueckgehalten(ereignisse, version),
                durchsicht=stand,
                grund=grund,
                versuche=versuche,
                zugestellt_am=zugestellt_am,
            )
        )
    return tuple(gefunden)


def _zeit_text(zeit: datetime | None) -> str:
    return "?" if zeit is None else zeit.astimezone(timezone.utc).isoformat(timespec="seconds")


def zurueckgehalten_zeilen(eintrag: ZurueckgehalteneFassung) -> list[str]:
    """Die Zeilen fuer `bewerbung durchsicht-offen` (nie Adressen oder Tokens)."""
    kennung = zustellung._anzeigetext(eintrag.application_id)
    go = f"bewerbung durchsicht-go {kennung} --fassung {eintrag.fassung}"
    if eintrag.durchsicht == STAND_ZUGESTELLT:
        stand = f"zugestellt ({_zeit_text(eintrag.zugestellt_am)})"
    elif eintrag.durchsicht == STAND_ENDGUELTIG:
        stand = (
            f"endgültig gescheitert ({eintrag.grund}) – die Prüfende sieht diese Fassung "
            f"nicht: Unterlagen prüfen und `bewerbung durchsicht-senden {kennung} "
            f"--fassung {eintrag.fassung}`, oder ohne Durchsicht `{go}`"
        )
    elif eintrag.durchsicht == STAND_FEHLGESCHLAGEN:
        stand = (
            f"fehlgeschlagen, wird wiederholt ({eintrag.versuche} "
            f"{'Versuch' if eintrag.versuche == 1 else 'Versuche'}, zuletzt {eintrag.grund or '?'})"
        )
    else:
        stand = "noch nicht versucht (Prüfadresse im Tick eingerichtet?)"
    return [
        f"{kennung}  {eintrag.firma} – {eintrag.rolle}  Fassung {eintrag.fassung}",
        f"    zurückgehalten seit: {_zeit_text(eintrag.seit)}",
        f"    Durchsicht-Mail: {stand}",
        f"    Freigabe-Mail nach dem GO: {go}",
    ]
