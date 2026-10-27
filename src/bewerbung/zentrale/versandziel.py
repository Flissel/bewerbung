"""Versandziel je Bewerbung: Kanal (E-Mail oder Portal) und Empfaenger.

Das Ziel ist ereignisbasiert (keine Schema-Aenderung): Jedes Setzen schreibt ein
Ereignis `versand.ziel_gesetzt` mit `{kanal, an, quelle}`; es gilt das juengste.
Gibt es keins, gilt der Kanal aus der Aufnahme (`applications.channel`) ohne
Empfaenger, Quelle `aufnahme`. Wer ein Mail-Ziel braucht, muss daher auch
`kanal == "email"` mit `an is None` abfangen (eine vor H4 angelegte Bewerbung).

Die Adresse einer Anzeige wird nur VORGESCHLAGEN (`vorschlag_aus_anzeige`);
gesetzt wird sie erst von der Aufnahme, vom Betreiber oder aus dem Pult. Eine
Anzeige ist Fremdtext: Sie kann eine fremde Adresse, mehrere oder eine
Freemail-Adresse tragen. Darum kommt jede Adresse durch `adresse_pruefen`
(genau eine ASCII-Adresse, klein gespeichert), und `freemail_warnung` macht
Freemail-Domains sichtbar.

Akteur des Ereignisses ist `von` (etwa `aufnahme`, `operator`, `felix`); die
`quelle` sagt, woher die Adresse stammt (`anzeige`, `cli`, `pult`,
`keine_adresse`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast

from bewerbung.package import finde_bewerbungsadresse
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload
from bewerbung.zentrale.modelle import ApplicationStatus, Channel

EREIGNIS = "versand.ziel_gesetzt"
QUELLE_AUFNAHME = "aufnahme"
FREEMAIL_WARNUNG = "Freemail-Adresse – passt sie zur Firma?"

# Genau eine Adresse, ASCII-Domain: kein Komma, kein Anzeigename, kein Umbruch.
# fullmatch statt match/$: "$" liesse einen angehaengten Zeilenumbruch durch.
_ADRESSE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_FREEMAIL = frozenset(
    {
        "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "web.de",
        "t-online.de", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
    }
)  # fmt: skip
_KANAELE = ("email", "portal")


@dataclass(frozen=True)
class Versandziel:
    kanal: Channel
    an: str | None
    quelle: str
    gesetzt_am: str | None  # None: nie gesetzt, es gilt der Kanal der Aufnahme


def adresse_pruefen(an: str) -> str:
    """Die Adresse in Kleinschreibung, oder ValueError (nie der Wert in der Meldung)."""
    if not isinstance(an, str) or _ADRESSE.fullmatch(an) is None:
        raise ValueError(
            "Adresse nicht erlaubt: genau eine Adresse wie name@firma.de, "
            "ohne Anzeigename, Komma, Leerzeichen oder Umlaut in der Domain"
        )
    return an.lower()


def freemail_warnung(an: str | None) -> str | None:
    """Warnung, wenn die Domain ein Freemail-Anbieter ist (nur die Domain selbst)."""
    if not an or "@" not in an:
        return None
    return FREEMAIL_WARNUNG if an.rpartition("@")[2].lower() in _FREEMAIL else None


def versandziel_lesen(repository: ZentraleRepository, application_id: str) -> Versandziel:
    """Das juengste gesetzte Ziel; ohne Ereignis der Kanal der Aufnahme.
    Unbekannte Bewerbung: KeyError."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    zeile = repository.connection.execute(
        "SELECT payload_json, created_at FROM events "
        "WHERE application_id = ? AND event_type = ? ORDER BY event_id DESC LIMIT 1",
        (application_id, EREIGNIS),
    ).fetchone()
    if zeile is None:
        return Versandziel(bewerbung.channel, None, QUELLE_AUFNAHME, None)
    nutzlast = _decode_payload(zeile["payload_json"])
    kanal, an, quelle = nutzlast.get("kanal"), nutzlast.get("an"), nutzlast.get("quelle")
    if kanal not in _KANAELE or not (an is None or isinstance(an, str)) or not isinstance(quelle, str):
        raise ValueError(f"{EREIGNIS} von {application_id} ist unlesbar")
    return Versandziel(cast(Channel, kanal), an, quelle, zeile["created_at"])


def versandziel_setzen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    kanal: Channel,
    an: str | None,
    quelle: str,
    von: str,
) -> Versandziel:
    """Setzt das Ziel (neues Ereignis; das juengste gilt).

    E-Mail verlangt eine gueltige Adresse (gespeichert in Kleinschreibung),
    Portal verlangt `an=None`. Unbekannte Bewerbung: KeyError; alles andere
    Unbrauchbare: ValueError, ohne dass etwas geschrieben wird."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    if kanal == "email":
        if an is None:
            raise ValueError("Kanal email braucht eine Adresse")
        adresse: str | None = adresse_pruefen(an)
    elif kanal == "portal":
        if an is not None:
            raise ValueError("Kanal portal hat keine Adresse")
        adresse = None
    else:
        raise ValueError("kanal muss email oder portal sein")
    if not isinstance(quelle, str) or not quelle.strip():
        raise ValueError("quelle ist Pflicht")
    if not isinstance(von, str) or not von.strip():
        raise ValueError("von ist Pflicht")
    ereignis = repository.append_event(
        application_id,
        bewerbung.run_id,
        EREIGNIS,
        von,
        {"kanal": kanal, "an": adresse, "quelle": quelle},
    )
    return Versandziel(kanal, adresse, quelle, ereignis.created_at)


def vorschlag_aus_anzeige(
    repository: ZentraleRepository, application_id: str, eigene_adresse: str
) -> str | None:
    """Die Bewerbungsadresse aus dem Anzeigentext (`jobs.description`), ohne
    `eigene_adresse`, in Kleinschreibung. None, wenn die Anzeige keine nennt
    oder die gefundene sich nicht als Versandziel setzen liesse. Schreibt nichts.
    Unbekannte Bewerbung: KeyError."""
    zeile = repository.connection.execute(
        "SELECT j.description FROM applications AS a "
        "LEFT JOIN jobs AS j ON j.job_id = a.job_id WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    if zeile is None:
        raise KeyError(application_id)
    gefunden = finde_bewerbungsadresse(zeile[0] or "", eigene_adresse)
    if gefunden is None:
        return None
    try:
        return adresse_pruefen(gefunden)
    except ValueError:
        return None


def offene_ohne_ziel(repository: ZentraleRepository) -> list[str]:
    """Bewerbungen, die auf die Unterlagenfreigabe warten und noch kein
    `versand.ziel_gesetzt` haben (aeltere zuerst)."""
    zeilen = repository.connection.execute(
        """
        SELECT a.application_id FROM applications AS a
        WHERE a.status = ?
          AND NOT EXISTS (
            SELECT 1 FROM events AS e
            WHERE e.application_id = a.application_id AND e.event_type = ?
          )
        ORDER BY a.created_at, a.application_id
        """,
        (ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE, EREIGNIS),
    ).fetchall()
    return [zeile[0] for zeile in zeilen]
