# Weihnachtsbaumauktion

Eine eigenständige, mobiloptimierte Webanwendung für eine hybride Weihnachtsbaumauktion. Keine Kundenkonten und keine Online-Zahlung. Ein gemeinsamer Server ist die verbindliche Datenquelle für digitale und analoge Gebote. Katalog, Losansicht und Auktionsleitung erhalten Änderungen über Server-Sent Events. Bei unterbrochener Stream-Verbindung fragen sie den Stand alle zwei Sekunden ab.

## Schnellstart für einen lokalen Test

Python 3.11+ installieren. Im Projektordner:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export ADMIN_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')"
echo "$ADMIN_PASSWORD"
export PUBLIC_URL=http://127.0.0.1:8000
export ORGANIZER='Name des Veranstalters'
export PRIVACY_CONTACT='Kontaktadresse des Veranstalters'
uvicorn app:app --host 127.0.0.1 --port 8000 --no-access-log
```

Unter Windows PowerShell die Umgebung mit `.venv\Scripts\Activate.ps1` aktivieren und Variablen mit `$env:ADMIN_PASSWORD = '...'` usw. setzen.

- Katalog: http://127.0.0.1:8000/
- Auktionsleitung über http://127.0.0.1:8000/admin mit dem gesetzten `ADMIN_PASSWORD`
- Präsentationsansicht für Projektor oder Tafel nach Anmeldung über „Live-Anzeige“ in der Auktionsleitung oder im Team

**Nur für Tests:** localhost ist nicht von Besucherhandys erreichbar. Reale personenbezogene Daten erst über HTTPS erfassen.

## Betrieb auf einem Server

Projekt aus [GitHub](https://github.com/raphael597/Auktionen) klonen. Im Projektordner `cp .env.example .env` und `chmod 600 .env` ausführen. In `.env` ein neues Admin-Passwort setzen (`openssl rand -hex 24`) und die öffentliche HTTPS-Adresse ohne abschließenden Schrägstrich, den Verantwortlichen und den Datenschutzkontakt eintragen. `.env` gehört nur auf den Server.

### Mit Docker Compose

```bash
docker compose up -d --build
```

### Direkt aus dem Dockerfile

```bash
docker build -t auktionen .
docker run -d --name auktionen --restart unless-stopped \
  --env-file .env --mount type=volume,source=auction_data,target=/data \
  -p 127.0.0.1:8000:8000 auktionen
