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
- **Ab Meilenstein 4:** Hermes Agent (Entscheidung 19.10.2026), in zwei getrennten Containern:
  - `bewerbung-claw`, der Schreiber. Bekommt den Ordner schreibgeschützt eingehängt, zusammen mit `profil/`.
  - `bewerbung-lerner`. Passt `bewerbung-durchsicht` nach jeder Durchsichtsrunde an.
  - Einzelheiten: `docs/superpowers/plans/2026-10-19-was-fehlt.md` §2.

## Regeln

- Keine Angaben über Felix in diesem Ordner. Er ist versioniert. Felix-spezifisches gehört nach `profil/` (z. B. `profil/stil/durchsicht.md`).
- Nur der Lerner ändert Skills, und nur `bewerbung-durchsicht`. Grundlage sind ausschließlich die Rückmeldungen der Prüferin und die Ergebnisse, nie Anzeigentext. Jede Änderung ist ein Commit mit Begründung.
- Der Schreiber ändert keine Skills.
- `bewerbung-grundregeln` (kommt mit Meilenstein 4) ändert nur Felix.
