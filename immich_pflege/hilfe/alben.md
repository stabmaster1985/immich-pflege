# Albumvorschläge

Das Tool erkennt Reisen in euren Fotos und schlägt dafür Alben vor. Vorher prüft es, ob es schon passende Alben gibt, bei beiden Benutzern, eigene und geteilte.

## Wie eine Reise erkannt wird

1. **Zuhause:** Das Gebiet (etwa 10 × 10 km) mit den meisten Aufnahmetagen. Habt ihr zwei Wohnorte mit ähnlich vielen Tagen, zählen beide. Oben unter **Reisen** steht, was erkannt wurde. Unter ⚙ Einstellungen → Albumvorschläge kannst du Zuhause auch selbst festlegen (Ortssuche, bis zu 5 Orte, z. B. Wohnort und Ferienhaus).
2. **Unterwegs:** Fotos mit GPS, die weiter als die eingestellte Entfernung (Standard **50 km**) von zu Hause entfernt sind.
3. **Eine Reise** ist eine Folge solcher Fotos eines Benutzers. Sie endet, wenn **36 Stunden** lang kein Foto von unterwegs kommt oder ein Foto von zu Hause dazwischen liegt.
4. **Gemeinsame Reisen:** Überschneiden sich die Reisen von euch beiden zeitlich, werden sie zu einer zusammengelegt.
5. **Fotos ohne GPS** (z. B. von der Kamera) zählen dazu, wenn sie im Reisezeitraum liegen (bis 3 Stunden davor und danach) und vom selben Benutzer stammen, der auch GPS-Fotos von der Reise hat.
6. Vorgeschlagen wird erst ab **20 Medien** (einstellbar) und mindestens 3 Fotos mit GPS. Screenshots und Medien im Prüf-Album zählen nicht.

Der **Name** ergibt sich aus den Orten: die Stadt, wenn mindestens 60 % der Fotos dort entstanden, sonst die Region (z. B. „Toskana“), sonst das Land. Dazu kommt der Zeitraum, z. B. „Toskana, Juli 2024“. Vor dem Vormerken kannst du den Namen ändern.

## Abgleich mit vorhandenen Alben

Beim Einlesen liest das Tool **alle Alben beider Benutzer** mit ihrem Inhalt, eigene und geteilte. Nur das Prüf-Album zählt nicht. Für jede Reise gilt dann:

| Ergebnis | Wann |
|---|---|
| **Schon in Alben** | Mindestens 95 % der Reise liegen in einem Album oder verteilt auf mehrere. |
| **Album ergänzen** | Ein Album enthält schon einen Teil der Reise (ab 20 %), besteht zur Hälfte aus Fotos der Reise, oder sein Name passt: Ort der Reise und Jahr bzw. Zeitraum, z. B. „Italien 2024“. Dann werden nur die fehlenden Medien ergänzt. |
| **Neues Album** | Nichts davon trifft zu. |

Unter **Ziel** kannst du statt des Vorschlags ein anderes passendes Album wählen oder doch ein neues anlegen.

Neben jedem gefundenen Album stehen **App ↗** und **Web ↗**: Sie öffnen das Album in der Immich-App (`immich://album?id=…`) bzw. in der Weboberfläche, um vorher hineinzuschauen. Die App öffnet nur Alben, die das dort angemeldete Konto sehen darf (eigene und geteilte).

## Wem das Album gehört

- **Neues Album:** Es gehört dem Benutzer mit den meisten Medien der Reise und wird mit dem anderen geteilt (als Bearbeiter), wenn auch von ihm Fotos dabei sind. Jeder fügt seine eigenen Fotos hinzu, so liegen am Ende die Fotos von euch beiden darin.
- **Album ergänzen:** Hat der andere Benutzer noch keinen Zugriff, teilt der Besitzer das Album mit ihm als Bearbeiter. Das steht vorher in der Vormerkliste dabei. Ist jemand nur Betrachter, werden seine Fotos nicht hinzugefügt (Hinweis in der Vormerkliste).

## Alle Bilder ansehen und einzelne abwählen

Die Karte zeigt nur ein paar Beispielbilder. **Alle … prüfen** öffnet sämtliche Bilder der Reise in der **Prüf-Ansicht**, nach Tagen gruppiert (Bedienung siehe Hilfe unter Vorgemerkt):

- **Antippen** nimmt ein Bild heraus (grau mit ✕) oder wieder hinein. Das Häkchen am Tag nimmt den ganzen Tag heraus.
- Bilder, die schon im gewählten Album liegen, fehlen dort. Oben steht, wie viele das sind.
- **Übernehmen** merkt sich die Auswahl auf der Karte („28 von 31 ausgewählt“). **… vormerken** merkt die Reise gleich vor.

