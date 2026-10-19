# skills/: Anleitungen für den Bewerbungs-Agenten

Jeder Unterordner ist ein Skill im AgentSkills-Format: `SKILL.md` mit `name` und
`description` im Kopf, Details unter `references/`. Dasselbe Format lesen
Claude Code, OpenClaw und Hermes Agent. Die Wahl des Agenten bleibt deshalb
offen; die Skills ziehen mit.

| Skill | Wofür |
|---|---|
| `bewerbung-durchsicht` | Regeln aus der Durchsicht durch die Prüferin: Auswahl, Briefform, Ton, Übernahme ihrer Texte, Lebenslauf, Rückmeldungen einordnen |

## Wer sie liest

- **Heute:** die Claude-Code-Sitzungen, die Bewertungen und Anschreiben schreiben. Die Anleitung `Desktop\Bewerbung\Durchsicht\werkzeuge\anleitung_neue_bewerbung.md` verweist darauf.
- **Ab Meilenstein 4:** `bewerbung-claw`. Der Ordner wird schreibgeschützt in den Workspace des Agenten gehängt (`skills/`), zusammen mit `profil/`.

## Regeln

- Keine Angaben über Felix in diesem Ordner. Er ist versioniert. Felix-spezifisches gehört nach `profil/` (z. B. `profil/stil/durchsicht.md`).
- Der Agent ändert Skills nicht selbst. Erkenntnisse aus einer Durchsicht gehen als Vorschlag an Felix; er übernimmt sie per Commit.
