"""HTTP-Basic fuer das Fenster: websockify-Plugin, das Geheimnis aus der Umgebung.

Vorher bekam websockify `--auth-source "portal:<geheimnis>"`; das stand in /proc/<pid>/cmdline,
lesbar fuer jeden Prozess im Container und per `ps` auf dem Host (Abnahme 13.11.2026). Jetzt
nennt `--auth-source` nur den NAMEN einer Umgebungsvariable, die allein websockify bekommt
(container/entrypoint.sh). websockify baut das Plugin beim Start mit `--auth-source` als einzigem
Argument; fehlt das Geheimnis, wirft der Konstruktor, websockify endet und mit ihm der Container.
"""

from __future__ import annotations

import os
import re
from typing import Any

NUTZER = "portal"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class BasicAusUmgebung:
    """Wie `websockify.auth_plugins.BasicHTTPAuth` mit `portal:<geheimnis>`, das Geheimnis aus der
    Umgebungsvariable, deren Name in `--auth-source` steht."""

    def __init__(self, src: str | None = None) -> None:
        from websockify.auth_plugins import BasicHTTPAuth  # nur im Container installiert

        name = src or ""
        if not _NAME.fullmatch(name):
            # Auch der Rueckfall auf die alte Form (`portal:<geheimnis>`): nie den Wert nennen.
            raise ValueError("--auth-source muss der Name einer Umgebungsvariable sein")
        geheimnis = os.environ.get(name, "")
        if not geheimnis:
            raise ValueError(f"Fenster-Geheimnis fehlt: {name} ist leer oder nicht gesetzt")
        self._basic = BasicHTTPAuth(f"{NUTZER}:{geheimnis}")

    def authenticate(self, headers: Any, target_host: Any, target_port: Any) -> None:
        self._basic.authenticate(headers=headers, target_host=target_host, target_port=target_port)