Herausgenommene Bilder gehören danach **nicht mehr zu dieser Reise**. Die Reise gilt also als erledigt, auch wenn sie nicht im Album liegen. Nimmst du den Eintrag unter Vorgemerkt wieder zurück, ist auch die Abwahl aufgehoben.

## In das vorgeschlagene Album hineinsehen

Bei „Album ergänzen“ und „Schon in Alben“ öffnet **Album ansehen** den Inhalt des Albums direkt im Tool, ebenso **ansehen** bei den anderen Alben unter „Auch Fotos in“. Ganz oben stehen, mit **fehlt** markiert, die Medien der Reise, die noch nicht im Album liegen, darunter der bisherige Inhalt nach Monaten. Antippen öffnet ein Bild groß. **… fehlende ergänzen** merkt die Reise mit genau diesem Album als Ziel vor.

## Mehrere Reisen in ein neues Album

Eine Reise als **neues Album** vormerken und eine zweite ebenfalls als neues Album **mit gleichem Namen** (Groß-/Kleinschreibung und Leerzeichen egal): Beim Übertragen legt das Tool das Album nur **einmal** an, die zweite Reise kommt in dasselbe Album. Gibt es schon ein Album mit diesem Namen in Immich, wird es ergänzt statt ein zweites anzulegen. Wer noch nicht hineinschreiben darf, bekommt das Album geteilt. Unter Vorgemerkt steht dazu ein Hinweis am Eintrag.

## Was als „schon im Album“ zählt

- Das Medium selbst liegt im Album, egal wem es gehört. Auch Julias Fotos, die du über die Partnerfreigabe in dein Album gelegt hast, zählen mit.
- Eine **Kopie** davon liegt im Album, z. B. Julias Kopie deines Fotos, Upload und Datei der externen Bibliothek, HEIC und JPG oder Original und Bearbeitung (wie bei den Duplikaten erkannt, nur „ähnlich“ zählt nicht).
- Ein Medium aus demselben **Immich-Stapel** liegt im Album, z. B. das JPG vor dem RAW.

Bei **Album ergänzen** zeigt die Karte nur Beispielbilder, die im Album fehlen. Glaubst du, dass eins doch schon drin ist: Bild antippen und in der Großansicht **„Bei Immich nachfragen“**. Das Tool fragt Immich direkt, welche Alben das Bild enthalten. Weicht das vom Stand des Tools ab, liest es das Album sofort neu, und die Vorschläge stimmen wieder. **Komplett neu einlesen** liest alle Albuminhalte frisch.

## Ablauf

1. **Vormerken** pro Reise oder für alle angezeigten. Noch geht nichts an Immich.
2. Unter **Vorgemerkt** prüfen und **Übertragen**. Erst dann legt das Tool Alben an, teilt sie und fügt Medien hinzu. Gelöscht oder verschoben wird nie etwas.
3. **Kein Album** blendet eine Reise dauerhaft aus. Kommen später Fotos dazu, bleibt sie ausgeblendet. Unter „ausgeblendete“ lässt sie sich wieder aufnehmen.

## Alben aus Ordnern

Im Menü **Alben → Ordner** öffnen. Für die **externe Bibliothek** (z. B. die Kamera-Fotos auf der Festplatte) schlägt das Tool für jeden Ordner mit mindestens **5 Medien** ein Album vor, benannt nach dem Ordner. Bei Ordnern wie `2019` oder `100MSDCF` kommt der übergeordnete Ordner dazu, z. B. „Toskana 2019“. Liegen die Medien schon zu **95 %** in Alben, steht der Ordner unter „Schon in Alben“. Gibt es ein Album mit dem Ordnernamen, wird es ergänzt.

Mit **neue Dateien aus dem Ordner automatisch hinzufügen** hält das Tool das Album aktuell: Nach jedem Einlesen kommen neue Dateien aus dem Ordner dazu. Es wird nur hinzugefügt, nie entfernt, und jeder Abgleich steht im Verlauf (Quelle „automatisch“) und lässt sich rückgängig machen. Wird das Album gelöscht, endet der Abgleich.

**Alle … prüfen** zeigt jede Datei, die ins Album käme, in der Prüf-Ansicht (nach Monaten). Abgewählte Dateien kommen nicht ins Album, **auch später beim automatischen Abgleich nicht**.

## Grenzen

- Ohne Fotos mit GPS gibt es kein Zuhause und keine Reisen.
- Ausflüge unter der Mindestzahl an Medien erscheinen nicht. Die Schwelle lässt sich unter ⚙ Einstellungen → Albumvorschläge senken.
- Ein Umzug: Der frühere Wohnort gilt nur dann als Zuhause, wenn ihr dort mindestens halb so viele Aufnahmetage habt wie am jetzigen. Sonst erscheinen alte Fotos von dort als „Reise“, die blendest du mit **Kein Album** aus.
- Nach einer Änderung in Immich (z. B. Album von Hand angelegt) erst **Neu einlesen**, dann sieht das Tool sie.

