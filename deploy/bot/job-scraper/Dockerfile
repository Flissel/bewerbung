# bewerbung-bot/job-scraper - career-ops als zeitgesteuerter Scraper.
#
# Basis ist dasselbe Playwright-Abbild, das career-ops in seinem eigenen
# Dockerfile nimmt: Chromium fuer check-liveness.mjs liegt darin schon unter
# /ms-playwright, passend zu playwright@1.63.0 aus career-ops' package.json.
# Anders als dort: kein texlive, kein Go, kein Bind-Mount des Quelltexts -
# der Scraper rendert nichts, hat kein Dashboard und laeuft aus dem Abbild.
FROM mcr.microsoft.com/playwright:v1.63.0-jammy

# career-ops wird geklont, nie in dieses Repo kopiert. Tag UND Commit: ein
# nachtraeglich verschobener Tag laesst den Bau scheitern statt still
# anderen Code zu bauen.
ARG CAREER_OPS_REPO=https://github.com/career-ops-hq/career-ops.git
ARG CAREER_OPS_TAG=career-ops-v1.35.0
ARG CAREER_OPS_COMMIT=e8332a8ba88c8da1e21eeeeec90bac517807b475

# PLAYWRIGHT_BROWSERS_PATH steht schon im Basisabbild; hier noch einmal,
# damit es nicht an dessen Stand haengt. TZ: career-ops rechnet "heute" in
# Ortszeit (lib/local-today.mjs) - fuer Sperrfristen und scan-history soll
# das der Berliner Tag sein, wie bisher unter Windows.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TZ=Europe/Berlin

RUN git clone --quiet --depth 1 --branch "$CAREER_OPS_TAG" "$CAREER_OPS_REPO" /app \
 && test "$(git -C /app rev-parse HEAD)" = "$CAREER_OPS_COMMIT" \
 && rm -rf /app/.git

WORKDIR /app

# career-ops fuehrt keine Paketsperre im Repo (.gitignore: package-lock.json),
# npm ci verlangt aber eine. Diese hier stammt aus der Installation vom
# 06.10.2026 (C:\Users\User\career-ops) und pinnt genau die Versionen, mit
# denen career-ops dort laeuft. Passt sie nicht zu package.json, bricht npm ci ab.
COPY package-lock.json /app/package-lock.json

# --ignore-scripts: career-ops' postinstall ruft "npx playwright install
# chromium" auf. Der Browser liegt schon im Basisabbild; ohne Skripte laedt
# der Bau garantiert nichts nach (playwright und playwright-core haben selbst
# keine Installationsskripte). Der Vergleich davor/danach beweist es.
RUN ls /ms-playwright > /tmp/browser-vorher \
 && npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
 && ls /ms-playwright | diff /tmp/browser-vorher - \
 && rm /tmp/browser-vorher \
 && test "$(node -p "require('playwright/package.json').version")" = "1.63.0"

# Eigene Teile: Laufskript, Anreicherung, Tests (Liste in .dockerignore).
COPY --chmod=0755 lauf.sh /bot/lauf.sh
COPY kandidaten.mjs /bot/kandidaten.mjs
COPY test /bot/test

# uid 1000 = debian auf der VM, Eigentuemer von ~/bewerbung-bot/scraper-daten.
# Im Playwright-Abbild ist das pwuser (erster adduser auf ubuntu:jammy).
RUN test "$(id -u pwuser)" = 1000
USER 1000:1000

# Beweise beim Bau, nicht erst um 06:00: Chromium startet als uid 1000 ohne
# Nachladen, Node rechnet in Berliner Zeit, und alle Tests laufen im
# fertigen Abbild (unter Linux mit echtem flock).
RUN node -e "require('playwright').chromium.launch().then((b) => b.close()).then(() => console.log('Chromium startet'))" \
 && node -e "process.exit(new Date('2026-07-01T12:00:00Z').getHours() === 14 ? 0 : 1)" \
 && cd /bot && node --test test/kandidaten.test.mjs test/lauf.test.mjs \
 && rm -rf /tmp/lauf-* /tmp/quittung-*

ENTRYPOINT ["/bot/lauf.sh"]