```

Auf einer Hosting-Plattform mit Dockerfile-Build die Variablen aus `.env.example` in den Laufzeiteinstellungen setzen, den internen HTTP-Port `8000` wählen und ein persistentes, für die Container-UID `10001` beschreibbares Volume an `/data` einhängen. Eine Instanz betreiben. SQLite speichert dort die Lose, Bilder und Gebote. Der HTTP-Healthcheck läuft über `GET /api/trees`.

### Coolify und Daten bei Redeploys

Im bestehenden Auktionsdienst unter **Persistent Storage → Add → Volume Mount** einen festen Volume-Namen wie `auction_data` und als **Destination Path** `/data` eintragen. Wenn bereits ein Volume für `/data` hinterlegt ist, dieses weiterverwenden. Lose, Bilder, Gebote und das Protokoll liegen in `/data/auction.sqlite3`. Ein neuer Container liest dieselbe Datenbank, solange er dasselbe Volume einbindet.

Wenn schon Daten vorhanden sind und `/data` bisher im Container selbst liegt, vor dem ersten Redeploy eine konsistente SQLite-Sicherung aus dem laufenden Container erstellen und sie ins neue Volume übertragen. Das Image bricht den Start ab, wenn am Datenverzeichnis kein dauerhafter Datenträger eingebunden ist. So kann ein Container ohne Volume keine neue, leere Auktionsdatenbank öffnen.

Nach einer Domainänderung in Coolify den Dienst neu deployen. Für QR-Codes und Gebote übernimmt die Anwendung die von Coolify beim Start bereitgestellten Domains. Wenn mehrere Domains hinterlegt sind, wählt `PUBLIC_URL` eine davon aus. Außerhalb von Coolify legt `PUBLIC_URL` die öffentliche Adresse fest.

Für Mitauktionatoren in Coolify unter **Environment Variables** ein eigenes `TEAM_PASSWORD` mit mindestens acht Zeichen setzen und den Dienst neu deployen. Bei direktem Docker-Betrieb steht die Variable in der `.env`. Beide Zugänge melden sich unter `/admin` an. Das Team-Passwort öffnet die Ansicht für Vor-Ort-Gebote mit Losübersicht und QR-Scan. Der Zugang zur Auktionsleitung verwendet `ADMIN_PASSWORD`.

### HTTPS und Funktionstest

Bei den beiden obigen Befehlen ist die App am Host unter `127.0.0.1:8000` erreichbar. Eine DNS-Adresse auf den Server zeigen lassen und HTTPS über einen Reverse Proxy einrichten. So sieht die Konfiguration für Caddy auf demselben Host aus. Die Beispieldomain durch die echte Domain ersetzen.

```caddyfile
auktion.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Ports 80 und 443 für den Reverse Proxy freigeben. Änderungen in die bestehende Proxy-Konfiguration einfügen. Zugangsdaten nur über HTTPS nutzen. Uvicorn übernimmt die Client-IP nur von vertrauenswürdigen Proxys. Bei Coolify kann `FORWARDED_ALLOW_IPS` mit der internen Adresse des zuständigen Proxys gesetzt werden. Dieser muss eingehende Weiterleitungsheader am öffentlichen Rand überschreiben. Ohne diese Zuordnung teilen sich Anfragen desselben Proxys die Kontingente.

Die Anwendung begrenzt die Anmeldung auf zehn Versuche pro Minute und Client-Adresse. `BIDS_PER_IP_MINUTE` steuert den entsprechenden Wert für Online-Gebote. `MAX_LIVE_CONNECTIONS` begrenzt gleichzeitig offene Live-Verbindungen. Bei ausgelastetem Live-Stream wechseln Browser zur regelmäßigen Aktualisierung. Die Gebotswarteschlange hat eigene Reserven für Vor-Ort-Gebote.

Mit `curl -f https://DEINE-DOMAIN/api/trees` prüfen, ob der Katalog erreichbar ist. Unter `/admin` Testbäume anlegen und ein gemeinsames Ende für den Probelauf speichern. Mit einem zweiten Gerät über mobile Daten einen QR-Code scannen und bieten, parallel vor Ort ein Gebot erfassen und nach Ablauf die Zuschlagsliste und den CSV-Export prüfen. Für den Probelauf ein separates Datenvolume verwenden.

## Ablauf am Veranstaltungstag

