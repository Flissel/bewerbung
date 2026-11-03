"""Autonomie-Hinweis (A2): der kurze, wahre Satz in der Bewerbungsmail, der sagt, was das
Agentensystem getan hat und was Felix beigetragen hat.

Der Hinweis wird je Fassung aus den Ereignissen der Bewerbung bestimmt (`autonomie_hinweis`)
und steht ueber `{hinweis}` im Mailtext (`versand`); damit ist er Teil des Fingerabdrucks. Ein
unwahrer Hinweis ist ein Anti-Ziel der Spec ("ohne menschliches Zutun" bei einer Bewerbung, an
der Felix etwas getan hat). Darum gilt im Zweifel mehr Beitrag, nie weniger.

Was Felix beigetragen haben kann (`Beitrag`, in der Reihenfolge von `BEITRAG_TEXT`):

    angaben     irgendein `fakten.antwort` der Bewerbung (auch zu einer frueheren Fassung)
    hinweise    irgendein `feedback.erfasst` der Bewerbung (auch zu einer frueheren Fassung)
    empfaenger  ein `versand.ziel_bestaetigt` eines anderen Akteurs als `AKTEUR_AUTONOM` (Felix
                gab im Pult frei und bestaetigte dabei das Ziel), oder ein `versand.ziel_gesetzt`
                eines Akteurs ausser `aufnahme` und `hermes` (Pult, Betreiber-CLI)
    freigabe    Die Unterlagen der Fassung gab ein anderer Akteur als `AKTEUR_AUTONOM` frei
                (Mail-Link, Pult ohne Zielbestaetigung), und dieser Akteur hat zur Fassung kein
                `versand.ziel_bestaetigt` geschrieben (sonst steht dort `empfaenger`)

Welche Fassung des Satzes gilt (`autonomie_hinweis`):

    keine Hermes-Fassung (`autonomie.hermes_fassung`)           ->  "" (kein Hinweis)
    mindestens ein Beitrag                                       ->  `BEIGETRAGEN`
    kein Beitrag, Unterlagen von `AKTEUR_AUTONOM` freigegeben    ->  `VOLL`
    kein Beitrag, Unterlagen (noch) nicht oder nicht eindeutig
    freigegeben                                                  ->  "" (kein Hinweis)

Der letzte Fall kennt keinen wahren Satz: Solange niemand die Unterlagen freigab, laesst sich
nicht sagen, wer es tut, und bei zwei verschiedenen Akteuren in den Ereignissen
(`freigaben.unterlagen_freigabe_akteur` liefert None) gilt die Freigabe nicht als autonom. Die
Mail-Bindung entsteht nach der Unterlagen-Freigabe; dann ist der Akteur bekannt.

Nur lesend, keine Uhr. Der Hinweis haengt nur an den Ereignissen der Bewerbung: Tut Felix nach der
Freigabe noch etwas, aendert sich der Text, der Fingerabdruck der Mail passt nicht mehr, und die
Mail geht nicht hinaus (`versand`: `bindung_veraltet`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from bewerbung.zentrale import autonomie
from bewerbung.zentrale.antworten import AKTEUR_HERMES
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload
from bewerbung.zentrale.freigaben import AKTEUR_AUTONOM, unterlagen_freigabe_akteur
from bewerbung.zentrale.pruefnotiz import ANTWORT
from bewerbung.zentrale.versandziel import EREIGNIS, EREIGNIS_BESTAETIGT

__all__ = [
    "BEIGETRAGEN",
    "BEITRAG_TEXT",
    "VOLL",
    "Beitrag",
    "autonomie_hinweis",
    "beitraege",
]

VOLL = (
    "Diese Bewerbung hat ein Agentensystem, das ich gebaut habe, "
    "ohne menschliches Zutun gefunden, bewertet, geschrieben, geprüft und versendet."
)
BEIGETRAGEN = "Erstellt und versendet von meinem Agentensystem; ich habe nur {beitrag}."

Beitrag = Literal["angaben", "hinweise", "empfaenger", "freigabe"]
BEITRAG_TEXT: dict[Beitrag, str] = {
    "angaben": "Angaben ergänzt",
    "hinweise": "Hinweise zum Text gegeben",
    "empfaenger": "den Empfänger bestätigt",
    "freigabe": "den Versand freigegeben",
}

# Akteure, deren `versand.ziel_gesetzt` nicht Felix' Beitrag ist: die Aufnahme (Adresse aus der
# Anzeige, `aufnahme._versandziel_aus_anzeige`) und Hermes (`agent_werkzeuge`).
AKTEUR_AUFNAHME = "aufnahme"
_ZIEL_OHNE_BEITRAG = frozenset({AKTEUR_AUFNAHME, AKTEUR_HERMES})


def _fassung_der(nutzlast_json: str) -> int | None:
    """Die `fassung` einer Nutzlast, oder None, wenn sie nicht lesbar oder keine ganze Zahl ist."""
    try:
        fassung = _decode_payload(nutzlast_json).get("fassung")
    except (TypeError, ValueError):
        return None
    return fassung if type(fassung) is int else None


def _lage(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> tuple[tuple[Beitrag, ...], str | None]:
    """(Beitraege, Akteur der Unterlagenfreigabe der Fassung); siehe `beitraege`."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    # Erst hier: `pult_daten` ist schwer (Durchsicht, Zustellung) und soll die Bereitschaft auf
    # der Karte zeigen; wie `autonomie.bereitschaft` holt sich dieses Modul die Konstante beim Aufruf.
    from bewerbung.zentrale.pult_daten import FEEDBACK_ERFASST

    gefunden: set[Beitrag] = set()
    bestaetigt_von: set[str] = set()  # Akteure, die das Ziel dieser Fassung bestaetigten
    zeilen = repository.connection.execute(
        """
        SELECT event_type, actor, payload_json FROM events
        WHERE application_id = ? AND event_type IN (?, ?, ?, ?)
        """,
        (application_id, ANTWORT, FEEDBACK_ERFASST, EREIGNIS, EREIGNIS_BESTAETIGT),
    ).fetchall()
    for zeile in zeilen:
        art, akteur = zeile["event_type"], zeile["actor"]
        if art == ANTWORT:
            gefunden.add("angaben")
        elif art == FEEDBACK_ERFASST:
            gefunden.add("hinweise")
        elif art == EREIGNIS:
            if akteur not in _ZIEL_OHNE_BEITRAG:
                gefunden.add("empfaenger")
        elif art == EREIGNIS_BESTAETIGT and akteur != AKTEUR_AUTONOM:
            # Auch mit unlesbarer Nutzlast: Ein Ereignis von Felix zaehlt im Zweifel mit.
            gefunden.add("empfaenger")
            if _fassung_der(zeile["payload_json"]) == artifact_version:
                bestaetigt_von.add(akteur)
    freigeber = unterlagen_freigabe_akteur(
        repository, application_id, bewerbung.run_id, artifact_version
    )
    if freigeber is not None and freigeber != AKTEUR_AUTONOM and freigeber not in bestaetigt_von:
        gefunden.add("freigabe")
    return tuple(beitrag for beitrag in BEITRAG_TEXT if beitrag in gefunden), freigeber


