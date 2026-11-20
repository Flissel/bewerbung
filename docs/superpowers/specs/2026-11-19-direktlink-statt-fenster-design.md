# Direktlink statt Fenster – Design

Stand 19.11.2026. Repos: `bewerbung` (Worker, Zentrale, Pult-API, Container) und `sales-claw`
(Pult-Karte in `sales-mcp/ui_freigabe_bewerbung.py`, Relay `sales-mcp/ui_portal_fenster.py`).
Löst ab bzw. ändert: `2026-11-09-portal-abgabe-design.md` (Fenster, §6.4, §8, §13),
`2026-11-14-portal-selbst-fenster-design.md` (Selbst-Fenster), den Not-Aus-Teil des Portal-Wegs.
Nicht-Ziel aus `2026-11-15-anschreiben-feedback-schleife-design.md` §3 („Fenster/VNC ausbauen,
Direktlink … eigenes Vorhaben direkt danach“, Felix: „ganz loswerden“).

## 1. Anlass und Ziel

Bei Portal-Bewerbungen schickt Felix immer selbst ab. Das Fenster (Chromium im Container, per VNC
über die sales-ui gezeigt) war dafür gedacht, ist aber der unzuverlässigste Teil: BJAK (Ashby)
lud im Bot-Browser nicht, der Bot fand kein Formular, und die Karte führte Felix nur zur Anzeige
bei arbeitnow statt zum Formular. Dazu zeigt die Karte „Bot bereitet vor …“, auch wenn der
Not-Aus den Bot anhält, ohne den Grund zu nennen.

**Ziel:** Felix bewirbt sich selbst, mit einem Klick direkt im echten Bewerbungsformular, und hat
alles daneben: PDF, die Feldtabelle mit vorbereiteten Antworten zum Kopieren, oder den Grund,
warum es keine gibt. Er wartet nie auf ein Fenster.

## 2. Entscheidungen von Felix (19.11.)

- **B:** Der Bot-Browser bleibt, öffnet das Formular aber **nur zum Lesen**: Felder lesen,
  Antworten vorbereiten, bei Lücken fragen. Er füllt nichts, schickt nichts ab, es gibt kein
  Fenster. (Verworfen: A = Bot-Browser ganz weg, nur Link + PDF + Standardangaben.)
- **Weg 2, zwei Schritte:** Schritt A bringt alles, was Felix merkt; Schritt B räumt den übrigen
  Fenster-Code weg. Je eigenes Ausrollen mit Felix' OK. (Verworfen: Weg 1 = alles in einem Zug;
  Weg 3 = neuer Leser von Grund auf, weil er Cookie-Ablehnen, Felderkennung und Bot-Fallen-
  Erkennung neu bauen müsste.)
- **Not-Aus:** stoppt alles, was etwas abschickt, **nicht das Lesen**. Der Bot liest Formulare
  auch bei gesetztem Not-Aus (wie Hermes beim Überarbeiten, Feedback-Spec Z. 69).
- **Meine Empfehlungen (20.11., Felix fragte danach; gelten mit seiner Freigabe dieses
  Entwurfs):** Auch das Verbuchen von „Habe ich selbst abgeschickt“ läuft bei Not-Aus, weil es
  nichts verschickt (§6). Alte Karten (BJAK, Denk Pharma) werden nicht neu gelesen; kein
  „Neu lesen“-Knopf (§6).
- **Kartentext** während des Überarbeitens wird: „Gibst du jetzt frei, gilt Fassung N. Hermes'
  neue Fassung wird dann verworfen.“ (N = die angezeigte Fassung).
- **Gestrichen:** „Begründung von Hermes wiederholt das Feedback“ – nicht belegt
  (`feedback.umgesetzt.grund` ist bei BJAK leer; „Was ist neu“ rechnet die Zentrale per Vergleich).

## 3. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele**
- Karte zeigt kurz nach der Unterlagen-Freigabe den Direktlink zum Formular (Ziel des
  Bewerbungslinks der Anzeige, nach Weiterleitungen), auch wenn das Formular selbst nicht lädt.
- Karte zeigt die Feldtabelle (Feld / Wert / Quelle) zum Kopieren, sobald der Bot gelesen hat.
- Karte nennt immer einen Grund, wenn keine Tabelle kommt oder der Bot nicht läuft.
- Rückfragen des Bots (Gehalt, Eintritt, Arbeitserlaubnis, Sensibles) bleiben: Felix antwortet in
  der Karte, die Antworten landen in der Tabelle.
