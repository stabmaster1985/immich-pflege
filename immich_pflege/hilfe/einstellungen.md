# Einstellungen

Alle Einstellungen werden hier gemacht und in `data/einstellungen.json` gespeichert. Werte aus einer optionalen `.env` haben Vorrang und erscheinen ausgegraut.

## Immich

- **Adresse:** IP oder Name des Immich-Servers mit Port, z. B. `http://192.168.1.20:2283`.
- **Adresse für Links im Browser** (optional): Die Links „Web ↗“ an den Bildern führen hierhin, z. B. zu deiner externen Immich-Adresse. Leer heißt: die Adresse oben.
- **API-Keys:** Pro Benutzer einer. In Immich als dieser Benutzer anmelden, dann *Kontoeinstellungen → API-Schlüssel → Neuer API-Schlüssel*. Ein leeres Feld beim Speichern behält den bisherigen Key. Keys werden nie an den Browser zurückgegeben.
- **Verbindung testen** zeigt die Immich-Version und zu jedem Key das zugehörige Konto, ohne zu speichern.
- **Selbsttest:** ruft jede Immich-Funktion, die das Tool nutzt, einmal **nur lesend** auf (Vorschaubilder, Original, Alben, Tags, Stapel, Duplikate, Speicherplatz, Ortssuche, Texterkennung, KI-Suche, Personen …), je Benutzer, und zeigt ✓ oder ✗ mit der Antwort von Immich. Schreibende Funktionen (Orte setzen, taggen, zusammenführen …) werden nicht ausprobiert, sondern anhand der Rechte des API-Keys geprüft. Dazu der Stand der Home-Assistant-Verbindung. Gut nach einem Immich-Update.
- **Rechte der API-Keys:** „Verbindung testen“ zeigt außerdem, ob der Key **alle Rechte** hat oder welche fehlen und wofür sie gebraucht werden (z. B. `asset.view` für Vorschaubilder, `asset.update` für Orte). Fehlende Rechte stehen auch als Hinweis auf der Startseite. Ergänzen in Immich unter Konto-Einstellungen → API-Schlüssel → Key bearbeiten (am einfachsten „Alle“). Der Key bleibt derselbe, im Tool ist nichts zu ändern. Welcher Key benutzt wird, steht hier bei den Benutzern (bzw. in der `.env` als `IMMICH_KEY_<NAME>` – der hat Vorrang).

## Automatisch einlesen

**Nur Änderungen:** Einlesen holt normalerweise nur, was sich seit dem letzten Mal geändert hat: neue und bearbeitete Fotos und solche, die in den Papierkorb gewandert sind. Das ist bei großen Bibliotheken viel schneller. Einmal pro Woche liest das Tool alles vollständig, dabei verschwinden auch endgültig gelöschte Fotos. Unter ⚙ → Automatisch einlesen gibt es **Jetzt komplett neu einlesen**. Kommandozeile: `pflege einlesen --komplett`.

**Im Hintergrund:** Einlesen läuft im Hintergrund, du kannst währenddessen weiterarbeiten. Die Listen zeigen bis dahin den bisherigen Stand. Oben im Kopf steht, was gerade passiert, z. B. „⟳ Einlesen: Medien von frank: 12.000“, danach „⟳ Alben lesen: 40 von 120“. Ist alles fertig, laden die Listen von selbst neu. Ein komplettes Einlesen liest auch alle Albuminhalte neu und dauert bei großen Bibliotheken einige Minuten.

Neue Fotos erscheinen im Tool erst nach dem Einlesen. Das geht **täglich** zu einer Uhrzeit oder **alle X Stunden**, in der gewählten Zeitzone und mit Sommer- und Winterzeit. Ein verpasster Termin, z. B. weil der Container aus war, wird nachgeholt. Schlägt das Einlesen fehl, versucht es das Tool nach 15 Minuten erneut.

**Danach sichere Ortsvorschläge vormerken:** Nach jedem automatischen Einlesen landen die sicheren Ortsvorschläge unter **Vorgemerkt**, als Eintrag „Automatisch …: sichere Orte“. Übertragen wird erst, wenn du es dort bestätigst. Dafür braucht es keinen n8n-Workflow mehr.

## Albumvorschläge

- **Reise ab km von zu Hause:** Ab dieser Entfernung zählen Fotos als „unterwegs“ (Standard 50 km).
- **Mindestens Medien:** Kleinere Ausflüge werden nicht vorgeschlagen (Standard 20).
- **Zuhause:** leer = automatisch erkennen. Sonst per Ortssuche festlegen, z. B. nach einem Umzug oder für einen zweiten Wohnort.

## Immich-Zustand (Wächter)

Das Tool prüft alle 10 Minuten, ob mit Immich etwas nicht stimmt, und zeigt das Ergebnis oben auf der **Startseite** (aufgeklappt: alle Prüfungen, **↻ Jetzt prüfen**). Geprüft wird:

