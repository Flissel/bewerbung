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

Gibt Felix im Pult frei und nennt dabei das Ziel, das er gesehen hat, schreibt die
Freigabe `versand.ziel_bestaetigt` mit `{fassung, kanal, an}` (`EREIGNIS_BESTAETIGT`):
Nur an genau diese Adresse darf der Versand ohne weitere Freigabe gehen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast

from bewerbung.package import finde_bewerbungsadresse
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, _utc_now
from bewerbung.zentrale.modelle import ApplicationStatus, Channel

EREIGNIS = "versand.ziel_gesetzt"
# Felix hat mit der Freigabe genau dieses Ziel gesehen und bestaetigt
# (`freigaben.entscheiden_ohne_token`, Nutzlast {fassung, kanal, an}).
EREIGNIS_BESTAETIGT = "versand.ziel_bestaetigt"
QUELLE_AUFNAHME = "aufnahme"
FREEMAIL_WARNUNG = "Freemail-Adresse – passt sie zur Firma?"

# Genau eine Adresse, ASCII-Domain: kein Komma, kein Anzeigename, kein Umbruch.
# fullmatch statt match/$: "$" liesse einen angehaengten Zeilenumbruch durch.
_ADRESSE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Freemail-Anbieter: Eine Bewerbung an eine solche Adresse bekommt die Warnung
# `freemail_warnung`, und ihre Domain ist keine Firmen-Domain (`antworten.warteliste`).
# Nur die Domain selbst zaehlt, keine Subdomain.
FREEMAIL_DOMAINS = frozenset(
    {
        "gmail.com", "googlemail.com", "gmx.de", "gmx.net", "web.de",
        "t-online.de", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
        "gmx.at", "gmx.ch", "gmx.com", "outlook.de", "hotmail.de", "live.de",
        "live.com", "yahoo.de", "aol.com", "aol.de", "freenet.de", "posteo.de",
        "mail.de", "arcor.de", "online.de", "me.com", "proton.me",
        "protonmail.com", "mailbox.org",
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
    return FREEMAIL_WARNUNG if an.rpartition("@")[2].lower() in FREEMAIL_DOMAINS else None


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


@dataclass(frozen=True)
class Bestaetigung:
    """Ein `versand.ziel_bestaetigt`: Ereignis, Akteur und das bestaetigte Ziel
    (`kanal` und `an` sind None, wenn sie im Ereignis kein Text sind)."""

    event_id: int
    akteur: str
    kanal: str | None
    an: str | None


def bestaetigung_lesen(
    repository: ZentraleRepository,
    application_id: str,
    fassung: int,
    *,
    run_id: str | None = None,
) -> Bestaetigung | None:
    """Das juengste `versand.ziel_bestaetigt` dieser Fassung (mit `run_id` nur aus
    diesem Lauf), sonst None. Ein nicht lesbares Ereignis zaehlt nicht. Nur lesend;
    die eine Stelle, an der Pult-Verlauf, Freigabe-Mail und die tokenlose
    Versand-Freigabe die Bestaetigung lesen."""
    sql = "SELECT event_id, actor, payload_json FROM events WHERE application_id = ? AND event_type = ?"
    parameter: list[object] = [application_id, EREIGNIS_BESTAETIGT]
    if run_id is not None:
        sql += " AND run_id = ?"
        parameter.append(run_id)
    for zeile in repository.connection.execute(sql + " ORDER BY event_id DESC", parameter):
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except (TypeError, ValueError):
            continue
        if type(nutzlast.get("fassung")) is int and nutzlast["fassung"] == fassung:
            kanal, an = nutzlast.get("kanal"), nutzlast.get("an")
            return Bestaetigung(
                event_id=zeile["event_id"],
                akteur=zeile["actor"],
                kanal=kanal if isinstance(kanal, str) else None,
                an=an if isinstance(an, str) else None,
            )
    return None


def ziel_danach_gesetzt(
    repository: ZentraleRepository, application_id: str, event_id: int
) -> bool:
    """Ob nach dem Ereignis `event_id` (etwa einer Bestaetigung) noch ein
    `versand.ziel_gesetzt` dieser Bewerbung kam, auch eins mit derselben Adresse.
    Dann deckt die Bestaetigung den Versand nicht mehr: Die tokenlose
    Versand-Freigabe lehnt ab (`freigaben._bestaetigtes_ziel`), die Mail geht nach
    Felix' Klick an das aktuelle Ziel, und der Pult-Verlauf nennt dieses. Nur lesend."""
    return (
        repository.connection.execute(
            "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? AND event_id > ? LIMIT 1",
            (application_id, EREIGNIS, event_id),
        ).fetchone()
        is not None
    )


def ziel_pruefen(kanal: str, an: str | None) -> str | None:
    """Die Adresse, wie sie gespeichert wird (E-Mail: Kleinschreibung, Portal:
    None), oder ValueError. E-Mail verlangt eine gueltige Adresse, Portal
    verlangt `an=None`."""
    if kanal == "email":
        if an is None:
            raise ValueError("Kanal email braucht eine Adresse")
        return adresse_pruefen(an)
    if kanal == "portal":
        if an is not None:
            raise ValueError("Kanal portal hat keine Adresse")
        return None
    raise ValueError("kanal muss email oder portal sein")


def _ziel_vorbereiten(
    repository: ZentraleRepository,
    application_id: str,
    kanal: str,
    an: str | None,
    quelle: str,
    von: str,
) -> tuple[str, str | None]:
    """(run_id, gespeicherte Adresse) fuer das Ereignis, oder KeyError (unbekannte
    Bewerbung) beziehungsweise ValueError (Unbrauchbares)."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    adresse = ziel_pruefen(kanal, an)
    if not isinstance(quelle, str) or not quelle.strip():
        raise ValueError("quelle ist Pflicht")
    if not isinstance(von, str) or not von.strip():
        raise ValueError("von ist Pflicht")
    return bewerbung.run_id, adresse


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
    run_id, adresse = _ziel_vorbereiten(repository, application_id, kanal, an, quelle, von)
    ereignis = repository.append_event(
        application_id,
        run_id,
        EREIGNIS,
        von,
        {"kanal": kanal, "an": adresse, "quelle": quelle},
    )
    return Versandziel(kanal, adresse, quelle, ereignis.created_at)


def versandziel_in_transaktion_setzen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    kanal: Channel,
    an: str | None,
    quelle: str,
    von: str,
) -> Versandziel:
    """Wie `versandziel_setzen`, aber ohne eigene Transaktion: Der Aufrufer haelt
    die Schreibtransaktion (etwa `BEGIN IMMEDIATE` samt seiner Pruefungen),
    committet und rollt bei jeder Ausnahme alles zurueck. Das Pult prueft damit
    Zustand und Fassung und schreibt das Ziel unter derselben Schreibsperre."""
    run_id, adresse = _ziel_vorbereiten(repository, application_id, kanal, an, quelle, von)
    angelegt = _utc_now()
    repository._insert_event(
        application_id,
        run_id,
        EREIGNIS,
        von,
        {"kanal": kanal, "an": adresse, "quelle": quelle},
        angelegt,
    )
    return Versandziel(kanal, adresse, quelle, angelegt)


def steht_in_anzeige(adresse: str, anzeige: str) -> bool:
    """Ob die Adresse (klein, ASCII) als ganze Adresse in der Anzeige steht, ohne auf Gross-
    und Kleinschreibung zu achten. Ein Stueck einer laengeren Adresse zaehlt nicht
    ("obs@firma.de" in "jobs@firma.de", "jobs@firma.de" in "jobs@firma.de.evil.com"); ein
    Satzzeichen dahinter schon."""
    muster = r"(?<![\w.+%-])" + re.escape(adresse) + r"(?![\w+%-]|\.\w)"
    return re.search(muster, anzeige, re.IGNORECASE | re.ASCII) is not None


def _anzeige_oder_none(repository: ZentraleRepository, application_id: str) -> str | None:
    """Der Anzeigentext der Bewerbung (`jobs.description`), leer ohne Text; None, wenn es die
    Bewerbung nicht gibt. Die eine Abfrage, aus der `anzeigentext_lesen` und
    `vorschlag_aus_anzeige` lesen."""
    zeile = repository.connection.execute(
        "SELECT j.description FROM applications AS a "
        "LEFT JOIN jobs AS j ON j.job_id = a.job_id WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    return None if zeile is None else (zeile[0] or "")


def anzeigentext_lesen(repository: ZentraleRepository, application_id: str) -> str:
    """Der Anzeigentext der Bewerbung (`jobs.description`); leer, wenn es keinen gibt oder die
    Bewerbung unbekannt ist. Nur lesend. Die eine Stelle, an der die Werkzeuge (Pruefung des
    Entwurfs, Bewerbungsadresse) und die Empfaenger-Regel (`empfaenger.empfaenger_pruefen`)
    den Anzeigentext lesen: Sie muessen denselben Text sehen."""
    return _anzeige_oder_none(repository, application_id) or ""


def vorschlag_aus_anzeige(
    repository: ZentraleRepository, application_id: str, eigene_adresse: str
) -> str | None:
    """Die Bewerbungsadresse aus dem Anzeigentext (`jobs.description`), ohne
    `eigene_adresse`, in Kleinschreibung. None, wenn die Anzeige keine nennt
    oder die gefundene sich nicht als Versandziel setzen liesse. Schreibt nichts.
    Unbekannte Bewerbung: KeyError."""
    anzeige = _anzeige_oder_none(repository, application_id)
    if anzeige is None:
        raise KeyError(application_id)
    gefunden = finde_bewerbungsadresse(anzeige, eigene_adresse)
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