- Abschluss wie heute: „Habe ich selbst abgeschickt“ oder „Nicht bewerben“.

**Nicht-Ziele**
- Der Bot füllt kein Formular aus, auch nicht zur Vorschau, und klickt nie Absenden.
- Keine neuen Stellenquellen, keine Änderung am Anschreiben-Ablauf oder an der Feedback-Schleife.
- Kein automatisches Absenden später „wenn es stabil ist“ – das wäre ein eigenes Vorhaben.

**Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch geht)**
- Ein Link, der an den falschen Ort führt (falsche Firma, Such- oder Login-Seite statt Formular)
  und als „Bewerbungsformular“ beschriftet ist. Im Zweifel nur „Anzeige ↗“.
- Eine Karte, die wieder „wartet“ ohne Grund.
- Der Bot umgeht CAPTCHA, Anmeldung oder Bot-Fallen, um doch Felder zu lesen.

## 4. Was Felix sieht (nach Schritt A)

```
Bjak – Applied AI Engineer · Fassung 2 · Score 4,0
Zum Bewerbungsformular ↗   Bewerbung als PDF   Anzeige ↗
Angaben zum Kopieren:
  Feld                 Wert          Quelle
  English level        ca. C1        deine Antwort
  Salary expectation   …             Standardwert
– oder –  Formular nicht gelesen: CAPTCHA. Deine Angaben: Gehalt …, Eintritt …, Arbeitserlaubnis …
Der Bot schickt hier nichts ab.
[Habe ich selbst abgeschickt]  [Nicht bewerben]   Feedback zu Fassung 2 …
```

Je Zustand des Portal-Laufs:

| Zustand | Karte |
|---|---|
| `wartet_auf_worker` | „Bot liest das Formular …“, PDF, Anzeige. Ist das Lebenszeichen des Workers älter als 10 min oder fehlt: „Bot läuft nicht (seit …)“ statt „liest“. Nie „bereitet vor“. |
| `frage_offen` | Fragen mit Antwortfeldern (wie heute), dazu Direktlink, PDF. |
| `bereit` | Direktlink, PDF, Feldtabelle, Hinweis „Der Bot schickt hier nichts ab“, Abschlussknöpfe. Kein „Fenster öffnen“. |
| `selbst_bewerben` | Grund in Worten (CAPTCHA, Anmeldung nötig, Bot-Falle, Seite lädt nicht, Formular nicht gefunden, Browser abgestürzt, von Felix gewählt), Direktlink falls bekannt sonst nur Anzeige, PDF, „Deine Angaben“ (Standardwerte + Antworten dieser Bewerbung), Abschlussknöpfe. Kein „Selbst-Fenster“, kein „Jetzt ausfüllen“. |
| `offline` | wie heute (Anzeige weg). |
| `abgeschickt`, `verworfen` | wie heute. |

**Beschriftung des Links** (Annahme A1, §14): Die vom Worker gemeldete Adresse muss immer https
sein, darf nicht auf `VERBOTENE_HOSTS` liegen und wird escaped wie heute `formular_url`. Dann:
- **„Zum Bewerbungsformular ↗“** nur, wenn (a) der Bot auf genau dieser Seite ein Formular
  erkannt hat (`_ist_formular` bzw. Felder gelesen), oder (b) der Host ein bekanntes
  Bewerbungssystem ist (`_BEKANNTE_HOSTS`, erweitert um mindestens `jobs.ashbyhq.com`). Ein
  Hindernis dort (CAPTCHA, Anmeldung) ändert die Beschriftung nicht, der Grund steht daneben.
- **„Bewerbungslink der Anzeige ↗ (host)“** sonst (anderer Host als die Anzeige, aber weder
  Formular erkannt noch bekanntes System). Keine Prüfung auf Firmennamen.
- **nur „Anzeige ↗“**, wenn keine Adresse gemeldet wurde.
Der Worker meldet dafür neben `formular_adresse` die Art (`formular`, `system`, `link`).
Der Knopf „Selbst bewerben“ bleibt (setzt `selbst_bewerben`, Grund `felix`), ist aber kaum noch
nötig. „Habe ich selbst abgeschickt“ (`portal/ausgang` „raus“) muss künftig auch aus `bereit`
gehen (heute nur aus `unklar` und `selbst_bewerben`, `pult.py` Z. 895).

## 5. Bot (Portal-Worker) nach Schritt A

