"""Freigabe-Zustellung: aus den Approval-Envelopes eines Ticks werden
E-Mails an den Nutzer selbst (Spec §5.3, §7 Schritt 6, §8).

Eine Mail je Bewerbung und Stufe. Sie nennt Stelle, Score, Bewertung,
Versandweg und die Hinweise der Pflichtpruefung und traegt je Entscheidung
einen Einmal-Link `{BASIS_URL}/freigabe/{approval_id}?t={token}`. In der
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
    Links traegt — solche Werte werden abgewiesen, bevor ein Token im Text
    steht. Steuer- und Formatzeichen werden zu Leerraum bzw. entfernt und
    jeder Wert auf eine Zeile gebracht: Ein Zeilenumbruch im Firmennamen
    ergaebe sonst im Rumpf eine Zeile, die wie ein weiterer Link aussieht.
  - Jede Ausnahme aus dem Senden wird zu einem Grund ohne Token und Rumpf
    (BenachrichtigungsFehler: sein Text, Tokens geschwaerzt; alles andere:
    nur der Typname). Keine Ausnahme verlaesst `zustellen` mit dem Rumpf.

Nachzustellung: Geht eine Mail nicht raus (SMTP-Fehler) oder stirbt der
Prozess zwischen Tick und Mail, sind die Tokens verloren. Dann widerruft die
Zentrale die nicht zugestellten Freigaben dieser Stufe und stellt dieselbe
Bindung mit neuen Tokens aus — fruehestens 15 Minuten nach einem
Fehlschlag, nie neben einer bereits verbrauchten Freigabe und nie, solange
ein Kommando der Bewerbung offen ist. Eine Unterlage, die fehlt, ausserhalb
des Artefaktverzeichnisses liegt oder nicht zum Beleg passt, und ein nicht
darstellbarer Wert werden gemeldet (`benachrichtigung.unterlage_fehlt`) und
nicht endlos neu versucht; die Zustellung der uebrigen Bewerbungen laeuft
weiter.
"""

from __future__ import annotations

import json
import secrets
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.zentrale.benachrichtigung import (
    Anhang,
    Benachrichtiger,
    BenachrichtigungsFehler,
)
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.freigaben import _token_digest
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.werkstatt import ANSCHREIBEN_PDF

ZUGESTELLT = "benachrichtigung.zugestellt"
FEHLGESCHLAGEN = "benachrichtigung.fehlgeschlagen"
UNTERLAGE_FEHLT = "benachrichtigung.unterlage_fehlt"
NACHZUSTELLEN_NACH = timedelta(minutes=15)
_ENTSCHEIDUNGEN: dict[str, tuple[str, ...]] = {
    "documents": ("approve", "revise", "reject"),
    "send": ("approve", "reject"),
}
_STATUS = {
    "documents": ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
    "send": ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
}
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


class UnterlageFehlt(Exception):
    """Eine Unterlage fehlt, weicht von ihrem Beleg ab oder ein Wert ist nicht
    darstellbar — nicht zustellen, nicht endlos neu versuchen."""


@dataclass(frozen=True)
class Freigabepaket:
    application_id: str
    run_id: str
    stage: str
    artifact_version: int
    envelopes: tuple[ApprovalEnvelope, ...]


def basis_url_pruefen(wert: str) -> str:
    adresse = (wert or "").strip()
    teile = urlsplit(adresse)
    try:
        teile.port  # wirft ValueError bei "host:port" ohne gueltige Zahl
    except ValueError:
        port_gueltig = False
    else:
        port_gueltig = True
    if (
        not port_gueltig
        or not adresse.isascii()
        or not adresse.isprintable()
        or any(zeichen.isspace() for zeichen in adresse)
        or teile.scheme != "https"
        or not teile.hostname
        or teile.username
        or teile.password
        or teile.query
        or teile.fragment
        or teile.path not in ("", "/")
    ):
        raise ValueError("BEWERBUNG_BASIS_URL muss die Form https://host[:port] haben")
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


def _anzeigetext(wert: object, feld: str) -> str:
    """Ein Wert aus Datenbank oder Verarbeitungsergebnis fuer Betreff und Rumpf:
    einzeilig, ohne Steuer- und Formatzeichen. Ein einzelnes Surrogat ist kein
    Text, den eine Mail tragen kann — abgewiesen, die Meldung nennt nur Feld
    und Codepunkt."""
    teile: list[str] = []
    for zeichen in "" if wert is None else str(wert):
        kategorie = unicodedata.category(zeichen)
        if kategorie == "Cs":
            raise UnterlageFehlt(
                f"{feld} enthaelt ein nicht darstellbares Zeichen (U+{ord(zeichen):04X})"
            )
        if kategorie == "Cf":
            continue
        teile.append(" " if kategorie in _ALS_LEERRAUM else zeichen)
    return " ".join("".join(teile).split())


