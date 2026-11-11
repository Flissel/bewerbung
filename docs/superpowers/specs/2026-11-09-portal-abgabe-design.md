# Portal-Abgabe: Der Bot füllt aus, Felix schickt ab

Entwurf, 2026-11-09. Im Gespräch mit Felix abgestimmt (08./09.11.2026), dazu ein
Wegwerf-Testlauf mit einer echten arbeitnow-Anzeige (Neurawork), bei dem nichts
abgeschickt wurde. Was im Testlauf gelernt wurde, steht in §9.

Mit „meine Entscheidung" markierte Punkte hat Claude festgelegt, nicht Felix
(Liste in §13).

## 1. Ziel und Warum

Heute schickt der Bot keine Portal-Bewerbung ab (`autonomie.nicht_autonom("portal")`).
Bei 21 Portal-Karten (Stand 08.11.2026) heißt das: Felix sucht für jede Karte
das Formular, tippt seine Daten ab und lädt die PDF hoch. Das ist der Engpass.

Ziel: Der Bot erledigt alles bis kurz vor dem Absenden. Felix tut je
Portal-Bewerbung höchstens das, was ein Mensch tun muss: ein Hindernis lösen
(Anmeldung, CAPTCHA), das AGB-Häkchen setzen und absenden. Gibt es kein
Hindernis, reicht ein Ja im Pult, und der Bot schickt selbst ab.

Erfolg heißt:
- Eine fertig vorbereitete Portal-Bewerbung kostet Felix am PC unter einer
  Minute.
- Die Karte zeigt danach verlässlich „abgeschickt" oder „fehlgeschlagen". „Unklar"
  gibt es nur, wenn der Ausgang wirklich nicht feststellbar war, und dann
  entscheidet Felix.

## 2. Festlegungen des Nutzers