**Vorbereiten** (`Worker.vorbereiten`) wird zum reinen Lesen:
1. Anzeige laden, Cookie-Banner nur ablehnen (`cookie_sparsam`, unverändert).
2. Formular suchen (`portale.finde_formular`). Dabei die **Formular-Adresse** festhalten: die
   Adresse, auf der das Formular steht, oder – wenn es nicht erkannt wird – das Ziel des
   Bewerbungslinks nach Weiterleitungen, sofern es auf einem anderen Host als die Anzeige liegt
   (etwa arbeitnow `…/apply` → `jobs.ashbyhq.com/…/application`). Das gilt auch, wenn die
   Zielseite nicht lädt oder ein Hindernis zeigt.
3. Felder lesen, Plan rechnen (`fuellplan.plane`) – **ohne** `_fuellen`/`fuelle_seite`, ohne
   Warten auf Nachladen, **ohne Bild**.
4. Genau eine Meldung: `vorbereitet` (mit `feldtabelle`, `fragen`, `hindernis`,
   `formular_adresse`), oder `selbst_bewerben` (mit `fehler`, `hindernis`, und
   `formular_adresse`, falls bekannt), oder `offline`.

**Sperre:** bleibt im Vorbereiten wie heute zu (nur GET/HEAD/OPTIONS) und wird nie mehr geöffnet,
weil es kein Fenster gibt. `rest_nach_freigabe` entfällt (gab es nur wegen des Füllens).

**Not-Aus:** `Worker.schritt` hält bei `not_aus_gesetzt` nicht mehr an; Vorbereiten läuft weiter.
Der Not-Aus-Spiegel in den Auftragsordner (`portal_schritt`) bleibt in Schritt A stehen (harmlos),
fällt in Schritt B weg.

**Befehle** `oeffnen`, `selbst_oeffnen`, `fuellen`: Der Worker führt sie in Schritt A nicht mehr
aus. Kommt doch einer (alter Befehl im Ordner), meldet er `abgelehnt` mit `fenster_entfernt` bzw.
`sitzung_ende` und öffnet nichts. `beenden` bleibt gültig.

**Protokoll:** `MeldungV1` bekommt ein optionales Feld `formular_adresse` (https, max. 2000,
gleiche Prüfung wie `formular_url`). Neue Meldungen mit Fenster-Arten schreibt der Worker nicht
mehr; die Literal-Werte bleiben bis Schritt B lesbar (alte Meldungen im Ordner).

## 6. Zentrale und Pult-API (Schritt A)

- `portal_laeufe`: neue Spalten `formular_adresse` und `formular_adresse_art` (je TEXT NULL; die
  Art braucht §4), gesetzt aus der Meldung, nur wenn sie die Prüfungen besteht. Schema-Migration
  12 → 13 (nur hinzufügen, keine Umbenennung). Nachtrag 20.11. aus dem Bauplan.
- Pult-Daten (`pult_daten`): liefern `formular_adresse`, Lebenszeichen-Alter des Workers, den
  Grund (`selbst_grund`/`hindernis`/`fehler`) und die „Deine Angaben“-Werte für `selbst_bewerben`:
  Standardwerte (`gehalt`, `eintritt`, `arbeitserlaubnis`), Felix' Antworten auf Fragen des Bots
  (`portal_laeufe.antworten`) und seine Antworten aus der Prüfnotiz (`fakten.antwort`, etwa
  Englisch „ca. C1“), je mit Quelle. Kein Feldwert ins Log.
- Pult-Routen `portal/fenster`, `portal/fenster-selbst`, `portal/fuellen`, `GET /portal/fenster`
  und `portal/bild.png`: antworten 410 „Fenster entfernt“. `portal/beenden` nur noch, um alte
  Sitzungen zu schließen. `antworten`, `ausgang`, `selbst`, `am-pc`, `nicht-bewerben`,
  `bewerbung.pdf` bleiben.
- Übergänge: `bereit` und `selbst_bewerben` führen nicht mehr nach `fenster_angefragt`.
- **Alte Läufe beim Ausrollen:** `fenster_angefragt` bekommt beim ersten Tick `beenden` und geht
  auf `bereit` (falls Feldtabelle da) sonst `selbst_bewerben`. `im_fenster` bekommt `beenden` und
  geht nach der bestehenden Regel auf `unklar` (Felix könnte schon abgeschickt haben). `unklar`
  bleibt `unklar` (Felix entscheidet per „abgeschickt“/„nicht bewerben“ wie heute).
