# skills/: Anleitungen für den Bewerbungs-Agenten

Jeder Unterordner ist ein Skill im AgentSkills-Format: `SKILL.md` mit `name` und
`description` im Kopf, Details unter `references/`. Dasselbe Format lesen
Claude Code, OpenClaw und Hermes Agent. Die Wahl des Agenten bleibt deshalb
offen; die Skills ziehen mit.

| Skill | Wofür |
|---|---|
| `bewerbung-durchsicht` | Regeln aus der Durchsicht durch die Prüferin: Auswahl, Briefform, Ton, Übernahme ihrer Texte, Lebenslauf, Rückmeldungen einordnen |
| `bewerbung-lauf` | Ablauf und Grundregeln für Hermes in einem Lauf: Stellen auswählen und bewerten, Anschreiben und Brief schreiben, prüfen, vollständig machen, vorlegen; abends die Antworten auf versendete Bewerbungen einordnen; die dreizehn Werkzeuge des Servers `bewerbung` |

## Wer sie liest

- **Heute:** die Claude-Code-Sitzungen, die Bewertungen und Anschreiben schreiben. Die Anleitung `Desktop\Bewerbung\Durchsicht\werkzeuge\anleitung_neue_bewerbung.md` verweist darauf.
- **Ab Meilenstein 4:** Hermes Agent (Entscheidung 19.10.2026), in zwei getrennten Containern:
  - `bewerbung-claw`, der Schreiber. Bekommt den Ordner schreibgeschützt eingehängt, aber kein `profil/`: Das Profil sieht er nur über das Werkzeug `profil_lesen` der Zentrale.
  - `bewerbung-lerner`. Passt `bewerbung-durchsicht` nach jeder Durchsichtsrunde an.
  - Einzelheiten: `docs/superpowers/plans/2026-10-19-was-fehlt.md` §2.

## Regeln

- Keine Angaben über Felix in diesem Ordner. Er ist versioniert. Felix-spezifisches gehört nach `profil/` (z. B. `profil/stil/durchsicht.md`).
- Nur der Lerner ändert Skills, und nur `bewerbung-durchsicht`. Grundlage sind ausschließlich die Rückmeldungen der Prüferin und die Ergebnisse, nie Anzeigentext. Jede Änderung ist ein Commit mit Begründung.
- Der Schreiber ändert keine Skills.
- `bewerbung-lauf` ist für Hermes schreibgeschützt (`skills/` ist im Container `claw` nur lesend unter `/skills` eingehängt, Hermes hat kein Skill-Werkzeug). Er ändert sich nur per PR, nie durch den Lerner und nie durch Anzeigentext. Er enthält nur allgemeine Regeln; was den Nutzer persönlich betrifft, steht in `profil/`.
- `bewerbung-grundregeln` (kommt mit Meilenstein 4) ändert nur Felix.