| Datum | Festlegung |
|---|---|
| 08.11.2026 | Der Bot soll Portal-Bewerbungen abgeben. Bei CAPTCHA und Login greift Felix von Hand ein. |
| 08.11.2026 | Portal-Konten hängen an Felix' Versandkonto. Felix legt sie selbst an, am PC. |
| 08.11.2026 | Bot-Fallen werden **respektiert, nicht umgangen**. Bei arbeitnow klickt Felix selbst auf Absenden. Option für später: arbeitnow um Erlaubnis oder eine Schnittstelle bitten. |
| 08.11.2026 | Bedienung meist am PC, gern auch am Handy. |
| 09.11.2026 | Testlauf am Handy: Das Fernfenster ist „kaum zu bedienen". **Am Handy gibt es kein Fernfenster.** |
| 09.11.2026 | Testlauf am PC: „prinzipiell ganz okay". |
| 09.11.2026 | Der Ablauf in §5 ist bestätigt. |
| 09.11.2026 | In Formulare kommt die Versandadresse. Sie gehört Felix und passt, auch wenn Briefkopf und Lebenslauf eine andere Adresse von ihm zeigen. |
| 09.11.2026 | **Testphase:** Es werden echte Menschen angeschrieben, erst muss alles passen. Der Weg zur Produktion geht schrittweise. |
| 09.11.2026 | Die Portal-Karten vom Oktober sind erledigt (abgegeben oder zurückgewiesen). **Keine Übernahme alter Karten**, der neue Ablauf startet mit neuen Karten. |
| 09.11.2026 | **Die Abgabe macht Felix zusammen mit dem Bot, über die Sales-UI.** Das Fenster öffnet sich im Bewerbungs-Tab der Freigaben. Die Freigaben bekommen Tabs je Kategorie, und Bewerbung ist ein eigener Tab, weil eine eigene Pipeline. Die Tabs sind ein eigener Entwurf in sales-claw, siehe §15. |
| 09.11.2026 | **Entwurf freigegeben**, einschließlich der Entscheidungen in §13 („Okay", nachdem die Kernpunkte im Chat vorgelegt waren). |

Weiter gültig:
- **Inhalt:** Nichts erfinden. Keinen Abschluss behaupten. Keine Steuerungstechnik (SPS) in Profil oder Briefe.
- **Geheimnisse und Konten:** Der Agent sieht und tippt keine Passwörter und legt keine Konten an. Zugangsdaten stehen in keiner Datei.
- **Bot-Schutz:** Keine CAPTCHA-Umgehung und keine Tarnung gegen Bot-Erkennung.
- **Plattformen:** Kein LinkedIn, kein StepStone, kein Indeed.

## 3. Wogegen entworfen wird

- **Ein getarnter Bot.** Dazu zählt:
  - Fingerabdruck fälschen oder `navigator.webdriver` verstecken;
  - Honeypot-Felder gezielt meiden, um eine Falle zu überlisten;
  - CAPTCHA-Löser einsetzen;
  - den Chromium-Hinweis „wird von automatisierter Software gesteuert" entfernen.

  Das ist ein **Anti-Ziel**: Selbst wenn es funktioniert, ist es ein Fehlschlag. Der Bot füllt nur sichtbare Felder, weil das sein normales Verhalten ist. Er reagiert nicht gezielt auf Fallen.
- **Eine Bewerbung, die rausgeht, ohne dass Felix genau diese Fassung gesehen
  hat.** Jedes Absenden braucht entweder Felix' Ja zur Fassung oder Felix'
  eigenen Klick.
- **Unklarer Ausgang.** Felix klickt, und niemand weiß, ob es ankam. Im
  Testlauf zeigte die Seite bei einer abgefangenen Absende-Anfrage *keine*
  Fehlermeldung. Daraus folgen doppelte Bewerbungen oder verlorene.
- **Fremder Text als Anweisung.** Formularseiten sind Fremdtext. Es bleibt bei
  der einen Modellstelle (Feldzuordnung) ohne Werkzeuge
  (`portal/zuordnung.py`).
- **Felix' Portal-Sitzungen in falschen Händen.** Das Browserprofil enthält nach
  der ersten Anmeldung Felix' Sitzungen bei Portalen.

## 4. Portalarten und welcher Weg gilt

Erkundung der 14 erreichbaren Portal-Karten am 08.11.2026:

| Art | Beispiele aus der Erkundung | Hindernis | Weg |
|---|---|---|---|
| Formular ohne Hindernis | Max Planck (Umantis) | – | **Ja im Pult** → der Bot schickt ab |
| Formular mit Bot-Falle | arbeitnow/JOIN-Kurzformular (Neurawork, WAITS, MAIA, CHAPTERS, innovIT) | Honeypot, Zeitstempel | **Felix im Fenster**: Häkchen, Absenden |
| Formular mit CAPTCHA | Ashby (Cosuno, Se3, Camunda), Recruitee (Ananda, ML Reply, ATZ) | sichtbar oder unsichtbar | **Felix im Fenster**: CAPTCHA, Absenden |
| Konto nötig | Workday-artige, Apple (Apple ID) | Anmeldung | Erstes Mal: Felix legt das Konto im Fenster an. Danach wie oben, die Sitzung bleibt im Profil. |
| Sperre schon beim Laden | HeyJobs (MONTANA) | Bot-Block | kein Fenster: **selbst bewerben** (PDF + Link) |
| Anzeige offline | 7 Karten | – | Karte zur Archivierung vorschlagen |

Die Tabelle beschreibt, was zu erwarten ist. Sie ist keine feste Liste. Die Art
erkennt der Worker je Lauf (`browser.pruefe_hindernisse` erweitert um
Bot-Fallen-Merkmale). Was er nicht sicher einordnen kann, behandelt er wie
„Felix im Fenster". Den Weg „Ja im Pult, der Bot schickt ab" gibt es nur, wenn
kein Hindernis erkannt wurde.

## 5. Der Ablauf (mit Felix abgestimmt)

1. **Unterlagen freigeben** im Pult, wie heute. Der bestehende Zustandsautomat
   reserviert danach den `portal_prepare`-Effekt (`control/runtime.py`).
2. **Der Bot bereitet vor** (Effekt `portal_prepare`, Container
   `bewerbung-portal`):
   - Er findet das Formular (`aufloesen.finde_formular`).
   - Er beantwortet die Cookie-Abfrage sparsam: Nur Notwendiges erlauben, nie „Alle akzeptieren". Die Wahl bleibt im Profil.
   - Er liest die Felder, ordnet sie zu und baut den Füllplan.
   - Gesperrte Felder behandelt er nach der Regel vom 09.10. (`2026-10-09-bewerbungs-bot-design.md` §2 und §6.3). Er rät nie. Die Regel zieht `fuellplan.py` heute noch nicht nach, das gehört zum Bau:
     - Gehalt, Eintrittsdatum und Arbeitserlaubnis füllt er aus `standardwerte.yaml`. Fehlt der Wert bei einem Pflichtfeld, fragt er im Pult. Felix' Antwort gilt für diese Bewerbung. Mit „Als Standardwert merken" landet sie in `standardwerte.yaml` (meine Entscheidung).
     - Geschlecht, Herkunft, Behinderung und Veteranenstatus füllt er nie aus Standardwerten. Bietet das Formular „keine Angabe", wählt er das. Sonst fragt er im Pult, und die Antwort gilt nur für diese Bewerbung und wird nie gespeichert.
   - Er lädt die Unterlagen hoch (§7).
   - Er holt das ganze Formular samt Häkchen und Absenden-Knopf ins Bild und macht ein Bild davon.

   Das AGB-Häkchen setzt er **nie**, denn die AGB zu akzeptieren ist Felix' Sache. Über die ganze Vorbereitung bleibt jede Anfrage gesperrt, die etwas abschicken könnte (§6.3). Danach meldet er `portal_prepared` → `wartet_auf_absendefreigabe`.
3. **Die Karte im Pult** zeigt:
   - „Bereit", das Bild, die Feldtabelle (Feld → Wert) und die erkannte Hindernisart;
   - Knöpfe je nach Art: „Ja, abschicken" (nur ohne Hindernis), „Am PC im Fenster erledigen", „Selbst bewerben".
4. **Absenden.** In der Testphase gibt es kein Alleine-Abschicken (meine Lesart
   von „mit dem User zusammen"): Auch ohne Hindernis öffnet Felix das Fenster
   und klickt selbst. Der Ja-Weg unten ist gebaut, steht aber hinter einem
   Schalter im Pult, der aus ist, bis Felix ihn einschaltet.
   - **Ohne Hindernis (nur bei eingeschaltetem Schalter):** Felix sagt Ja. Das ist die Absendefreigabe nach dem bestehenden Protokoll, gebunden an Fassung, Hash und Lauf (`lauf.py`, `freigaben.py`). Der Worker lädt das Formular neu, füllt es erneut, prüft die Feldtabelle gegen die freigegebene und klickt Absenden.
   - **Mit Hindernis:** Felix klickt am PC auf „Im Fenster erledigen". Das zählt als Absendefreigabe für diese Fassung. Der Worker füllt das Formular im Fenster frisch, hebt die Sperre auf und **rührt die Seite danach nicht mehr an**. Ab jetzt hat Felix die Seite: Login, CAPTCHA, Häkchen, Absenden.
5. **Ergebnis:** Der Worker liest den Netzverkehr seines eigenen Browsers mit
   und erkennt die Absende-Anfrage samt Antwort (§6.4). Die Karte geht auf
   „abgeschickt" (mit Zeit und Bild der Seite danach), auf „fehlgeschlagen"
   (mit Grund) oder auf „unklar". Bei „unklar" entscheidet Felix im Pult mit
   „Ist raus" oder „Ist nicht raus". Nie automatisch wiederholen
   (wie `versand_unklar`). Nach dem ersten erfolgreichen Absenden sperrt der
   Worker wieder, damit ein zweiter Klick nichts schickt. Ein gescheitertes
   Absenden lässt die Seite offen zum Korrigieren (§6.3, §6.4).
6. **Handy:** Es gibt kein Fenster. Die Karte zeigt Bild und Knöpfe:
   - **„Ja, abschicken"** (nur ohne Hindernis).
   - **„Am PC erledigen":** Die Karte landet in einer Liste „Am PC".
   - **„Selbst bewerben":** PDF zum Herunterladen, Link zur Originalseite und die Feldwerte zum Kopieren. Danach meldet Felix „Abgeschickt".
7. **Antworten** der Firmen kommen ins Versandpostfach (A1 Eingang, eigener
   Entwurf).

## 6. Das Fenster

### 6.1 Container `bewerbung-portal`

Der Container steht in `container/` (August 2026), war aber nie lauffähig.
Er wird Teil des Compose-Projekts `bewerbung-bot` mit eigenem Volume und eigenem
Netz. Nötig sind, alles im Testlauf belegt:

**Bauen**
- `DEBIAN_FRONTEND=noninteractive`, sonst hängt der Build an tzdata.
- Das Basisimage `playwright/python:v1.47.0-jammy` bringt Python 3.10 mit, das Paket verlangt ≥3.11. Ein Image mit passendem Python wählen. Wie, entscheidet der Bauende.
- Das `playwright`-Paket fehlt im Image und muss gepinnt zur Browserversion hinein.

**Laufen**
- `init: true`: Sonst bleiben Zombies, weil websockify als PID 1 keine Prozesse abräumt.
- `shm_size: 1gb` plus `--disable-dev-shm-usage`. Mit 64 MB `/dev/shm` stürzte der Browser ab, und das Fenster wurde schwarz.
- Startet der Browser nach einem Absturz neu, wird der Lauf wiederhergestellt und neu gefüllt. Im Test dauerte das rund 8 s. `--hide-crash-restore-bubble` gehört dazu.

**Bedienung**
- Tastaturlayout Deutsch (`setxkbmap -layout de -variant nodeadkeys`), sonst kommen keine Umlaute an.
- Querformat 1280×900 für den PC. Die Seite wird nach dem Nachladen der Werbung so gescrollt, dass das Formular in der Mitte steht.

### 6.2 Zugang

- **Das Fenster liegt in der Sales-UI**, eingebettet im Bewerbungs-Tab der Freigaben (Festlegung 09.11.):
  - Es ist nur hinter derselben Anmeldung erreichbar (Rolle `freigeben`).
  - Es bekommt keinen eigenen `tailscale serve`-Port, und es gibt kein Funnel.
  - Das Tailnet allein reicht als Schranke ohnehin nicht. Darin ist auch ein zweites Konto (`macbook-pro-von-ivan`, Stand 09.11.2026). Ohne Anmeldung bekäme dieses Gerät Felix' Portal-Sitzungen und einen Browser, der abschicken kann.
  - Wie noVNC und sein WebSocket durch sales-ui geführt werden, entscheidet der Bauende.
- **Der Knopf zum Fenster** sitzt auf der Karte im Bewerbungs-Tab und ist nur am PC sinnvoll. Am Handy zeigt die Karte ihn nicht. Meine Entscheidung: Erkannt wird das an der Bildschirmbreite, Felix kann es übersteuern.
- **Ein Lauf zur Zeit im Fenster** (meine Entscheidung). Öffnet Felix eine andere Karte, wartet die erste.
- **Neuere noVNC-Version:** jammy liefert 1.0. Meine Entscheidung: eine gepinnte neuere Version, Mausrad und Tastatur sind dort besser.
- **Ein schmaler Balken über der Seite** sagt, was gilt: „Bot füllt aus, Absenden gesperrt" oder „Du bist dran". Der rote TESTLAUF-Balken war nur für den Versuch.
- **Der Chromium-Hinweis** „wird von automatisierter Software gesteuert" bleibt stehen (§3).

### 6.3 Die Sperre

**Grundsatz (meine Entscheidung): Vor der Freigabe verlässt nichts von Felix den
Browser**, auch kein hochgeladener Lebenslauf. Bis zur Absendefreigabe bricht
der Browser jede Anfrage ab, die nicht GET, HEAD oder OPTIONS ist. Ausgenommen
sind die Prüfpfade bekannter Schutzdienste (Cloudflare
`/cdn-cgi/challenge-platform/`, `challenges.cloudflare.com`). Das ist keine
Umgehung, sie werden nur nicht kaputtgemacht.

Manche Portale brauchen solche Anfragen schon zum Anzeigen oder Ausfüllen:
- Formulardaten per POST (Ashby/GraphQL);
- Upload sofort bei der Dateiauswahl;
- mehrstufige Formulare, die bei „Weiter" speichern (vermutlich Umantis, Workday).

Dort bricht das Vorbereiten an dieser Stelle ab. Die Karte zeigt dann:
- die Feldtabelle aus dem Füllplan;
- das Bild, so weit der Bot kam;
- den Hinweis „Rest wird nach der Freigabe ausgefüllt".

Ausgefüllt und hochgeladen wird erst nach dem Ja oder der Übernahme. Beim Ja
geht der Bot die Schritte selbst durch. Prüft er dabei, dass jeder Wert der
freigegebenen Feldtabelle entspricht, und weicht etwas ab (neues Pflichtfeld,
anderer Schritt), hält er an und meldet die Karte als „Im Fenster erledigen".

Im Test wurden so nur Statistik- und Cookie-Anfragen abgefangen und Felix'
Klick auf „Apply" (`POST …/send_application`).

Nach der Freigabe ist die Seite offen. Wieder zu ist sie erst nach einem
**erfolgreichen** Absenden (§6.4) oder wenn die Sitzung endet. Ein
gescheitertes Absenden lässt sie offen: Felix kann im Fenster einen Fehler
korrigieren oder ein CAPTCHA wiederholen und erneut absenden.

### 6.4 Absenden erkennen

Ein Skript, das in jeder Seite läuft, meldet `submit`-Ereignisse von Formularen.
Der Worker ordnet die nächste Nicht-GET-Anfrage an den Formular-Host (oder
dessen bekannten Bewerbungsdienst, etwa JOIN hinter arbeitnow) diesem Absenden
zu und wertet ihre Antwort aus:
- **2xx oder 3xx** → abgeschickt.
- **4xx, 5xx oder abgebrochen** → fehlgeschlagen, mit Statuscode.
- **Keine solche Anfrage** bis Felix das Fenster schließt oder 15 Minuten nach der Übernahme vergehen → unklar.

Vorsicht bei 2xx: Manche Portale antworten auch auf einen Validierungsfehler
mit 200 und einer Fehlerliste im Inhalt. Für jede bekannte Portalart muss die
Erkennung deshalb zwischen „angenommen" und „abgelehnt trotz 200"
unterscheiden. Die genaue Zuordnung je Portalart überlasse ich dem Bauenden.
Sie muss gegen aufgezeichnete Antworten getestet sein (§10).

**Wege aus den Zuständen** (meine Entscheidung). Die Namen der Zustände im
Statusmodell legt der Bauende fest.
- **Gescheitertes Absenden im Fenster:** Die Seite bleibt offen (§6.3), und die Karte zeigt den letzten Fehler.
- **Sitzung endet nach gescheitertem Absenden** (Fenster zu oder 15 min Ruhe): Die Karte geht zurück auf „Bereit", mit dem letzten Fehler. Ein neuer Versuch braucht eine neue Übernahme, also eine neue Freigabe.
- **Sitzung endet ganz ohne erkanntes Absenden:** Die Karte wird „unklar". Vielleicht hat Felix abgeschickt, und die Erkennung hat es verpasst.
- **Gescheitertes Absenden nach Ja im Pult:** Die Karte zeigt „fehlgeschlagen" mit Grund und die Knöpfe „Im Fenster erledigen" und „Selbst bewerben".
- **Unklar:** Felix setzt „Ist raus" (→ abgeschickt) oder „Ist nicht raus" (→ Bereit).
- Nie automatisch wiederholen.

### 6.5 Feldzuordnung und Modell

Meine Entscheidung, nach der Festlegung vom 09.10. („Claude über das Abo,
nicht über API-Schlüssel"):
- **Bekannte Portalarten ohne Modell:** arbeitnow/JOIN, Umantis, Ashby und Recruitee bekommen eine feste Feldzuordnung.
- **Unbekannte Formulare über das Modell:** Nur sie gehen an die eine Modellstelle (`zuordnung.py`). Dafür bekommt `bewerbung-portal` eine **eigene Shim-Instanz in seinem eigenen Netz**. Er hängt nicht im Netz von `agent`, `shim` oder Zentrale, damit ein Browser, der fremde Seiten lädt, keinen Weg zur Datenbank hat.
- **Budget:** Die Aufrufe zählen gegen dasselbe Abo-Kontingent und bekommen eine eigene Tagesgrenze.
- **Kein Ersatzmodell:** Gibt es kein Modell oder ist das Kontingent erschöpft, geht ein unbekanntes Formular auf „Im Fenster erledigen", ohne Vorbefüllung der unklaren Felder.

### 6.6 Browserprofil

Das Profil liegt in einem eigenen Volume nur von `bewerbung-portal`. Es ist
weder in der Datenbank-Sicherung noch in einem anderen Container eingehängt.

Meine Entscheidung: Das Pult bekommt einen Knopf „Portal-Sitzungen löschen".
Er leert das Profil bis auf die Cookie-Wahl. Konten legt Felix im Fenster an,
mit der Versandadresse. Der Agent sieht dabei nichts, und kein Passwort landet
in einer Datei.

## 7. Unterlagen im Formular

- **Eine Datei je Upload-Feld.**
  - Ein Feld (wie bei arbeitnow/JOIN, „CV / Resume"): Anschreiben und Lebenslauf werden zu einer PDF zusammengelegt (`Felix_Baumann_Bewerbung.pdf`). Im Testlauf hing zuerst nur das Anschreiben, das wäre eine unvollständige Bewerbung gewesen.
  - Getrennte Felder: getrennte Dateien.
- **Der Lebenslauf** kommt aus `BEWERBUNG_LEBENSLAUF_VORLAGE`, gerendert wie in `durchsicht.lebenslauf_rendern`.
- **Zeugnisse** gehören nicht zu v1. Fordert ein Pflichtfeld sie an, fragt der Bot im Pult.
- **Datum im Anschreiben:** Die Neurawork-Fassung trug den 15.10.2026, die Abgabe wäre gut drei Wochen später gewesen. Meine Entscheidung: Die Karte zeigt einen Hinweis „Datum im Anschreiben ist N Tage alt", wenn die Abgabe mehr als 7 Tage nach dem Briefdatum liegt. Felix kann dann neu erstellen lassen. Das ist eine neue Fassung mit neuer Freigabe. Automatisch umdatiert wird nicht, weil das den Hash und damit die Freigabe bricht.
- **Fragen der Anzeige ohne eigenes Feld:** Neurawork wollte 3–5 Sätze zu einem KI-Projekt, das Formular hat dafür kein Feld. Solche Bitten gehören ins Anschreiben. Die Prüfnotiz von Hermes soll vermerken, ob sie abgedeckt sind (Neurawork: ja, durch den Sales-Claw-Absatz).

## 8. Fehler und Sonderfälle

| Fall | Reaktion |
|---|---|
| Browser stürzt ab | Neustart, Lauf neu füllen, Karte unverändert |
| Absende-Anfrage 2xx/3xx | `abgeschickt`, Zeit, Bild der Seite danach |
| Absende-Anfrage 4xx/5xx/abgebrochen oder 200 mit Fehlerliste, im Fenster | Seite bleibt offen, Felix korrigiert; Karte zeigt den Fehler |
| Dasselbe nach „Ja im Pult" | `fehlgeschlagen` mit Grund, keine Wiederholung; „Im Fenster erledigen" oder „Selbst bewerben" |
| Kein Absenden erkannt, Sitzung zu Ende | `unklar`, Felix entscheidet im Pult |
| Zweiter Klick nach erfolgreichem Absenden | gesperrt, nichts geht raus |
| Portal braucht POST schon zum Ausfüllen (Upload, „Weiter") | Vorbereiten hält dort an; Rest nach der Freigabe (§6.3) |
| Beim Ja-Weg weicht ein späterer Schritt von der Feldtabelle ab | anhalten, „Im Fenster erledigen" |
| Unbekanntes Formular, kein Modell oder Kontingent erschöpft | „Im Fenster erledigen" ohne Vorbefüllung der unklaren Felder |
| Formular nicht gefunden | „Selbst bewerben" (PDF + Link) |
| Sperre beim Laden (Bot-Block) | „Selbst bewerben", kein zweiter Versuch mit anderen Mitteln |
| Anzeige offline | Archivierung vorschlagen |
| Gesperrtes Pflichtfeld ohne Standardwert | Frage im Pult, Lauf wartet |
| Not-Aus aktiv | kein Vorbereiten, kein Absenden |
| Felix übernimmt, macht aber nichts | nach 15 min Sitzungsende, Fenster wieder gesperrt; Karte `unklar` |

## 9. Was der Testlauf gezeigt hat (08./09.11.2026)

- **Handy:** Das Fernfenster ist kaum bedienbar (Schrift, Scrollen, Tastatur). Daraus folgt §5 Schritt 6.
- **PC:** Nach den Korrekturen in §6.1 bedienbar.
  - Klicken, Scrollen und Tasten gehen.
  - Ein Mausrad-Schritt scrollt etwa eine Textzeile.
  - Umlaute kommen erst mit deutschem Layout an.
- **Container:** Er war in drei Punkten nicht baubar und in zwei Punkten nicht stabil (§6.1).
- **arbeitnow:**
  - Das Formular ist von JOIN.
  - Die Cookie-Abfrage hat keinen „Ablehnen"-Knopf auf der ersten Ebene, nur über „Optionen verwalten".
  - Die Seite zeigt bei abgefangenem Absenden keinen Fehler.
  - Absende-Anfrage: `POST https://www.arbeitnow.com/api/<anzeige>/send_application`.
- **Unterlagen:** Ein Upload-Feld braucht eine zusammengelegte PDF (§7).

Testaufbau: Compose-Projekt `bewerbung-portal-spike`, Dateien unter
`~/bewerbung-bot/spike-portal/` auf der VM. Am 09.11.2026 wurde er abgebaut
(Port aus, Projekt samt Volume entfernt, PDFs gelöscht). Geblieben sind Image
und Dateien als Referenz für den Bau.

## 10. Tests und Abnahme

- **Aufgezeichnete Formularseiten** (arbeitnow/JOIN, Umantis, Ashby, Recruitee):
  - Vorbereiten füllt die erwarteten Felder.
  - Das AGB-Häkchen bleibt leer.
  - Kein Nicht-GET geht vor der Freigabe raus.
- **Absende-Erkennung** gegen aufgezeichnete Antworten:
  - 2xx → abgeschickt;
  - 200 mit Fehlerliste → nicht abgeschickt;
  - 4xx → fehlgeschlagen;
  - nichts → unklar.
- **Vorbereiten ohne Datenabfluss:** Ein mehrstufiges Formular oder ein Upload bei Dateiauswahl hält vor dem ersten Nicht-GET an. Der Lebenslauf hat den Browser vor der Freigabe nicht verlassen.
- **Zugang:** Ohne Anmeldung an sales-ui mit Rolle `freigeben` ist das Fenster nicht erreichbar, auch nicht aus dem Tailnet.
- **Freigabe:**
  - Ohne gültige Freigabe für genau diese Fassung und diesen Lauf öffnet sich die Sperre nicht.
  - Eine geänderte Fassung widerruft die Freigabe.
  - Ein zweiter Klick nach erkanntem Absenden schickt nichts.
- **Container:**
  - Er baut auf der VM aus sauberem Stand.
  - Umlaute kommen an.
  - Ein absichtlich beendeter Browser ist nach Neustart wieder gefüllt.
  - Nach einer Stunde Laufzeit gibt es keine Zombies.
- **Abnahme:** je eine echte Bewerbung auf jedem der beiden Wege. „Felix im Fenster" etwa über arbeitnow, „Ja im Pult" etwa über Max Planck. Felix wählt die Stellen.

## 11. Nicht im Umfang

- CAPTCHA lösen, Tarnung jeder Art, Bot-Fallen gezielt umgehen.
- Konten durch den Bot anlegen oder Passwörter eintippen.
- Fernfenster am Handy.
- Zeugnisse (v1), zugeschnittene Lebensläufe je Stelle.
- Antworten lesen (A1 Eingang, eigener Entwurf).
- arbeitnow um Erlaubnis oder Schnittstelle bitten. Das ist Felix' Option, eine eigene Mail.

## 12. Dem Bauenden überlassen

- **Container:** wie das Python-Problem im Image gelöst wird und welche noVNC-Version es wird (gepinnt).
- **Absende-Erkennung:** wie die Absende-Anfrage je Portalart zugeordnet wird (§6.4), mit Tests.
- **Bot-Fallen erkennen:** welche Merkmale `pruefe_hindernisse` dafür ergänzt bekommt.
- **Abläufe:** Aufbau von Worker und Warteschlange, und wie Zentrale und Worker sich Läufe übergeben. Vorlage ist das vorhandene Auftragspaket (`portal/auftrag.py`).
- **Pult:** Gestaltung von Karte und „Am PC"-Liste, angelehnt an das bestehende Pult.
- **Fenster hinter sales-ui:** wie noVNC und sein WebSocket hinter die sales-ui-Anmeldung kommen (§6.2).
- **Statusmodell:** Namen und Übergänge der neuen Zustände (§6.4).

## 13. Meine Entscheidungen (zum Gegenlesen)

0. In der Testphase schickt der Bot nie allein ab, auch nicht ohne Hindernis. Der Ja-Weg steht hinter einem Schalter, der aus ist (§5 Schritt 4).
1. Das Fenster liegt hinter der Pult-Anmeldung (sales-ui, Rolle `freigeben`), nicht nur hinter dem Tailnet, wegen des zweiten Kontos im Tailnet (§6.2).
2. Vor der Freigabe verlässt nichts von Felix den Browser. Portale, die zum Ausfüllen schon POST brauchen, werden erst nach der Freigabe fertig ausgefüllt (§6.3).
3. Ein gescheitertes Absenden lässt die Seite offen, gesperrt wird erst nach Erfolg. Die Wege aus „fehlgeschlagen" und „unklar" stehen in §6.4.
4. Feste Feldzuordnung für bekannte Portale. Unbekannte gehen über eine eigene Shim-Instanz im eigenen Netz, mit eigener Tagesgrenze (§6.5).
5. Antworten auf gesperrte Felder gelten je Bewerbung. Bei Gehalt, Eintrittsdatum und Arbeitserlaubnis ist „Als Standardwert merken" möglich (§5 Schritt 2).
6. Ein Lauf zur Zeit im Fenster (§6.2).
7. Fenster-Knopf nur auf breiten Bildschirmen, übersteuerbar (§6.2).
8. Neuere gepinnte noVNC-Version (§6.2).
9. „Im Fenster erledigen" gilt als Absendefreigabe für diese Fassung. Danach rührt der Bot die Seite nicht mehr an (§5 Schritt 4).
10. 15 Minuten nach Übernahme ohne Aktivität endet die Sitzung (§6.4, §8).
11. Knopf „Portal-Sitzungen löschen" (§6.6).
12. Hinweis bei altem Briefdatum statt automatischem Umdatieren (§7).
13. Die zusammengelegte PDF heißt `Felix_Baumann_Bewerbung.pdf` (§7).

## 14. Verhältnis zu früheren Entwürfen

| Entwurf | Was bleibt | Was sich ändert |
|---|---|---|
| `2026-08-05-openclaw-portale-design.md` | Worker, eine Modellstelle, harte Sperre, dauerhaftes Profil | noVNC im Tailnet statt nur VM-intern; bei Hindernissen schickt Felix im Fenster ab statt „Halt" |
| `2026-10-09-bewerbungs-bot-design.md` §5.4, §9 | Freigabe an Fassung gebunden, nie wiederholen bei unklarem Ausgang | „Bot-Schutz, Login → Paket plus Link" wird zu „erst Fenster, Paket plus Link nur am Handy oder bei Sperre beim Laden"; der Portal-Teil von `bewerbung-dispatch` ist der Container `bewerbung-portal` |

## 15. Abhängigkeit: Freigaben-Tabs in der Sales-UI

Das Fenster braucht den Bewerbungs-Tab der Freigaben in der Sales-UI
(Repo `sales-claw`, `sales-mcp/ui.py`, `ui_freigabe_bewerbung.py`).

Heute ist `/freigaben` eine lange Seite mit einem Block je Art: WhatsApp,
LinkedIn, E-Mail, verbundene Kanäle, Mails aufräumen, Marketing, Bewerbungen
und Eingang. Felix will daraus Tabs je Kategorie machen, granular, mit
Bewerbung als eigenem Tab.

Das ist ein eigener Entwurf in sales-claw und kommt vor dem Bau dieses
Entwurfs.

**Erledigt 09.11.2026:** Die Freigaben stehen in Reitern (sales-claw
`edb7f1f` auf `feat/stufe-1-fundament`, auf der VM live). Der Reiter
*Bewerbungen* liegt unter `/freigaben?tab=bewerbungen` und zeigt den Abschnitt
aus `ui_freigabe_bewerbung.abschnitt`. Rückleitungen der Bewerbungs-Aktionen
landen über ihre `bw_*`-Parameter von selbst in diesem Reiter.
