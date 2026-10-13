"""Stelle -> Bewerbung.

Eine bewertete Stelle wird zu Job und Ranking (fit = Score x 20). Ab der
Schwelle (Startwert 4,0, Spec §7 Schritt 4) entsteht genau eine Bewerbung im
Zustand `neu` — aber nur, wenn es fuer diese Stelle noch keine gibt und fuer
dieselbe Firma (Gross-/Kleinschreibung egal) in den letzten 180 Tagen keine
angelegt bzw. bei Altbewerbungen keine versendet wurde (Spec §7 Schritt 8,
§9 "Stelle bei Firma mit laufender Sperrfrist").

Bis Meilenstein 4 ruft `bewerbung stelle-aufnehmen` diese Funktion mit einem
career-ops-Bericht auf; danach das Werkzeug `bewertung_einreichen`.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import secrets
from typing import Literal

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import Channel, JobRecord, NewApplication, RankingRecord

SCHWELLE = 4.0
SPERRFRIST_TAGE = 180
MAX_ANZEIGE_ZEICHEN = 50_000
_MAX_ROLLE = 300
Grund = Literal["angelegt", "unter_schwelle", "bewerbung_existiert", "sperrfrist"]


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
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not 0 <= self.score <= 5
        ):
            raise ValueError("score muss zwischen 0 und 5 liegen")
        if self.kanal not in ("email", "portal"):
            raise ValueError("kanal muss email oder portal sein")
        if not isinstance(self.url, str) or not self.url.startswith(("https://", "http://")):
            raise ValueError("url muss mit http:// oder https:// beginnen")
        if not self.firma.strip() or not self.rolle.strip():
            raise ValueError("firma und rolle sind Pflicht")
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


def job_id_fuer(url: str) -> str:
    return "co-" + sha256(url.strip().encode("utf-8")).hexdigest()[:16]


def fit_aus_score(score: float) -> int:
    return max(0, min(100, round(score * 20)))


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


def _sperrfrist_laeuft(repository: ZentraleRepository, firma: str, heute: date) -> bool:
    schluessel = firma.strip().casefold()
    letzte = repository.last_application_dates_by_company().get(schluessel)
    if letzte is not None and (heute - letzte).days < SPERRFRIST_TAGE:
        return True
    zeilen = repository.connection.execute(
        """
        SELECT a.company, a.created_at
        FROM applications AS a
        WHERE NOT EXISTS (
            SELECT 1 FROM events AS e
            WHERE e.application_id = a.application_id
              AND e.event_type = 'application.imported'
        )
        """
    ).fetchall()
    for zeile in zeilen:
        if zeile["company"].strip().casefold() != schluessel:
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
) -> AufnahmeErgebnis:
    jetzt = datetime.now(timezone.utc)
    stichtag = heute or jetzt.date()
    job_id = job_id_fuer(kandidat.url)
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
    if _bewerbung_fuer_job(repository, job_id):
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    if _sperrfrist_laeuft(repository, kandidat.firma, stichtag):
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
        # Primaerschluessel laesst genau eine durch.
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    return AufnahmeErgebnis(job_id, fit, "angelegt", application_id)
