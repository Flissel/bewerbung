# Offene Punkte

Stand 2026-08-04.

---

# TODO — was ich von dir brauche

Sortiert danach, was am meisten blockiert. Bei jedem Punkt steht, was ich damit mache.

## Muss erledigt sein, bevor die erste Bewerbung rausgeht

- [x] ~~CTO-Titel aus beiden Lebenslauf-Dateien nehmen.~~ **Erledigt 2026-08-04.**
      Beide docx tragen jetzt „AI Automation Engineer | Vibe Coder", beide PDFs sind neu
      erzeugt. Sicherung unter `Desktop/Bewerbung/_backup_20260804-140927/`.

- [x] ~~Anzahl der MCP-Server angleichen.~~ **Erledigt 2026-08-04.**
      Deutsch und Englisch sagen jetzt beide „über 30". Vorher 22+ bzw. 32.

- [ ] **Master-Profil einmal ganz durchlesen.**
      `profil/master.yaml`, etwa 170 Zeilen. Was da falsch steht, steht in jeder Bewerbung.
      Ich habe alles gegen deine Lebensläufe geprüft, aber ich kenne nur die Dokumente,
      nicht die Wirklichkeit.
      → Danach ist der letzte Vorbehalt weg und das System ist einsatzbereit.

- [x] ~~Absenderadresse bestätigt?~~ **Erledigt 2026-08-04.** Die bestätigte Adresse steht
      in `profil/master.yaml` unter `kontakt.email`; `package.build_eml` zieht den Absender
      von dort. Der Wert selbst gehört nicht in diese Datei — sie ist versioniert.

## Brauche ich, um dich richtig darzustellen

- [ ] **Was war deine Rolle bei IAV tatsächlich?**
      Der Lebenslauf sagt „Research-Team-Werkstudent". Die Aufgaben, die dort stehen,
      lesen sich nach eigenverantwortlicher Entwicklung. Wenn es mehr war, untertreibt
      der Lebenslauf.
      → Klärt sich vermutlich mit dem Arbeitszeugnis, das unterwegs ist.

- [ ] **IAV-Arbeitszeugnis, sobald es da ist.**
      → Ich trage es bei `zeugnisse` ein und gleiche die Rollenbezeichnung damit ab.

- [ ] **Crelux-Arbeitszeugnis anfordern.** Entwurf liegt bereit unter
      `Desktop/Bewerbung/Crelux Zeugnisanforderung.md` — mit Anschrift, Rechtslage
      und Anschreiben zum Anpassen. Auf der Maschine ist das Zeugnis nicht
      auffindbar (Bewerbungsordner durchsucht, nichts von Crelux).
      Geprüft am 2026-08-04: Crelux GmbH besteht weiter, HRB 156662 München,
      Am Klopferspitz 19a in Martinsried, gehört zu WuXi AppTec. Der Anspruch
      nach § 109 GewO verjährt erst Ende 2027.

- [ ] **Von wem ist `Zwischenzeugnis Felix Baumann.pdf`?**
      Scan ohne auslesbaren Text, Speicherdatum Juni 2020 — passt zu keiner deiner
      Stationen sauber.
      → Ich trage die zugehörige Station ein, damit klar ist, was es belegt.

- [ ] **Was ist `Abitur Zeugnis.pdf`?**
      Keiner deiner Lebensläufe nennt ein Abitur, nur Fachhochschulreife und Mittlere
      Reife.
      → Entweder Lebenslauf ergänzen oder die Datei aus den Anhängen nehmen.

- [ ] **Sollen IAV, Crelux und Micron in KI-Bewerbungen auftauchen?**
      Der deutsche Lebenslauf führt sie, der englische lässt sie komplett weg — der hat
      gar keinen Abschnitt „Berufserfahrung". Das ist eine Positionierungsfrage, keine
      Faktenfrage.
      → Danach richtet sich, welche Fassung das System als Lebenslauf anhängt.

## Damit das System besser trifft