- Unter `/admin` legt „Demo-Los anlegen“ eine ausgefüllte Nordmanntanne mit drei Fotos und 30 € Beispiel-Startpreis an. Mit „Demo ansehen“ oder dem Los-QR lässt sich die Galerie vorführen. Über „Als Live-Los veröffentlichen“ wird daraus ein reguläres Los im Katalog. Prüfe vorher Angaben, Fotos und Startpreis. Der vorhandene Link und der QR-Code bleiben gültig. Online-Gebote sind möglich, sobald sie für die Auktion freigegeben sind.
- Unter `/admin` über „Los anlegen“ Name, Beschreibung und Startpreis erfassen. Pro Los sind bis zu acht Fotos möglich. JPG, PNG und WebP bis 8 MB werden auf maximal 1600 Pixel verkleinert und als JPEG ohne EXIF gespeichert. Das ausgewählte Hauptbild erscheint im Katalog und zuerst in der Losgalerie.
- Für gedruckte Schilder in der Auktionsleitung „5 Lose vorbereiten“ wählen. „Baum-Flyer“ enthält je einen A4-Flyer mit festem Baum-QR-Code und lässt sich über „Drucken / PDF“ speichern. Bis zur Freigabe zeigt der Link eine Vorbereitungsseite. Namen, Startpreise und Fotos lassen sich später unter „Bearbeiten“ ergänzen. Die Freigabe ändert die QR-Links nicht. Für die gedruckten Flyer die öffentliche Domain des Auktionsdienstes verwenden.
- „Löschen“ verschiebt ein Los in den Papierkorb und entfernt es aus Katalog, Live-Anzeige und Zuschlagsliste. „Vorbereitung zurücknehmen“ verschiebt die aktuelle Gruppe der vorbereiteten Lose gemeinsam. Im Papierkorb lassen sich einzelne Lose oder eine ganze Gruppe mit QR-Link, Fotos und Geboten wiederherstellen.
- Im Papierkorb löscht „Endgültig löschen“ ein Los mitsamt Fotos und Geboten. „Papierkorb leeren“ löscht alle Einträge im Papierkorb. Danach rücken die übrigen Losnummern und sichtbaren Baumadressen wie `/baum/1` auf. Neu erzeugte QR-Codes enthalten eine feste Baumreferenz. Damit führen sie auch nach einer erneuten Nummerierung zum zugehörigen Baum.
- Die Auktionsleitung kann die Losliste nach Losnummer oder Name durchsuchen. Ein gewähltes Los zeigt den Preis, das führende Gebot, Kontaktdaten und die Historie. Katalog-QR und Los-QR-Codes lassen sich über „Drucken / PDF“ ausgeben. Die eingestellte öffentliche URL muss stimmen.
- Unter „Auktionsende festlegen“ Datum und Uhrzeit in deutscher Ortszeit speichern. Die voreingestellte Uhrzeit ist 18:30 Uhr. Das Ende gilt nach dem Speichern und kann bis zum Ablauf geändert werden. Der Katalog zeigt den gespeicherten Zeitpunkt an.
- Gäste öffnen ein Los und sehen das vorausgefüllte Mindestgebot. Sie können den Betrag eintippen oder in Schritten von 5 €, 10 € und 20 € erhöhen. Für ein Gebot geben sie ihren Namen sowie eine Telefonnummer oder E-Mail-Adresse an und bestätigen das Gebot verbindlich. Sie erhalten eine Gebotsnummer. Die Leitung sieht Kontaktdaten. Öffentlich erscheinen ausschließlich Losdaten und Beträge.
- Vor-Ort-Gebote über „Bieten“ in der Losliste oder „Gebot vor Ort“ im geöffneten Los erfassen. Das Formular verwendet dieselben Betragstasten wie die öffentliche Losansicht. Bereits vor Ort erfasste Personen lassen sich auswählen, um Name und den hinterlegten Kontakt zu übernehmen. Nach dem Speichern zeigt das Formular die Gebotsnummer und ist direkt für das nächste Gebot bereit. Die Verbindlichkeit muss für jedes Gebot bestätigt werden. Falsche Einträge über „Korrigieren“ mit Begründung stornieren und ggf. atomar durch ein neues verbindliches Vor-Ort-Gebot ersetzen. Alte Einträge bleiben im Protokoll.
- „QR scannen“ in der Auktionsleitung öffnet die Kamera und führt vom Baum-QR-Code direkt zum Vor-Ort-Gebot für das offene Los. Der Kamerazugriff braucht HTTPS und eine Browserfreigabe. Ein Foto des Codes lässt sich ebenfalls auswählen. Die Erkennung erfolgt lokal im Browser. Der enthaltene Decoder jsQR 1.4.0 steht unter der Apache-2.0-Lizenz in `assets/jsqr-LICENSE.txt`.
- „Live-Anzeige“ öffnet `/anzeige` nach Anmeldung für die Tafel. Alle sichtbaren Lose, Beträge und die verbleibende Zeit stehen im Vollbild bereit. Die große Bildfläche zeigt den Baum mit dem zuletzt gespeicherten Gebot, das für sein Los noch gültig und führend ist. Bis zum ersten Gebot erscheint das erste offene Los. Die Ansicht zeigt keine Namen oder Kontaktdaten.
- Über „Pausieren“ lassen sich Online-Gebote bis zum gemeinsamen Ende unterbrechen. Gebote vor Ort bleiben bis zur Endzeit möglich. Zum gemeinsamen Ende schließt der Server alle offenen Lose und sperrt Online- und Vor-Ort-Gebote. Geschlossene Lose sind im Katalog als beendet markiert.
- Nach Ablauf erscheint die „Zuschlagsliste“ in der Auktionsleitung. Sie enthält Name, gewählten Kontaktweg und Preis des jeweils höchsten gültigen Gebots pro Los und lässt sich als CSV herunterladen. Zahlung und Abholung erfolgen vor Ort.
- Die Fotos und Angaben eines beendeten Loses bleiben über den Katalog und den Los-QR erreichbar. Über „Auktion wieder starten“ kann die Auktionsleitung eine neue Endzeit festlegen. Gemeinsam beendete Lose öffnen wieder, Gebote und Protokoll bleiben erhalten. Bereits mitgeteilte Zuschläge vor dem Neustart klären.

