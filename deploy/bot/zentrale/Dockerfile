# Image der Bewerbungszentrale (Meilenstein 3): Web-UI und Tick-Schleife.
#
# Gebaut aus dem Repo-Wurzelverzeichnis (deploy/bot/docker-compose.yml,
# context: ../..). Dockerfile.dockerignore daneben (BuildKit liest
# <Dockerfile>.dockerignore vor einer .dockerignore im Kontext) laesst nur
# pyproject.toml, uv.lock, src/ und deploy/bot/zentrale/ hinein. Keine
# Lebenslauf-Vorlage, kein profil/ im Image: beides wird zur Laufzeit nur
# lesend eingehaengt.
#
# Laeuft mit read_only-Wurzel; beschreibbar sind nur /daten (Volume), die
# Portal-Volumes unter /portal und /tmp (tmpfs). Darum HOME=/tmp: render.py legt Profil und HOME von LibreOffice je
# Aufruf in ein tempfile-Verzeichnis unter /tmp.
FROM python:3.11-slim-bookworm

ARG UID=1000
ARG GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH \
    HOME=/tmp

# LibreOffice ohne Oberflaeche: rendert das Anschreiben statt Word (Spec §5.3).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer-nogui fontconfig \
 && rm -rf /var/lib/apt/lists/*

# Schriften kommen vom Rechner des Nutzers (deploy/bot/schriften_holen.py),
# nicht aus dem Netz. Systemweit, nicht unter HOME: render.py setzt HOME je
# Aufruf um. Fehlen sie, bricht der Bau ab: ein Anschreiben in Ersatzschrift
# passt nicht zum Lebenslauf.
COPY deploy/bot/zentrale/fonts/ /usr/share/fonts/bewerbung/
RUN fc-cache -f \
 && fc-list : family | grep -q "Montserrat" \
 && fc-list : family | grep -q "Source Sans"

COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-dev --extra ui --extra agent --no-editable \
 && rm /usr/local/bin/uv

# Mountpunkte der Portal-Volumes (R47): Ein neues benanntes Volume uebernimmt beim ersten
# Einbinden den Eigentuemer des Mountpunkts. Fehlte er, waere es root-eigen, und weder die
# Zentrale (Auftraege) noch der Worker im Portal-Image (Meldungen, gleiche UID) koennte schreiben.
RUN groupadd --gid "${GID}" bot \
 && useradd --uid "${UID}" --gid "${GID}" --no-create-home --home-dir /tmp bot \
 && mkdir -p /daten/applications /portal/auftraege /portal/meldungen \
 && chown -R "${UID}:${GID}" /daten /portal/auftraege /portal/meldungen

USER ${UID}:${GID}
EXPOSE 8765