- **Not-Aus-Tor im Tick** (`betrieb.py` Z. 959-963): Heute läuft `runtime.tick` nicht, wenn der
  Not-Aus an ist und als Nächstes ein `send.approve` käme. „Habe ich selbst abgeschickt“ verbucht
  über `abgeschickt_verbuchen` → `versand_freigeben_ohne_token` (`kanal="portal"`) genau so ein
  `send.approve`; bei Not-Aus bliebe es vorn liegen und hielte die ganze Schlange an (auch neue
  Unterlagen-Freigaben, also auch das Lesen neuer Läufe). Neu: Ein `send.approve`, dessen Ziel
  der Portal-Weg ist (`PortalUebergabe.send_once`, schickt nichts), geht auch bei Not-Aus durch.
  Mail-Versand bleibt gestoppt. Im Zweifel (Ziel nicht eindeutig lesbar) gilt es als Mail und
  bleibt stehen. Begründung: Felix' Regel „Not-Aus stoppt alles, was etwas abschickt“.
- **Bestehende Läufe** werden nicht neu gelesen (meine Empfehlung 20.11., gilt mit Felix'
  Freigabe dieses Entwurfs): Läufe ohne
  `formular_adresse` zeigen „Anzeige ↗“. Kein Knopf „Formular neu lesen“ in Schritt A.
- Betriebsdoku (`betrieb.py`, Portal-Teil von `portal_weg.py`): Not-Aus stoppt Mail-Versand;
  Lesen und das Verbuchen von Felix' eigener Portal-Bewerbung laufen weiter.

## 7. sales-claw (Schritt A)

- Portal-Karte nach §4: Direktlink, Grund-Texte, „Deine Angaben“, Lebenszeichen-Hinweis.
- Entfernt aus der Karte: „Fenster öffnen“, „Fenster trotzdem hier öffnen“, „Selbst-Fenster“,
  „Jetzt ausfüllen“, „Beenden“ (für Fenster), das Bild.
- Relay `ui_portal_fenster.py`: Route antwortet 410, wird in Schritt B gelöscht.
- Text während des Überarbeitens nach §2, nur auf der Unterlagen-Karte (dort gibt es „Freigeben“).
  Die Portal-Karte hat keinen Freigabe-Knopf und zeigt während des Überarbeitens nur
  „Hermes überarbeitet Fassung N …“ ohne diesen Satz.

## 8. Container und Deploy (Schritt A)

- `container/Dockerfile`, `entrypoint.sh`: x11vnc und websockify raus, `EXPOSE 6080` raus.
  Xvfb + Chromium bleiben wie heute (kein Wechsel auf headless: so ändert sich am Verhalten der
  Seiten nichts).
- Healthcheck des Dienstes `portal` (Compose Z. 561 prüft Port 6080): neu über das Lebenszeichen
  (`lebenszeichen.json` höchstens 8 min alt; Nachtrag 20.11.: ein Vorbereiten kann die Schleife bis ~7,5 min blockieren, mit den Compose-retries 3 × 30 s bleibt ein toter Worker unter der 10-min-Grenze der Karte).
- `PORTAL_FENSTER_SCHLUESSEL` wird nicht mehr gelesen; Variable, Netz `bewerbung-fenster` und
  `fenster-netz-anlegen.sh` bleiben bis Schritt B stehen.

## 9. Schritt B: Aufräumen (eigenes Ausrollen, für Felix ohne sichtbare Änderung)

- Worker: Fenster-, Selbst-Fenster-, Füll- und Absende-Erkennungscode raus (`_oeffnen`,
  `_selbst_*`, `_fuellen`, Balken, `absenden.py`-Teile, `browser.fuelle_seite`, Zustand
  `absendung_offen`/`erfolg`, Nachlauf), Befehls-Arten außer `beenden`.
- Zentrale: Zustände `fenster_angefragt`, `im_fenster` und Modus/Phasen des Selbst-Fensters aus
  Ablauf und Prüfungen; Zeitgrenze und Worker-weg nur noch, wo sie ohne Fenster Sinn ergeben;
  Not-Aus-Spiegel in den Auftragsordner. Schema: Werte in CHECK erst entfernen, wenn kein Lauf sie
  mehr hat (sonst stehen lassen und dokumentieren).
- Deploy: Variable `PORTAL_FENSTER_SCHLUESSEL` aus Compose, Netz `bewerbung-fenster`,
  `fenster_auth.py`, sales-claw Relay und `fenster-netz-anlegen.sh`. Das Geheimnis in bot.env
  entfernt Felix bzw. ein Skript, ohne den Wert anzuzeigen.