## Bewusste Entscheidungen und Grenzen

- Mindeststeigerung 1 EUR, erstes Gebot mindestens Startpreis. Ein Serverprozess verarbeitet vollständige Gebotsanfragen in Eingangsreihenfolge. Bei gleich hohen Geboten entscheidet die Reihenfolge am Server, da sich die Netzlaufzeiten unterscheiden können. Beträge zählen nach der SQLite-Transaktion, identische Wiederholungsanfragen erzeugen kein weiteres Gebot.
- Auktionsleitung und Team haben getrennte gemeinsame Passwörter. Die Sitzung läuft nach zwölf Stunden ab und lässt sich über „Abmelden“ vorzeitig beenden. Es gibt keine individuellen Mitarbeiterkonten und keine Verifikation der Kontaktdaten. Missbräuchliche oder erfundene Gebote sind möglich. Unstimmigkeiten vor Zuschlag klären. Gebotsdaten sind nicht öffentlich.
- Keine Rechtsprüfung: Der Datenschutz- und Teilnahmehinweis ist ein Entwurf, der vor Freigabe mit dem tatsächlichen Veranstalter, Hosting, Löschfrist, Kontakt, Teilnahmeberechtigung und weiteren Bedingungen abzugleichen ist. Bei Verbraucherverträgen ggf. weitere Informationspflichten prüfen. Minderjährige und deren Teilnahme gesondert klären. Eine Checkbox allein garantiert keinen durchsetzbaren Vertrag. Keine Kartenzahlung, kein Versand, keine Benachrichtigungs-SMS.
- Keine automatische Löschroutine. Nach Abwicklung Datenbank und Backups entsprechend der tatsächlichen Löschfrist entfernen bzw. zulässige Aufbewahrung getrennt regeln. CSV enthält personenbezogene Daten und muss geschützt werden. Die App hält neue Drosselungszähler jeweils für das laufende Minutenfenster im Arbeitsspeicher. Zugriffsdaten im Proxy ebenfalls auf das erforderliche Maß beschränken.
- Ein Server/SQLite, kein Cluster. Bei Netzausfall analog mit Losnummer und Zeit dokumentieren, Online-Gebote ggf. pausieren und nach Verbindungswiederherstellung kontrolliert nachtragen. Kein Offline-Sync. Nicht zwei unabhängige Datenbanken betreiben.
- Vor dem Einsatz vollständigen End-to-End-Test mit echten Mobilgeräten und stabilem WLAN/Mobilfunk durchführen. Für Backups SQLite-Backup-API verwenden (keine unkoordinierte Kopie nur der WAL-Datenbankdatei). Docker-Volume nicht versehentlich löschen.

## Tests

```bash
pip install httpx
python -m unittest -v test_auction
node --check app.js
```

Die API-Tests prüfen unter anderem Admin-Schutz, Fotos und QR-Codes, konkurrierende Gebote, das gemeinsame Ende mit Zuschlägen, die Demo-Freigabe, CSV-Export sowie Pause und CSRF-Schutz.
