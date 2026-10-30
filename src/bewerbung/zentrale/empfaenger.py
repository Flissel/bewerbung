"""Die Empfaenger-Regel des autonomen Versands (A2).

Ob eine Bewerbung ohne Felix' Blick an ihre Adresse gehen darf, entscheidet allein diese
Regel (`empfaenger_pruefen`); sie gibt kein Ja ohne Grund. Geprueft wird das aktuelle
Versandziel (`versandziel.versandziel_lesen`), genau in dieser Reihenfolge:

1. Der Kanal ist nicht E-Mail: `kein_email_weg`.
2. Das Ziel hat keine Adresse: `keine_adresse`.
3. Die Adresse steht nicht als ganze Adresse in der Anzeige: `nicht_in_anzeige`. Felix kann das
   Ziel im Pult auf irgendeine Adresse stellen; eine Anzeige ist Fremdtext, und nur eine
   Adresse, die dort steht, hat die Firma selbst veroeffentlicht.
4. Die Domain gehoert einem Freemail-Anbieter (`versandziel.FREEMAIL_DOMAINS`): `freemail`.
5. Die Domain ist keine belegte Domain der Firma (`antworten.belegte_domains`: ein
   Impressum, das den Firmennamen als ganze Wortfolge nennt) und keine Subdomain davon:
   `domain_unbelegt`. "karriere.acme.de" ist eine Subdomain von "acme.de", "evilacme.de" und
   "acme-karriere.de" nicht.
6. Sonst `ok`.

Die Regel liest nur und darf in einer laufenden Transaktion aufgerufen werden. Eine
unbekannte Bewerbung ist ein `KeyError`.

Importe: Den Anzeigentext liest das Modul selbst (dieselbe Quelle wie
`agent_werkzeuge._anzeige`, `jobs.description`), statt `agent_werkzeuge` zu laden: Das zoege
das Profil, die Werkstatt und den PDF-Bau in jeden Aufrufer der Regel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from bewerbung.zentrale.antworten import belegte_domains
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.versandziel import FREEMAIL_DOMAINS, steht_in_anzeige, versandziel_lesen

EmpfaengerGrund = Literal[
    "ok", "kein_email_weg", "keine_adresse", "nicht_in_anzeige", "freemail", "domain_unbelegt"
]


@dataclass(frozen=True)
class Empfaengerurteil:
    """Das Urteil der Empfaenger-Regel. `an` ist die aktuelle Adresse des Versandziels in
    Kleinschreibung, None ohne Adresse."""

    grund: EmpfaengerGrund
    an: str | None

    @property
    def ok(self) -> bool:
        return self.grund == "ok"


def _anzeige(repository: ZentraleRepository, application_id: str) -> str:
    """Der Anzeigentext der Bewerbung (`jobs.description`); leer, wenn es keinen gibt."""
    zeile = repository.connection.execute(
        "SELECT j.description FROM applications AS a LEFT JOIN jobs AS j ON j.job_id = a.job_id "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    return (zeile[0] or "") if zeile is not None else ""


def empfaenger_pruefen(repository: ZentraleRepository, application_id: str) -> Empfaengerurteil:
    """Das Urteil zum aktuellen Versandziel der Bewerbung (siehe Modulkopf). Nur lesend.
    Unbekannte Bewerbung: KeyError."""
    ziel = versandziel_lesen(repository, application_id)
    an = ziel.an.lower() if ziel.an else None
    if ziel.kanal != "email":
        return Empfaengerurteil("kein_email_weg", an)
    if an is None:
        return Empfaengerurteil("keine_adresse", None)
    if not steht_in_anzeige(an, _anzeige(repository, application_id)):
        return Empfaengerurteil("nicht_in_anzeige", an)
    domain = an.rpartition("@")[2]
    if domain in FREEMAIL_DOMAINS:
        return Empfaengerurteil("freemail", an)
    belegt = belegte_domains(repository, application_id)
    if not any(domain == d or domain.endswith("." + d) for d in belegt):
        return Empfaengerurteil("domain_unbelegt", an)
    return Empfaengerurteil("ok", an)
