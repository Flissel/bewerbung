"""Freigabe-Zustellung: aus den Approval-Envelopes eines Ticks werden
E-Mails an den Nutzer selbst (Spec §5.3, §7 Schritt 6, §8).

Eine Mail je Bewerbung und Stufe. Sie nennt Stelle, Score, Bewertung,
Versandweg und die Hinweise der Pflichtpruefung und traegt je Entscheidung
einen Einmal-Link `{BASIS_URL}/freigabe/{approval_id}?t={token}`. In der Stufe
"Versand" nennt sie zusaetzlich Weg und Empfaenger (`Versand: E-Mail an ...`
oder Handarbeit; H4 Task 5), damit Felix sieht, wohin der Klick sendet. In der
Stufe "Unterlagen" haengt das Anschreiben-PDF an — nur wenn sein Pfad
aufgeloest unter dem Artefaktverzeichnis liegt und seine Bytes dem Hash in
der Datenbank entsprechen (dieselbe Pruefung wie die Web-Vorschau).

Der Klartext-Token lebt nur im Speicher: Er steht in der Mail und sonst
nirgends. Ereignisse nennen nur approval_ids. Zwei Linien halten ihn aus
Fehlertexten heraus:
  - Werte aus Datenbank und Verarbeitungsergebnis (Firmenname aus einer
    gescrapten Anzeige, Hinweise der Pflichtpruefung) werden vor dem Bauen
    der Mail bereinigt. Ein einzelnes Surrogat liesse nachricht_bauen mit
    einem UnicodeEncodeError scheitern, dessen Objekt den ganzen Rumpf samt
    Links traegt — es wird zu U+FFFD. Steuer- und Formatzeichen werden zu
    Leerraum bzw. entfernt und jeder Wert auf eine Zeile gebracht (ein
    Zeilenumbruch im Firmennamen ergaebe sonst eine Zeile, die wie ein
    weiterer Link aussieht); Adressen werden entschaerft ("hxxps[:]//"),
    damit ueber den echten Links kein fremder klickbarer Link steht.
  - Jede Ausnahme aus dem Senden wird zu einem Grund ohne Token und Rumpf
    (BenachrichtigungsFehler: sein Text, Tokens geschwaerzt; alles andere:
    nur der Typname). Keine Ausnahme verlaesst `zustellen_mit_bilanz` mit dem
    Rumpf.

Einziger oeffentlicher Zustellweg ist `zustellen_mit_bilanz` (mit dem GO-Tor
`zurueckhalten`); einen Weg ohne dieses Tor gibt es nicht (Final-Review M5),
und `zurueckhalten` muss jeder Aufrufer ausdruecklich uebergeben (K3).

Ausgang je Paket (Bewerbung + Stufe), jedes Paket fuer sich — eine kaputte
Bewerbung haelt die anderen nicht auf, auch kein gescheitertes Ereignis
(das wird nur mit Typname geloggt):
  - `benachrichtigung.zugestellt`: Mail ist raus.
  - `benachrichtigung.fehlgeschlagen` (voruebergehend): SMTP-Fehler, Datei
    oder Artefaktverzeichnis fehlt oder ist nicht lesbar, unerwarteter Fehler
    beim Bauen. Wird nachgestellt.
  - `benachrichtigung.unterlage_fehlt` (endgueltig): Unterlage weicht vom
    Beleg ab, liegt ausserhalb des Artefaktverzeichnisses oder ist nicht an
    die Fassung gebunden. Diese Stufe und Fassung wird nicht neu versucht.
  - `benachrichtigung.zurueckgehalten` (M4 Teil 1, Task 5): Die Unterlagen-
    Fassung wartet auf das GO der Pruefadresse (`zurueckhalten`, siehe
    betrieb.tick_und_zustellen). Keine Mail, nichts gebaut; die Tokens
    verfallen ungesehen.

Nachzustellung: Geht eine Mail nicht raus oder stirbt der Prozess zwischen
Tick und Mail, sind die Tokens verloren. Dann widerruft die Zentrale die
lebenden Freigaben dieser Stufe und stellt dieselbe Bindung mit neuen Tokens
aus (dieselben Helfer wie control.approvals.ensure_current_approval) — nie
neben einer verbrauchten Freigabe, nie solange ein Kommando der Bewerbung
offen ist, nie nach `unterlage_fehlt` fuer diese Fassung, und erst:
  - nach dem n-ten Fehlschlag seit der letzten Zustellung dieser Stufe
    `nach * 2**min(n-1, 6)` nach dem juengsten (15 min bis 16 h);
  - fuer Freigaben ohne jedes Zustellereignis (Absturz) `nach` nach ihrer
    Ausstellung — ein paralleler Tick koennte sie gerade noch zustellen;
  - war das letzte Zustellereignis dieser Stufe und Fassung `zurueckgehalten`:
    sofort (ohne Wartezeit), sobald fuer genau diese Fassung `durchsicht.go`
    vorliegt, sonst nie — auch nicht, wenn die Durchsicht inzwischen aus ist
    (dann gibt `bewerbung durchsicht-go` sie frei).

Autonomie (A2 Task 6): Freigaben, die der autonome Weg entscheidet (die Unterlagen einer
Hermes-Fassung, der Versand nach einer autonomen Unterlagenfreigabe), gehen nie per Mail an
Felix. `betrieb.tick_und_zustellen` sondert ihre Pakete aus und haelt sie mit
`autonom_vermerken` fest: `benachrichtigung.autonom` {stage, artifact_version, approval_ids}.
Nach diesem Vermerk stellt die Nachzustellung fuer genau diese Stufe und Fassung nie neu aus
(`_neu_ausstellen_in_transaktion`); ein Vermerk, den man nicht lesen kann, gilt als Vermerk. Er
bleibt auch stehen, wenn die Autonomie spaeter ausgeschaltet wird: Die Unterlagen solcher
Fassungen entscheidet Felix dann im Pult. Der Versand einer Fassung, deren Unterlagen die
Autonomie freigab, wird auch von einem Tick ohne Autonomie vermerkt (nie eine Mail an Felix); die
Fassung wartet dann, bis die Autonomie wieder an ist.

Portal-Weg (Portal-Abgabe Teil 1): Die Versand-Freigaben einer Bewerbung mit Versandziel Portal
gehen nie per Mail an Felix (`betrieb.tick_und_zustellen` sondert sie aus); verbucht werden sie,
wenn der Worker das Absenden meldet. Darum stellt die Nachzustellung sie nie neu aus
(`_portal_versand`), auch wenn das Versandziel sich nicht lesen laesst (im Zweifel keine Mail).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from bewerbung.control.approvals import (
    ApprovalEnvelope,
    issue_live_approval,
    revoke_live_approval,
)
from bewerbung.zentrale.benachrichtigung import (
    Anhang,
    Benachrichtiger,
    BenachrichtigungsFehler,
    betreff_mit_fassung,
)
from bewerbung.zentrale.datenbank import (
    ZentraleRepository,
    _control_sha256,
    _utc_now,
    schreibtransaktion,
)
from bewerbung.zentrale.freigaben import _COMMAND_TYPES, _REQUIRED_STATUS, ApprovalBinding
from bewerbung.zentrale.versandziel import bestaetigung_lesen, versandziel_lesen
from bewerbung.zentrale.werkstatt import ANSCHREIBEN_PDF

ZUGESTELLT = "benachrichtigung.zugestellt"
FEHLGESCHLAGEN = "benachrichtigung.fehlgeschlagen"
UNTERLAGE_FEHLT = "benachrichtigung.unterlage_fehlt"
ZURUECKGEHALTEN = "benachrichtigung.zurueckgehalten"
# A2 Task 6: Die Freigaben gehoeren der Autonomie; es geht keine Mail an Felix und es wird
# nichts nachgestellt. Nutzlast {stage, artifact_version, approval_ids}.
AUTONOM = "benachrichtigung.autonom"
# (application_id, Fassung) -> True, solange die Freigabe-Mail der Unterlagen
# auf das GO der Pruefadresse wartet (betrieb.tick_und_zustellen).
Zurueckhalten = Callable[[str, int], bool]
NACHZUSTELLEN_NACH = timedelta(minutes=15)
_MAX_VERDOPPLUNGEN = 6
# Entscheidungen und Wartezustand je Stufe kommen aus freigaben — eine Quelle.
_ENTSCHEIDUNGEN: dict[str, tuple[str, ...]] = {
    stufe: tuple(entscheidungen) for stufe, entscheidungen in _COMMAND_TYPES.items()
}
_STATUS = dict(_REQUIRED_STATUS)
_BESCHRIFTUNG = {
    "approve": "Freigeben",
    "revise": "Überarbeiten (erst neuen Entwurf einreichen)",
    "reject": "Ablehnen",
}
_STUFE = {"documents": "Unterlagen", "send": "Versand"}
_KANAL = {"email": "E-Mail", "portal": "Portal"}
# Steuerzeichen und Zeilen-/Absatztrenner werden Leerraum, Formatzeichen
# (Nullbreitenleerzeichen, Bidi-Steuerung, weiches Trennzeichen) fallen weg.
_ALS_LEERRAUM = frozenset({"Cc", "Zl", "Zp"})
_ERSATZZEICHEN = "\ufffd"
_HTTP_ADRESSE = re.compile(r"\bhttp(s?)://", re.IGNORECASE)
_LOG = logging.getLogger(__name__)


class UnterlageFehlt(Exception):
    """Endgueltig: Die Unterlage weicht vom Beleg ab, liegt ausserhalb des
    Artefaktverzeichnisses oder ist nicht gebunden — nicht zustellen, diese
    Stufe und Fassung nicht neu versuchen."""


class UnterlageNichtErreichbar(Exception):
    """Voruebergehend: Datei oder Artefaktverzeichnis fehlt oder ist nicht
    lesbar (etwa ein nicht eingehaengtes Volume) — Fehlschlag, Nachzustellung."""


@dataclass(frozen=True)
class Freigabepaket:
    application_id: str
    run_id: str
    stage: str
    artifact_version: int
    envelopes: tuple[ApprovalEnvelope, ...]


_RECHNERNAME = re.compile(r"[a-z0-9.-]+")


def basis_url_pruefen(wert: str) -> str:
    adresse = (wert or "").strip()
    teile = urlsplit(adresse)
    try:
        port = teile.port  # ValueError bei "host:abc" oder ausserhalb 0..65535
    except ValueError:
        port_gueltig = False
    else:
        port_gueltig = port is None or 1 <= port <= 65535
    if (
        not port_gueltig
        or not adresse.isascii()
        or not adresse.isprintable()
        or any(zeichen.isspace() for zeichen in adresse)
        or teile.scheme != "https"
        or not teile.hostname
        or teile.netloc.endswith(":")
        or teile.username
        or teile.password
        or teile.query
        or teile.fragment
        or teile.path not in ("", "/")
    ):
        raise ValueError("BEWERBUNG_BASIS_URL muss die Form https://host[:port] haben")
    # urlsplit nimmt jeden Rechnernamen hin, auch einen nicht ersetzten
    # Platzhalter wie "<rechner>.<tailnet>.ts.net". Erlaubt sind nur die
    # Zeichen nach RFC 1123 (hostname ist bereits kleingeschrieben).
    if _RECHNERNAME.fullmatch(teile.hostname or "") is None:
        raise ValueError(
            "BEWERBUNG_BASIS_URL: Rechnername darf nur Buchstaben, Ziffern, "
            "Punkt und Bindestrich enthalten (Platzhalter nicht ersetzt?)"
        )
    return adresse.rstrip("/")


def pakete(envelopes: Iterable[ApprovalEnvelope]) -> tuple[Freigabepaket, ...]:
    gruppen: dict[tuple[str, str, str, int], list[ApprovalEnvelope]] = {}
    for umschlag in envelopes:
        if umschlag.token is None:
            # Ein wiederholter Tick liefert bestehende Freigaben ohne Token;
            # die sind bereits zugestellt oder werden nachgestellt.
            continue
        schluessel = (
            umschlag.application_id,
            umschlag.run_id,
            umschlag.stage,
            umschlag.artifact_version,
        )
        gruppen.setdefault(schluessel, []).append(umschlag)
    return tuple(
        Freigabepaket(application_id, run_id, stage, version, tuple(liste))
        for (application_id, run_id, stage, version), liste in gruppen.items()
    )


def _anzeigetext(wert: object) -> str:
    """Ein Wert aus Datenbank oder Verarbeitungsergebnis fuer Betreff und Rumpf:
    einzeilig, ohne Steuer- und Formatzeichen, einzelne Surrogate als U+FFFD,
    Adressen entschaerft ("https://x" -> "hxxps[:]//x")."""
    teile: list[str] = []
    for zeichen in "" if wert is None else str(wert):
        kategorie = unicodedata.category(zeichen)
        if kategorie == "Cs":
            teile.append(_ERSATZZEICHEN)
        elif kategorie != "Cf":
            teile.append(" " if kategorie in _ALS_LEERRAUM else zeichen)
    text = " ".join("".join(teile).split())
    text = _HTTP_ADRESSE.sub(lambda treffer: f"hxxp{treffer.group(1)}[:]//", text)
    return text.replace("://", "[:]//")


def _beleg_lesen(pfad: object, digest: object, wurzel: Path, was: str) -> bytes:
    """Liest eine Datei nur, wenn ihr aufgeloester Pfad unter dem
    Artefaktverzeichnis liegt und ihre Bytes zum Hash der Datenbank passen."""
    try:
        datei = Path(str(pfad)).resolve(strict=True)
    except ValueError:  # NUL im gespeicherten Pfad
        raise UnterlageFehlt(f"{was}: gespeicherter Pfad ist ungueltig") from None
    except OSError:
        raise UnterlageNichtErreichbar(f"{was} fehlt") from None
    try:
        datei.relative_to(wurzel)
    except ValueError:
        raise UnterlageFehlt(f"{was} liegt ausserhalb des Artefaktverzeichnisses") from None
    try:
        inhalt = datei.read_bytes()
    except OSError:
        raise UnterlageNichtErreichbar(f"{was} ist nicht lesbar") from None
    if not secrets.compare_digest(sha256(inhalt).hexdigest(), str(digest)):
        raise UnterlageFehlt(f"{was} weicht vom Beleg ab")
    return inhalt


def _anschreiben(
    repository: ZentraleRepository, application_id: str, artifact_version: int, wurzel: Path
) -> Anhang:
    """Die an die Fassung gebundenen Bytes des Anschreiben-PDFs (auch fuer die
    Durchsicht, durchsicht.py)."""
    beleg = repository.document_artifact(application_id, ANSCHREIBEN_PDF, artifact_version)
    if beleg is None:
        raise UnterlageFehlt("Anschreiben-PDF ist nicht an die Fassung gebunden")
    pfad, digest = beleg
    return Anhang("Anschreiben.pdf", _beleg_lesen(pfad, digest, wurzel, "Anschreiben-PDF"))


def _pruefhinweise(
    repository: ZentraleRepository, application_id: str, artifact_version: int, wurzel: Path
) -> tuple[str, ...]:
    zeile = repository.connection.execute(
        """
        SELECT path, sha256 FROM artifacts
        WHERE application_id = ? AND kind = 'processing-result' AND version = ?
        """,
        (application_id, artifact_version),
    ).fetchone()
    if zeile is None:
        return ()
    inhalt = _beleg_lesen(zeile["path"], zeile["sha256"], wurzel, "Verarbeitungsergebnis")
    try:
        daten = json.loads(inhalt)
    except ValueError:
        raise UnterlageFehlt("Verarbeitungsergebnis ist kein lesbares JSON") from None
    review = daten.get("review") if isinstance(daten, dict) else None
    hinweise = review.get("issues") if isinstance(review, dict) else None
    if not isinstance(hinweise, list):
        return ()
    return tuple(hinweis for hinweis in hinweise if isinstance(hinweis, str))


def _versand_an(repository: ZentraleRepository, paket: Freigabepaket) -> str:
    """Weg und Empfaenger fuer die Versand-Freigabe-Mail (H4 Task 5): beim
    E-Mail-Weg die Adresse des aktuellen Versandziels — an sie geht die Mail nach
    dem Klick, denn die Bindung der Fassung ist mit ihr vorbereitet. Hat Felix
    fuer diese Fassung im Pult eine andere Adresse bestaetigt, steht sie daneben
    (deshalb kommt die Mail statt des Versands). Portal oder E-Mail ohne Adresse:
    Handarbeit; ein nicht lesbares Ziel sagt das."""
    try:
        ziel = versandziel_lesen(repository, paket.application_id)
    except ValueError:
        return "Versandziel nicht lesbar – Handarbeit nötig"
    if ziel.kanal != "email" or not ziel.an:
        return "Portal – Handarbeit nötig"
    text = f"E-Mail an {_anzeigetext(ziel.an)}"
    bestaetigt = bestaetigung_lesen(
        repository, paket.application_id, paket.artifact_version, run_id=paket.run_id
    )
    if bestaetigt is not None and bestaetigt.an and bestaetigt.an.lower() != ziel.an.lower():
        text += f" (im Pult bestätigt: {_anzeigetext(bestaetigt.an)})"
    return text


def nachricht(
    repository: ZentraleRepository,
    paket: Freigabepaket,
    *,
    basis_url: str,
    artifact_root: Path,
) -> tuple[str, str, tuple[Anhang, ...]]:
    """Betreff, Rumpf und Anhaenge der Freigabe-Mail. Alle Pruefungen laufen,
    bevor ein Token in den Text kommt: UnterlageFehlt und
    UnterlageNichtErreichbar tragen nie einen Token."""
    try:
        wurzel = Path(artifact_root).resolve(strict=True)
    except (OSError, ValueError):
        raise UnterlageNichtErreichbar("Artefaktverzeichnis fehlt") from None
    kopf = repository.connection.execute(
        """
        SELECT a.company, a.role, a.channel, r.fit, r.reason
        FROM applications AS a
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        WHERE a.application_id = ?
        """,
        (paket.application_id,),
    ).fetchone()
    if kopf is None:
        raise UnterlageFehlt("Bewerbung fehlt")
    firma = _anzeigetext(kopf["company"])
    rolle = _anzeigetext(kopf["role"])
    kanal = _anzeigetext(_KANAL.get(kopf["channel"], kopf["channel"]))
    bewertung = _anzeigetext(kopf["reason"])
    hinweise = tuple(
        text
        for text in (
            _anzeigetext(h)
            for h in _pruefhinweise(
                repository, paket.application_id, paket.artifact_version, wurzel
            )
        )
        if text
    )
    anhaenge = (
        (_anschreiben(repository, paket.application_id, paket.artifact_version, wurzel),)
        if paket.stage == "documents"
        else ()
    )
    score = (
        "–"
        if kopf["fit"] is None
        else f"{kopf['fit'] / 20:.1f}".replace(".", ",") + " / 5"
    )
    zeilen = [
        f"Freigabe angefragt: {_STUFE[paket.stage]} (Fassung {paket.artifact_version})",
        "",
        f"Firma:      {firma}",
        f"Stelle:     {rolle}",
        f"Score:      {score}",
    ]
    if bewertung:
        zeilen.append(f"Bewertung:  {bewertung}")
    zeilen.append(f"Versandweg: {kanal}")
    if paket.stage == "send":
        zeilen.append(f"Versand:    {_versand_an(repository, paket)}")
    zeilen.extend(f"Hinweis:    {hinweis}" for hinweis in hinweise)
    zeilen += ["", "Entscheiden (nur im Tailnet erreichbar, jeder Link wirkt genau einmal):"]
    reihenfolge = {entscheidung: i for i, entscheidung in enumerate(_ENTSCHEIDUNGEN[paket.stage])}
    for umschlag in sorted(paket.envelopes, key=lambda e: reihenfolge.get(e.decision, 99)):
        zeilen.append(
            f"  {_BESCHRIFTUNG[umschlag.decision]}: "
            f"{basis_url}/freigabe/{umschlag.approval_id}?t={umschlag.token}"
        )
    if anhaenge:
        zeilen += ["", f"Anhang: {anhaenge[0].dateiname}"]
    zeilen += ["", "Diese Nachricht kommt von der Bewerbungszentrale, nicht vom Agenten."]
    betreff = betreff_mit_fassung(
        f"Freigabe {_STUFE[paket.stage]}: {firma} – {rolle}", paket.artifact_version
    )
    return betreff, "\n".join(zeilen) + "\n", anhaenge


def _ohne_token(text: str, paket: Freigabepaket) -> str:
    for umschlag in paket.envelopes:
        if umschlag.token:
            text = text.replace(umschlag.token, "***")
    return text


def _senden(
    benachrichtiger: Benachrichtiger,
    paket: Freigabepaket,
    betreff: str,
    text: str,
    anhaenge: tuple[Anhang, ...],
) -> str | None:
    """None, wenn die Mail raus ist; sonst ein Grund ohne Token und Rumpf.

    Gibt einen Text statt einer Ausnahme zurueck: Nach dem except-Block ist
    das Fehlerobjekt geloescht, nichts kann es (auch nicht als __context__
    einer spaeteren Ausnahme) nach aussen tragen. Ein UnicodeEncodeError aus
    nachricht_bauen haelt in .object und args den ganzen Rumpf samt Tokens."""
    try:
        benachrichtiger.senden(betreff, text, anhaenge)
    except BenachrichtigungsFehler as fehler:
        return _ohne_token(str(fehler), paket)
    except Exception as fehler:  # noqa: BLE001 - Text und args koennen den Rumpf tragen
        return f"Benachrichtigung nicht zugestellt ({type(fehler).__name__})"
    return None


def _paket_zustellen(
    repository: ZentraleRepository,
    paket: Freigabepaket,
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
    artifact_root: Path,
) -> tuple[str, dict[str, object]]:
    """Ereignistyp und Angaben fuer genau ein Paket; wirft nie (ausser
    BaseException wie KeyboardInterrupt)."""
    try:
        betreff, text, anhaenge = nachricht(
            repository, paket, basis_url=basis_url, artifact_root=artifact_root
        )
    except UnterlageFehlt as fehler:
        return UNTERLAGE_FEHLT, {"grund": _ohne_token(str(fehler), paket)}
    except UnterlageNichtErreichbar as fehler:
        return FEHLGESCHLAGEN, {"grund": _ohne_token(str(fehler), paket)}
    except Exception as fehler:  # noqa: BLE001 - etwa ein nicht dekodierbarer Datenbankwert
        return FEHLGESCHLAGEN, {"grund": f"Freigabe-Nachricht nicht gebaut ({type(fehler).__name__})"}
    grund = _senden(benachrichtiger, paket, betreff, text, anhaenge)
    if grund is not None:
        return FEHLGESCHLAGEN, {"grund": grund}
    return ZUGESTELLT, {"empfaenger": "eigene Adresse"}


def _festhalten(
    repository: ZentraleRepository,
    paket: Freigabepaket,
    ereignis: str,
    angaben: dict[str, object],
) -> None:
    """Schreibt das Zustellereignis; scheitert das (Datenbank gesperrt), wird
    nur Ereignis, Bewerbung und Fehlertyp geloggt und das naechste Paket folgt.
    Ohne Ereignis gilt die Freigabe als nie zugestellt (Schonfrist, dann neu)."""
    nutzlast: dict[str, object] = {
        "approval_ids": [umschlag.approval_id for umschlag in paket.envelopes],
        "stage": paket.stage,
        "artifact_version": paket.artifact_version,
        **angaben,
    }
    try:
        repository.append_event(
            paket.application_id, paket.run_id, ereignis, "control-plane", nutzlast
        )
    except Exception as fehler:  # noqa: BLE001 - die uebrigen Pakete gehen vor
        art = type(fehler).__name__
    else:
        return
    _LOG.warning(
        "Zustellungsereignis %s fuer %s nicht gespeichert (%s)",
        ereignis,
        paket.application_id,
        art,
    )


def autonom_vermerken(repository: ZentraleRepository, paket: Freigabepaket) -> None:
    """Haelt fest, dass die Freigaben dieses Pakets der Autonomie gehoeren: das Ereignis `AUTONOM`
    {stage, artifact_version, approval_ids} (Akteur `control-plane`, ohne Token) in einer
    Schreibtransaktion. Danach stellt die Nachzustellung fuer diese Stufe und Fassung nie neu aus.
    Anders als `_festhalten` wirft es: Wer den Vermerk nicht schreiben kann, darf das Paket nicht
    als vermerkt zaehlen (der Aufrufer, `betrieb`, haelt die Mail dann trotzdem zurueck)."""
    nutzlast: dict[str, object] = {
        "stage": paket.stage,
        "artifact_version": paket.artifact_version,
        "approval_ids": [umschlag.approval_id for umschlag in paket.envelopes],
    }
    with schreibtransaktion(repository):
        repository._insert_event(
            paket.application_id, paket.run_id, AUTONOM, "control-plane", nutzlast, _utc_now()
        )


@dataclass(frozen=True)
class Zustellbilanz:
    """Ausgang je Paket, nur Anzahlen (fuer die Tick-Ausgabe): zugestellt,
    voruebergehend fehlgeschlagen, Unterlage endgueltig nicht zustellbar,
    zurueckgehalten bis zum GO der Pruefadresse."""

    zugestellt: int
    fehlgeschlagen: int
    unterlage_fehlt: int
    zurueckgehalten: int = 0


def _halten(
    zurueckhalten: Zurueckhalten | None, stage: str, application_id: str, artifact_version: int
) -> bool:
    """Ob die Freigabe-Mail dieser Fassung auf das GO wartet: nur Stufe
    documents, ohne `zurueckhalten` nie. Laesst sich das nicht pruefen
    (Datenbank gesperrt), wird zurueckgehalten — im Zweifel geht keine
    Freigabe-Mail raus; geloggt wird nur der Typname."""
    if zurueckhalten is None or stage != "documents":
        return False
    try:
        return bool(zurueckhalten(application_id, artifact_version))
    except Exception as fehler:  # noqa: BLE001 - fail closed, nur der Typname
        art = type(fehler).__name__
    _LOG.warning(
        "GO fuer %s (Fassung %s) nicht pruefbar (%s); Freigabe-Mail zurueckgehalten",
        application_id,
        artifact_version,
        art,
    )
    return True


def zustellen_mit_bilanz(
    repository: ZentraleRepository,
    envelopes: Iterable[ApprovalEnvelope],
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
    artifact_root: Path,
    zurueckhalten: Zurueckhalten | None,
) -> Zustellbilanz:
    """Stellt je Bewerbung und Stufe eine Mail zu und zaehlt den Ausgang je
    Paket. Jedes Paket fuer sich: Weder eine kaputte Unterlage noch ein nicht
    speicherbares Ereignis haelt die anderen auf. Nur eine ungueltige
    basis_url bricht vorher ab (ValueError, ohne Token).

    Ist `zurueckhalten(application_id, Fassung)` fuer ein Paket der Stufe
    documents wahr, geht keine Mail raus; stattdessen steht ZURUECKGEHALTEN im
    Protokoll. Die Tokens verfallen ungesehen, nach dem GO stellt die
    Nachzustellung neue aus (nachzustellende_freigaben). `zurueckhalten` hat
    keinen Standardwert (K3): wer es vergisst, scheitert mit TypeError, statt
    das GO-Tor still zu umgehen; `None` heisst ausdruecklich ohne Durchsicht."""
    basis = basis_url_pruefen(basis_url)
    anzahl = {ZUGESTELLT: 0, FEHLGESCHLAGEN: 0, UNTERLAGE_FEHLT: 0, ZURUECKGEHALTEN: 0}
    for paket in pakete(envelopes):
        if _halten(zurueckhalten, paket.stage, paket.application_id, paket.artifact_version):
            ereignis, angaben = ZURUECKGEHALTEN, {}
        else:
            ereignis, angaben = _paket_zustellen(
                repository, paket, benachrichtiger, basis_url=basis, artifact_root=artifact_root
            )
        if ereignis in anzahl:  # ein kuenftiger Ausgang zaehlt nicht, bricht aber nichts ab
            anzahl[ereignis] += 1
        _festhalten(repository, paket, ereignis, angaben)
    return Zustellbilanz(
        zugestellt=anzahl[ZUGESTELLT],
        fehlgeschlagen=anzahl[FEHLGESCHLAGEN],
        unterlage_fehlt=anzahl[UNTERLAGE_FEHLT],
        zurueckgehalten=anzahl[ZURUECKGEHALTEN],
    )


def _zeitpunkt(wert: object) -> datetime | None:
    try:
        zeit = datetime.fromisoformat(str(wert))
    except ValueError:
        return None
    return zeit if zeit.utcoffset() is not None else None


def _approval_ids(nutzlast: dict[str, object]) -> set[str]:
    werte = nutzlast.get("approval_ids")
    return {str(wert) for wert in werte} if isinstance(werte, list) else set()


def _zustellereignisse(
    repository: ZentraleRepository, application_id: str
) -> list[tuple[str, dict[str, object], datetime | None]]:
    """Zustellereignisse der Bewerbung in Schreibreihenfolge."""
    gelesen: list[tuple[str, dict[str, object], datetime | None]] = []
    for zeile in repository.connection.execute(
        """
        SELECT event_type, payload_json, created_at FROM events
        WHERE application_id = ? AND event_type IN (?, ?, ?, ?)
        ORDER BY event_id
        """,
        (application_id, ZUGESTELLT, FEHLGESCHLAGEN, UNTERLAGE_FEHLT, ZURUECKGEHALTEN),
    ):
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        if isinstance(nutzlast, dict):
            gelesen.append((zeile["event_type"], nutzlast, _zeitpunkt(zeile["created_at"])))
    return gelesen


def naechster_versuch_faellig(
    fehlschlaege: int, letzter: datetime | None, *, jetzt: datetime, nach: timedelta
) -> bool:
    """Wartezeit nach n Fehlschlaegen: `nach * 2**min(n-1, 6)` ab dem
    juengsten (15 min bis 16 h). Auch fuer die Durchsicht (durchsicht.py)."""
    if fehlschlaege == 0 or letzter is None:
        return True
    return jetzt >= letzter + nach * 2 ** min(fehlschlaege - 1, _MAX_VERDOPPLUNGEN)


def _wartezeit_um(
    ereignisse: list[tuple[str, dict[str, object], datetime | None]],
    stage: str,
    *,
    jetzt: datetime,
    nach: timedelta,
) -> bool:
    """(a) Nach n Fehlschlaegen seit der letzten Zustellung dieser Stufe:
    `nach * 2**min(n-1, 6)` ab dem juengsten Fehlschlag."""
    fehlschlaege = 0
    letzter: datetime | None = None
    for typ, nutzlast, zeit in ereignisse:
        if nutzlast.get("stage") != stage:
            continue
        if typ == ZUGESTELLT:
            fehlschlaege, letzter = 0, None
        elif typ == FEHLGESCHLAGEN:
            fehlschlaege += 1
            letzter = zeit or letzter
    return naechster_versuch_faellig(fehlschlaege, letzter, jetzt=jetzt, nach=nach)


def _zuletzt_zurueckgehalten(
    ereignisse: list[tuple[str, dict[str, object], datetime | None]],
    stage: str,
    version: int,
) -> bool:
    """Ob das letzte Zustellereignis dieser Stufe und Fassung ZURUECKGEHALTEN ist."""
    letztes: str | None = None
    for typ, nutzlast, _zeit in ereignisse:
        if nutzlast.get("stage") == stage and nutzlast.get("artifact_version") == version:
            letztes = typ
    return letztes == ZURUECKGEHALTEN


def _autonom_vermerkt(
    repository: ZentraleRepository, application_id: str, stage: str, version: int
) -> bool:
    """Ob es fuer diese Stufe und Fassung einen Vermerk `AUTONOM` gibt. Ein Vermerk, dessen Nutzlast
    sich nicht lesen laesst, gilt als Vermerk (im Zweifel keine Mail an Felix)."""
    for zeile in repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = ?",
        (application_id, AUTONOM),
    ):
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            return True
        if not isinstance(nutzlast, dict):
            return True
        if nutzlast.get("stage") == stage and nutzlast.get("artifact_version") == version:
            return True
    return False


def _portal_versand(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob das aktuelle Versandziel das Portal ist (`versandziel_lesen`). Ein Ziel, das sich nicht
    lesen laesst, gilt als Portal: Die Versand-Freigabe wird dann nicht neu ausgestellt, und eine
    Mail gaebe es ohnehin nicht (`portal_weg.portal_freigaben_aussondern`, fail closed)."""
    try:
        return versandziel_lesen(repository, application_id).kanal == "portal"
    except KeyError:
        return False
    except ValueError:
        _LOG.warning(
            "Versandziel von %s unlesbar; Versand-Freigabe nicht nachgestellt", application_id
        )
        return True


