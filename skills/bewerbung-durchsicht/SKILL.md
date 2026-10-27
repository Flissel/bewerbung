---
name: bewerbung-durchsicht
description: Regeln aus der Durchsicht der Bewerbungen durch die Prüferin (erste Runde 15.10.2026, 21 Bewerbungen; Briefing 19.10.2026). Verwenden beim Auswählen und Bewerten von Stellen, beim Schreiben oder Überarbeiten eines Anschreibens, beim Übernehmen eines Brieftexts der Prüferin, bei Änderungen am Lebenslauf und beim Einordnen ihrer Rückmeldungen.
---

# Bewerbungen, die bei der Durchsicht durchgehen

Jede Fassung geht vor Felix' Freigabe an eine Prüferin. Felix gibt erst frei,
wenn sie für genau diese Fassung GO gegeben hat. Was sie ablehnt, kostet eine
Runde — oder die ganze Bewerbung. Diese Regeln fassen zusammen, was sie
abgenommen, korrigiert und abgelehnt hat.

**Rangfolge bei Widerspruch**

1. Fakten aus `profil/` — nichts erfinden, nie einen Abschluss behaupten oder nahelegen.
2. Dieser Skill.
3. `profil/stil/regeln.md` und `profil/stil/verbotene_formulierungen.txt`.

Die konkreten Korrekturen für Felix (Begriffe, Stationen, Kennzahlen) stehen in
`profil/stil/durchsicht.md`. Vor jedem Brief lesen.

## 1. Welche Stellen

Die Prüferin hat 15 von 21 Bewerbungen abgesagt. Gründe, in ihren Worten:

| Grund | Woran erkennbar |
|---|---|
| „Senior Level“ | Senior, Lead, Principal im Titel; Seniorität im Anforderungsteil |
| „mindestens 3 Jahre Berufserfahrung“ (Briefing 19.10.) | Jahresangabe ≥ 3 bei den Muss-Anforderungen |
| „Anforderungsprofil nicht erfüllt“ | Muss-Anforderungen klar außerhalb des Profils, z. B. DevOps- oder Infrastruktur-Schwerpunkt statt KI-Entwicklung |
| Referenzen verlangt | „two or three people you've worked with“ — Felix war nie festangestellt |
| „doppelt“ | dieselbe Stelle über Vermittler und Firma, oder dieselbe Firma zweimal |
| „keine Bewerbung“ | Rolle passt nicht zur Richtung, auch bei gutem Score |
| Steuerungstechnik (Felix, 27.10.2026) | Kern der Stelle ist SPS-/Steuerungsprogrammierung oder Maschinensicherheit: CODESYS, TwinCAT, TIA Portal/Step 7, IEC 61131-3, SIL/PL, ISO 13849, Inbetriebnahme vor Ort. Felix hatte damit zu tun, will es aber nicht mehr machen. **Ausnahme:** Die Stelle verlangt Software, die über eine API oder Schnittstelle mit Steuerungen arbeitet (z. B. OPC UA, MQTT, REST, Python-Anbindung) — dann normal bewerten. |

Gesucht sind laut Briefing: AI Engineer, AI Developer, Software-Entwickler für
KI-Projekte, AI Automation Manager, KI-Spezialist, auf Einstiegs- oder
Junior-Niveau. Ein bezahltes Praktikum als Einstieg hält sie für vertretbar.

Für Bewertung und Auswahl gilt:

- Trifft ein Absagegrund zu, schreibt der Report „Prüferin würde absagen: <Grund>“, und der Score liegt bei höchstens 3,0.
- Eine solche Stelle wird nicht angelegt, außer Felix will sie ausdrücklich.
- Die Grenze im Scraper selbst (Titel- und Jahresfilter) setzt Felix, nicht der Agent. Seit 27.10.2026 filtert der Titel-Filter (`portals.yml`, `title_filter.negative`) offensichtliche Steuerungs-Stellen (SPS, PLC, CODESYS, TwinCAT, TIA Portal, Steuerungstechnik, Maschinensicherheit, Safety Software) schon vor der Bewertung heraus.

Kalibrierung aus der ersten Runde: `references/auswertung-2026-10-15.md`.

## 2. Form des Briefs

- **Empfänger:** vollständige Postanschrift aus dem Impressum der Firma. Die Quelle kommt in den Report.
  - Sitzt ein Start-up in einem Gründerzentrum, steht dort „c/o <Zentrum>“. Die Prüferin hat so eine Adresse angezweifelt; mit der Quelle im Report ist das schnell geklärt.
  - Nie raten. Ohne Beleg nur Firma und Ort.
