# Kompakte Karten und „Anzeige offline“ – Design

Stand 21.11.2026. Repos: `sales-claw` (Pult-Karte `sales-mcp/ui_freigabe_bewerbung.py`, CSS in
`sales-mcp/ui.py`) und `bewerbung` (Zentrale: Tick, Freigaben, Pult-API, Schema). Baut auf dem
ausgerollten Stand 8a1264e auf (Direktlink statt Fenster, Schritt A; Schema 13).

## 1. Anlass und Ziel

Felix (21.11.): Der Reiter „Bewerbungen“ in der sales-ui soll eine **Übersicht** sein, nicht
eine Wand aus Text. „Alles immer erst haben, wenn ich draufklicke … sodass ich eine
Entscheidungsgrundlage habe. Aber erst, wenn ich es bearbeiten möchte.“ Und: Offene Bewerbungen
bleiben, **bis sie verworfen werden** – „heißt, wenn die Anzeige nicht mehr online ist,
abbrechen“.

**Ziel:**
1. Jede offene Bewerbung ist eine Zeile. Erst ein Klick zeigt alles, was heute auf der Karte steht.
2. Eine Bewerbung verschwindet aus der Übersicht nur, wenn Felix sie verwirft oder wenn ihre
   Anzeige nachweislich offline ist. Dann bricht die Zentrale sie ab, und sie steht mit Grund
   unter „Zuletzt entschieden“. Ausnahme Portal-Karten (Felix bewirbt sich dort selbst): Sie
   werden nur als „Anzeige offline“ markiert, Felix entscheidet (§6.1).
3. Keine Bewerbung verfällt mehr von allein. Die 7-Tage-Regel für unbeantwortete Fragen entfällt
   (§6.7).

## 2. Entscheidungen von Felix (21.11.)

- **Karten-Skizze bestätigt („genau“):** Zeile = Etikett + „Firma – Rolle“ + kurzer Stand;
  Details erst nach Klick; die bearbeitete Karte ist nach dem Neuladen wieder offen; Not-Aus und
  Lauf-Kasten bleiben oben; „Zuletzt entschieden“ bleibt.
- **Offline heißt abbrechen**, automatisch, nicht nur markieren (Mail-Karten; Portal-Karten
  siehe unten).
- **Regeln der Prüfung bestätigt („passt“):** nur eindeutige Zeichen zählen, zweimal im Abstand
  von mindestens 6 Stunden; Server-Fehler, Sperren, Zeitüberschreitungen zählen nie; geprüft
  wird zweimal am Tag, eine Anfrage je Anzeige, **auch bei Not-Aus** (es wird nur gelesen, nichts
  verschickt); „bereit“-Karten werden mitgeprüft; LinkedIn, StepStone und Indeed werden nie
  angefragt, solche Karten bleiben, bis Felix sie verwirft.
- **Weg 1 gewählt („ok“):** Die Zentrale fragt die Anzeige-Adresse selbst ab (normale
  Seitenabfrage, kein Bot-Browser). Verworfen: Weg 2 = je Quelle ihre Schnittstelle fragen
  (Greenhouse, Personio, Ashby …) – genauer bei Portalen, die eine gelöschte Stelle mit Status 200
  zeigen, aber Code je Quelle, und eine unvollständig geladene Liste sähe wie „gelöscht“ aus.
  Kann später für ein einzelnes Portal ergänzt werden. Verworfen: Prüfung im Bot-Browser (schwer,
  Bot-Erkennung).
- **Reihenfolge:** erst die Karten (nur sales-claw), dann die Online-Prüfung. Zwei Teile, je
  eigenes Ausrollen mit Felix' OK.
- **Portal-Karten nur markieren („Okay, beides so wie vorgeschlagen“):** Ist die Anzeige einer
  Portal-Karte offline, bricht die Zentrale nicht ab, sondern markiert die Zeile rot mit
  „Anzeige offline“. Felix klickt dann „abgeschickt“ oder „nicht bewerben“. Grund: Die Zentrale
  weiß nicht, ob er sich auf der Seite schon beworben hat; Firmen nehmen Anzeigen oft vom Netz,
  sobald genug Bewerbungen da sind. Mail-Karten werden wie oben automatisch abgebrochen.
- **7-Tage-Regel streichen (ebenda):** Bewerbungen mit unbeantworteten Fragen werden nicht mehr
  nach 7 Tagen abgelehnt. Sie bleiben mit „Fragen offen“ stehen, bis Felix antwortet, sie
  verwirft oder die Anzeige offline ist.