def _go_liegt_vor(repository: ZentraleRepository, application_id: str, artifact_version: int) -> bool:
    """durchsicht.go_liegt_vor; laesst es sich nicht pruefen, gilt: kein GO
    (geloggt wird nur der Typname)."""
    # durchsicht importiert dieses Modul; darum erst beim Aufruf.
    from bewerbung.zentrale import durchsicht

    try:
        return durchsicht.go_liegt_vor(repository, application_id, artifact_version)
    except Exception as fehler:  # noqa: BLE001 - fail closed, nur der Typname
        art = type(fehler).__name__
    _LOG.warning(
        "GO fuer %s (Fassung %s) nicht pruefbar (%s); nicht nachgestellt",
        application_id,
        artifact_version,
        art,
    )
    return False


def nachzustellende_freigaben(
    repository: ZentraleRepository,
    *,
    jetzt: datetime,
    nach: timedelta = NACHZUSTELLEN_NACH,
) -> tuple[ApprovalEnvelope, ...]:
    """Neue Freigaben fuer jede Bewerbung, deren Freigabe-Mail nachzustellen
    ist (Modultext). Eine zurueckgehaltene Unterlagen-Fassung ist nur faellig,
    wenn fuer sie `durchsicht.go` vorliegt — dann sofort, ohne Wartezeit."""
    if not isinstance(jetzt, datetime) or jetzt.utcoffset() is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    kandidaten = repository.connection.execute(
        "SELECT application_id FROM applications WHERE status IN (?, ?) ORDER BY application_id",
        (_STATUS["documents"].value, _STATUS["send"].value),
    ).fetchall()
    neu: list[ApprovalEnvelope] = []
    for zeile in kandidaten:
        neu.extend(_neu_ausstellen(repository, zeile["application_id"], jetzt=jetzt, nach=nach))
    return tuple(neu)