- **Immich erreichbar:** antwortet der Server?
- **Uploads je Person:** wann zuletzt etwas Neues ankam (externe Bibliotheken zählen nicht). Kommt bei jemandem länger als die eingestellten Tage nichts, scheitern Uploads vom Handy womöglich still – z. B. weil Immich auf der Platte nicht schreiben darf. Wer selten fotografiert, stellt die Grenze höher oder auf 0 (aus).
- **Speicher:** wie voll die Platte ist, auf der Immich speichert (Warnung ab der eingestellten Grenze, Fehler ab 97 %). Ist die Platte plötzlich **viel kleiner als sonst**, ist die Upload-Platte vermutlich nicht eingebunden und Immich schreibt auf die Systemplatte – das meldet der Wächter sofort.
- **Immich-Aufgaben:** ob seit der letzten Quittierung Aufgaben fehlgeschlagen sind (Vorschaubilder, Videos umwandeln, Gesichter …). Fehler von früher zählen nicht. **Passt so (quittieren)** übernimmt den aktuellen Stand als normal – ebenso eine bewusst getauschte, kleinere Platte.
- **Datenbank-Sicherung:** wie alt die neueste Sicherung von Immich ist (Immich: Verwaltung → Einstellungen → Sicherung). 0 = nicht prüfen.

Aufgaben und Sicherung kann Immich nur einem **Admin-API-Key** zeigen, mit den Rechten „queue.read“ (bzw. „job.read“) und „maintenance“ oder „Alle“. Fehlt das, steht dort „nur mit Admin-API-Key prüfbar“ – das ist kein Fehler.

**Melden:** Mit dem Haken kommen Probleme per ntfy/Telegram (Kanal wie beim Wochenbericht) – erst, wenn ein Problem **zweimal hintereinander** auftritt (ein kurzer Neustart von Immich löst also nichts aus), und noch einmal mit „wieder in Ordnung“. In Home Assistant gibt es dafür die Sensoren **Immich-Zustand**, **Immich-Problem**, **Immich-Speicher belegt**, **Letzte Datenbank-Sicherung** und **Letzter Upload** sowie die Entität **Ereignis** für Automationen.

## Wochenbericht

Einmal pro Woche eine kurze Nachricht aufs Handy: offene Duplikate, verortbare Fotos (davon sicher), Reisen ohne Album, was zum Aufräumen ansteht, falsche Zeiten und was vorgemerkt ist. Dafür braucht es kein n8n.

- **ntfy:** In der ntfy-App ein Thema abonnieren (z. B. `https://ntfy.sh/ein-langer-zufaelliger-name`) und genau diese Adresse eintragen. Mit eigenem ntfy-Server oder geschütztem Thema zusätzlich ein Zugangstoken.
- **Telegram:** Bei @BotFather einen Bot anlegen, dessen Token eintragen, dem Bot einmal schreiben und die eigene Chat-ID eintragen (z. B. über @userinfobot).
- **Testnachricht senden** speichert die Einstellungen und schickt sofort eine Nachricht.

Verpasst der Container den Termin, holt er ihn beim nächsten Start nach, solange es dieselbe Woche ist.

**An diesem Tag:** Über denselben Kanal kommt auf Wunsch jeden Morgen eine Nachricht mit den Fotos vom selben Kalendertag aus früheren Jahren, z. B. „vor 2 Jahren (2024): 23 Fotos – Siena“. Antippen öffnet bei ntfy das schönste Foto direkt in der Immich-App (Favorit, sonst ein Foto aus einem Album). Bei Telegram steht ein Link zur Weboberfläche darunter. An Tagen ohne frühere Fotos kommt nichts. Screenshots, archivierte Fotos und das Prüf-Album zählen nicht. **Heute testen** schickt die heutige Nachricht sofort.

## Home Assistant (MQTT)

Optional: Das Tool schickt seine Kennzahlen (Duplikate, Fotos ohne Ort, Aufräumen, Album- und Tag-Vorschläge, Vorgemerkt, letzter Scan, Version) per MQTT an den Broker. Home Assistant legt über die MQTT-Integration das Gerät **„Immich-Pflege“** mit diesen Sensoren und dem Knopf **„Neu scannen“** von selbst an.

- **Broker**, **Port** und ggf. **Benutzer/Passwort** des MQTT-Brokers eintragen, den Haken setzen, speichern.
- **Adresse dieses Tools:** z. B. `http://192.168.0.114:2222` – damit führt „Gerät besuchen“ in Home Assistant hierher.
- Gesendet wird nach jeder Änderung (Einlesen, Vormerken, Übertragen, Rückgängig) und zusätzlich alle **… Sekunden**. **Jetzt senden** schickt sofort.
- Darunter steht, ob die Verbindung steht. Ist der Broker nicht erreichbar, versucht es das Tool im Hintergrund weiter – sonst läuft alles normal.
- Dazu kommen der **Immich-Zustand** (siehe oben), **Galerie-Besucher** und **Galerie-Downloads** und die Entität **Ereignis**: Sie meldet `problem`, `wieder_ok`, `galerie_erster_besuch`, `galerie_besucher` und `galerie_download` – ideal als Auslöser für eigene Automationen (z. B. Licht blinken lassen, wenn Immich ein Problem hat).
- Übernehmen, Löschen oder Taggen geht bewusst **nicht** über Home Assistant, nur hier mit Vorschau.