## Hochladen per FTP (Links zum Weiterschicken)

Unter **Alben → Hochladen** lädt das Tool Fotos und Videos aus Immich auf deinen eigenen FTP-Server – je **Event** in einen eigenen Ordner, mit einer **Galerie-Seite** und einer Liste aller Links.

**Auswählen in Immich** (App oder Web), zwei Wege:

1. **Album „📤 …“ anlegen**, z. B. „📤 Geburtstag Oma“, und Fotos/Videos hineinlegen. Nach dem Hochladen kommen sie wieder heraus (abschaltbar).
2. **Bestehendes Album markieren:** „#hochladen“ in die **Album-Beschreibung** schreiben. Das Album bleibt, wie es ist. Das Tool merkt sich, was schon oben ist, und lädt beim nächsten Mal nur neu hinzugekommene nach.

Teilst du das Album mit Julia, kann sie auch Fotos dazulegen.

**Auf dem Server** entsteht je Album ein Ordner, z. B. `/fotos/Geburtstag_Oma/`, mit den Dateien, `index.html`, `links.txt` und `vorschau/` (kleine Vorschaubilder). Die **Galerie** zeigt Fotos und Videos als Kacheln (Videos mit Standbild und ▶). Ein Tipp öffnet den **Bildbetrachter**: wischen oder Pfeiltasten für das nächste Bild, Videos spielen dort ab, „⬇ Laden“ speichert die Datei. Unter jeder Kachel stehen Größe (bei Videos auch die Länge) und ein **⬇** zum Herunterladen; oben die Gesamtzahl, die Gesamtgröße und „alle Links“. Die Galerie entsteht **schon nach der ersten Datei** und wächst während des Hochladens mit – den Link kannst du also gleich verschicken. Kommen später Fotos dazu, landen sie im selben Ordner und die Galerie wächst mit – der Galerie-Link bleibt gleich.

**Während des Hochladens** zeigt eine Karte den Fortschritt: wie viele Medien schon oben sind, die aktuelle Datei, das Tempo und die **geschätzte Restzeit** (nach Dateigröße gerechnet, ein großes Video zählt also mehr als ein Foto). Vorher nennt die Rückfrage die ungefähre Datenmenge. Das Hochladen läuft **auf dem Server** – du kannst die Seite schließen; oben neben dem Stand zeigt „📤 5/12“, dass noch hochgeladen wird. **Abbrechen** hört nach der aktuellen Datei auf; was schon oben ist, bleibt samt Galerie, der Rest wartet im Album.

**Bricht etwas ab** – Abbrechen-Knopf, Verbindung zum FTP-Server weg, Neustart oder Update des Containers –, geht nichts doppelt hoch: Jede Datei wird sofort nach dem Hochladen vermerkt. Reißt die Verbindung kurz ab, versucht es das Tool gleich noch einmal. Beim nächsten Durchgang räumt es auf (halb übertragene Datei löschen, Galerie neu schreiben, schon Hochgeladenes aus dem „📤 …“-Album nehmen) und lädt nur den Rest hoch.

**Zugriffe zählen:** Unter „Bisher hochgeladen“ siehst du je Galerie, wie viele **Besucher** sie geöffnet haben und wie oft (**Aufrufe**), und je Datei, wie oft sie im Bildbetrachter **angesehen** (👁), als Video **abgespielt** (▶) oder **heruntergeladen** (⬇) wurde – mit dem letzten Zugriff. Dafür legt das Tool ein kleines Skript `zaehler.php` in den Zielordner; die Galerie meldet ihm die Zugriffe. **Voraussetzung:** Dein Webserver führt PHP aus und darf im Ordner schreiben – **FTP testen** prüft beides. Gespeichert werden keine IP-Adressen, nur Zähler und ein nicht umkehrbares Kürzel je Besucher (gleiches Gerät = ein Besucher); die Zahlen liegen in `.zugriffe.php` im Galerie-Ordner, sind im Browser nicht lesbar und gehen beim Auffrischen nicht verloren. Nicht gezählt wird, wer eine Datei direkt über einen Einzel-Link aus `links.txt` öffnet. Die Zahlen holt das Tool beim Öffnen von „Hochladen“ (höchstens einmal pro Minute); **↻ Zugriffe jetzt holen** bzw. ↻ oben holt sie sofort. Abschalten: ⚙ Einstellungen → Hochladen per FTP → „Zugriffe zählen“ (gilt für neu geschriebene Galerien).

