<p align="center"><img src="app/static/logo.svg" width="96" alt="Logo von STL-Copilot"></p>

# STL-Copilot

**Deine 3D-Druck-Sammlung im Browser.** STL-Copilot zeigt die Ordner auf deinem NAS oder Server als Projekte: mit drehbaren 3D-Vorschauen, Beschreibungen, Suche, Download und direktem Öffnen im Slicer.

Version 1.5.2 · Entwickelt von [ossilampe](https://github.com/ossilampe) · Läuft in einem einzigen Docker-Container

![Projekte mit 3D-Vorschau](bilder/projekte-dunkel.png)

Alle Modelle in der Übersicht drehen sich, wenn du mit der Maus darüberfährst oder daran ziehst:

![Drehende 3D-Vorschauen](bilder/drehen.gif)

*Die Bilder zeigen Beispieldaten.*

## Inhalt

- [Was es kann](#was-es-kann)
- [Rundgang mit Bildern](#rundgang-mit-bildern)
- [Installation](#installation)
- [Passwort vergessen](#passwort-vergessen)
- [Aktualisieren und sichern](#aktualisieren-und-sichern)
- [Einstellungen im Container](#einstellungen-im-container)
- [Android-App und API](#android-app-und-api)
- [Hilfe bei Problemen](#hilfe-bei-problemen)
- [Für Entwickler](#für-entwickler)

## Was es kann

- **Ordner bleiben Ordner:** Deine Ordnerstruktur ist die Projektstruktur. Du musst nichts importieren oder umsortieren.
- **Mehrere Bibliotheken:** Binde beliebig viele Verzeichnisse ein, auf Wunsch schreibgeschützt.
- **3D sofort sichtbar:** STL, 3MF, OBJ, STEP und GLB erscheinen als drehbare Modelle, G-Code als Druckbahnen.
- **Druckangaben:** Druckzeit, Gewicht, Filamente mit Farbe und Einstellungen aus 3MF und G-Code.
- **Beschreibungen:** Eine md-Datei im Ordner wird angezeigt und lässt sich direkt im Browser bearbeiten.
- **Slicer:** Mit einem Klick am PC in Bambu Studio oder OrcaSlicer öffnen.
- **Download:** Einzelne Dateien oder ganze Ordner als ZIP.
- **Drei Ansichten:** Kacheln, Liste mit Details und einfache Liste.
- **Suche und Favoriten:** Gesucht wird in Namen und Beschreibungen.
- **Benutzer:** Leser, Bearbeiter und Verwalter mit eigenen Rechten.
- **API-Tokens:** Zugang für Apps und Skripte, mit QR-Code, einzeln sperrbar.
- **Aussehen:** Hell oder dunkel, eigene Farben, Deutsch und Englisch, auch am Handy.

### Welche Dateien eine Vorschau haben

| Art | Formate |
|---|---|
| 3D-Modelle | STL, 3MF, OBJ, STEP/STP, GLB |
| Druckbahnen | G-Code, `.gcode.3mf` |
| Bilder | JPG, PNG, WebP, GIF, SVG, BMP, AVIF |
| Dokumente und Text | PDF, MD, TXT, CSV, JSON, YAML, XML, SCAD, Quelltext |
| Video und Ton | MP4, WebM, MP3, OGG, WAV |
| Archive | ZIP (Inhaltsliste) |

Andere CAD-Dateien wie F3D oder FCStd werden aufgelistet und lassen sich herunterladen.

## Rundgang mit Bildern

### Projektordner

Ein Klick auf ein Projekt öffnet den Ordner mit Beschreibung und allen Dateien. Unterordner wie „STL“ oder „Bilder“ zählen zum Projekt.

![Geöffneter Projektordner](bilder/ordner.png)

### Beschreibung bearbeiten

Links schreibst du, rechts siehst du das Ergebnis. Bilder aus dem Ordner fügst du über eine Auswahl ein. Vor jedem Speichern wird die alte Fassung gesichert.

![Beschreibung bearbeiten](bilder/beschreibung-bearbeiten.png)

Gesucht wird nach `Beschreibung.md`, `README.md`, `description.md` und `index.md`, danach nach der ersten anderen md-Datei.

### Modell ansehen und im Slicer öffnen

In der großen Ansicht siehst du Maße, Volumen und Bauplatte. Mit den Pfeiltasten blätterst du weiter.

![3D-Ansicht eines STL-Modells](bilder/viewer-stl.png)

| 3MF | G-Code Schicht für Schicht |
|:---:|:---:|
| ![3MF-Datei](bilder/viewer-3mf.png) | ![G-Code mit Schichtregler](bilder/viewer-gcode.png) |

> [!NOTE]
> Die Slicer-Knöpfe gibt es nur am PC, denn Bambu Studio und OrcaSlicer laufen nicht auf dem Handy. Bei OrcaSlicer muss in dessen Einstellungen die Verknüpfung für `orcaslicer://`-Links eingeschaltet sein.

### Druckzeit, Gewicht und Filament

STL-Copilot liest die Druckangaben aus 3MF- und G-Code-Dateien. Das Wichtigste steht schon auf der Kachel:

![Kacheln mit Druckzeit, Gewicht und Filamentfarben](bilder/druck-kacheln.png)

Beim Anklicken kommen alle Einzelheiten dazu: Menge je Filament, Platten mit Bild und Teilen, Schichthöhe, Füllung, Wände, Düse und Drucker.

| Geslicte Datei | Projektdatei |
|:---:|:---:|
| ![Druckangaben einer geslicten Datei](bilder/druck-geslict.png) | ![Druckangaben einer Projektdatei](bilder/druck-projekt.png) |

| Datei | Filament, Farben, Einstellungen | Druckzeit und Mengen |
|---|:---:|:---:|
| Geslicte Datei `.gcode.3mf` | ja | ja |
| G-Code aus Bambu Studio, OrcaSlicer, PrusaSlicer | ja | ja |
| G-Code aus Cura | teilweise | Zeit und Länge |
| Projektdatei `.3mf` aus Bambu Studio oder OrcaSlicer | ja | nein |

> [!NOTE]
> Projektdateien enthalten keine Druckzeit und keine Gramm, weil diese erst beim Slicen entstehen. Exportiere die Platte in Bambu Studio als geslicte Datei, wenn du sie sehen möchtest.

### Drei Ansichten

| Kacheln | Liste mit Details | Liste |
|:---:|:---:|:---:|
| ![Kacheln](bilder/ansicht-kacheln.png) | ![Liste mit Details](bilder/ansicht-details.png) | ![Liste](bilder/ansicht-liste.png) |

### Hell oder dunkel, wie du magst

![Helles Design](bilder/projekte-hell.png)

![Einstellungen für die Darstellung](bilder/einstellungen-darstellung.png)

### Am Handy

| Projekte | Ordner | Modell |
|:---:|:---:|:---:|
| ![Projekte am Handy](bilder/handy-projekte.png) | ![Ordner am Handy](bilder/handy-ordner.png) | ![Modell am Handy](bilder/handy-viewer.png) |

### Benutzer verwalten

| Rolle | Ansehen und laden | Beschreibungen bearbeiten | Benutzer und Bibliotheken verwalten |
|---|:---:|:---:|:---:|
| Leser | ja | nein | nein |
| Bearbeiter | ja | ja | nein |
| Verwalter | ja | ja | ja |

![Benutzerverwaltung](bilder/einstellungen-benutzer.png)

### Bibliotheken und System

| Bibliotheken | System |
|:---:|:---:|
| ![Bibliotheken](bilder/einstellungen-bibliotheken.png) | ![Systemeinstellungen](bilder/einstellungen-system.png) |

## Installation

### Das brauchst du

- einen Server oder ein NAS mit **Docker** und **Docker Compose**
- den Pfad zu deinem Ordner mit den Druckdateien

Getestet ist STL-Copilot auf einem UGREEN-NAS mit Intel-/AMD-Prozessor (x86-64).

### 1. Dateien holen

```bash
git clone https://github.com/ossilampe/Docker.git
cd Docker/STL-Copilot
```

Ohne git: auf GitHub **Code → Download ZIP** wählen, entpacken und den Ordner `STL-Copilot` auf den Server kopieren.

### 2. Benutzernummer herausfinden

Der Container soll mit dem Benutzer laufen, dem deine Dateien gehören:

```bash
id
```

Die Ausgabe enthält zum Beispiel `uid=1000` und `gid=10`. Daraus wird im nächsten Schritt `user: "1000:10"`.

### 3. docker-compose.yml anpassen

Passe `user` und die Ordner unter `volumes` an:

```yaml
services:
  stl-copilot:
    build: .
    image: stl-copilot:1.5.2
    container_name: stl-copilot
    restart: unless-stopped
    user: "1000:1000"              # Benutzer- und Gruppennummer aus Schritt 2
    ports:
      - "8095:8080"                # links der Port, unter dem du die Seite öffnest
    environment:
      TZ: Europe/Berlin
    volumes:
      - ./daten:/data              # Datenbank und Vorschauen
      # links der Ordner auf dem Server, rechts der Name in STL-Copilot
      - /pfad/zu/3D-Druck:/bibliotheken/3D-Druck
      # weitere Ordner, ":ro" bedeutet schreibgeschützt
      # - /pfad/zu/Archiv:/bibliotheken/Archiv:ro
```

### 4. Datenordner anlegen und starten

Setze bei `chown` dieselben Nummern ein wie bei `user`:

```bash
mkdir -p daten
sudo chown 1000:1000 daten
docker compose up -d --build
```

Beim ersten Mal wird das Image gebaut, das dauert einige Minuten.

### 5. Ersten Zugang anlegen

Öffne `http://<adresse-des-servers>:8095` und lege deinen Zugang an.

> [!IMPORTANT]
> Mach das direkt nach dem Start: Wer die Seite zuerst öffnet, wird Verwalter.

Jeder Ordner unter `/bibliotheken/` wird beim ersten Start automatisch zur Bibliothek. Später eingebundene Ordner fügst du unter **Einstellungen → Bibliotheken** hinzu.

### Was mit deinen Dateien passiert

STL-Copilot verschiebt, löscht und benennt nichts um. Geschrieben wird nur eine einzige Sache: die Beschreibung (md-Datei), wenn du sie im Browser speicherst. Mit `:ro` hinter dem Ordner ist auch das ausgeschlossen.

### Zugriff von außen

STL-Copilot ist für das Heimnetz gedacht. Von unterwegs nimmst du am besten ein VPN. Hinter einem Reverse-Proxy mit https trägst du dessen Adresse als `TRUSTED_PROXY` ein.

## Passwort vergessen

![Anmeldung mit Hilfe bei vergessenem Passwort](bilder/anmeldung.png)

**Ein Benutzer hat sein Passwort vergessen:** Ein Verwalter setzt unter **Einstellungen → Benutzer** ein neues. Bei der nächsten Anmeldung muss der Benutzer ein eigenes vergeben.

**Kein Verwalter kommt mehr hinein:** Dann hilft die Konsole auf dem Server.

```bash
docker exec -it stl-copilot verwaltung passwort NAME
```

Der Befehl löscht das alte Passwort, meldet alle Browser dieses Benutzers ab und zeigt ein Einmal-Passwort an:

```text
Das Passwort von „Anna“ ist gelöscht, alle Browser sind abgemeldet.

    Einmal-Passwort: xxxx-xxxx-xxxx

Beim nächsten Anmelden muss ein neues Passwort vergeben werden.
```

| Befehl | Was er macht |
|---|---|
| `verwaltung benutzer` | zeigt alle Benutzer mit Rolle |
| `verwaltung passwort NAME` | löscht das Passwort und gibt ein Einmal-Passwort aus |
| `verwaltung passwort NAME --tokens-sperren` | löscht zusätzlich alle API-Tokens, zum Beispiel nach einem Handyverlust |
| `verwaltung verwalter NAME` | gibt einen Benutzer frei und macht ihn zum Verwalter |

Vor jeden Befehl gehört `docker exec -it stl-copilot`. Namen mit Leerzeichen setzt du in Anführungszeichen.

## Aktualisieren und sichern

**Aktualisieren:** Sichere vorher deine angepasste `docker-compose.yml`, denn die neue Fassung kann eine geänderte enthalten.

```bash
git pull
docker compose up -d --build
```

**Sichern:** Container stoppen, den Ordner `daten` kopieren, wieder starten.

```bash
docker compose stop
sudo cp -a daten daten-sicherung
docker compose start
```

In `daten` liegen Datenbank, Vorschauen und die alten Fassungen deiner Beschreibungen. Der Unterordner `daten/cache` darf jederzeit weg, die Vorschauen werden dann neu erzeugt.

## Einstellungen im Container

Diese Angaben sind freiwillig und kommen in der `docker-compose.yml` unter `environment`:

| Name | Bedeutung |
|---|---|
| `TZ` | Zeitzone, zum Beispiel `Europe/Berlin` |
| `ADMIN_USER`, `ADMIN_PASSWORD` | legt den ersten Verwalter beim Start an statt über die Webseite |
| `TRUSTED_PROXY` | Adresse des Reverse-Proxys |
| `PREVIEW_JOBS` | gleichzeitige Umwandlungen, Standard 2 |

## Android-App und API

Eine eigene Android-App ist geplant: **[STL-Copilot App](https://github.com/ossilampe/Apps/tree/main/Android/STL-Copilot-App)**

Den Zugang dafür erstellst du unter **Einstellungen → Apps & API**. Nimm für jedes Gerät einen eigenen Token, dann kannst du ihn einzeln sperren.

![API-Token mit QR-Code](bilder/einstellungen-api.png)

Für eigene Skripte: Alle Aufrufe beginnen mit `/api/v1`, die vollständige Beschreibung liegt auf deinem Server unter `/api/openapi.json`.

```bash
curl -H "Authorization: Bearer sc_DEIN_TOKEN" "http://<adresse-des-servers>:8095/api/v1/entries?q=vase"
```

| Aufruf | Zweck |
|---|---|
| `POST /app-login` | Name und Passwort gegen einen Token tauschen |
| `GET /folders`, `GET /folders/{id}` | Bibliotheken, Ordnerinhalt mit Beschreibung |
| `GET /entries?q=…&ext=.stl&projects=true` | Suche und Filter, seitenweise |
| `GET /files/{id}/thumb`, `/geometry`, `/raw`, `/download` | Vorschaubild, 3D-Daten, Datei |
| `GET /files/{id}/print`, `/plates/{n}` | Druckangaben, Bild einer Druckplatte |
| `PUT /folders/{id}/description` | Beschreibung speichern (Token mit Schreibrecht) |
| `PUT` und `DELETE /favorites/{id}` | Favoriten |

Benutzer, Bibliotheken und Tokens lassen sich nur im Browser verwalten, nicht mit einem Token.

## Hilfe bei Problemen

| Problem | Lösung |
|---|---|
| Container startet nicht, „unable to open database file“ | Der Ordner `daten` gehört nicht dem Benutzer aus `user`. Schritt 4 wiederholen. |
| Beschreibung lässt sich nicht speichern | Der Benutzer aus `user` darf in den Ordner nicht schreiben, oder er ist mit `:ro` eingebunden. |
| Neue Dateien fehlen | Oben auf das Pfeil-Symbol klicken, dann wird neu eingelesen. |
| Vorschau lädt lange | Beim ersten Mal werden die 3D-Daten vorbereitet, danach geht es schnell. |
| Slicer öffnet sich nicht | Der Slicer muss auf diesem PC installiert sein. Bei OrcaSlicer die Link-Verknüpfung einschalten. |
| Slicer öffnet sich, lädt aber nichts | Der PC erreicht den Server nicht unter dieser Adresse. Unter **Einstellungen → System** die richtige eintragen. |
| „could not find an available … address pool“ beim Start | Docker hat keine freien Netze mehr. In der `docker-compose.yml` die Zeile `network_mode: bridge` ergänzen. |

Meldungen des Containers zeigt `docker logs stl-copilot`.

## Für Entwickler

Python mit FastAPI und SQLite, die Oberfläche ist reines JavaScript mit three.js und braucht keinen Build-Schritt.

```bash
pip install -r requirements.txt pytest httpx
python -m pytest tests
DATA_DIR=./daten LIBRARY_ROOT=/pfad uvicorn app.main:app --port 8095
```

three.js liegt unter der MIT-Lizenz bei, siehe `app/static/vendor`.
