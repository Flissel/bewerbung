"""Bausteine fuer die Tests des Versanddienstes (H4 Task 3).

Die SMTP-Attrappe steht fuer Gmail, `laufender_dienst` startet den echten
Dienst kurz auf 127.0.0.1 (Port vom System), damit der Client ueber echtes HTTP
sprechen kann. Alle Adressen und Zugangsdaten sind erfunden.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from email.message import EmailMessage
from types import SimpleNamespace

from bewerbung.versanddienst.dienst import Einstellungen, create_app

BENUTZER = "versand@example.org"
PASSWORT = "abcdwxyzabcdwxyz"
SCHLUESSEL = "dienst-schluessel-nur-fuer-tests"
PROBE_AN = "probe@example.org"


class Verbindung:
    def __init__(self, smtp: SmtpAttrappe) -> None:
        self._smtp = smtp
        # Wie bei smtplib.SMTP: der Socket, dessen Zeitlimit der Dienst vor QUIT kuerzt.
        self.sock = SimpleNamespace(settimeout=self._zeitlimit)

    def _zeitlimit(self, sekunden: float) -> None:
        self._smtp.ablauf.append(f"settimeout:{sekunden:g}")

    def login(self, benutzer: str, passwort: str) -> object:
        self._smtp.ablauf.append("login")
        self._smtp.anmeldungen.append((benutzer, passwort))
        if self._smtp.fehler_login is not None:
            raise self._smtp.fehler_login
        return (235, b"ok")

    def send_message(
        self,
        nachricht: EmailMessage,
        from_addr: str | None = None,
        to_addrs: list[str] | None = None,
    ) -> object:
        # Auch ein gescheiterter Versuch zaehlt: "nie ein zweiter Versuch".
        self._smtp.ablauf.append("send_message")
        self._smtp.nachrichten.append(nachricht)
        self._smtp.umschlaege.append((from_addr, list(to_addrs or [])))
        if self._smtp.verzoegerung:
            time.sleep(self._smtp.verzoegerung)
        if self._smtp.fehler_senden is not None:
            raise self._smtp.fehler_senden
        return {}

    def quit(self) -> object:
        self._smtp.ablauf.append("quit")
        self._smtp.beendet += 1
        if self._smtp.beim_quit is not None:
            self._smtp.beim_quit()
        if self._smtp.fehler_quit is not None:
            raise self._smtp.fehler_quit
        return (221, b"bye")


class SmtpAttrappe:
    """Die Fabrik, die der Dienst statt SMTP_SSL aufruft; merkt sich alles."""

    def __init__(self) -> None:
        self.verbindungen = 0
        self.beendet = 0
        self.anmeldungen: list[tuple[str, str]] = []
        self.nachrichten: list[EmailMessage] = []
        self.umschlaege: list[tuple[str | None, list[str]]] = []
        self.fehler_verbinden: BaseException | None = None
        self.fehler_login: BaseException | None = None
        self.fehler_senden: BaseException | None = None
        self.fehler_quit: BaseException | None = None
        self.verzoegerung = 0.0
        self.beim_quit: Callable[[], None] | None = None
        self.ablauf: list[str] = []  # die Aufrufe einer Verbindung in ihrer Reihenfolge

    def __call__(self) -> Verbindung:
        self.verbindungen += 1
        if self.fehler_verbinden is not None:
            raise self.fehler_verbinden
        return Verbindung(self)

    @property
    def anzahl(self) -> int:
        return len(self.nachrichten)

    @property
    def empfaenger(self) -> list[str]:
        return self.umschlaege[-1][1]

    @property
    def betreff(self) -> str:
        return str(self.nachrichten[-1]["Subject"])


@contextmanager
def laufender_dienst(einstellungen: Einstellungen, smtp: SmtpAttrappe) -> Iterator[str]:
    """Der echte Dienst (uvicorn) in einem Faden; liefert die Basis-URL."""
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            create_app(einstellungen, smtp_factory=smtp),
            host="127.0.0.1",
            port=0,
            log_level="warning",
            access_log=False,
        )
    )
    faden = threading.Thread(target=server.run, daemon=True)
    faden.start()
    frist = time.monotonic() + 15
    while not server.started:
        if not faden.is_alive() or time.monotonic() > frist:
            raise RuntimeError("Versanddienst im Test nicht gestartet")
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        faden.join(15)
