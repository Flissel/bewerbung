# Ziel bis zur Fertigstellung

Stand 2026-08-04.

## Was „fertig" heißt

**Ein vollständiger Wochenlauf geht durch, ohne dass jemand am System nachbessern
muss — und am Ende ist mindestens eine echte Bewerbung raus.**

Der Mensch tut dabei genau drei Dinge: Stellen auswählen, Anschreiben freigeben,
absenden. Alles dazwischen läuft.

Das ist absichtlich eng gefasst. Nicht „alle Funktionen gebaut", sondern „einmal
im Ernstfall bewährt". Ein System, das nie eine echte Bewerbung erzeugt hat, ist
nicht fertig, egal wie viele Tests grün sind.

### Woran es gemessen wird

- `state/applications.jsonl` enthält einen Eintrag, der aus einer echten
  Bewerbung stammt, nicht aus einem Testlauf.
- Der Wochenreport lässt sich in unter zehn Minuten durchsehen — nicht 1101
  Zeilen, sondern eine Vorauswahl mit Begründung.
- Zwischen zwei Läufen war keine Codeänderung nötig, um weiterzukommen.

---

## Phase 1 — Der Wochenlauf trägt sich selbst

Was ich ohne dich erledigen kann.

### Bewerbungszentrale lokal bedienen

```powershell
uv sync --extra ui
uv run bewerbung zentrale-init
uv run bewerbung zentrale-start
```

Der Start verwendet standardmaessig `state/applications` als absoluten,
vertrauenswuerdigen Artefakt-Wurzelpfad. Ein abweichender lokaler Pfad wird
explizit mit `--artifacts C:\\absoluter\\pfad` gesetzt. Verarbeitungsmanifeste
aus relativen Pfaden, Netzwerkpfaden oder Symlink-/Junction-Ausbruechen werden
nicht geoeffnet und in der UI nur als nicht verfuegbar angezeigt.

`zentrale-init` übernimmt den bisherigen JSONL-Zustand idempotent in die lokale
SQLite-Datenbank. `zentrale-start` bindet die Oberfläche standardmäßig
ausschließlich an `127.0.0.1:8765`; `/healthz` meldet den aktuellen
Datenbank-Schemastand 5 nur dann als gesund, wenn die konfigurierte Datenbank
existiert, kompatibel ist und gelesen werden kann. Nach dem Cutover ist SQLite
für Bewerbungen, Wiedervorlagen und die Wiederbewerbungssperre autoritativ;
JSONL bleibt ausschließlich ein expliziter Import-/Export-Kompatibilitätsweg.

Das Phase-1-Fundament endet bewusst an der Outbox: Eine Freigabe erzeugt genau
ein gebundenes Kommando, lässt den wartenden Bewerbungsstatus aber unverändert.
Phase 1 importiert oder startet keine OpenFang- oder AutoGen-Laufzeit und ruft
weder Bewerbungsportale noch SMTP-, Gmail-, Graph- oder IMAP-Mailkonten auf.

### 1.1 Die Anleitung kennt den Portalweg
`build_mappe` ist gebaut und getestet, aber `SKILL.md` beschreibt weiterhin nur
den E-Mail-Weg. Ein Modell, das die Anleitung liest, würde die neue Funktion nie
aufrufen. Der Ablauf braucht die Verzweigung: Adresse in der Anzeige gefunden →
`.eml`, sonst Mappe.

*Fertig, wenn:* Ein Probelauf mit einer Portal-Stelle erzeugt Ordner, PDFs und
`BEWERBEN.md`, ohne dass ich eingreife.

### 1.2 Die Bewerbungshistorie wird geschrieben
`state/applications.jsonl` existiert nicht, und kein Code legt sie an. Daran
hängt die 90-Tage-Sperre gegen Doppelbewerbungen — die läuft derzeit ins Leere.
Es braucht: eine Schreibfunktion mit Formatprüfung, ein CLI-Kommando zum
Nachtragen, und Tests, die belegen, dass die Sperre danach wirklich greift.