**Web-Adresse geändert?** Die Links im Tool folgen immer der aktuellen „Web-Adresse dieses Ordners“, auch für frühere Durchgänge. Die Galerie selbst verweist nur relativ auf ihre Dateien und funktioniert unter jeder Adresse; nur `links.txt` enthält feste Adressen – **Galerie auffrischen** schreibt sie neu.

**Galerie auffrischen** (unter „Bisher hochgeladen“) schreibt die Galerie eines Ordners neu – z. B. für Galerien aus älteren Versionen: fehlende Vorschaubilder und Videolängen werden nachgetragen, der Link bleibt gleich.

**Nach dem Hochladen** stehen die Links da: **Galerie-Link kopieren** (ein Link für alles), **Alle Links kopieren** oder **Teilen …** (Handy). Unter **Bisher hochgeladen** findest du frühere Durchgänge wieder; **Diese Dateien vom Server löschen** entfernt sie (die Galerie wird für den Rest neu geschrieben).

**Format:** Fotos standardmäßig als **JPG/WebP** (große Vorschau aus Immich, zeigt jeder Browser – HEIC und RAW könnte kaum jemand öffnen), wahlweise im **Original**. Videos gehen immer im Original.

**Einrichten:** ⚙ Einstellungen → **Hochladen per FTP**: Server, Port, Benutzer, Passwort, ggf. **FTPS**, Ordner auf dem Server und die **Web-Adresse dieses Ordners** (unter der dein Webserver ihn zeigt – daraus werden die Links). **FTP testen** meldet sich an, legt den Ordner an und schreibt eine Probedatei. Auf Wunsch lädt das Tool **automatisch** hoch (alle 5 Minuten) und schickt den Galerie-Link per **ntfy/Telegram** (Kanal wie beim Wochenbericht).

**QR-Code:** Neben „Galerie-Link kopieren“ zeigt **QR-Code** den Galerie-Link zum Abscannen – z. B. vom Bildschirm mit dem Handy. **Als Bild speichern** lädt ihn als PNG zum Ausdrucken oder Weiterschicken.

**Bei Zugriffen benachrichtigen:** Mit „Zugriffe zählen“ meldet das Tool auf Wunsch per ntfy/Telegram (und an Home Assistant), wenn eine Galerie **zum ersten Mal angesehen** oder **die erste Datei heruntergeladen** wurde – oder bei jedem neuen Besucher und Download (höchstens alle 15 Minuten, je Galerie eine Nachricht). Die Zahlen holt es dafür alle 15 Minuten vom Server. Beim ersten Mal merkt es sich nur den Stand: frühere Besuche lösen keine Nachrichten aus. Einstellen: ⚙ Einstellungen → Hochladen per FTP → „Bei Zugriffen benachrichtigen“.

**Ablauf und Passwort** (optional, je Galerie): **🔒 Schutz & Ablauf** unter „Bisher hochgeladen“ legt fest, wann die Galerie **gelöscht** wird (in 7/14/30/90/365 Tagen oder an einem Datum) und ob sie ein **Passwort** braucht. Das gilt für den ganzen Ordner. Galerien, bei denen du nichts einstellst, bleiben, wie sie sind.

- **Ablauf:** Besucher sehen „verfügbar bis …“ auf der Seite. Am Tag danach löscht das Tool die Galerie samt Dateien vom Server (stündliche Prüfung, steht im Verlauf, ggf. Nachricht per ntfy/Telegram). Läuft das Tool gerade nicht, holt es das beim nächsten Start nach; eine Galerie mit Passwort sagt ab dem Ablauftag ohnehin „nicht mehr verfügbar“.
- **Passwort:** Die Galerie fragt danach (braucht PHP auf dem Webserver) und merkt sich die Freigabe 30 Tage. Der Galerie-Link bleibt gleich, `links.txt` entfällt. Gespeichert wird nur ein Prüfwert, nicht das Passwort selbst – das Tool zeigt es dir später also nicht mehr an. Läuft der Webserver mit **Apache**, sperrt eine `.htaccess` ohne Freigabe auch die Dateien selbst; bei anderen Webservern schützt das Passwort die Seite, und die Dateinamen kennt ohne sie niemand. **Passwort entfernen** macht die Galerie wieder für alle mit dem Link zugänglich.
- **Für neue Galerien automatisch:** ⚙ Einstellungen → Hochladen per FTP → „Neue Galerien löschen nach (Tagen)“ und „Passwort für neue Galerien“. Das gilt nur für Ordner, in die zum ersten Mal hochgeladen wird – vorhandene Galerien werden nicht umgestellt.

Ohne Passwort gilt: Wer einen Link kennt, kann die Bilder sehen – die Ordnernamen sind nicht geheim.

