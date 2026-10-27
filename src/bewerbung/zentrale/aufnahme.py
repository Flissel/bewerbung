"""Stelle -> Bewerbung.

Eine bewertete Stelle wird zu Job und Ranking (fit = Score x 20). Ab der
Schwelle (3,5; der Startwert der Spec §7 Schritt 4 war 4,0) entsteht genau eine
Bewerbung im Zustand `neu` — aber nur, wenn es fuer diese Stelle noch keine gibt
und die Sperrfrist fuer dieselbe Firma nicht laeuft (Spec §7 Schritt 8, §9 "Stelle
bei Firma mit laufender Sperrfrist").

Sperrfrist (180 Tage): Sie folgt dem Versand. Es zaehlen versendete
Altbewerbungen (mit ihrem `versendet_am`) und Bewerbungen, die noch laufen
(neu, in Arbeit, wartend, blockiert, Versand unklar — vom Anlegedatum an).
Eine archivierte Bewerbung — der einzige Zustand, in dem eine Bewerbung ohne
Versand endet — sperrt die Firma nicht: ein verworfener Entwurf darf keine
bessere Stelle derselben Firma blockieren. "Dieselbe Firma" heisst gleicher
`_firmenschluessel`: Schreibweise, Leerraum, Punkte und eine angehaengte
Rechtsform (GmbH, AG, GmbH & Co. KG ...) spielen keine Rolle.

Ist zu einer Stelle schon eine Bewerbung entstanden, bleibt ihr Job-Datensatz
(der Anzeigentext ist die Eingabe der Pflichtpruefung) unveraendert; nur das
Ranking wird aktualisiert.

Grenze: Pruefen und Anlegen laufen nicht in einer gemeinsamen Transaktion.
Dieselbe Stelle zweimal gleichzeitig sichert der deterministische
Primaerschluessel ab; zwei gleichzeitige Aufnahmen VERSCHIEDENER Stellen
derselben Firma koennen die Sperrfrist dagegen beide passieren.

Versandziel (H4): Bei Kanal `email` sucht die Aufnahme die Bewerbungsadresse
in der Anzeige (ohne die eigene Adresse aus dem Profil) und setzt sie als
Versandziel mit Quelle `anzeige`. Findet sie keine brauchbare, wird das Ziel
`portal` mit Quelle `keine_adresse`: ein E-Mail-Kanal bleibt nie ohne
Empfaenger. Eine Anzeige ist Fremdtext; die Adresse ist nur ein Vorschlag, den
Felix im Pult sieht und mit der Freigabe bestaetigt (versandziel.py).

Bis Meilenstein 4 ruft `bewerbung stelle-aufnehmen` diese Funktion mit einem
career-ops-Bericht auf; danach das Werkzeug `bewertung_einreichen`.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import secrets
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import (
    ApplicationStatus,
    Channel,
    JobRecord,
    NewApplication,
    RankingRecord,
)
from bewerbung.zentrale.versandziel import versandziel_setzen, vorschlag_aus_anzeige

SCHWELLE = 3.5
SPERRFRIST_TAGE = 180
MAX_ANZEIGE_ZEICHEN = 50_000
_MAX_ROLLE = 300
Grund = Literal["angelegt", "unter_schwelle", "bewerbung_existiert", "sperrfrist"]

_TEXTFELDER = ("url", "firma", "rolle", "ort", "report", "anzeigentext", "groesste_luecke", "quelle")
# Nullbreite Zeichen (ZWSP, ZWNJ, ZWJ, Word Joiner, BOM) trennen wie ein Leerzeichen.
_NULLBREITE = {ord(zeichen): " " for zeichen in "\u200b\u200c\u200d\u2060\ufeff"}
# Punkte und Apostrophe verschwinden ("A.G." -> "ag"), ohne Woerter zu trennen.
_OHNE_LUECKE = {ord(zeichen): None for zeichen in ".'\u2019`\u00b4"}
_RECHTSFORMEN = frozenset(
    {
        "gmbh", "mbh", "ag", "se", "kg", "ug", "co", "ev", "gbr", "ohg", "kgaa",
        "ltd", "inc", "llc", "plc", "sarl", "bv", "nv", "haftungsbeschränkt",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Kandidat:
    url: str
    firma: str
    rolle: str
    ort: str
    score: float
    report: str
    kanal: Channel
    anzeigentext: str
    groesste_luecke: str = ""
    remote: bool = False
    quelle: str = "career-ops"

    def __post_init__(self) -> None:
        for feld in _TEXTFELDER:
            if not isinstance(getattr(self, feld), str):
                raise ValueError(f"{feld} muss ein Text sein")
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not 0 <= self.score <= 5
        ):
            raise ValueError("score muss zwischen 0 und 5 liegen")
        if self.kanal not in ("email", "portal"):
            raise ValueError("kanal muss email oder portal sein")
        if not self.url.startswith(("https://", "http://")):
            raise ValueError("url muss mit http:// oder https:// beginnen")
        if not self.firma.strip() or not self.rolle.strip():
            raise ValueError("firma und rolle sind Pflicht")
        if not _firmenschluessel(self.firma):
            raise ValueError("firma enthaelt keinen erkennbaren Namen")
        if len(self.rolle) > _MAX_ROLLE:
            raise ValueError(f"rolle ist laenger als {_MAX_ROLLE} Zeichen")
        if not self.anzeigentext.strip():
            raise ValueError("anzeigentext fehlt — ohne Anzeige keine Faktenpruefung")
        if len(self.anzeigentext) > MAX_ANZEIGE_ZEICHEN:
            raise ValueError(f"anzeigentext ist laenger als {MAX_ANZEIGE_ZEICHEN} Zeichen")


@dataclass(frozen=True)
class AufnahmeErgebnis:
    job_id: str
    fit: int
    grund: Grund
    application_id: str | None = None


def _kanonische_url(url: str) -> str:
    """Gleiche Stelle, gleiche Adresse: Schema und Host klein, ohne Fragment,
    ohne utm_*-Parameter, ohne abschliessenden Schraegstrich."""
    teile = urlsplit(url.strip())
    zugang, trenner, host = teile.netloc.rpartition("@")
    abfrage = "&".join(
        stueck
        for stueck in teile.query.split("&")
        if stueck and not stueck.split("=", 1)[0].lower().startswith("utm_")
    )
    return urlunsplit(
        (
            teile.scheme.lower(),
            zugang + trenner + host.lower(),
            teile.path.rstrip("/"),
            abfrage,
            "",
        )
    )


def job_id_fuer(url: str) -> str:
    return "co-" + sha256(_kanonische_url(url).encode("utf-8")).hexdigest()[:16]


def fit_aus_score(score: float) -> int:
    return max(0, min(100, round(score * 20)))


def _rechtsformende(woerter: list[str]) -> int:
    """Wie viele Woerter am Ende eine Rechtsform bilden (0 = keine).
    Einzelbuchstaben-Folgen wie "e v" oder "a g" (aus "e. V.", "A. G.")
    zaehlen als ein Wort."""
    if woerter[-1] in _RECHTSFORMEN:
        return 1
    for laenge in range(2, min(4, len(woerter)) + 1):
        gruppe = woerter[-laenge:]
        if all(len(wort) == 1 for wort in gruppe) and "".join(gruppe) in _RECHTSFORMEN:
            return laenge
    return 0


def _firmenschluessel(name: str) -> str:
    """Vergleichsschluessel fuer "dieselbe Firma" (Sperrfrist).

    NFKC, Leerraum (auch geschuetzt) und nullbreite Zeichen werden zu einem
    Leerzeichen, Gross-/Kleinschreibung entfaellt, Punkte und Apostrophe
    verschwinden, sonstige Satzzeichen (auch "&") trennen Woerter; angehaengte
    Rechtsformen werden abgeschnitten, auch mehrfach ("GmbH & Co. KG"). Keine
    Transliteration: "Mueller" ist nicht "Müller". Bestuende der Name nur aus
    Rechtsformen, bleibt er ganz stehen.
    """
    text = unicodedata.normalize("NFKC", name).translate(_NULLBREITE).casefold()
    text = text.translate(_OHNE_LUECKE)
    text = "".join(
        " " if unicodedata.category(zeichen).startswith("P") else zeichen for zeichen in text
    )
    woerter = text.split()
    rest = list(woerter)
    while rest:
        laenge = _rechtsformende(rest)
        if not laenge:
            break
        del rest[-laenge:]
    return " ".join(rest or woerter)


def _begruendung(kandidat: Kandidat) -> str:
    score = f"{kandidat.score:.1f}".replace(".", ",")
    teile = [f"Score {score}/5", f"Bericht {kandidat.report}"]
    if kandidat.groesste_luecke.strip():
        teile.append(f"größte Lücke: {kandidat.groesste_luecke.strip()}")
    return " · ".join(teile)


def _bewerbung_fuer_job(repository: ZentraleRepository, job_id: str) -> bool:
    return (
        repository.connection.execute(
            "SELECT 1 FROM applications WHERE job_id = ? LIMIT 1", (job_id,)
        ).fetchone()
        is not None
    )


def _job_vorhanden(repository: ZentraleRepository, job_id: str) -> bool:
    return (
        repository.connection.execute(
            "SELECT 1 FROM jobs WHERE job_id = ? LIMIT 1", (job_id,)
        ).fetchone()
        is not None
    )


def _versand_je_firma(repository: ZentraleRepository) -> dict[str, date]:
    """Letztes Versanddatum der Altbewerbungen, nach Firmenschluessel."""
    je_firma: dict[str, date] = {}
    for name, tag in repository.last_application_dates_by_company().items():
        schluessel = _firmenschluessel(name)
        if schluessel not in je_firma or tag > je_firma[schluessel]:
            je_firma[schluessel] = tag
    return je_firma


def sperrfrist_laeuft(
    repository: ZentraleRepository,
    firma: str,
    heute: date,
    *,
    ausser: str | None = None,
) -> bool:
    """Ob fuer diese Firma die Sperrfrist laeuft. `ausser` laesst eine
    Bewerbung aussen vor — die, die reaktiviert werden soll (sie sperrte sich
    sonst selbst)."""
    schluessel = _firmenschluessel(firma)
    letzte = _versand_je_firma(repository).get(schluessel)
    if letzte is not None and (heute - letzte).days < SPERRFRIST_TAGE:
        return True
    zeilen = repository.connection.execute(
        """
        SELECT a.company, a.created_at
        FROM applications AS a
        WHERE a.status != ?
          AND a.application_id IS NOT ?
          AND NOT EXISTS (
            SELECT 1 FROM events AS e
            WHERE e.application_id = a.application_id
              AND e.event_type = 'application.imported'
          )
        """,
        (ApplicationStatus.ARCHIVIERT, ausser),
    ).fetchall()
    for zeile in zeilen:
        if _firmenschluessel(zeile["company"]) != schluessel:
            continue
        angelegt = datetime.fromisoformat(zeile["created_at"]).date()
        if (heute - angelegt).days < SPERRFRIST_TAGE:
            return True
    return False


def nimm_auf(
    repository: ZentraleRepository,
    kandidat: Kandidat,
    *,
    schwelle: float = SCHWELLE,
    heute: date | None = None,
    eigene_adresse: str = "",
) -> AufnahmeErgebnis:
    """`eigene_adresse` (kontakt.email aus dem Profil) wird nie als
    Versandziel vorgeschlagen."""
    jetzt = datetime.now(timezone.utc)
    stichtag = heute or jetzt.date()
    job_id = job_id_fuer(kandidat.url)
    hat_bewerbung = _bewerbung_fuer_job(repository, job_id)
    # Mit einer Bewerbung darf sich der gepruefte Anzeigentext nicht mehr
    # aendern. (Fehlt der Job-Datensatz trotzdem, braucht ihn das Ranking.)
    if not hat_bewerbung or not _job_vorhanden(repository, job_id):
        repository.upsert_job(
            JobRecord(
                job_id=job_id,
                source=kandidat.quelle,
                company=kandidat.firma.strip(),
                title=kandidat.rolle.strip(),
                location=kandidat.ort.strip(),
                remote=kandidat.remote,
                url=kandidat.url.strip(),
                description=kandidat.anzeigentext,
                posted_at=None,
                fetched_at=jetzt.isoformat(),
            )
        )
    fit = fit_aus_score(kandidat.score)
    repository.upsert_ranking(
        RankingRecord(
            job_id=job_id,
            fit=fit,
            reason=_begruendung(kandidat),
            evaluated_at=jetzt.isoformat(),
        )
    )
    if kandidat.score < schwelle:
        return AufnahmeErgebnis(job_id, fit, "unter_schwelle")
    if hat_bewerbung:
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    if sperrfrist_laeuft(repository, kandidat.firma, stichtag):
        return AufnahmeErgebnis(job_id, fit, "sperrfrist")
    application_id = "bw-" + job_id
    try:
        repository.create_application(
            NewApplication(
                application_id=application_id,
                job_id=job_id,
                company=kandidat.firma.strip(),
                role=kandidat.rolle.strip(),
                channel=kandidat.kanal,
                run_id="lauf-" + secrets.token_hex(8),
            )
        )
    except sqlite3.IntegrityError:
        # Zwei gleichzeitige Aufnahmen derselben Stelle: der deterministische
        # Primaerschluessel laesst genau eine durch. Jeden anderen
        # Integritaetsfehler (oder eine gleichnamige Bewerbung zu einer
        # anderen Stelle) nicht verschlucken.
        vorhanden = repository.get_application(application_id)
        if vorhanden is None or vorhanden.job_id != job_id:
            raise
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    if kandidat.kanal == "email":
        _versandziel_aus_anzeige(repository, application_id, eigene_adresse)
    return AufnahmeErgebnis(job_id, fit, "angelegt", application_id)


def _versandziel_aus_anzeige(
    repository: ZentraleRepository, application_id: str, eigene_adresse: str
) -> None:
    """E-Mail-Kanal: die Adresse der Anzeige, sonst Portal. Nie ein E-Mail-Kanal
    ohne Empfaenger."""
    adresse = vorschlag_aus_anzeige(repository, application_id, eigene_adresse)
    if adresse is not None:
        versandziel_setzen(
            repository, application_id, kanal="email", an=adresse, quelle="anzeige", von="aufnahme"
        )
    else:
        versandziel_setzen(
            repository, application_id, kanal="portal", an=None, quelle="keine_adresse", von="aufnahme"
        )


_TITEL = re.compile(r"^# (?:Bewertung|Evaluation): (?P<firma>.+?) — (?P<rolle>.+?)\s*$", re.M)
_SCORE = re.compile(r"^\*\*Score:\*\*\s*(?P<score>\d+(?:[.,]\d+)?)\s*/\s*5", re.M)
_URL = re.compile(r"^\*\*URL:\*\*\s*(?P<url>\S+)", re.M)
_ANZEIGE = re.compile(
    r"^## Job Description \(archived verbatim\)[ \t]*\n+`{3}text[ \t]*\n(?P<text>.*?)\n`{3}",
    re.M | re.S,
)
# Manche Berichte archivieren die Anzeige ohne ```text-Zaun; sie reicht dann bis
# zur Ueberschrift "## Machine Summary" (career-ops legt sie fest), davor steht
# meist ein "---". Fehlt die Ueberschrift, gibt es keinen Treffer. Ein leerer
# Abschnitt liefert einen leeren Text; _pruefe_anzeige weist ihn ab.
_ANZEIGE_OHNE_ZAUN = re.compile(
    r"^## Job Description \(archived verbatim\)[ \t]*\n+(?!`{3})(?P<text>.*?)\n+(?:---[ \t]*\n+)?(?=## Machine Summary)",
    re.M | re.S,
)
_BERICHTSABSCHNITT = re.compile(r"^## (?:Machine Summary|[A-G]\))", re.M)
_NUR_VERWEIS = re.compile(r"See\s+jds/[^\n]*", re.I)
_POSTED_ZEILE = re.compile(r"^Posted:[^\n]*\n?", re.I | re.M)
# Beschriftete Segmente wie "posted: 2026-10-07" sind kein Ort.
_BESCHRIFTET = re.compile(r"(?:posted|trust|note|rank)\s*:", re.I)
# PIPELINE: url | firma | rolle | ort [| posted: Datum]. Der Ort ist das vierte
# Feld; fehlt es (drei Felder) oder ist es leer, bleibt der Ort leer. [ \t] statt
# \s: ein leeres Ortsfeld darf nicht die naechste Zeile der Anzeige verschlucken.
_PIPELINE = re.compile(
    r"^PIPELINE: [^|\n]*\|[^|\n]*\|[^|\n]*\|[ \t]*(?P<ort>[^|\n]*?)[ \t]*(?:\|[^\n]*)?$", re.M
)


def _pruefe_anzeige(name: str, anzeige: str) -> None:
    """Die Anzeige ist die Gegenseite der Faktenpruefung. Was nach einem
    Berichtsabschnitt (die eigene Bewertung des Agenten) oder einem Verweis
    statt Anzeigentext aussieht, wird nicht geraten, sondern abgewiesen."""
    text = anzeige.strip()
    if not text:
        raise ValueError(f"{name}: Anzeigentext ist leer — nichts archiviert")
    if text.startswith("---"):
        raise ValueError(f"{name}: Anzeigentext beginnt mit einer Trennlinie statt mit der Anzeige")
    if _BERICHTSABSCHNITT.search(text):
        raise ValueError(
            f"{name}: Anzeigentext enthaelt Berichtsabschnitte (Machine Summary / A)-G)) "
            "— die Anzeige ist nicht sauber abgegrenzt"
        )
    if _NUR_VERWEIS.fullmatch(_POSTED_ZEILE.sub("", text).strip()):
        raise ValueError(
            f"{name}: Anzeigentext ist nur ein Verweis auf jds/ — ohne den archivierten Text "
            "gibt es keine Faktenpruefung"
        )


def kandidat_aus_report(pfad: Path, *, kanal: Channel) -> Kandidat:
    """Liest einen Bewertungsbericht von career-ops (reports/NNN-*.md)."""
    try:
        text = Path(pfad).read_text(encoding="utf-8")
    except UnicodeDecodeError as fehler:
        raise ValueError(f"{Path(pfad).name}: keine gueltige UTF-8-Datei ({fehler.reason})") from fehler
    titel = _TITEL.search(text)
    score = _SCORE.search(text)
    url = _URL.search(text)
    anzeige = _ANZEIGE.search(text) or _ANZEIGE_OHNE_ZAUN.search(text)
    for name, treffer in (("Titel", titel), ("Score", score), ("URL", url), ("Anzeigentext", anzeige)):
        if treffer is None:
            raise ValueError(f"{Path(pfad).name}: {name} nicht gefunden")
    assert titel is not None and score is not None and url is not None and anzeige is not None
    _pruefe_anzeige(Path(pfad).name, anzeige.group("text"))
    ort = _PIPELINE.search(anzeige.group("text"))
    ort_text = ort.group("ort") if ort is not None else ""
    if _BESCHRIFTET.match(ort_text):
        ort_text = ""
    try:
        return Kandidat(
            url=url.group("url"),
            firma=titel.group("firma").strip(),
            rolle=titel.group("rolle").strip(),
            ort=ort_text,
            score=float(score.group("score").replace(",", ".")),
            report=str(pfad),
            kanal=kanal,
            anzeigentext=anzeige.group("text"),
        )
    except ValueError as fehler:
        raise ValueError(f"{Path(pfad).name}: {fehler}") from fehler