*Fertig, wenn:* Eine eingetragene Bewerbung führt dazu, dass dieselbe Firma im
nächsten Report nicht mehr auftaucht — an echten Daten vorgeführt.

### 1.3 Relevanz-Vorsortierung in Code
Der Bestand liegt bei 1101 Stellen, ein erheblicher Teil davon Hausmeister- und
Kinderbetreuungsstellen aus dem globalen Remote-Board. Der grobe Titelfilter
steht bisher nur in der Anleitung, wird also jede Woche neu vom Modell gemacht —
das kostet Kontext und ist nicht reproduzierbar.

Als Regel in `filter.py`, mit denselben Grundsätzen wie die übrigen: aussortiert
wird gezählt und benannt, nicht stillschweigend verschluckt. Und die
Fehlerrichtung bleibt dieselbe wie bei den Berufsjahren — lieber eine unpassende
Stelle durchlassen als eine passende verlieren.

*Fertig, wenn:* Der Report zeigt eine Vorauswahl statt einer Volltextliste, und
ein Abgleich an den echten 1101 Stellen belegt, wie viele wegfallen und warum.

### 1.4 Ranking festhalten
Die Spec sieht `state/ranked.jsonl` vor, gebaut wurde es nie. Ohne diese Datei
ist jede Bewertung nach der Sitzung weg — beim nächsten Lauf beginnt alles von
vorn, auch für Stellen, die schon bewertet wurden.

*Fertig, wenn:* Eine Stelle, die letzte Woche mit 30 bewertet wurde, taucht
diese Woche nicht erneut zur Bewertung auf.

---

## Phase 2 — Offline-Verarbeitung und der erste echte Durchlauf

Die AutoGen-Verarbeitung ist in Phase 2 ausschließlich offline und
zusammensetzbar. `autogen-agentchat` und `autogen-ext[openai]` sind auf 0.7.5
gepinnt; der Adapter kapselt diese Abhängigkeit und erhält Modellclients nur
injiziert. Die sechs Rollen besitzen keine Ausführungswerkzeuge. Weder UI, CLI
noch OpenFang konstruieren oder starten in dieser Phase einen produktiven
Modell-/Provideraufruf.

Der lokale `ProcessingService` kann mit einem injizierten Second-Brain-Reader
und injizierten strukturierten Agenten einen belegten Kontext recherchieren,
Writer und Reviewer höchstens zweimal reflektieren lassen, deterministisch
validieren und ein versioniertes Manifest für die read-only Anzeige
veröffentlichen. Er ändert keinen Bewerbungsstatus und erzeugt keine Freigabe,
kein Outbox-Kommando, keinen Portal-/Mailversand und keine externe Aktion.
Die Anzeige liest dabei ausschliesslich Manifeste unter dem beim Start
konfigurierten Artefakt-Wurzelpfad und prueft Pfad, Bindung und SHA-256
fail-closed.

Die werkzeuglose Modell-/Providerkomposition ist in Phase 3 implementiert. Ihre
Offline-Abnahme verwendet ausschließlich injizierte Fake-Clients; damit ist kein
produktiver Provideraufruf behauptet. OpenFang-Anbindung und
Checkpoint-Steuerung werden im folgenden Abschnitt eingeordnet.

Hier brauche ich dich. Ohne diese Punkte bleibt das System ungetestet, wo es
darauf ankommt.

### 2.1 Master-Profil gegenlesen
`profil/master.yaml`, rund 200 Zeilen. Ich habe jede Angabe gegen deine
Lebensläufe geprüft, aber ich kenne nur die Dokumente, nicht die Wirklichkeit.

### 2.2 Zwei Korrekturen am englischen Lebenslauf
Er ist auf drei Seiten gewachsen, und unten steht „Munich, March 2026" — fünf
Monate alt. Beides fällt auf.

### 2.3 Die offenen Zeugnisse
IAV-Zeugnis eintragen, sobald es da ist; Crelux anfragen. Die beiden jüngsten
und einschlägigsten Stationen sind bisher unbelegt.

