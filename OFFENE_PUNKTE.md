# Offene Punkte

Stand 2026-08-03, nach Abschluss der zwölf Aufgaben aus
`docs/superpowers/plans/2026-08-03-bewerbungs-automation.md`.

## Vor der ersten echten Bewerbung zu klären

Diese Punkte betreffen den Inhalt deiner Unterlagen. Niemand außer dir kann sie
entscheiden.

1. **Absenderadresse festlegen.** `package.build_eml` bekommt den Absender als
   Parameter, gespeist aus `profil/master.yaml`, Feld `kontakt.email`. Der Wert dort
   stammt aus dem Lebenslauf. Prüfen, ob von dieser Adresse aus beworben werden soll.

2. **IAV GmbH, Crelux GmbH, Micron Semiconductor GmbH.** Diese drei Werkstudentenstellen
   stehen wörtlich mit Zeiträumen im deutschen Lebenslauf, fehlen aber im neueren
   englischen AI-Developer-CV. Sie sind derzeit alle in `profil/master.yaml`. Ob sie in
   KI-fokussierten Anschreiben auftauchen sollen, ist eine Positionierungsfrage.

3. **GitHub-Link `req-orchestrator`** trägt im Lebenslauf einen führenden Bindestrich
   (`github.com/Flissel/-req-orchestrator`). Sieht nach Tippfehler aus und wäre ein toter
   Link in einer Bewerbung. Für `coding-engine` und `swe_desgine` fehlen die Links ganz —
   im PDF steht nur der Ankertext ohne extrahierbares Ziel.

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

## Bewusst auf später verschoben

13. **Automatisches Ausfüllen von Online-Formularen.** War im ursprünglichen Wunsch
    enthalten, ist nicht in dieser Fassung. Jedes Portal braucht eigene Arbeit ohne
    Wiederverwendung; E-Mail deckt Arbeitsagentur und Firmenseiten ab. Nachrüsten, sobald
    klar ist, welche Portale tatsächlich häufig vorkommen.

14. **Pro Stelle zugeschnittener Lebenslauf.** Derzeit eine feste Fassung je Sprache.
    Zuschneiden lohnt erst, wenn sich das Master-Profil im Alltag bewährt hat.

15. **Follow-up-Automatik.** Fällige Nachfassungen erscheinen nur im Wochenreport.
