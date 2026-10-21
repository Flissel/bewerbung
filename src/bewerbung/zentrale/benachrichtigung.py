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

Empfaengersperre: Freigabe-Nachrichten (`senden`) gehen nur an kontakt.email
aus profil/master.yaml. Der Konstruktor liest sie selbst; es gibt keinen
Parameter fuer eine andere Adresse. Vor jedem Verbindungsaufbau wird die
fertige Nachricht geprueft (To genau die eigene Adresse, kein Cc, Bcc oder
Resent-*), und der SMTP-Umschlag nennt ausdruecklich nur diese Adresse.

Durchsicht (Task 24): Ein zweiter, getrennter Weg (`durchsicht_senden`) geht
an genau eine fest konfigurierte Pruefadresse (BENACHRICHTIGUNG_DURCHSICHT_AN,
geprueft wie kontakt.email, dazu nur druckbares ASCII). Er traegt nur das
Durchsicht-Paket ohne Freigabe-Links; dieselbe Pruefung vor dem
Verbindungsaufbau, dieselbe Geheimnisfilterung. Ohne konfigurierte Adresse
sperrt er, bevor eine Verbindung entsteht. Keine Meldung nennt die Adresse.
Tiefenverteidigung: `_zustellen` verbindet sich nur fuer eine der beiden
Adressen und prueft die Kopfzeilen dafuer erneut; `durchsicht_senden`
verweigert jede Nachricht, deren Betreff, Text oder Textdatei im ZIP die Form
eines Freigabe-Links hat — "/freigabe/", ein Pfad und ein Token-Parameter
"?t=" bzw. "&t=" (InhaltGesperrt). Ein solcher Link dort waere ein Fehler im
Aufrufer. Ein blosser Pfad "/freigabe/..." ohne Token-Parameter (etwa in einer
Anzeigen-URL von Dritten) sperrt nicht.

