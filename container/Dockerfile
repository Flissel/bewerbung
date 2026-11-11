# Portal-Container: Xvfb + Chromium (Playwright) + x11vnc/websockify.
# Gebaut und gestartet wird er aus deploy/bot/docker-compose.yml (Profil `portal`).
FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      xvfb x11vnc x11-xkb-utils fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Kein README.md im Repo-Wurzelverzeichnis - nur kopieren, was wirklich da ist.
COPY pyproject.toml ./
COPY src ./src
# Browser an einen Ort, den auch der Nutzer `portal` lesen kann.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN pip install --no-cache-dir ".[portal]" websockify==0.12.0 \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

# UID/GID wie das Zentrale-Image (Compose: BOT_UID/BOT_GID, Vorgabe 1000): Beide teilen die
# Volumes der Auftraege und Meldungen (R47). Erst hier deklariert, damit eine andere UID den
# Browser oben nicht neu laedt.
ARG UID=1000
ARG GID=1000

COPY container/entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh \
 && groupadd --gid "${GID}" portal \
 && useradd --uid "${UID}" --gid "${GID}" --create-home portal \
 && chown portal:portal /app \
 && mkdir -p /auftraege /meldungen /profil \
 && chown portal:portal /auftraege /meldungen /profil
# Die Mountpunkte gehoeren dem Portal-Nutzer: Docker uebernimmt den Eigentuemer beim
# ersten Einbinden eines neuen benannten Volumes, sonst waeren sie root-eigen.

USER portal
ENV DISPLAY=:99

# Nur im Container-Netz; veroeffentlicht wird nichts (kein `ports` im Compose).
EXPOSE 6080

CMD ["./entrypoint.sh"]