- [ ] **Wunschfirmen nennen.**
      `config/companies.yaml` ist leer, deshalb liefert die Karriereseiten-Quelle nichts.
      → Firma plus Karriereseiten-URL genügt, den Rest richte ich ein.

- [ ] **Suchbegriffe schärfen.**
      Aktuell drei Startwerte für München. Nach ein paar Tagen Treffer siehst du, was
      passt und was nicht.
      → Sag mir, welche Treffer daneben lagen, dann stelle ich nach.

- [x] ~~Git-Historie bereinigen.~~ **Erledigt 2026-08-04.** Über alle 38 Commits mit
      `git filter-repo` ersetzt: Geburtsdatum, Straße, Postleitzahl, Telefonnummer und
      beide E-Mail-Adressen. Zwei Durchgänge nötig, weil ein Testkommentar die Ziffern
      einzeln in Anführungszeichen führte. Endkontrolle: null Treffer in der gesamten
      Historie. Danach 158 Tests grün. Kopie des alten Stands liegt unter
      `Documents/Code/bewerbung_backup_20260804-141634/` — löschen, sobald du dir sicher
      bist, denn sie enthält die alte Historie mitsamt den Daten.

---

## Dringend: Titel in beiden Lebensläufen ändern

0. **Der CTO-Titel ist nicht gedeckt.** Die Kopfzeile beider Lebenslauf-Dateien lautet
   „AI Automation Engineer & CTO | Vibe Coder". Am 2026-08-04 bestätigt: Es wurde noch
   nicht gegründet — es gibt keine Firma und keine Rolle hinter dem Titel.

   Im Master-Profil ist er entfernt und steht nicht mehr im Faktenbestand; ein Anschreiben,
   das „als CTO" schreibt, wird jetzt beanstandet. **Die beiden Lebenslauf-Dateien sind
   noch unverändert.** Solange dort „CTO" steht, geht der Titel mit jeder Bewerbung raus.

   Warum das ein Risiko ist: Der deutsche Lebenslauf führt drei Werkstudentenstellen und
   keine Leitungsposition. Die erste Rückfrage im Gespräch ist „Bei welcher Firma sind Sie
   CTO?" — darauf gibt es keine gute Antwort. Wer die Gründungsabsicht zeigen will, schreibt
   sie ins Anschreiben („Ich baue derzeit VibeMind auf"), nicht in den Titel. Sobald
   gegründet ist, gehört sie als reguläre Station mit Zeitraum in den Lebenslauf.

## Arbeitszeugnisse: die beiden wichtigsten Stationen sind nicht belegt

0b. **Für IAV und Crelux liegt kein Zeugnis vor.** In `Desktop/Bewerbung/Lebens/` liegen
    sieben Dateien; das neueste Arbeitszeugnis ist das von Micron aus dem Jahr 2021. Damit
    sind ausgerechnet die beiden jüngsten und fachlich einschlägigsten Stationen unbelegt:
    Crelux (Oktober 2021 bis Juni 2024, knapp drei Jahre) und IAV (Juni 2024 bis Dezember
    2025, anderthalb Jahre).

    Das IAV-Zeugnis ist laut Nutzer unterwegs. Sobald es da ist: unter `zeugnisse` in
    `profil/master.yaml` eintragen **und** die dortige Rollenbezeichnung damit abgleichen —
    im Lebenslauf steht „Research-Team-Werkstudent", und das Zeugnis ist die Stelle, an der
    sich klärt, ob das die Tätigkeit trifft.

    Für Crelux besteht der Anspruch auf ein Zeugnis unabhängig davon, wie lange das Ende
    zurückliegt. Wenn dort keines existiert, lohnt die Anfrage — eine dreijährige Station
    ohne Zeugnis fällt bei deutschen Arbeitgebern auf.

    Die Datei `Zwischenzeugnis Felix Baumann.pdf` ist ein Scan ohne auslesbaren Text; wer
    sie ausgestellt hat, ließ sich nicht maschinell feststellen. Bitte selbst nachsehen und
    im Profil benennen, damit klar ist, welche Station sie abdeckt.

## Vor der ersten echten Bewerbung zu klären

Diese Punkte betreffen den Inhalt deiner Unterlagen. Niemand außer dir kann sie
entscheiden.

1. ~~Absenderadresse festlegen.~~ **Erledigt am 2026-08-04.** Die Adresse ist bestätigt
   und steht in `profil/master.yaml`, Feld `kontakt.email`. `package.build_eml` zieht den
   Absender von dort. Der Wert selbst gehört nicht in diese Datei — sie ist versioniert.

1a. **Schreibweise der Straße weicht vom Lebenslauf ab.** Am 2026-08-04 bestätigt: ein
    Wort mit ausgeschriebenem „straße". Beide Lebenslauf-Dateien verwenden die
    abgekürzte, getrennt geschriebene Form. Das Profil ist korrigiert, die Lebensläufe
    nicht. Dort angleichen, damit Briefkopf und Anschreiben nicht auseinanderlaufen.

2. **IAV GmbH, Crelux GmbH, Micron Semiconductor GmbH.** Diese drei Werkstudentenstellen
   stehen wörtlich mit Zeiträumen im deutschen Lebenslauf, fehlen aber im neueren
   englischen AI-Developer-CV. Sie sind derzeit alle in `profil/master.yaml`. Ob sie in
   KI-fokussierten Anschreiben auftauchen sollen, ist eine Positionierungsfrage.

3. ~~GitHub-Links~~ **Erledigt am 2026-08-03.** Der führende Bindestrich in
   `github.com/Flissel/-req-orchestrator` ist kein Tippfehler, sondern der echte
   Repository-Name — die URL antwortet mit 200. Die fehlenden Links sind ergänzt:
   `Coding_engine` (mit Unterstrich und großem C, der Lebenslauf schrieb „coding-engine")
   und `swe_desgine`. Beide verifiziert.

3a. **Die beiden Lebenslauf-Dateien selbst sind noch nicht angepasst.** Das Master-Profil
    ist aktuell, die PDFs und docx auf dem Desktop nicht. Anzugleichen sind: die Anzahl
    der MCP-Server (siehe Punkt 16) und der Projektname `Coding_engine`.

4. **`Abitur Zeugnis.pdf`** liegt in `Desktop/Bewerbung/Lebens/`, aber keiner der beiden
   Lebensläufe nennt ein Abitur — nur Fachhochschulreife und Mittlere Reife. Der
   Widerspruch ist ungeklärt.

5. **`profil/master.yaml` gegenlesen.** Der Inhalt wurde aus deinen Lebensläufen
   extrahiert und von einem zweiten Durchgang Angabe für Angabe gegengeprüft, aber nicht
   von dir bestätigt. Was dort falsch steht, steht später in jeder Bewerbung.

## Konfiguration, die noch leer oder vorläufig ist

6. **`config/companies.yaml` ist leer.** Solange keine Wunschfirmen eingetragen sind,
   liefert die Karriereseiten-Quelle nichts. Beim Eintragen unbedingt `link_pattern`
   setzen — ein leerer Wert trifft jeden Link der Seite, auch Impressum und Datenschutz.

7. **`config/searches.yaml` enthält drei plausible Startwerte** für München. Nach dem
   ersten Lauf schärfen: welche Begriffe treffen, welcher Umkreis, Remote ja oder nein.

8. **Remote-Boards liefern viel Rauschen.** Der Wochenreport listete zuletzt 215 Treffer,
   darunter Hausmeister-, Kinderbetreuungs- und Kostenschätzer-Stellen aus dem globalen
   RemoteOK-Board. Das Ranking fängt das ab, kostet aber Kontext. Ein Titel-Stichwortfilter
   für die Remote-Profile wäre der nächste sinnvolle Ausbau.

## Technischer Zustand, der beobachtet gehört

9. **Arbeitsagentur-API war am 2026-08-03 ausgefallen.** Der Suchendpunkt
   `pc/v4/jobs` antwortete durchgehend mit 404, während `pc/v4/jobdetails` derselben
   Version normal mit 200 antwortete. Ohne API-Key kommt 403, der Key wird also akzeptiert —
   kein Zugangsproblem. Am selben Vormittag lieferte derselbe Aufruf noch 121 Stellen.
   Anbieterseitig, deshalb keine Codeänderung. Vor Produktivnutzung prüfen, ob der
   Endpunkt zurück ist.

10. **Git-Historie enthält noch personenbezogene Werte.** Geburtsdatum, Straße,
    Postleitzahl und private E-Mail wurden aus allen getrackten Dateien entfernt, stehen
    aber weiterhin in älteren Commits dieses Branches. Das Repo hat bewusst kein Remote.
    Soll es je eines bekommen, muss die Historie vorher bereinigt werden.

11. **RemoteOK liefert verstümmelte Zeichen.** Sieben von hundert Einträgen enthalten
    schon in den Rohbytes doppelt kodierte Sequenzen, teilweise mitten in einer
    Byte-Sequenz abgeschnitten. Nachgeprüft: unser Code liest korrekt, die Verstümmelung
    kommt vom Anbieter. Betroffen sind ausschließlich fremdsprachige, für dich irrelevante
    Stellen. Bewusst nicht repariert — ein Reparaturdurchlauf würde korrekten Text
    gefährden.

12. **`store.read_ids` und `store.read_jobs` haben keinen Fehlerfang.** Eine beschädigte
    `state/jobs.jsonl` würde sie mit einem Traceback beenden. Die Fehlerdatei ist
    inzwischen abgesichert, die Hauptdatenquelle nicht. Ob sie es sein soll, ist eine
    Design-Entscheidung, keine Fehlerbehebung.

## Am 2026-08-03 nachgetragen und geklärt

16. **Anzahl der eigenen MCP-Server: über 30.** Die beiden Lebensläufe widersprachen sich
    (deutsch 22+, englisch 32) und untertrieben beide. Nachgezählt auf dieser Maschine:
    38 eindeutige eigene Server-Implementierungen in `Vibemind_V1` und `Documents/Code`,
    nach Abzug dreier mutmaßlicher Dubletten rund 35. Gezählt wurden nur Dateien, die
    eine Server-Instanz erzeugen und einen Einstiegspunkt haben; Tests, Doku, Fremdcode,
    Worktrees und Kopien blieben außen vor. Etwa 21 davon sind Security- und System-PoCs,
    rund 17 Produktivteile.

    Für Bewerbungen gewählt: **„über 30 eigene MCP-Server"** — belegbar auch nach Abzug
    aller Dubletten, und im HR-Screening liest sich eine klare Zahl besser als eine
    Differenzierung. Die Aufteilung PoC/Produktiv gehört ins Fachgespräch, nicht ins
    Anschreiben.

17. **Ins Profil nachgetragen**, alles aus den Lebensläufen belegt: VibeMind als
    Dachprojekt, die Kennzahlen (150 Agenten, über 30 MCP-Server, 12 autonome Spaces),
    die Positionsbezeichnung „AI Automation Engineer & CTO | Vibe Coder", die zwei
    fehlenden GitHub-Links und die Interessen. Die BMW-Ausbildung steht jetzt unter
    `ausbildung` statt unter `stationen`, passend zum deutschen Lebenslauf.

    Nachgemessen: Diese Aussagen waren vorher alle blockiert und sind jetzt gedeckt,
    während erfundene Angaben weiterhin auffallen.

## Bewusst auf später verschoben

13. **Automatisches Ausfüllen von Online-Formularen.** War im ursprünglichen Wunsch
    enthalten, ist nicht in dieser Fassung. Jedes Portal braucht eigene Arbeit ohne
    Wiederverwendung; E-Mail deckt Arbeitsagentur und Firmenseiten ab. Nachrüsten, sobald
    klar ist, welche Portale tatsächlich häufig vorkommen.

14. **Pro Stelle zugeschnittener Lebenslauf.** Derzeit eine feste Fassung je Sprache.
    Zuschneiden lohnt erst, wenn sich das Master-Profil im Alltag bewährt hat.

15. **Follow-up-Automatik.** Fällige Nachfassungen erscheinen nur im Wochenreport.