## 3. Was wir gemessen haben (21.11.)

Alle 48 Anzeigen hinter Felix' Bewerbungen einmal per GET abgefragt (ohne Weiterleitung):

| Quelle | gelöscht | online |
|---|---|---|
| arbeitnow.com | 12 × **410** (archivierte) | 13 archivierte + alle 6 offenen: 200 |
| arbeitsagentur.de (`/jobsuche/jobdetail/…`) | 10 × **410** (archivierte) | 5 archivierte + beide offenen: 200 |

Die 200er-Seiten der archivierten Anzeigen enthalten keinen Text wie „abgelaufen“ oder „nicht mehr
verfügbar“; sie sind wirklich noch online. Beide Quellen, aus denen heute alle Bewerbungen kommen,
melden eine gelöschte Anzeige also direkt mit 410. Offen sind heute 8 Bewerbungen (7 in
`wartet_auf_unterlagenfreigabe`, 1 in `wartet_auf_absendefreigabe` mit Portal-Lauf).

## 4. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele:** siehe §1. Dazu: Felix sieht immer, warum eine Karte weg ist (Verlauf).

**Nicht-Ziele:**
- Schnittstellen einzelner Quellen oder Portale (Weg 2), Bot-Browser-Prüfung.
- Ein Knopf „wiederherstellen“ für abgebrochene Bewerbungen. Wer eine trotzdem will, findet sie
  im Verlauf mit dem Link zur Anzeige und bewirbt sich von Hand.
- Neue Quellen oder ein Umbau des Scrapers.
- Änderungen an Not-Aus, Lauf-Kasten, „Am PC“ oder an der Monitoring-Sicht „Verlauf“ (außer den
  neuen Zeilen aus §6.5).

**Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch läuft):**
- Eine Bewerbung verschwindet, deren Anzeige noch online ist (Störung, Sperre, Wartung).
- Eine Portal-Bewerbung steht als „abgebrochen“ da, obwohl Felix sich schon selbst beworben hat.
- Eine Bewerbung verschwindet, nur weil Zeit vergangen ist.
- Irgendeine Anfrage an LinkedIn, StepStone oder Indeed.
- Die Prüfung löst irgendetwas aus, das etwas verschickt, oder hält den Tick spürbar auf.
- Eine Karte klappt nach einer Aktion zu, und Felix muss sie suchen.

## 5. Teil 1: Kompakte Karten (sales-claw)

**Heute:** `_karte` und `_portal_karte` geben `<details class="karte" open>` aus; die `summary`
enthält Etikett und `<b>Firma – Rolle</b>`, darunter steht alles (Angaben, Lücke, Links,
Prüfhinweise, Was ist neu, Abweichungen, Prüfnotiz, Versand, Knöpfe, Feedback).

**Neu:**
- **Zugeklappt:** `<details class="karte">` ohne `open`. Der Inhalt unter der `summary` bleibt,
  wie er ist.
- **Die Zeile (`summary`):** Etikett (wie heute: Kanal bzw. „Portal“), „Firma – Rolle“, dahinter
  ein **kurzer Stand** in einem Wort oder wenigen Wörtern, z. B. „Freigabe nötig“, „Fragen offen“,
  „bereit · geht 14:30 raus“, „Feedback läuft“, „Wartet auf Durchsicht“, „Selbst bewerben“, „Bot
  liest“. Er kommt aus Daten, die die Karte schon hat (`autonom.stand`/`faellig_am`,
  `ueberarbeitung.stand`, `wartet_auf_durchsicht`, Portal-`zustand` mit den Wörtern aus
  `PORTAL_ZUSTAENDE`). Fehlt ein Wert, steht kein Stand (nie ein Fehlertext in der Zeile).
- **Wichtiges bleibt in der Zeile sichtbar:** eine Warnung, die heute in Rot auf der Karte steht
  (z. B. Not-Aus hält eine „bereit“-Karte, Empfänger prüfen), wird in der Zeile zu einem
  kurzen Stand mit derselben Warnfarbe, damit sie beim Zuklappen nicht verschwindet. Dazu gehört
  bei Portal-Karten der vorhandene Worker-Zustand `offline` („Anzeige offline“); ab Teil 2 auch
  die Markierung aus der Online-Prüfung (§6.4).