def _neu_ausstellen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    jetzt: datetime,
    nach: timedelta,
) -> list[ApprovalEnvelope]:
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Nachzustellung braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        umschlaege = _neu_ausstellen_in_transaktion(
            repository, application_id, jetzt=jetzt, nach=nach
        )
        verbindung.commit()
        return umschlaege
    except BaseException:
        verbindung.rollback()
        raise


def _neu_ausstellen_in_transaktion(
    repository: ZentraleRepository,
    application_id: str,
    *,
    jetzt: datetime,
    nach: timedelta,
) -> list[ApprovalEnvelope]:
    verbindung = repository.connection
    bewerbung = verbindung.execute(
        "SELECT run_id, status, artifact_version FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    stage = next(
        (
            s
            for s, status in _STATUS.items()
            if bewerbung is not None and bewerbung["status"] == status.value
        ),
        None,
    )
    if stage is None:
        return []
    run_id = bewerbung["run_id"]
    version = bewerbung["artifact_version"]
    if _autonom_vermerkt(repository, application_id, stage, version):
        return []  # die Autonomie entscheidet diese Freigaben: Felix bekommt dazu keine Mail
    if stage == "send" and _portal_versand(repository, application_id):
        return []  # Portal-Weg: verbucht, wenn der Worker das Absenden meldet; nie eine Mail
    bindung = verbindung.execute(
        """
        SELECT sha256 FROM artifacts
        WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
        """,
        (application_id, version),
    ).fetchone()
    if bindung is None:
        return []
    try:
        # Dieselbe Formpruefung wie bei der Ausstellung im Tick.
        binding_sha256 = _control_sha256(bindung["sha256"])
    except ValueError:
        return []
    offenes_kommando = verbindung.execute(
        "SELECT 1 FROM commands WHERE application_id = ? AND consumed_at IS NULL LIMIT 1",
        (application_id,),
    ).fetchone()
    verbraucht = verbindung.execute(
        """
        SELECT 1 FROM approvals
        WHERE application_id = ? AND run_id = ? AND stage = ? AND artifact_version = ?
          AND consumed_at IS NOT NULL
        LIMIT 1
        """,
        (application_id, run_id, stage, version),
    ).fetchone()
    if offenes_kommando is not None or verbraucht is not None:
        return []
    lebend = verbindung.execute(
        """
        SELECT approval_id, approved_decision, created_at FROM approvals
        WHERE application_id = ? AND run_id = ? AND stage = ? AND artifact_version = ?
          AND binding_sha256 = ? AND consumed_at IS NULL AND revoked_at IS NULL
        """,
        (application_id, run_id, stage, version, binding_sha256),
    ).fetchall()
    ereignisse = _zustellereignisse(repository, application_id)
    zugestellt = {
        approval_id
        for typ, nutzlast, _zeit in ereignisse
        if typ == ZUGESTELLT
        for approval_id in _approval_ids(nutzlast)
    }
    if {z["approved_decision"] for z in lebend if z["approval_id"] in zugestellt} == set(
        _ENTSCHEIDUNGEN[stage]
    ):
        return []
    if any(
        typ == UNTERLAGE_FEHLT
        and nutzlast.get("stage") == stage
        and nutzlast.get("artifact_version") == version
        for typ, nutzlast, _zeit in ereignisse
    ):
        return []
    if _zuletzt_zurueckgehalten(ereignisse, stage, version):
        # Wartet auf das GO: dann ohne Wartezeit, sonst nie. Nur das GO gibt sie
        # frei, nie eine abgeschaltete Durchsicht. Die zurueckgehaltenen Freigaben
        # stehen im Ereignis (versucht), (d) haelt sie also nicht auf.
        if not _go_liegt_vor(repository, application_id, version):
            return []
    elif not _wartezeit_um(ereignisse, stage, jetzt=jetzt, nach=nach):
        return []
    versucht = {
        approval_id for _typ, nutzlast, _zeit in ereignisse for approval_id in _approval_ids(nutzlast)
    }
    if lebend and not any(z["approval_id"] in versucht for z in lebend):
        # (d) Nie versucht: vielleicht stellt ein paralleler Tick sie gerade zu.
        ausgestellt = [t for t in (_zeitpunkt(z["created_at"]) for z in lebend) if t is not None]
        if ausgestellt and min(ausgestellt) > jetzt - nach:
            return []

    zeitpunkt = _utc_now()
    for zeile in lebend:
        revoke_live_approval(
            repository,
            zeile["approval_id"],
            run_id=run_id,
            reason="neu_zugestellt",
            revoked_at=zeitpunkt,
        )
    return [
        issue_live_approval(
            repository,
            ApprovalBinding(application_id, run_id, stage, version, binding_sha256, decision),  # type: ignore[arg-type]
            created_at=zeitpunkt,
        )
        for decision in _ENTSCHEIDUNGEN[stage]
    ]
