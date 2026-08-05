# Playwright-Abbild bringt Browser und Systemabhaengigkeiten schon mit.
FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

RUN apt-get update \
 && apt-get install -y --no-install-recommends x11vnc xvfb novnc websockify \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Kein README.md im Repo-Wurzelverzeichnis (pyproject.toml verweist auch
# nicht per readme-Feld darauf) - nur kopieren, was wirklich da ist.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir ".[portal]"

COPY container/entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh

# Zustand: Browserprofil mit den vom Nutzer hergestellten Sitzungen,
# eingehende Auftragspakete, Belege und laeufe.jsonl.
ENV BEWERBUNG_STATE=/state
VOLUME /state

# X11-Anzeige fuer x11vnc und einen Browser (von Hand oder spaeter
# automatisiert gestartet) - eine Stelle fuer die Zahl; entrypoint.sh liest
# sie von hier statt sie zu duplizieren.
ENV DISPLAY=:99

# noVNC nur containerintern; die Veroeffentlichung regelt compose.yml.
EXPOSE 6080

# Stand heute: entrypoint.sh stellt nur die X11/VNC/noVNC-Infrastruktur
# bereit, damit sich der Nutzer von Hand anmelden kann (README.md,
# Abschnitt "Stand dieses Containers"). Es startet keine Ereignisschleife,
# die Laeufe selbststaendig annimmt - bewerbung.portal.dienst bekommt in
# Task 9 zunaechst nur eine einmalige Rueckimportfunktion, keine Schleife.
CMD ["./entrypoint.sh"]