- **Wieder offen nach einer Aktion:** Jede Karte bekommt `id="karte-<application_id>"` (als
  HTML-Attribut maskiert). Jede Weiterleitung nach einer Aktion an einer Karte (`ziel()` in
  `routen`) trägt zusätzlich `bw_karte=<application_id>` und springt auf `#karte-<application_id>`
  statt `#bewerbungen`. Beim Aufbau der Seite bekommt genau diese Karte `open`. Nur eine Kennung,
  die als offene Karte vorkommt, öffnet etwas; alles andere wird ignoriert. Kein JavaScript.
- **Die Meldung nach einer Aktion** (`bw_hinweis`, etwa „Schon entschieden – Seite neu laden“)
  steht zusätzlich oben in der wieder geöffneten Karte, denn der Sprung zur Karte scrollt an der
  Meldung oben vorbei (vor allem auf dem Handy). *(Meine Entscheidung nach der Prüfung.)*
- **Platz:** Die Zeile ist einzeilig; zu lange „Firma – Rolle“ wird mit „…“ gekürzt, auch auf
  dem Handy (Breite ab 360 px). Abstände zwischen den Zeilen klein.
- **Unverändert:** Not-Aus, Hinweis, „Am PC“, Lauf-Kasten oben; „Zuletzt entschieden“ unten;
  alle Formulare, Bestätigungs-Haken und Texte in der aufgeklappten Karte.

## 6. Teil 2: Anzeige offline → abbrechen (bewerbung)

### 6.1 Welche Bewerbungen geprüft werden

Genau die, die als offene Karte erscheinen (`GET /bewerbungen?status=offen`):
- **Unterlagen-Karten** (`offene_bewerbungen`: `wartet_auf_unterlagenfreigabe` mit lebendiger
  Unterlagen-Freigabe, auch „bereit“): werden geprüft und abgebrochen.
- **Portal-Karten** (`portal_karten`: `wartet_auf_absendefreigabe` mit aktivem Portal-Lauf):
  werden geprüft, aber **nur markiert**, nie abgebrochen (Felix, 21.11.). Hier bewirbt sich Felix
  selbst auf der Seite; die Zentrale weiß nicht, ob er schon abgeschickt hat (Zustände
  `selbst_bewerben`, `bereit` mit „Am PC“, `unklar`). Der Worker kennt schon einen Zustand
  `offline` (eine Ladung mit `dns_fehler`/`http_404`/`http_410`, Karte „Anzeige offline –
  archivieren?“, Ausgang nur `verworfen`). Die Prüfung der Zentrale ändert den Worker-Zustand
  **nicht**; beide Wege führen nur zur selben roten Zeile. *(Meine Entscheidung.)*

Nicht geprüft: Bewerbungen auf der Versand-Stufe ohne Portal-Lauf („Freigabe per Mail“, „Versand
hängt“, autonom freigegebene, die auf den Versand warten). Sie sind keine offene Karte; Felix oder
die Autonomie hat über sie schon entschieden. *(Meine Entscheidung nach der Prüfung.)*

Nie geprüft: Anzeige ohne Adresse, nicht `https`, Host in `portal_weg.VERBOTENE_HOSTS` (auch
Subdomains), IP-Adresse statt Name. Solche Bewerbungen bleiben, bis Felix sie verwirft.

### 6.2 Die Abfrage

- Ein `GET` auf die Anzeige-Adresse, wie sie in `jobs.url` steht. Nur HTTPS, Port 443, kein
  Cookie, **keine Weiterleitung folgen**, eigener User-Agent (`bewerbung-zentrale/1 (+anzeige)`).
- Dieselbe Härtung wie `impressum.py`: alle IPs vorher auflösen, nur öffentliche, mit genau der
  geprüften IP verbinden, Zertifikat gegen den Namen, harte Fristen (Verbindung 10 s, Abruf 20 s).
  Die Helfer von dort wiederverwenden statt einen zweiten Weg nach draußen zu bauen; dafür müssen
  sie den User-Agent als Parameter nehmen (heute fest `(+impressum)`, `impressum.py:98`) und den
  Rumpf **nicht** lesen (heute bis 1 MB bei Status 200): Die Prüfung braucht nur die Statuszeile.
  Je Prüfung nur **eine** IP (die erste öffentliche); scheitert sie, ist das Ergebnis `unklar`.
- **Ergebnis:**
  - `weg`: Status **404 oder 410**.
  - `online`: Status 200.
  - `unklar`: alles andere – 3xx, 401/403/429, 5xx, DNS-Fehler, Zeitüberschreitung, TLS-Fehler,
    nicht öffentliche IP. `unklar` bricht nie ab und setzt nichts zurück.