Eigenes Gmail-App-Passwort nur fuer Benachrichtigungen — getrennt vom
spaeteren Versand-Passwort in bewerbung-dispatch und einzeln widerrufbar.
"""

from __future__ import annotations

import base64
import io
import re
import smtplib
import ssl
import zipfile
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
DURCHSICHT_VARIABLE = "BENACHRICHTIGUNG_DURCHSICHT_AN"
# Anhaenge sind entweder das Anschreiben (PDF) oder das Durchsicht-Paket (ZIP).
_UNTERTYPEN = frozenset({"pdf", "zip"})
# Stolperdraht: die Form der echten Freigabe-Links. zustellung.nachricht baut
# `{basis}/freigabe/{approval_id}?t={token}`, freigabe.html
# `/freigabe/{id}/anschreiben.pdf?t={token}`. Gesperrt ist "/freigabe/", dann
# ein Pfad ohne Leerraum und ohne "#", dann direkt ein "?t=" oder "&t=" (auch
# nach weiteren Parametern: `?x=1&t=`). Ein Pfad "/freigabe/..." allein genuegt
# nicht: Stellenanzeigen Dritter duerfen ihn enthalten. Der Pfad ist auf 300
# Zeichen begrenzt (echte Links: rund 60), damit fremder Anzeigentext ohne
# Leerraum die Suche nicht quadratisch macht.
_FREIGABE_LINK = re.compile(r"/freigabe/[^\s#]{0,300}?[?&]t=")
# Fuer eingehende Mails (eingang.py, Final-Review M7): der ganze Link samt
# Token wird ersetzt. Er reicht vom Stolperdraht aus bis zum naechsten Leerraum
# oder Begrenzer davor und danach.
FREIGABE_LINK_ERSATZ = "[Freigabe-Link entfernt]"
_LINK_BEGRENZER = frozenset("<>\"'")


def _link_grenze(zeichen: str) -> bool:
    return zeichen.isspace() or zeichen in _LINK_BEGRENZER


def ohne_freigabe_links(text: str) -> str:
    """Ersetzt jeden Freigabe-Link (Form wie _FREIGABE_LINK, erweitert auf die
    ganze Adresse bis zum Leerraum bzw. bis "<", ">", Anfuehrungszeichen) durch
    FREIGABE_LINK_ERSATZ. Ein Pfad "/freigabe/..." ohne Token-Parameter bleibt.
    Linear: jedes Zeichen wird hoechstens einmal rueckwaerts und einmal
    vorwaerts angesehen."""
    teile: list[str] = []
    gelesen = 0
    for treffer in _FREIGABE_LINK.finditer(text):
        if treffer.start() < gelesen:
            continue  # liegt im schon ersetzten Link
        anfang = treffer.start()
        while anfang > gelesen and not _link_grenze(text[anfang - 1]):
            anfang -= 1
        ende = treffer.end()
        while ende < len(text) and not _link_grenze(text[ende]):
            ende += 1
        teile += [text[gelesen:anfang], FREIGABE_LINK_ERSATZ]
        gelesen = ende
    teile.append(text[gelesen:])
    return "".join(teile)


class BenachrichtigungsFehler(RuntimeError):
    """Die Benachrichtigung ging nicht raus; der Text ist frei von Geheimnissen."""


class EmpfaengerGesperrt(BenachrichtigungsFehler):
    """Eine Nachricht haette jemand anderen als den Nutzer (Freigabe) bzw. die
    Pruefadresse (Durchsicht) erreicht."""


class InhaltGesperrt(BenachrichtigungsFehler):
    """Eine Durchsicht-Nachricht truege einen Freigabe-Link (oder ihr ZIP
    liesse sich nicht pruefen). Fuer diese Fassung endgueltig: durchsicht.py
    haelt sie als Code INHALT_GESPERRT fest."""


@dataclass(frozen=True)
class Anhang:
    dateiname: str
    inhalt: bytes = field(repr=False)
    untertyp: str = "pdf"

    def __post_init__(self) -> None:
        if self.untertyp not in _UNTERTYPEN:
            raise ValueError("Anhang: nur pdf oder zip")


def _einzeilig(text: object) -> str:
    return " ".join(str(text).split())


def betreff_mit_fassung(kopf: str, fassung: int, *, maxlaenge: int = BETREFF_MAXLAENGE) -> str:
    """`{kopf} (Fassung {fassung})`, hoechstens `maxlaenge` Zeichen lang.

    `_bauen` schneidet jeden zu langen Betreff von hinten ab; bei einer langen
    Rolle ginge dabei "(Fassung N)" verloren — und die Fassung sagt, welche
    Unterlagen gemeint sind. Darum kuerzt diese Funktion den Kopf, hinten auf
    "…", und laesst die Fassung stehen. Die Fassung geht der Laengengrenze
    vor: ist schon "(Fassung N)" allein laenger als `maxlaenge`, bleibt nur sie.
    """
    anhang = f" (Fassung {fassung})"
    betreff = f"{kopf}{anhang}"
    if len(betreff) <= maxlaenge:
        return betreff
    platz = maxlaenge - len(anhang) - 1  # ein Zeichen fuer die Ellipse
    if platz < 0:
        return anhang.lstrip()
    return f"{kopf[:platz].rstrip()}…{anhang}"


def _adresse(wert: object, feld: str) -> str:
    adresse = wert.strip() if isinstance(wert, str) else ""
    if _ADRESSE.fullmatch(adresse) is None:
        raise ValueError(f"{feld} ist keine einzelne E-Mail-Adresse")
    return adresse


def durchsicht_adresse(wert: object) -> str | None:
    """BENACHRICHTIGUNG_DURCHSICHT_AN: leer oder fehlend heisst Durchsicht aus
    (None). Sonst genau eine Adresse wie kontakt.email (kein Komma, kein
    Zeilenumbruch, kein Anzeigename), dazu nur druckbares ASCII. Die Meldung
    nennt nur den Variablennamen, nie den Wert."""
    if wert is None or (isinstance(wert, str) and not wert.strip()):
        return None
    adresse = _adresse(wert, DURCHSICHT_VARIABLE)
    if not (adresse.isascii() and adresse.isprintable()):
        raise ValueError(
            f"{DURCHSICHT_VARIABLE} enthaelt Zeichen ausserhalb von druckbarem ASCII"
        )
    return adresse


def _ohne_freigabe_link(betreff: str, text: str, anhaenge: tuple[Anhang, ...]) -> None:
    """Stolperdraht fuer die Durchsicht: Betreff, Text und jede Textdatei in
    einem ZIP-Anhang (auch die Stellenanzeige) duerfen nichts in der Form eines
    Freigabe-Links enthalten (_FREIGABE_LINK). Ein ZIP, das sich nicht lesen
    laesst, ist nicht pruefbar und wird ebenfalls verweigert. Die Meldung nennt
    nie den gefundenen Text."""
    meldung = "Durchsicht-Nachricht traegt einen Freigabe-Link"
    if _FREIGABE_LINK.search(str(betreff)) or _FREIGABE_LINK.search(str(text)):
        raise InhaltGesperrt(meldung)
    for anhang in anhaenge:
        if anhang.untertyp != "zip":
            continue
        try:
            with zipfile.ZipFile(io.BytesIO(anhang.inhalt)) as archiv:
                texte = [
                    archiv.read(eintrag)
                    for eintrag in archiv.namelist()
                    if eintrag.lower().endswith(".txt")
                ]
        except Exception:  # noqa: BLE001 - nicht pruefbar heisst gesperrt
            raise InhaltGesperrt("Durchsicht-Anhang ist kein lesbares ZIP") from None
        if any(_FREIGABE_LINK.search(inhalt.decode("utf-8", "replace")) for inhalt in texte):
            raise InhaltGesperrt(meldung)


def _maskiert(adresse: str) -> str:
    lokal, _, domain = adresse.partition("@")
    return f"{lokal[:2]}…@{domain}" if domain else "…"


def _antwort(roh: object) -> str:
    return roh.decode("utf-8", "replace") if isinstance(roh, bytes) else str(roh)


class Benachrichtiger:
    def __init__(
        self,
        profil_pfad: Path,
        *,
        benutzer: str,
        passwort: str,
        durchsicht_an: str | None = None,
    ) -> None:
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
        # Die zweite, feste Adresse nur fuer Durchsicht-Nachrichten; None = aus.
        self._durchsicht = durchsicht_adresse(durchsicht_an)

    @property
    def empfaenger(self) -> str:
        return self._empfaenger

    @property
    def durchsicht_eingerichtet(self) -> bool:
        return self._durchsicht is not None

    def __repr__(self) -> str:
        # Die Pruefadresse erscheint auch maskiert nicht: sie steht nur in bot.env.
        durchsicht = ", durchsicht=eingerichtet" if self._durchsicht is not None else ""
        return f"Benachrichtiger(empfaenger={_maskiert(self._empfaenger)}{durchsicht})"

    def _bauen(
        self, an: str, betreff: str, text: str, anhaenge: tuple[Anhang, ...]
    ) -> EmailMessage:
        nachricht = EmailMessage()
        nachricht["From"] = self._benutzer
        nachricht["To"] = an
        nachricht["Subject"] = _einzeilig(betreff)[:BETREFF_MAXLAENGE] or "Bewerbungszentrale"
        nachricht.set_content(text, subtype="plain", charset="utf-8", cte="quoted-printable")
        for anhang in anhaenge:
            nachricht.add_attachment(
                anhang.inhalt,
                maintype="application",
                subtype=anhang.untertyp,
                filename=_einzeilig(anhang.dateiname),
            )
        return nachricht

    def nachricht_bauen(
        self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()
    ) -> EmailMessage:
        return self._bauen(self._empfaenger, betreff, text, anhaenge)

    def durchsicht_bauen(
        self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()
    ) -> EmailMessage:
        return self._bauen(self._durchsicht_adresse(), betreff, text, anhaenge)

    def senden(self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()) -> None:
        """Freigabe-Nachricht: nur an kontakt.email."""
        nachricht = self.nachricht_bauen(betreff, text, anhaenge)
        self._pruefe_empfaenger(
            nachricht,
            self._empfaenger,
            "Benachrichtigungen gehen nur an die eigene Adresse aus profil/master.yaml",
        )
        self._zustellen(nachricht, self._empfaenger)

    def durchsicht_senden(
        self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()
    ) -> None:
        """Durchsicht-Nachricht: nur an BENACHRICHTIGUNG_DURCHSICHT_AN, getrennt
        von `senden`. Ohne eingerichtete Adresse gesperrt, vor jeder Verbindung."""
        an = self._durchsicht_adresse()
        _ohne_freigabe_link(betreff, text, anhaenge)
        nachricht = self.durchsicht_bauen(betreff, text, anhaenge)
        self._pruefe_empfaenger(
            nachricht,
            an,
            f"Durchsicht-Nachrichten gehen nur an die Adresse aus {DURCHSICHT_VARIABLE}",
        )
        self._zustellen(nachricht, an)

    def _durchsicht_adresse(self) -> str:
        if self._durchsicht is None:
            raise EmpfaengerGesperrt(
                f"Keine Durchsicht-Adresse eingerichtet ({DURCHSICHT_VARIABLE} ist leer)"
            )
        return self._durchsicht

    def _zustellen(self, nachricht: EmailMessage, an: str) -> None:
        """Verbindung, Anmeldung und Versand an genau `an`. Fehlertexte ohne
        Geheimnis und ohne Ausloeser (from None).

        Tiefenverteidigung zu den Pruefungen in senden/durchsicht_senden: `an`
        muss kontakt.email oder die eingerichtete Pruefadresse sein, und die
        Kopfzeilen werden fuer genau diese Adresse noch einmal geprueft — vor
        dem Verbindungsaufbau."""
        erlaubt = {self._empfaenger}
        if self._durchsicht is not None:
            erlaubt.add(self._durchsicht)
        if an not in erlaubt:
            raise EmpfaengerGesperrt(
                "Benachrichtigungen gehen nur an kontakt.email oder die Adresse aus "
                f"{DURCHSICHT_VARIABLE}"
            )
        self._pruefe_empfaenger(
            nachricht, an, "Kopfzeilen der Nachricht passen nicht zum Empfaenger"
        )
        verbindung: smtplib.SMTP_SSL | None = None
        try:
            verbindung = smtplib.SMTP_SSL(
                SMTP_HOST,
                SMTP_PORT,
                timeout=SMTP_TIMEOUT_S,
                context=ssl.create_default_context(),
            )
            verbindung.login(self._benutzer, self._passwort)
            verbindung.send_message(nachricht, from_addr=self._benutzer, to_addrs=[an])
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

    @staticmethod
    def _pruefe_empfaenger(nachricht: EmailMessage, erlaubt: str, meldung: str) -> None:
        an = [str(wert).strip() for wert in nachricht.get_all("To") or []]
        if an != [erlaubt] or any(nachricht.get_all(kopf) for kopf in _FREMDE_EMPFAENGER):
            raise EmpfaengerGesperrt(meldung)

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