## 10. Grenzen, die bleiben

- Der Bot klickt nie Absenden, setzt nie das AGB-Häkchen, umgeht kein CAPTCHA, keine Anmeldung,
  keine Bot-Falle. Cookie-Banner: nur ablehnen.
- Kein LinkedIn, StepStone, Indeed (`VERBOTENE_HOSTS`, netzseitige Sperre am Portal-Subnetz).
  Eine Formular-Adresse auf einem verbotenen Host wird verworfen.
- Logs nennen Lauf-IDs, Codes und Hosts, nie Feldwerte, Antworten oder Query-Strings.
- Keine Geheimnisse in Dateien, Configs oder Commits.

## 11. Ausrollen

Wie bisher: Sicherung (`zentrale.sqlite3`, Artefakte), Image-Tags `*-vor-direktlink`,
Probe-Migration 12 → 13 auf einer Kopie, dann Schritt für Schritt je mit Felix' OK, alle
Zentrale-Dienste in einem `up -d` neu (sonst 503 bis zur Migration, R23 der Feedback-Schleife),
sales-claw per `update.sh`. Schritt B erst, wenn Schritt A ein paar echte Bewerbungen lang
lief und Felix OK gibt.

## 12. Abnahme Schritt A

- BJAK-Fall: arbeitnow-Anzeige → Formular-Adresse `jobs.ashbyhq.com/…/application`, auch wenn
  die Ashby-Seite nicht rendert; Karte zeigt „Zum Bewerbungsformular ↗“ und den Grund. Belegt am
  19.11. per einfachem Abruf: Die Anzeige trägt einen Link `…/108044/apply` (Titel „Apply for
  Applied AI Engineer - AI Finance Agent“, darin ein Knopf), und `…/apply` antwortet mit HTTP 302
  auf `https://jobs.ashbyhq.com/bjakcareer/<id>/application?utm_source=arbeitnow.com&ref=arbeitnow.com`.
  Testdaten: eine kleine nachgebaute Seite mit derselben Link-Form (keine Kopie der echten Seite)
  und ein Fake-Server, der `/apply` per 302 weiterleitet.
- Formular erkannt: Feldtabelle mit Quellen, keine einzige Eingabe in der Seite (Test: kein
  `fill`/`set_input_files`/Klick auf Formularelemente während des Vorbereitens).
- Not-Aus an: Lauf wird trotzdem gelesen; Mail-Versand bleibt gestoppt; „Habe ich selbst
  abgeschickt“ wird verbucht und die Schlange läuft danach weiter (neue Unterlagen-Freigabe wird
  übergeben); ein Mail-`send.approve` vorn hält sie weiterhin an.
- Worker aus: Karte sagt nach 10 min „Bot läuft nicht“.
- Fenster-Routen: 410; Karte ohne Fenster-Knöpfe.
- Live: eine echte Portal-Bewerbung bis „Habe ich selbst abgeschickt“ (Felix schickt ab).

## 13. Dem Bauenden überlassen

- Wie die Formular-Adresse technisch gefunden wird (Navigation im Bot-Browser unter der Sperre
  oder ein zusätzlicher HTTP-Schritt im Worker mit denselben Host- und Adressprüfungen wie die
  Sperre), solange §5.2 und §10 gelten. Empfehlung: im Browser, weil die Sperre dort schon gilt.
- Erkennung von Bewerbungslinks, die nur „Apply“ heißen oder auf `/apply` enden (arbeitnow).
- Genauer Wortlaut der Grund-Texte auf der Karte.
- Ob `wartet_auf_worker` ein eigenes „liest gerade“ braucht oder das Lebenszeichen reicht.

## 14. Meine Annahmen (von Felix zu prüfen)

- A1: Beschriftung des Links in drei Stufen (§4); „Zum Bewerbungsformular“ nur bei erkanntem
  Formular oder bekanntem Bewerbungssystem.
- Kein Bild mehr auf der Karte (ein Bild vom leeren Formular bringt wenig).
- „Deine Angaben“ (Standardwerte + beide Arten von Antworten) auch dann, wenn der Bot nicht
  lesen konnte.
- Xvfb + sichtbarer Chromium bleiben, nur VNC fällt weg.
- Alte Fenster-Läufe: `fenster_angefragt` → `bereit`/`selbst_bewerben`, `im_fenster` → `unklar`.