## Automatisch vormerken

Unter **Automatisch einlesen**: Nach jedem automatischen Einlesen werden die angehakten Arten vorgemerkt (sichere Orte, identische Duplikate, Messenger-Kopien, Original + Bearbeitung, Serienbilder stapeln). Dazu wählst du, ob Duplikat-Kopien ins Prüf-Album oder in den Papierkorb sollen. Übertragen wird erst unter Vorgemerkt. Per `.env`: `AUTO_STAGE=identisch,messenger,serien`, `AUTO_STAGE_ACTION=album`.

## Duplikate

- **Prüf-Album:** Name des Albums für nicht behaltene Kopien.
- **Bei Original + Bearbeitung behalten:** die bearbeitete Fassung (`IMG_E…`, Standard) oder das Original.
- **Bild-Fingerabdruck:** Findet ähnliche Kopien, etwa per WhatsApp verschickte Fotos. Lädt dafür einmalig das kleine Vorschaubild jedes Fotos.

## Fotos ohne Ort

- **Zeitfenster:** Wie weit ein Foto mit GPS zeitlich entfernt sein darf (Standard ±2 Stunden).
- **Externe Bibliotheken:** Standardmäßig werden sie nicht geändert. Zum Freigeben muss der Ordner in Immich beschreibbar eingebunden sein (ohne `:ro`), weil Immich den Ort zusätzlich in eine `.xmp`-Datei neben dem Original schreibt.
- **Screenshots ausblenden:** Screenshots und Bildschirmaufnahmen tauchen nicht auf.

## Zugang

- **Benutzername + Passwort** aktivieren die Anmeldeseite. Mit „Angemeldet bleiben“ gilt die Anmeldung 90 Tage und verlängert sich bei Benutzung.
- **Neues Passwort** meldet alle anderen Geräte ab.
- **Login abschalten:** Benutzername leeren und speichern.
- **n8n und curl** melden sich per Basic Auth mit denselben Daten an.

## Als App installieren

Die Oberfläche lässt sich wie eine App auf den Startbildschirm legen – mit eigenem Symbol und ohne Adressleiste:

- **iPhone/iPad (Safari):** Teilen-Knopf → **„Zum Home-Bildschirm“**.
- **Android (Chrome):** Menü ⋮ → **„App installieren“** bzw. **„Zum Startbildschirm hinzufügen“**.

Als richtige App (eigenes Fenster) bietet Chrome das nur über **HTTPS** an, also z. B. hinter einem Reverse Proxy. Über `http://IP:2222` legt Chrome nur eine Verknüpfung an; Safari öffnet die Seite auch dann ohne Adressleiste. Die App speichert nichts zwischen – die Daten kommen immer frisch vom Server.

## Updates

Die Karte **Version** zeigt den laufenden Stand. Es gibt zwei Wege für Updates:

### Update-Dienst auf dem Server (empfohlen)

Ein kleiner Dienst auf dem Docker-Server (systemd) übernimmt die Updates. Die App selbst bekommt **keine** Rechte am Server, sie legt nur einen Auftrag in `data/updater/` ab.

1. **Vorbereiten:** Stündlich, oder per „Jetzt auf Updates prüfen“, holt der Dienst neue Versionen von GitHub und baut sie **komplett fertig**. Die laufende Version bleibt dabei unberührt.
2. **Letzter Blick:** Die Karte zeigt „Version … ist vorbereitet“ mit allen Änderungen, am Zahnrad erscheint ein roter Punkt.
3. **Umschalten per Klick:** Der Wechsel dauert nur Sekunden. Startet die neue Version nicht sauber, schaltet der Dienst **automatisch auf die alte zurück** und zeigt den Fehler an.

Eingerichtet wird der Dienst einmalig mit `sudo ./installieren.sh` (oder nur der Dienst: `sudo ./updater/install.sh`) im Projektordner auf dem Server. Danach hält er sich selbst aktuell: Bringt ein Update eine neue Fassung des Dienstes mit, übernimmt er sie beim Umschalten. Entfernen: `sudo ./updater/install.sh --entfernen`.

### n8n-Workflow (optional)

Nur nötig, wenn auf dem Server kein systemd läuft. Ohne Update-Dienst startet **Jetzt aktualisieren** den n8n-Workflow `n8n/immich-pflege-update.json`, dafür die Webhook-Adresse eintragen. Header-Name leer lassen bedeutet: Webhook ohne Authentifizierung. Hier wird erst nach dem Klick geholt und gebaut, das dauert 1–3 Minuten.
