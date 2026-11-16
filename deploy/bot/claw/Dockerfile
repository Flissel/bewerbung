# Container claw (H2): Hermes Agent plus der Treiber, der je Schritt einen `hermes -z`-Aufruf startet.
# Baukontext: deploy/bot/claw/ (compose: build.context). Das Hermes-Image (Flissel/hermes-agent,
# Stand fcbdeca1eb) baut die VM selbst und traegt den Namen unten; ein anderes Image gibt es nicht.
ARG HERMES_IMAGE=bewerbung-bot/hermes-agent:fcbdeca1
FROM ${HERMES_IMAGE}

# Treiber, Vorlage der Konfiguration und Auftraege: root-eigen und nur lesbar (0444), der Nutzer
# hermes kann sie nicht aendern. Der Treiber kopiert config.yaml bei jedem Start nach
# $HERMES_HOME/profiles/<profil>/ (Vorgabe /opt/data, ein Volume).
COPY --chmod=0444 treiber.py config.yaml /opt/bewerbung/
COPY --chmod=0444 auftraege/auswahl.md auftraege/schreiben.md auftraege/auswerten.md auftraege/ueberarbeiten.md /opt/bewerbung/auftraege/
# --chmod gilt auch fuer die dabei angelegten Ordner (dann dr--r--r--): ohne x-Bit kommt hermes
# nicht hinein. Die Ordner bleiben root-eigen und nur les- und betretbar.
RUN chmod 0555 /opt/bewerbung /opt/bewerbung/auftraege

# Der main-wrapper.sh des Hermes-Images fuehrt ein ausfuehrbares erstes Argument direkt als Nutzer
# hermes aus; der Treiber braucht nur die Standardbibliothek.
CMD ["python3", "/opt/bewerbung/treiber.py"]