def beitraege(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> tuple[Beitrag, ...]:
    """Was Felix zu dieser Bewerbung beigetragen hat, in der Reihenfolge von `BEITRAG_TEXT`
    (siehe Modulkopf). `artifact_version` ist die Fassung, deren Mail gebaut wird: Auf sie bezieht
    sich nur die Freigabe; Antworten, Feedback und Ziel zaehlen fuer die ganze Bewerbung. Nur
    lesend. Unbekannte Bewerbung: KeyError."""
    return _lage(repository, application_id, artifact_version)[0]


def _aufzaehlung(teile: Sequence[str]) -> str:
    """"a", "a und b", "a, b und c", ..."""
    if len(teile) <= 2:
        return " und ".join(teile)
    return ", ".join(teile[:-1]) + " und " + teile[-1]


def autonomie_hinweis(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> str:
    """Der Hinweis fuer die Mail dieser Fassung (siehe Modulkopf); "", wenn es keinen wahren gibt.
    Nur lesend. Unbekannte Bewerbung: KeyError."""
    if repository.get_application(application_id) is None:
        raise KeyError(application_id)
    if not autonomie.hermes_fassung(repository, application_id, artifact_version):
        return ""
    teile, freigeber = _lage(repository, application_id, artifact_version)
    if teile:
        texte = [BEITRAG_TEXT[beitrag] for beitrag in teile]
        return BEIGETRAGEN.format(beitrag=_aufzaehlung(texte))
    return VOLL if freigeber == AKTEUR_AUTONOM else ""
