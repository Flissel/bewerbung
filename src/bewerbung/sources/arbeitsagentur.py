"""Stellensuche der Bundesagentur für Arbeit.

Am 2026-08-03 hörte die Quelle ohne Vorwarnung auf zu liefern: `/pc/v4/jobs`
antwortete auf allen sechs Suchprofilen mit 404. Nachgemessen statt vermutet —
`/pc/v6/jobs` antwortet mit 200, `v5` und `v4` mit 404, `v2` und der Pfad ohne
`pc` mit 403. Die Schnittstelle ist also umgezogen, nicht ausgefallen.

Mit dem Umzug wurde auch die Antwortstruktur umbenannt:

    v4                                v6
    stellenangebote                   ergebnisliste
    titel                             stellenangebotsTitel
    arbeitgeber                       firma
    refnr                             referenznummer
    arbeitsort {plz, ort}             stellenlokationen[].adresse {plz, ort}
    aktuelleVeroeffentlichungsdatum   veroeffentlichungszeitraum.von
    externeUrl                        externeURL

Neu und für uns brauchbar ist `homeofficemoeglich` — bisher stand `remote` bei
dieser Quelle pauschal auf False.

**Der Detailabruf ist nicht mitgezogen.** `jobdetails` antwortet unter v6 wie
unter v5 mit 403, also nicht mit 404: Der Pfad existiert, aber der öffentliche
Schlüssel wird dafür nicht mehr akzeptiert. Damit liefert diese Quelle derzeit
keine Beschreibungstexte. `description` bleibt trotzdem bestehen und gibt
konsequent einen leeren Text zurück — ändert sich die Lage, greift sie wieder,
ohne dass hier etwas umgebaut werden muss.

Was der fehlende Text kostet: Die Regel `max_required_years` im Vorfilter kann
bei diesen Stellen nicht greifen, und ein Anschreiben braucht die Anzeige aus
einer anderen Quelle. Titel, Firma, Ort, Datum und Adresse bleiben vollständig.
"""

from __future__ import annotations

import base64
from datetime import date, datetime
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..models import Job

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
JOBDETAIL_UI = "https://www.arbeitsagentur.de/jobsuche/jobdetail/"


def search(client: httpx.Client, was: str, wo: str, umkreis: int, size: int) -> list[dict]:
    response = client.get(
        f"{BASE}/jobs",
        params={"was": was, "wo": wo, "umkreis": umkreis, "size": size, "page": 1},
        headers=HEADERS,
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("ergebnisliste") or []


def description(client: httpx.Client, refnr: str) -> str:
    """Die Trefferliste liefert keinen Beschreibungstext, nur der Detailaufruf.
    Ein Fehlschlag hier darf die Stelle nicht verlieren — dann eben ohne Text.
    Das gilt sowohl für HTTP-Fehlerstatus als auch für Transport-Ausnahmen
    (Verbindungsabbruch, Timeout, ...), die httpx als HTTPError-Hierarchie wirft.

    Seit dem Umzug auf v6 antwortet dieser Pfad durchgehend mit 403; die
    Funktion liefert dann leeren Text. Sie bleibt bestehen, damit die Quelle
    wieder Beschreibungen liefert, sobald der Zugang zurückkommt."""
    token = base64.b64encode(refnr.encode("utf-8")).decode("ascii")
    try:
        response = client.get(f"{BASE}/jobdetails/{token}", headers=HEADERS, timeout=30)
    except httpx.HTTPError:
        return ""
    if response.status_code != 200:
        return ""
    return response.json().get("stellenangebotsBeschreibung") or ""


def _ohne_tracking(url: str) -> str:
    """Entfernt die Abfrageparameter aus einer externen Adresse.

    v6 hängt an `externeURL` UTM-Parameter an (`utm_source=arbeitsagentur` und
    weitere), v4 tat das nicht. Ohne diese Bereinigung bekäme dieselbe Stelle
    eine andere Kennung als vor dem Umzug — `models.job_id` bildet den Hash
    über Firma, Titel und URL. Nebenbei fällt damit die Nachverfolgung weg."""
    teile = urlsplit(url)
    return urlunsplit((teile.scheme, teile.netloc, teile.path, "", ""))


def _ort(entry: dict) -> str:
    """Erste Stellenlokation als 'PLZ Ort'. v6 liefert eine Liste; leer sein
    darf sie auch."""
    lokationen = entry.get("stellenlokationen") or []
    adresse = (lokationen[0].get("adresse") if lokationen else None) or {}
    teile = [adresse.get("plz"), adresse.get("ort")]
    return " ".join(t for t in teile if t and t != "null")


def _veroeffentlicht(entry: dict) -> date | None:
    """Datum der Veröffentlichung. v6 führt es an zwei Stellen; genommen wird
    die erste, die ein brauchbares ISO-Datum trägt."""
    zeitraum = entry.get("veroeffentlichungszeitraum") or {}
    for roh in (zeitraum.get("von"), entry.get("datumErsteVeroeffentlichung")):
        if not roh:
            continue
        try:
            return date.fromisoformat(str(roh)[:10])
        except ValueError:
            continue
    return None


def to_job(entry: dict, beschreibung: str, fetched_at: datetime) -> Job:
    refnr = entry.get("referenznummer") or ""
    extern = entry.get("externeURL") or ""
    return Job(
        source="arbeitsagentur",
        company=(entry.get("firma") or "").strip(),
        title=(entry.get("stellenangebotsTitel") or "").strip(),
        location=_ort(entry),
        remote=bool(entry.get("homeofficemoeglich")),
        url=_ohne_tracking(extern) if extern else f"{JOBDETAIL_UI}{refnr}",
        description=beschreibung,
        posted_at=_veroeffentlicht(entry),
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    max_results = int(profile.get("max_results", 50))
    entries = search(
        client,
        was=profile["was"],
        wo=profile["wo"],
        umkreis=int(profile.get("umkreis", 50)),
        size=max_results,
    )
    jobs: list[Job] = []
    for entry in entries[:max_results]:
        text = description(client, entry.get("referenznummer") or "")
        jobs.append(to_job(entry, text, fetched_at))
    return jobs