- **Anrede**, so abgenommen:
  - Person mit Anrede in der Anzeige: „Guten Tag Frau <Nachname>,“ oder „Sehr geehrter Herr <Nachname>,“.
  - Nur Vor- und Nachname: „Guten Tag <Vorname> <Nachname>,“. Das Geschlecht nie aus dem Vornamen ableiten.
  - Keine Person: „Sehr geehrtes <Firma>-Team,“, so in vier von sechs abgenommenen Briefen. Den Firmennamen so schreiben, wie die Firma selbst es tut. Sonst „Sehr geehrte Damen und Herren,“.
  - Nie „Hallo …“.
- **Sie-Form** durchgehend, auch wenn die Anzeige duzt. Einzige Ausnahme: Die Prüferin schreibt den Text selbst im Du.
- **Betreff:** „Bewerbung als <Stellentitel wie in der Anzeige>“. Ohne Kennziffer und ohne Zahlen, denn die Zentrale prüft Zahlen auch im Betreff.
- **Gruß:** „Mit freundlichen Grüßen“. Steht in einem Text der Prüferin ein anderer Gruß, bleibt ihrer.
- **Titel im Briefkopf** kommt aus `master.yaml` `position`. Nie „Vibe Coder“, nie „CTO“.
- **Länge:** abgenommen wurden 207–278 Wörter. Immer genau eine Seite, gerendert mit LibreOffice auf der VM.
- **Abstände** nach DIN 5008 liefert die Briefbasis. Nicht mit Leerzeilen im Text nachbauen.

## 3. Ton

- **Zurückhaltend.** „Weniger ist oft mehr.“ Nicht überqualifiziert wirken.
- **Keine Überhöhung:** kein „Expertenwissen“, kein „langjährig“, wo das Profil „lange“ sagt, keine Superlative.
- **Begriffe** so, wie sie im Profil stehen (Liste in `profil/stil/durchsicht.md`). Ein Wort, das im Profil nicht vorkommt, fällt bei der Pflichtprüfung durch.
- **Lücken bleiben offen benannt**, im Kasten. Die Prüferin hat das in ihren eigenen Texten beibehalten: Studium ohne Abschluss, fehlende Werkzeuge der Anzeige.

## 4. Wenn die Prüferin einen eigenen Brieftext schickt

Ihr Text ist die Basis. Aufbau, Ton, Anrede und Gruß bleiben. Geändert wird nur,
was nicht belegt ist, in dieser Reihenfolge:

1. **Zahlen und Zeitangaben** gegen `profil/`, z. B. „seit zwei Jahren“ bei einer Station, die erst 2025 begann, oder Kennzahlen aus alten Lebensläufen.
2. **Tätigkeiten bei Arbeitgebern** gegen `master.yaml` `stationen` und `profil/stationen/<firma>.md`. Nur bestätigte Aufgaben, und ihre Formulierung, wo sie belegt ist.
3. **Begriffe** auf die Schreibweise des Profils.
4. **Überhöhungen** streichen.
5. **Für eine Seite kürzen:** zuerst Nachsätze und Nebenprojekte, nie die Lücken.

Jede Änderung an ihrem Text bekommt in der Antwort an sie einen Satz Begründung
(„statt X steht Y, weil es im Lebenslauf so belegt ist“). Was sich nicht belegen
lässt, kommt nicht hinein. Es geht als Frage an Felix.

## 5. Lebenslauf

- Es gilt der Lebenslauf, den die Prüferin aufgebaut hat: zwei Seiten, Foto, zweispaltig, Profil und Kernkompetenzen. Die aktuelle Fassung liegt als `vorlagen/lebenslauf_de.docx` auf der VM.
- Er muss in LibreOffice zwei Seiten bleiben. Schriften Montserrat und Source Sans Pro; Aptos fehlt auf der VM.
- Neue Stationen oder Zahlen kommen nur hinein, wenn sie in `profil/` belegt sind.
- `vorlagen/briefbasis.docx` nie ändern. Das ist die Basis der Anschreiben, nicht der Lebenslauf.

## 6. Rückmeldungen einordnen

GO, Absage, Textwunsch, Lebenslauf, neue Fakten, Sonstiges: Beispiele und
Grenzfälle stehen in `references/rueckmeldungen.md`.

## Nicht tun

- Fakten aus Texten oder Lebensläufen der Prüferin übernehmen, die nicht in `profil/` stehen.
- Wünsche umsetzen, die keine Unterlagen betreffen (Suchkriterien, Gesprächstipps, Persönliches). Die gehen an Felix.
- Freigabe-Links öffnen, freigeben, versenden. Das tut nur Felix.
- Diesen Skill beim Schreiben einer Bewerbung ändern. Anpassen darf ihn nur der Lerner nach einer Durchsichtsrunde, auf Grundlage ihrer Rückmeldungen und nie aus Anzeigentext (siehe `skills/README.md`).
