"""Benachrichtiger der Zentrale: E-Mails an genau eine Adresse — die eigene.

Bis VibeMind angebunden ist, ist die Freigabe-Nachricht eine E-Mail an den
Nutzer selbst (Spec §5.3). Gebaut nach dem Muster von
sales-claw/sales-mcp/mail_dispatch.py, kopiert statt mitbenutzt:
  - nur TLS: Port 465 mit implizitem TLS (smtplib.SMTP_SSL) und geprueftem
    Zertifikat (ssl.create_default_context()); unverschluesselt geht nichts;
  - das Passwort steht nie in argv, Logs oder Fehlertexten. Antworten des
    Servers koennen die Anmeldung spiegeln; _ohne_geheimnis filtert Klartext
    und beide Base64-Formen (AUTH LOGIN, AUTH PLAIN);
  - der Betreff wird einzeilig (sonst Kopfzeilen-Injektion, z.B. "Bcc:"),
    der Rumpf quoted-printable (ohne 8BITMIME kaemen Umlaute verstuemmelt an).

Empfaengersperre: Die einzige Empfaengeradresse ist kontakt.email aus
profil/master.yaml. Der Konstruktor liest sie selbst; es gibt keinen
Parameter fuer eine andere Adresse. Vor jedem Verbindungsaufbau wird die
fertige Nachricht geprueft (To genau die eigene Adresse, kein Cc, Bcc oder
Resent-*), und der SMTP-Umschlag nennt ausdruecklich nur diese Adresse.

Eigenes Gmail-App-Passwort nur fuer Benachrichtigungen — getrennt vom
spaeteren Versand-Passwort in bewerbung-dispatch und einzeln widerrufbar.
"""

from __future__ import annotations

import base64
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from bewerbung import profil

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT_S = 30.0
BETREFF_MAXLAENGE = 200
_ADRESSE = re.compile(r"[^@\s<>,;\"'()]+@[^@\s<>,;\"'()]+\.[^@\s<>,;\"'()]+")
_FREMDE_EMPFAENGER = ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc")


class BenachrichtigungsFehler(RuntimeError):
    """Die Benachrichtigung ging nicht raus; der Text ist frei von Geheimnissen."""


class EmpfaengerGesperrt(BenachrichtigungsFehler):
    """Eine Nachricht haette jemand anderen als den Nutzer erreicht."""


@dataclass(frozen=True)
class Anhang:
    dateiname: str
    inhalt: bytes = field(repr=False)


def _einzeilig(text: object) -> str:
    return " ".join(str(text).split())


def _adresse(wert: object, feld: str) -> str:
    adresse = wert.strip() if isinstance(wert, str) else ""
    if _ADRESSE.fullmatch(adresse) is None:
        raise ValueError(f"{feld} ist keine einzelne E-Mail-Adresse")
    return adresse


def _maskiert(adresse: str) -> str:
    lokal, _, domain = adresse.partition("@")
    return f"{lokal[:2]}…@{domain}" if domain else "…"


def _antwort(roh: object) -> str:
    return roh.decode("utf-8", "replace") if isinstance(roh, bytes) else str(roh)