- Abfrage-Adressen und Status dürfen ins Log (Host + Status/Fehlerklasse), nie ein Rumpf.

### 6.3 Wann geprüft wird und wann abgebrochen

- Je Bewerbung ist eine Prüfung **fällig**, wenn ihre letzte Prüfung mindestens 12 Stunden alt
  ist (= zweimal am Tag) oder es noch keine gab. Ist das letzte eindeutige Ergebnis `weg`, ist die
  nächste schon 6 Stunden danach fällig.
- **Abbrechen**, wenn die beiden letzten eindeutigen Ergebnisse (`online`/`weg`, `unklar`
  übersprungen) beide `weg` sind und mindestens 6 Stunden auseinanderliegen. Ein `online`
  dazwischen setzt die Zählung zurück.
- Der Tick prüft je Durchlauf höchstens **2** fällige Bewerbungen (die am längsten fälligen
  zuerst) und hört auf, sobald der Schritt **45 s** gebraucht hat. Der Healthcheck des Ticks
  (`herzschlag.HOECHSTALTER_S` = 540 s) hat heute 532,5 s verplant (`herzschlag.py:30-39`); der
  Plan muss diese Rechnung mit dem neuen Schritt neu aufstellen. Bei heute 8 offenen Bewerbungen
  ist jede trotzdem binnen Minuten dran.
- Läuft **auch bei Not-Aus** (Felix, 21.11.). Läuft unabhängig von `BEWERBUNG_AUTONOM`,
  `BEWERBUNG_VERSAND` und `BEWERBUNG_PORTAL`.
- Ein Fehler in diesem Schritt (Ausnahme, DB gesperrt) erscheint mit Typnamen im Log und hält den
  Tick nicht auf – wie `portal_weg.portal_schritt`.

### 6.4 Wie abgebrochen wird

Neuer Akteur `zentrale:anzeige`, neues Ereignis `anzeige.offline` {fassung, status, erste_am,
zweite_am} (Codes und Zeiten, kein Text aus der Anzeige). Der Abbruch nutzt die vorhandenen Wege
und deren Transaktion unter `BEGIN IMMEDIATE`; wer zuerst kommt, gewinnt:
- **Unterlagen-Karte:** die lebendige documents/reject-Freigabe der aktuellen Fassung verbrauchen
  (Kommando `application.archive`), wie `freigaben.autonom_ablehnen` – aber **ohne** dessen Sperre
  „nie nach Feedback“: Ist die Anzeige weg, spielt Feedback keine Rolle mehr.
- **Portal-Karte: kein Abbruch, nur Markierung.** Gilt nach derselben Regel wie ein Abbruch
  (zwei eindeutige `weg` mit mindestens 6 Stunden Abstand, §6.3) als offline, liefert die
  Pult-API das an der Karte mit, und die Zeile zeigt in Warnfarbe „Anzeige offline“. Es wird nichts
  verbraucht, kein Ereignis `anzeige.offline` geschrieben, der Portal-Lauf läuft weiter. Felix
  entscheidet mit den vorhandenen Knöpfen („Habe ich selbst abgeschickt“ / „Nicht bewerben“).
  Die Prüfung läuft im 12-Stunden-Takt weiter; ein späteres `online` nimmt die Markierung wieder
  weg. *(Takt und Rücknahme: meine Entscheidung.)*
- Hat Felix oder der Versand die Bewerbung inzwischen entschieden (PultAblehnung
  `schon_entschieden`, `nicht_offen`, `fassung_veraltet`), passiert nichts; das ist kein Fehler.
- Ein Abbruch verschickt nie etwas und schreibt Felix keine Mail.

### 6.5 Was Felix sieht

- **Verlauf („Zuletzt entschieden“):** `entschiedene_bewerbungen` nimmt heute nur Entscheidungen
  mit Akteur `sales-ui:*` **über die Unterlagen-Stufe** auf (`pult_daten.py:977-983`). Neu kommen
  die Abbrüche des Akteurs `zentrale:anzeige` dazu (nur Unterlagen-Stufe, Portal-Karten werden
  nicht abgebrochen), mit einem Feld `grund` = `anzeige_offline`. Die sales-ui zeigt sie als
  „Abgebrochen – Anzeige offline (410)“ mit dem Link „Anzeige ↗“.
