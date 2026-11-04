Lauf {lauf_id}: Wähle bis zu {ziel} Stellen aus und lege sie an.
Arbeite nach dem Skill bewerbung-lauf, Abschnitt „Auswahl“. Lade zuerst mit skill_view die Skills bewerbung-lauf und bewerbung-durchsicht (sie sind nicht vorgeladen). Sonst nutze nur die Werkzeuge des Servers bewerbung.
Fokus (Skill, Abschnitt „Bewertung“): zuerst `ki_automatisierung`. Bleiben weniger als {ziel} Stellen, fülle mit `ai_developer` und `ai_consulting` auf. `andere`: bewerten und melden, aber nicht anlegen. Steuerungstechnik bleibt ausgeschlossen.
Beende mit auswahl_abschliessen(lauf_id="{lauf_id}", begruendung=…), auch wenn du nichts anlegst.
