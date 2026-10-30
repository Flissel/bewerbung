# Hermes autonom: Fahrplan

Spec: `docs/superpowers/specs/2026-10-28-hermes-autonomie-lernen-design.md`, von Felix am 29.10.2026 abgenommen.

Der Entwurf umfasst mehrere Teilsysteme, deshalb hat jedes einen eigenen Plan. Jeder Teilplan endet mit einem Nachweis am laufenden System. Die Reihenfolge folgt Spec §7.

| # | Teilplan | Braucht vorher | Nachweis | Braucht von Felix |
|---|---|---|---|---|
| A1 | **Eingang und Messung.** Zentrale-Seite von Vertrag v1 (`/api/eingang/warteliste`, `/api/eingang/mails`, eigener Schlüssel), Warteliste, Auswertung durch Hermes um 20:00, 30/90-Tage-Regel, Sofort-Nachricht an Felix per Mail, Ereignisse und Merkmale je Bewerbung. Plan: `2026-10-29-hermes-a1-eingang-messung.md`. | H2 (in `master`) | Eine echte Absage oder Einladung aus Felix' Postfach erscheint eingeordnet an der richtigen Bewerbung. Bei einer Einladung kommt die Sofort-Nachricht. | `BEWERBUNG_EINGANG_KEY` in `bot.env` und in sales-claw eintragen |
| A1-S | **Sales-Seite** (eigene sales-claw-Sitzung, läuft schon): drei Postfächer nur lesend, Meldung um 19:45 | Vertrag v1 | Sales meldet nur passende Mails | App-Passwörter für Gmail und GMX, IMAP in GMX einschalten |
| A2 | **Autonomer Versand:** belegte Firmen-Domain und Empfänger-Regel, Sendeverzögerung 4 h, Tagesgrenze 5, Not-Aus, offene Fragen halten an (7 Tage), Fassungen des Autonomie-Hinweises, Tagesübersicht 20:30, täglicher Lauf, Fokus KI, Durchsicht aus | A1 | Eine Bewerbung geht ohne Freigabe raus. Gestoppt und Not-Aus wirken. Der Hinweis stimmt je Fall. | Wortlaut des Autonomie-Hinweises festlegen; Prüfadresse leeren |
| A3 | **Feedback-Bitte und Lerner:** Feedback-Bitte nach Absage (Regeln §5.5), Lerner mit Stil-Repo, Vermutungen mit Zahlen, Zurücknehmen; Auswertungsansicht in der sales-ui | A1, A2 | Absage → Feedback-Bitte geht raus. Eine Feedback-Antwort wird zur sichtbaren, zurücknehmbaren Regel. Die Auswertung zeigt Quoten und Zeiten. | – |
| A4 | **Lebenslauf-Anlage** je Stelle (1–2 Seiten, nur Belegtes, eigener PDF-Anhang in der Bindung) | A2 | Die Bewerbungsmail hat drei Anhänge, die Anlage besteht die Pflichtprüfung | – |
| A5 | **Abgabe-Stapel** für Portale: „Ich sitze am PC“, gemeinsame Abgabe, wahrer Hinweis; der Browser-Weg bleibt H5 | A2 | Portal-Bewerbungen sammeln sich, und eine gemeinsame Abgabe läuft durch | am PC sitzen |
| A6 | **Inbetriebnahme** zusammen mit H2 Task 11 und den Teilen oben | A1, A2 (A3–A5 einzeln nachziehbar) | Erster autonomer Lauf, erste Antworten eingeordnet | Token, Schlüssel, Prüfadresse, OK für die VM |

Die Reihenfolge ist A1 → A2 → A3 → A4 → A5. A6 kann nach A2 beginnen; A3 bis A5 lassen sich danach einzeln einspielen. Den Detailplan je Teil schreibe ich, wenn der vorige gebaut ist. So fließt ein, was beim Bauen auffällt.