- **Aufgeklappte Karte:** eine kleine Zeile mit dem letzten Prüfergebnis, z. B. „Anzeige online
  (geprüft 09:12)“ oder, nach dem ersten `weg`, „Anzeige meldet 410 – zweite Prüfung ab 15:12“.
  Nicht in der Zeile (die bleibt kurz).
- **Tagesübersicht (Mail an Felix):** eine Zeile mit der Zahl der heute abgebrochenen
  Bewerbungen, wenn es welche gab. Die Tagesübersicht geht nur mit `BEWERBUNG_AUTONOM=an` raus
  (`betrieb.py:1059-1071`, heute an); ohne sie steht der Abbruch nur im Verlauf.
- Teil 2 berührt darum auch sales-claw: Prüfzeile in der aufgeklappten Karte, Markierung der
  Portal-Zeile, Verlauf-Zeile mit Grund. Die sales-ui muss mit einer Zentrale ohne diese Felder
  weiter laufen (fehlt das Feld, fehlt die Zeile).

### 6.6 Speicher

Neue Tabelle für die Prüfungen (Migration Schema 14): je Prüfung eine Zeile mit Bewerbung,
Fassung, geprüfter Adresse, Zeitpunkt, Ergebnis (`online`/`weg`/`unklar`) und Code
(HTTP-Status oder Fehlerklasse). Nur anhängen; die jüngsten Zeilen entscheiden.

**Rückweg:** Die Healthchecks verlangen genau die passende Schema-Version (`web.py:257`,
`control/cli.py:266`, `agent_dienst.py:761`); ein Image für Schema 13 meldet auf 14 einen 503.
Der Rückweg ist darum wie bei früheren Migrationen: Sicherung der Datenbank vor dem Umschalten,
zurück = Sicherung einspielen + altes Image.

### 6.7 Die 7-Tage-Regel entfällt

Heute lehnt `autonomie.autonom_schritt` (Teil `verfall`, läuft auch bei Not-Aus) eine Bewerbung
ab, deren offene Fragen seit `FRAGEN_VERFALL` = 7 Tagen unbeantwortet sind
(`freigaben.autonom_ablehnen`, Ereignis `autonom.verfallen`). Das widerspricht „bleiben, bis sie
verworfen werden“ und entfällt (Felix, 21.11.):
- Der Teil `verfall` läuft nicht mehr; nichts lehnt eine Bewerbung wegen Zeit ab.
- Die Pult-API liefert `autonom.verfaellt_am` weiter als Schlüssel, aber immer leer, damit eine
  ältere sales-ui nicht bricht; die Karte zeigt dann „Wartet auf deine Antworten“ ohne Datum (das
  kann sie schon). Die Tagesübersicht nennt kein „verfällt am“ mehr.
- Alte Ereignisse `autonom.verfallen` bleiben lesbar (Verlauf, Tagesübersicht des Tages).
- Gehört zu Teil 2 (Zentrale). Messung 21.11.: Keine der 7 offenen Unterlagen-Karten ist
  autonom (`nicht_autonom`), die Regel greift also bis zum Ausrollen bei keiner.
- Ob `autonom_ablehnen` entfällt oder zur Grundlage des Abbruchs aus §6.4 wird, entscheidet der
  Bauende.

## 7. Einschränkungen

- Keine Zugangsdaten in Dateien, Konfiguration oder Commits; keine neuen Geheimnisse nötig.
- Keine CAPTCHA-Umgehung, keine Bot-Tarnung: Die Abfrage nennt sich ehrlich (User-Agent) und
  nimmt hin, wenn eine Seite sperrt (`unklar`).
- Felix' Wortlaut auf der Seite: Deutsch, kurz, keine Fachwörter.
- Zwei Repos, Feature-Zweige, Ausrollen je Teil nur mit Felix' OK (Board-Claim vor VM-Arbeit).

## 8. Dem Bauenden überlassen

- Genaue Wörter des kurzen Stands je Zustand (innerhalb der Beispiele in §5 und der vorhandenen
  Worttabellen).
- Name und Spalten der neuen Tabelle, Name des Moduls (Vorschlag `anzeige_pruefung.py`), wie der
  austauschbare Abrufer für Tests ohne Netz aussieht (wie in `impressum.py`).
- Wo genau im Tick der Schritt läuft (Vorschlag: am Ende, neben `portal_schritt` und
  `antworten_pflegen`).
- Das CSS der Zeile.