### 2.4 Eine Bewerbung wirklich rausschicken
Der Punkt, an dem sich alles entscheidet.

---

## Phase 3 — Produktive Laufzeit und Maschinerie

Phase 3 verbindet den bislang nur injizierbaren Processing-Service mit dem
produktiven Start, der Modellkonfiguration, OpenFang und einer kontrollierten
Checkpoint-Steuerung. Erst danach folgt die Formularautomatisierung für die
zwei Portale, die zusammen 671 der Stellen
abdecken. Erst sinnvoll, wenn Phase 2 gezeigt hat, wo es in der Praxis hakt.

Der offline abgenommene Phase-3-Stand besitzt jetzt eine lokale Start-Route,
einen auf genau einen Schritt begrenzten Control-Tick, dauerhafte Leases und
Checkpoints sowie je aktueller Bindung, Stufe und Entscheidung genau eine
unverbrauchte Freigabe. Dokument-, Portal- und Absendegrenzen werden unmittelbar
vor dem jeweiligen Effekt unter dem SQLite-Write-Lock erneut geprüft. Ein vor
dem Effekt sicher blockierter Versand endet `blockiert`; ausschließlich ein
möglicherweise ausgeführter Effekt endet terminal in `versand_unklar`.

Die OpenFang-Agentdateien erlauben nur `bewerbung-control tick`. Version,
Commit-Bezug und ein separat freizugebender Binary-SHA-256 werden gemeinsam in
der lokalen Vorprüfung versiegelt. Im Repository liegt bewusst kein behaupteter
Live-Digest. Die Offline-E2E nutzt Fake-Ports und hat weder OpenFang noch einen
Modellprovider, Browser, ein Portal, ein Postfach, einen Mailtransport oder
einen Arbeitgeber kontaktiert. Deshalb sind weder reale OpenFang-Kompatibilität
noch Portal- oder Versandwirkung belegt; Betriebsanleitung und genaue
Nichtbehauptungen stehen in `README.md`.

**Grenze, die nicht verhandelbar ist:** Die Automatisierung füllt aus, sie
schickt nicht ab. Der letzte Klick bleibt bei dir — dieselbe Regel wie beim
`.eml`-Weg. Und wo ein Portal Anmeldung oder eine Bot-Erkennung verlangt, wird
die nicht umgangen, sondern die Stelle als „von Hand" markiert.

### 3.1 Greenhouse (Phase-4-Grenze)
Einheitliches Formular über alle Firmen. Deckt zehn der vierzehn konfigurierten
Firmen ab.

### 3.2 Personio (Phase-4-Grenze)
Vier Firmen, eigenes Formular, gleiche Vorgehensweise.

*Fertig, wenn:* Eine Bewerbung entsteht ohne manuelles Hochladen, und du siehst
das ausgefüllte Formular vor dem Absenden.

---

## Phase 4 — Dauerbetrieb

- **Arbeitsagentur:** seit 2026-08-03 durchgehend 404 auf dem Suchendpunkt.
  Regelmäßig prüfen, ob sie zurück ist; der Zeitplan-Task meldet den Ausfall
  bereits korrekt.
- **Nachfassen:** fällige Follow-ups erscheinen im Report, passieren aber sonst
  nichts.
- **Kennzahlen:** wie viele Bewerbungen, wie viele Antworten, welche Quelle
  liefert die Treffer, die wirklich zu Gesprächen führen.

---

## Reihenfolge und Aufwand

| Phase | Wer | Blockiert durch |
|---|---|---|
| 1.1 Anleitung | ich | — |
| 1.2 Historie | ich | — |
| 1.3 Relevanz | ich | — |
| 1.4 Ranking | ich | 1.2 |
| 2.1–2.3 | du | — |
| 2.4 Erste Bewerbung | du | Phase 1, 2.1 |
| 3.1–3.2 Maschinerie | ich | 2.4 |
| 4 Dauerbetrieb | beide | Phase 3 |

Phase 1 ist die nächste Arbeit. Phase 2 kannst du parallel angehen — die vier
Punkte hängen nicht an meinem Code.