class Benachrichtiger:
    def __init__(self, profil_pfad: Path, *, benutzer: str, passwort: str) -> None:
        try:
            eigene = profil.load(Path(profil_pfad))["kontakt"]["email"]
        except (OSError, KeyError, TypeError, AttributeError, profil.ProfileError):
            # AttributeError: profil.validate ruft .get auf Abschnitten auf, die in
            # einem YAML-gueltigen, aber schief gebauten Profil Listen oder Texte sind.
            raise ValueError(
                "Profil fuer den Benachrichtiger nicht lesbar (kontakt.email)"
            ) from None
        self._empfaenger = _adresse(eigene, "kontakt.email")
        self._benutzer = _adresse(benutzer, "BENACHRICHTIGUNG_SMTP_USER")
        # smtplib baut "\0Benutzer\0Passwort" und kodiert es als ASCII. Scheitert das
        # (Zero-Width-Space, BOM, Umlaut im Benutzer), steht der ganze String samt
        # Passwort in repr und args des UnicodeEncodeError.
        if not self._benutzer.isascii():
            raise ValueError(
                "BENACHRICHTIGUNG_SMTP_USER enthaelt Zeichen ausserhalb von ASCII — "
                "bitte die Gmail-Adresse neu und ohne Sonderzeichen eintragen"
            )
        if not isinstance(passwort, str) or not passwort.strip():
            raise ValueError("BENACHRICHTIGUNG_SMTP_PASSWORT fehlt")
        # Google zeigt App-Passwoerter in Vierergruppen mit Leerzeichen an;
        # beim Einfuegen bleiben die oft stehen.
        self._passwort = "".join(passwort.split())
        # smtplib kodiert die Anmeldung als ASCII; ein verirrtes Zeichen (etwa ein
        # Zero-Width-Space aus der Zwischenablage) wuerde dort als UnicodeEncodeError
        # mit dem Zeichen im Text und ausserhalb von BenachrichtigungsFehler auftauchen.
        if not self._passwort.isascii():
            raise ValueError(
                "BENACHRICHTIGUNG_SMTP_PASSWORT enthaelt Zeichen ausserhalb von ASCII — "
                "bitte das App-Passwort neu und ohne Sonderzeichen eintragen"
            )

    @property
    def empfaenger(self) -> str:
        return self._empfaenger

    def __repr__(self) -> str:
        return f"Benachrichtiger(empfaenger={_maskiert(self._empfaenger)})"

    def nachricht_bauen(
        self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()
    ) -> EmailMessage:
        nachricht = EmailMessage()
        nachricht["From"] = self._benutzer
        nachricht["To"] = self._empfaenger
        nachricht["Subject"] = _einzeilig(betreff)[:BETREFF_MAXLAENGE] or "Bewerbungszentrale"
        nachricht.set_content(text, subtype="plain", charset="utf-8", cte="quoted-printable")
        for anhang in anhaenge:
            nachricht.add_attachment(
                anhang.inhalt,
                maintype="application",
                subtype="pdf",
                filename=_einzeilig(anhang.dateiname),
            )
        return nachricht

    def senden(self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()) -> None:
        nachricht = self.nachricht_bauen(betreff, text, anhaenge)
        self._pruefe_empfaenger(nachricht)
        verbindung: smtplib.SMTP_SSL | None = None
        try:
            verbindung = smtplib.SMTP_SSL(
                SMTP_HOST,
                SMTP_PORT,
                timeout=SMTP_TIMEOUT_S,
                context=ssl.create_default_context(),
            )
            verbindung.login(self._benutzer, self._passwort)
            verbindung.send_message(
                nachricht, from_addr=self._benutzer, to_addrs=[self._empfaenger]
            )
        except smtplib.SMTPAuthenticationError as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"SMTP-Anmeldung abgelehnt ({fehler.smtp_code}) — "
                    f"BENACHRICHTIGUNG_SMTP_USER/-PASSWORT pruefen (Gmail verlangt ein "
                    f"App-Passwort). Antwort: {_antwort(fehler.smtp_error)}"
                )
            ) from None
        except smtplib.SMTPResponseException as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"Mailserver antwortet mit {fehler.smtp_code}: {_antwort(fehler.smtp_error)}"
                )
            ) from None
        except TimeoutError:
            raise BenachrichtigungsFehler(
                f"Mailserver antwortet nicht innerhalb von {SMTP_TIMEOUT_S:g} s"
            ) from None
        except ssl.SSLError as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(f"TLS-Fehler zum Mailserver: {fehler}")
            ) from None
        except UnicodeError:
            # Tiefenverteidigung zu den ASCII-Pruefungen im Konstruktor: Das Objekt des
            # UnicodeEncodeError aus smtplib enthaelt "\0Benutzer\0Passwort" — weder
            # Text noch Ausloeser duerfen nach aussen.
            raise BenachrichtigungsFehler("Anmeldedaten nicht ASCII-kodierbar") from None
        except (OSError, smtplib.SMTPException) as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"Mailserver nicht erreichbar ({type(fehler).__name__}): {fehler}"
                )
            ) from None
        finally:
            if verbindung is not None:
                try:
                    verbindung.quit()
                except Exception:  # noqa: BLE001 - das Abmelden ist Beiwerk
                    pass

    def _pruefe_empfaenger(self, nachricht: EmailMessage) -> None:
        an = [str(wert).strip() for wert in nachricht.get_all("To") or []]
        if an != [self._empfaenger] or any(
            nachricht.get_all(kopf) for kopf in _FREMDE_EMPFAENGER
        ):
            raise EmpfaengerGesperrt(
                "Benachrichtigungen gehen nur an die eigene Adresse aus profil/master.yaml"
            )

    def _ohne_geheimnis(self, text: str) -> str:
        sauber = _einzeilig(text)
        formen = (
            self._passwort,
            base64.b64encode(self._passwort.encode("utf-8")).decode("ascii"),
            base64.b64encode(f"\0{self._benutzer}\0{self._passwort}".encode("utf-8")).decode(
                "ascii"
            ),
        )
        for form in formen:
            if form:
                sauber = sauber.replace(form, "***")
        return sauber
