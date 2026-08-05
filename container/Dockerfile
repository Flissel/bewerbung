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

# Zustand: Browserprofil mit den vom Nutzer hergestellten Sitzungen,
# eingehende Auftragspakete, Belege und laeufe.jsonl.
ENV BEWERBUNG_STATE=/state
VOLUME /state

# noVNC nur containerintern; die Veroeffentlichung regelt compose.yml.
EXPOSE 6080

CMD ["python", "-m", "bewerbung.portal.dienst"]
