# Weihnachtsbaumauktion

Eine eigenständige, mobiloptimierte Webanwendung für eine hybride Weihnachtsbaumauktion. Keine Kundenkonten und keine Online-Zahlung. Ein gemeinsamer Server ist die verbindliche Datenquelle für digitale und analoge Gebote. Die Ansichten aktualisieren sich alle zwei Sekunden.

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
- Auktionsleitung: http://127.0.0.1:8000/admin (Benutzer `admin`, das gesetzte Passwort)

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

### HTTPS und Funktionstest

Bei den beiden obigen Befehlen ist die App am Host unter `127.0.0.1:8000` erreichbar. Eine DNS-Adresse auf den Server zeigen lassen und HTTPS über einen Reverse Proxy einrichten. So sieht die Konfiguration für Caddy auf demselben Host aus. Die Beispieldomain durch die echte Domain ersetzen.

```caddyfile
auktion.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Ports 80 und 443 für den Reverse Proxy freigeben. Änderungen in die bestehende Proxy-Konfiguration einfügen. Zugangsdaten nur über HTTPS nutzen. Bei Proxybetrieb kann die IP-Drosselung gemeinsame IPs betreffen. Bei Bedarf `BIDS_PER_IP_MINUTE` anpassen und nur vertrauenswürdige Proxys zur Weiterleitung der Client-IP zulassen.

Mit `curl -f https://DEINE-DOMAIN/api/trees` prüfen, ob der Katalog erreichbar ist. Unter `/admin` einen Testbaum anlegen. Mit einem zweiten Gerät über mobile Daten einen QR-Code scannen und bieten, parallel analog bieten, einen Testzuschlag erteilen und den Export prüfen. Für den Probelauf ein separates Datenvolume verwenden.

## Ablauf am Veranstaltungstag

- Unter `/admin` über „Los anlegen“ Name, Beschreibung und Startpreis erfassen. Pro Los sind bis zu acht Fotos möglich. JPG, PNG und WebP bis 8 MB werden auf maximal 1600 Pixel verkleinert und als JPEG ohne EXIF gespeichert. Das ausgewählte Hauptbild erscheint im Katalog und zuerst in der Losgalerie.
- Die Losliste lässt sich nach Losnummer oder Name durchsuchen und nach Status filtern. Ein gewähltes Los zeigt den Preis, das führende Gebot, Kontaktdaten und die Historie. Katalog-QR und Los-QR-Codes lassen sich über „Drucken / PDF“ ausgeben. Die eingestellte öffentliche URL muss stimmen.
- Gäste öffnen den Katalog oder ein Los, sehen Startpreis/Höchstgebot und bieten mit Namen, Telefonnummer und verbindlicher Bestätigung. Sie erhalten eine Gebotsnummer. Die Leitung sieht Kontaktdaten; öffentlich erscheinen ausschließlich Losdaten und Beträge.
- Analoge Gebote über „Gebot vor Ort“ eintragen. Die Zustimmung der bietenden Person muss tatsächlich vorliegen. Falsche Einträge über „Korrigieren“ mit Begründung stornieren und ggf. atomar durch ein neues verbindliches analoges Gebot ersetzen. Alte Einträge bleiben im Protokoll.
- „Zuschlag erteilen“ schließt das Los. Falls in der Zwischenzeit ein neues Höchstgebot eingeht, wird der Zuschlag verweigert und muss erneut bestätigt werden. Über „Pausieren“ lassen sich Online-Gebote unterbrechen. Gebote vor Ort bleiben möglich. Wiederöffnen nur, wenn der bereits erteilte Zuschlag wirksam geklärt wurde.
- Am Ende „Zuschläge CSV“ herunterladen. Die Liste enthält die Käufer, Telefonnummern und Preise aller geschlossenen Lose mit gültigem Höchstgebot. Zahlung und Abholung erfolgen vor Ort.

## Bewusste Entscheidungen und Grenzen

- Mindeststeigerung: 1 EUR; erstes Gebot mindestens Startpreis. Keine automatische Schlusszeit: Auktionsleitung erteilt den Zuschlag. Beträge werden in ganzen Cent gespeichert, Gebote und Zuschläge in SQLite-Transaktionen serialisiert. Identische Wiederholungsanfragen sind idempotent.
- Ein gemeinsamer, passwortgeschützter Admin-Zugang (HTTP Basic Auth); keine individuellen Mitarbeiterkonten, keine SMS-/Telefonnummernverifikation. Missbräuchliche oder erfundene Gebote sind trotzdem möglich. Unstimmigkeiten vor Zuschlag klären. Gebotsdaten sind nicht öffentlich.
- Keine Rechtsprüfung: Der Datenschutz- und Teilnahmehinweis ist ein Entwurf, der vor Freigabe mit dem tatsächlichen Veranstalter, Hosting, Löschfrist, Kontakt, Teilnahmeberechtigung und weiteren Bedingungen abzugleichen ist. Bei Verbraucherverträgen ggf. weitere Informationspflichten prüfen. Minderjährige und deren Teilnahme gesondert klären. Eine Checkbox allein garantiert keinen durchsetzbaren Vertrag. Keine Kartenzahlung, kein Versand, keine Benachrichtigungs-SMS.
- Keine automatische Löschroutine. Nach Abwicklung Datenbank und Backups entsprechend der tatsächlichen Löschfrist entfernen bzw. zulässige Aufbewahrung getrennt regeln. CSV enthält personenbezogene Daten und muss geschützt werden. IP-Drosselungsdaten werden bei weiteren Geboten bereinigt; Zugriffsdaten im Proxy ebenfalls auf erforderliches Maß beschränken.
- Ein Server/SQLite, kein Cluster. Bei Netzausfall analog mit Losnummer und Zeit dokumentieren, Online-Gebote ggf. pausieren und nach Verbindungswiederherstellung kontrolliert nachtragen. Kein Offline-Sync. Nicht zwei unabhängige Datenbanken betreiben.
- Vor dem Einsatz vollständigen End-to-End-Test mit echten Mobilgeräten und stabilem WLAN/Mobilfunk durchführen. Für Backups SQLite-Backup-API verwenden (keine unkoordinierte Kopie nur der WAL-Datenbankdatei). Docker-Volume nicht versehentlich löschen.

## Tests

```bash
pip install httpx
python -m unittest -v test_auction
node --check app.js
```

Die vier API-Testgruppen prüfen Admin-Schutz und Foto/QR, Verbindlichkeit und konkurrierende Gebote, idempotente Wiederholung, Datenschutz des öffentlichen API, analoge Korrektur, veraltete Zuschläge, Export, Pause und CSRF-Schutz.