def _beleg_lesen(pfad: object, digest: object, wurzel: Path, was: str) -> bytes:
    """Liest eine Datei nur, wenn ihr aufgeloester Pfad unter dem
    Artefaktverzeichnis liegt und ihre Bytes zum Hash der Datenbank passen."""
    try:
        datei = Path(str(pfad)).resolve(strict=True)
    except (OSError, ValueError):
        raise UnterlageFehlt(f"{was} fehlt") from None
    try:
        datei.relative_to(wurzel)
    except ValueError:
        raise UnterlageFehlt(f"{was} liegt ausserhalb des Artefaktverzeichnisses") from None
    try:
        inhalt = datei.read_bytes()
    except OSError:
        raise UnterlageFehlt(f"{was} ist nicht lesbar") from None
    if not secrets.compare_digest(sha256(inhalt).hexdigest(), str(digest)):
        raise UnterlageFehlt(f"{was} weicht vom Beleg ab")
    return inhalt


def _anschreiben(repository: ZentraleRepository, paket: Freigabepaket, wurzel: Path) -> Anhang:
    beleg = repository.document_artifact(
        paket.application_id, ANSCHREIBEN_PDF, paket.artifact_version
    )
    if beleg is None:
        raise UnterlageFehlt("Anschreiben-PDF fehlt")
    pfad, digest = beleg
    return Anhang("Anschreiben.pdf", _beleg_lesen(pfad, digest, wurzel, "Anschreiben-PDF"))


