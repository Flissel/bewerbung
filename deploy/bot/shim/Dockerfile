FROM node:22-bookworm-slim
# Claude-Shim fuer Hermes (OpenAI-kompatibel, :8125) mit Budget-Huelle. Kein Modell auf der VM: die
# Claude-CLI ruft das Abo in der Cloud auf (Anmeldung per CLAUDE_CODE_OAUTH_TOKEN aus env_file).
# Muster: rowboat deploy/headless/shim/Dockerfile (Vibemind_V1).
# Die drei fremden Dateien (Shim, Werkzeugmodul, claude_budget.py) gehoeren nicht ins Repo: Sie
# liegen auf der VM in ~/bewerbung-bot/shim-fremd/ (fremd_uebertragen.ps1) und kommen als benannter
# Kontext `fremd` in den Bau (compose: build.additional_contexts.fremd).
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-yaml ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# Gleiche Version wie am PC (claude --version am 25.10.2026).
RUN npm install -g @anthropic-ai/claude-code@2.1.268 && npm cache clean --force
WORKDIR /opt/shim
COPY --from=fremd claude_code_openai_shim.py claude_code_openai_tools.py claude_budget.py /opt/shim/
COPY shim_huelle.py agent_budget.yaml /opt/shim/
COPY start.sh /usr/local/bin/bewerbung-shim-start
RUN chmod 0644 /opt/shim/* && chmod 0755 /usr/local/bin/bewerbung-shim-start
ENV VIBEMIND_BUDGET_CONFIG=/opt/shim/agent_budget.yaml \
    CLAUDE_CODE_CLI=/usr/local/bin/claude \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1
# node = uid 1000 = debian auf der VM: die Zaehldateien in ~/bewerbung-bot/shim-budget gehoeren debian.
USER node
ENTRYPOINT ["/usr/local/bin/bewerbung-shim-start"]
CMD ["python3", "/opt/shim/shim_huelle.py", "--host", "0.0.0.0", "--port", "8125"]