def _pruefhinweise(
    repository: ZentraleRepository, paket: Freigabepaket, wurzel: Path
) -> tuple[str, ...]:
    zeile = repository.connection.execute(
        """
        SELECT path, sha256 FROM artifacts
        WHERE application_id = ? AND kind = 'processing-result' AND version = ?
        """,
        (paket.application_id, paket.artifact_version),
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


def nachricht(
    repository: ZentraleRepository,
    paket: Freigabepaket,
    *,
    basis_url: str,
    artifact_root: Path,
) -> tuple[str, str, tuple[Anhang, ...]]:
    """Betreff, Rumpf und Anhaenge der Freigabe-Mail. Alle Pruefungen (Belege,
    Zeichen) laufen, bevor ein Token in den Text kommt: Eine UnterlageFehlt
    traegt nie einen Token."""
    wurzel = Path(artifact_root).resolve(strict=True)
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
    firma = _anzeigetext(kopf["company"], "Firma")
    rolle = _anzeigetext(kopf["role"], "Stelle")
    kanal = _anzeigetext(_KANAL.get(kopf["channel"], kopf["channel"]), "Versandweg")
    bewertung = _anzeigetext(kopf["reason"], "Bewertung")
    hinweise = tuple(
        text
        for text in (
            _anzeigetext(hinweis, "Hinweis") for hinweis in _pruefhinweise(repository, paket, wurzel)
        )
        if text
    )
    anhaenge = (_anschreiben(repository, paket, wurzel),) if paket.stage == "documents" else ()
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
    betreff = f"Freigabe {_STUFE[paket.stage]}: {firma} – {rolle}"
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


def zustellen(
    repository: ZentraleRepository,
    envelopes: Iterable[ApprovalEnvelope],
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
    artifact_root: Path,
) -> int:
    """Stellt je Bewerbung und Stufe eine Mail zu; liefert die Anzahl
    versendeter Mails. Eine kaputte Bewerbung haelt die anderen nicht auf."""
    basis = basis_url_pruefen(basis_url)
    gesendet = 0
    for paket in pakete(envelopes):
        nutzlast: dict[str, object] = {
            "approval_ids": [umschlag.approval_id for umschlag in paket.envelopes],
            "stage": paket.stage,
            "artifact_version": paket.artifact_version,
        }
        fehlt: str | None = None
        gescheitert: str | None = None
        try:
            betreff, text, anhaenge = nachricht(
                repository, paket, basis_url=basis, artifact_root=artifact_root
            )
        except UnterlageFehlt as fehler:
            fehlt = _ohne_token(str(fehler), paket)
        except Exception as fehler:  # noqa: BLE001 - z.B. Artefaktverzeichnis nicht eingehaengt
            gescheitert = f"Freigabe-Nachricht nicht gebaut ({type(fehler).__name__})"
        else:
            gescheitert = _senden(benachrichtiger, paket, betreff, text, anhaenge)
        if fehlt is not None:
            ereignis, grund = UNTERLAGE_FEHLT, {"grund": fehlt}
        elif gescheitert is not None:
            ereignis, grund = FEHLGESCHLAGEN, {"grund": gescheitert}
        else:
            ereignis, grund = ZUGESTELLT, {"empfaenger": "eigene Adresse"}
            gesendet += 1
        repository.append_event(
            paket.application_id,
            paket.run_id,
            ereignis,
            "control-plane",
            {**nutzlast, **grund},
        )
    return gesendet


def _nutzlasten(
    repository: ZentraleRepository, application_id: str, event_type: str
) -> list[tuple[dict[str, object], str]]:
    gelesen: list[tuple[dict[str, object], str]] = []
    for zeile in repository.connection.execute(
        "SELECT payload_json, created_at FROM events WHERE application_id = ? AND event_type = ?",
        (application_id, event_type),
    ):
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        if isinstance(nutzlast, dict):
            gelesen.append((nutzlast, zeile["created_at"]))
    return gelesen


def nachzustellende_freigaben(
    repository: ZentraleRepository,
    *,
    jetzt: datetime,
    nach: timedelta = NACHZUSTELLEN_NACH,
) -> tuple[ApprovalEnvelope, ...]:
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
        bewerbung = verbindung.execute(
            "SELECT run_id, status, artifact_version FROM applications WHERE application_id = ?",
            (application_id,),
        ).fetchone()
        stage = next(
            (s for s, status in _STATUS.items() if bewerbung is not None and bewerbung["status"] == status),
            None,
        )
        if stage is None:
            verbindung.commit()
            return []
        run_id = bewerbung["run_id"]
        version = bewerbung["artifact_version"]
        bindung = verbindung.execute(
            """
            SELECT sha256 FROM artifacts
            WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
            """,
            (application_id, version),
        ).fetchone()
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
        if bindung is None or offenes_kommando is not None or verbraucht is not None:
            verbindung.commit()
            return []
        lebend = verbindung.execute(
            """
            SELECT approval_id, approved_decision FROM approvals
            WHERE application_id = ? AND run_id = ? AND stage = ? AND artifact_version = ?
              AND binding_sha256 = ? AND consumed_at IS NULL AND revoked_at IS NULL
            """,
            (application_id, run_id, stage, version, bindung["sha256"]),
        ).fetchall()
        zugestellt = {
            str(approval_id)
            for nutzlast, _zeit in _nutzlasten(repository, application_id, ZUGESTELLT)
            for approval_id in nutzlast.get("approval_ids") or []
        }
        if {z["approved_decision"] for z in lebend if z["approval_id"] in zugestellt} == set(
            _ENTSCHEIDUNGEN[stage]
        ):
            verbindung.commit()
            return []
        grenze = jetzt - nach
        kuerzlich_gescheitert = any(
            datetime.fromisoformat(zeit) >= grenze
            for _nutzlast, zeit in _nutzlasten(repository, application_id, FEHLGESCHLAGEN)
        )
        unterlage_fehlt = any(
            nutzlast.get("stage") == stage and nutzlast.get("artifact_version") == version
            for nutzlast, _zeit in _nutzlasten(repository, application_id, UNTERLAGE_FEHLT)
        )
        if kuerzlich_gescheitert or unterlage_fehlt:
            verbindung.commit()
            return []

        zeitpunkt = _utc_now()
        for zeile in lebend:
            verbindung.execute(
                """
                UPDATE approvals SET revoked_at = ?, revocation_reason = 'neu_zugestellt'
                WHERE approval_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
                """,
                (zeitpunkt, zeile["approval_id"]),
            )
            repository._insert_event(
                application_id,
                run_id,
                "approval.revoked",
                "control-plane",
                {
                    "approval_id": zeile["approval_id"],
                    "stage": stage,
                    "artifact_version": version,
                    "reason": "neu_zugestellt",
                },
                zeitpunkt,
            )
        umschlaege: list[ApprovalEnvelope] = []
        for decision in _ENTSCHEIDUNGEN[stage]:
            approval_id = secrets.token_urlsafe(32)
            token = secrets.token_urlsafe(32)
            verbindung.execute(
                """
                INSERT INTO approvals (
                    approval_id, application_id, run_id, stage, artifact_version,
                    binding_sha256, token_sha256, created_at, approved_decision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    application_id,
                    run_id,
                    stage,
                    version,
                    bindung["sha256"],
                    _token_digest(token),
                    zeitpunkt,
                    decision,
                ),
            )
            repository._insert_event(
                application_id,
                run_id,
                "approval.issued",
                "control-plane",
                {
                    "approval_id": approval_id,
                    "stage": stage,
                    "artifact_version": version,
                    "binding_sha256": bindung["sha256"],
                    "decision": decision,
                },
                zeitpunkt,
            )
            umschlaege.append(
                ApprovalEnvelope(
                    approval_id=approval_id,
                    application_id=application_id,
                    run_id=run_id,
                    stage=stage,
                    artifact_version=version,
                    binding_sha256=bindung["sha256"],
                    decision=decision,  # type: ignore[arg-type]
                    created_at=zeitpunkt,
                    token=token,
                )
            )
        verbindung.commit()
        return umschlaege
    except BaseException:
        verbindung.rollback()
        raise
