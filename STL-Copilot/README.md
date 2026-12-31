<p align="center"><img src="app/static/logo.svg" width="96" alt="STL-Copilot logo"></p>

# STL-Copilot

**Your 3D print collection in the browser.** STL-Copilot shows the folders on your NAS, server or Windows PC as projects: with 3D previews you can rotate, descriptions, search, download and opening directly in the slicer.

Version 1.7.1 · Developed by [ossilampe](https://github.com/ossilampe) · For NAS and servers (Docker) or as a [Windows program](https://github.com/ossilampe/Windows/tree/main/STL-Copilot)

![Projects with 3D preview](bilder/projekte-dunkel.png)

All models in the overview rotate when you move the mouse over them or drag them:

![Rotating 3D previews](bilder/drehen.gif)

*The pictures show sample data and the German interface. The interface is also available in English.*

## Contents

- [What this fork adds](#what-this-fork-adds)
- [What it can do](#what-it-can-do)
- [Tour with pictures](#tour-with-pictures)
- [Installation with Docker](#installation-with-docker)
- [Installation on Windows](#installation-on-windows)
- [Forgotten password](#forgotten-password)
- [Matching with MakerWorld](#matching-with-makerworld)
- [Updating and backing up](#updating-and-backing-up)
- [Container settings](#container-settings)
- [Android app and API](#android-app-and-api)
- [MCP for Claude and other AI programs](#mcp-for-claude-and-other-ai-programs)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)
- [Changes](CHANGELOG.md) (German)

## What this fork adds

- **Upload:** drop files into the window, or use the upload button. They go into the open folder, another library or a new one. Existing files are never overwritten.
- **Delete:** **Delete file** or **Delete library and files** in the menu `⋯` deletes a file, or a whole library with its files, from disk for good, after a confirmation.
- **Organise:** **Move** in the menu `⋯` puts a file, a folder or a whole library into another folder, a new folder or a new library, for example Miniatures or Parts. The files really move on disk; favourites stay.
- **MCP server** for Claude and other AI programs, see [below](#mcp-for-claude-and-other-ai-programs).

Only administrators can upload, move and delete, and only in the Docker version. For new libraries, `/bibliotheken` must be mounted and writable.

These additions are not in the image `ghcr.io/ossilampe/stl-copilot` used in the instructions below. Build the image of this fork with `sh deploy/build.sh` in the root of the repository and use the tag it prints. The update button only works with the original image.

## What it can do

**Collection and folders**

- Your folder structure is the project structure; nothing is imported or renamed, and only an administrator moves things
- As many libraries as you like, read-only if you wish
- View as tiles, list with details or simple list
- Search in names and descriptions, sorting and favourites
- Lists remember their position when you go back

**Preview and print details**

- 3D models you can rotate for STL, 3MF, OBJ, STEP and GLB
- G-code as toolpaths, layer by layer
- Print time, weight, filaments with colour, and settings from 3MF and G-code
- Dimensions and volume of the model
- Part pictures from Fusion, SolidCraft and FreeCAD files, own icons for other CAD programs

**Description and origin**

- Show md files in the folder and edit them directly in the browser
- Show author, license and source, or enter them yourself
- [Matching with MakerWorld](#matching-with-makerworld): see which projects are already published, and take over the description

**Printing and downloading**

- On a PC, open in Bambu Studio or OrcaSlicer with one click
- Download single files or whole folders as ZIP

**Users and operation**

- Readers, editors and administrators with their own rights
- API tokens for apps and scripts, with QR code, each revocable on its own
- Setup in the browser and updates at the press of a button
- Light or dark, your own colours, German and English, also on the phone

What was added in which version is in the [change list](CHANGELOG.md) (German) and under [Releases](https://github.com/ossilampe/Docker/releases).

### Which files have a preview

| Kind | Formats |
|---|---|
| 3D models | STL, 3MF, OBJ, STEP/STP, GLB |
| Toolpaths | G-code, `.gcode.3mf` |
| Images | JPG, PNG, WebP, GIF, SVG, BMP, AVIF |
| Documents and text | PDF, MD, TXT, CSV, JSON, YAML, XML, SCAD, source code |
| Video and audio | MP4, WebM, MP3, OGG, WAV |
| Archives | ZIP (list of contents) |

CAD files from Fusion, SolidCraft, FreeCAD, Blender, SketchUp, SolidWorks, Inventor and other programs get their own coloured icon and can be downloaded. For Fusion, SolidCraft and FreeCAD the tile shows the part if the file contains a preview picture. The detail view of every file shows author, license and source where they are given in the file or in a `LICENSE.txt` next to it, for example for models from MakerWorld and Thingiverse. If they are missing, you can enter them for a whole folder or a single file. The print files themselves stay unchanged. The icons are drawn by the author; all program names belong to their respective owners.

![CAD files with part picture and icon](bilder/cad-vorschau.png)

## Tour with pictures

### Project folder

A click on a project opens the folder with its description and all files. Subfolders such as "STL" or "Bilder" (images) count as part of the project.

![Open project folder](bilder/ordner.png)

### Editing the description

You write on the left and see the result on the right. Pictures from the folder are inserted from a selection. The old version is backed up before every save.

![Editing the description](bilder/beschreibung-bearbeiten.png)

STL-Copilot looks for `Beschreibung.md`, `README.md`, `description.md` and `index.md`, then for the first other md file.

### Viewing a model and opening it in the slicer

The large view shows dimensions, volume and build plate. The arrow keys take you to the next file.

![3D view of an STL model](bilder/viewer-stl.png)

| 3MF | G-code layer by layer |
|:---:|:---:|
| ![3MF file](bilder/viewer-3mf.png) | ![G-code with layer slider](bilder/viewer-gcode.png) |

> [!NOTE]
> The slicer buttons are only available on a PC, because Bambu Studio and OrcaSlicer do not run on phones. For OrcaSlicer, the association for `orcaslicer://` links must be switched on in its settings.

### Print time, weight and filament

STL-Copilot reads the print details from 3MF and G-code files. The most important ones are already on the tile:

![Tiles with print time, weight and filament colours](bilder/druck-kacheln.png)

A click adds all the details: amount per filament, plates with picture and parts, layer height, infill, walls, nozzle and printer.

| Sliced file | Project file |
|:---:|:---:|
| ![Print details of a sliced file](bilder/druck-geslict.png) | ![Print details of a project file](bilder/druck-projekt.png) |

| File | Filament, colours, settings | Print time and amounts |
|---|:---:|:---:|
| Sliced file `.gcode.3mf` | yes | yes |
| G-code from Bambu Studio, OrcaSlicer, PrusaSlicer | yes | yes |
| G-code from Cura | partly | time and length |
| Project file `.3mf` from Bambu Studio or OrcaSlicer | yes | no |

> [!NOTE]
> Project files contain no print time and no grams, because these only come from slicing. Export the plate in Bambu Studio as a sliced file if you want to see them.

### Three views

| Tiles | List with details | List |
|:---:|:---:|:---:|
| ![Tiles](bilder/ansicht-kacheln.png) | ![List with details](bilder/ansicht-details.png) | ![List](bilder/ansicht-liste.png) |

### Light or dark, as you like

![Light design](bilder/projekte-hell.png)

![Appearance settings](bilder/einstellungen-darstellung.png)

### On the phone

| Projects | Folder | Model |
|:---:|:---:|:---:|
| ![Projects on the phone](bilder/handy-projekte.png) | ![Folder on the phone](bilder/handy-ordner.png) | ![Model on the phone](bilder/handy-viewer.png) |

### Managing users

| Role | View and download | Edit descriptions | Manage users and libraries |
|---|:---:|:---:|:---:|
| Reader | yes | no | no |
| Editor | yes | yes | no |
| Administrator | yes | yes | yes |

![User management](bilder/einstellungen-benutzer.png)

### Libraries and system

| Libraries | System |
|:---:|:---:|
| ![Libraries](bilder/einstellungen-bibliotheken.png) | ![System settings](bilder/einstellungen-system.png) |

## Installation with Docker

### What you need

- a server or NAS with **Docker** and **Docker Compose**
- the drive that holds your print files, for example `/volume1`

STL-Copilot is tested on a UGREEN NAS with an Intel/AMD processor (x86-64).

### 1. Find your user number

The container should run as the user who owns your files:

```bash
id
```

The output contains, for example, `uid=1000` and `gid=10`. In the next step this becomes `user: "1000:10"`.

### 2. Create docker-compose.yml

This one file is all you need. Adjust `user` and the drive in front of `:/nas`:

```yaml
services:
  stl-copilot:
    image: ghcr.io/ossilampe/stl-copilot:latest
    container_name: stl-copilot
    restart: unless-stopped
    user: "1000:1000"              # user and group number from step 1
    ports:
      - "8095:8080"                # on the left the port under which you open the page
    environment:
      TZ: Europe/Berlin
    volumes:
      - daten:/data                # database and previews
      - /volume1:/nas              # drive of the NAS; you choose the folders in the browser

  # Only for the update button in the menu, otherwise leave this block out
  update:
    image: ghcr.io/ossilampe/stl-copilot:latest
    container_name: stl-copilot-update
    restart: unless-stopped
    command: python -m app.update
    user: "0:0"
    network_mode: none
    volumes:
      - daten:/data
      - /var/run/docker.sock:/var/run/docker.sock

volumes:
  daten:
    name: stl-copilot-daten
```

The drive depends on the device (number or name may differ on yours):

| Device | Line under `volumes` | Example of a print folder |
|---|---|---|
| UGREEN | `- /volume1:/nas` | `/volume1/Name/3D` |
| Synology | `- /volume1:/nas` | `/volume1/3D-Druck` |
| QNAP | `- /share/CACHEDEV1_DATA:/nas` | `/share/CACHEDEV1_DATA/3D-Druck` |
| Unraid | `- /mnt/user:/nas` | `/mnt/user/3D-Druck` |
| TrueNAS | `- /mnt/POOL:/nas` | `/mnt/POOL/3D-Druck` |
| Linux server | `- /srv:/nas` | `/srv/3D-Druck` |

STL-Copilot does not scan the whole drive by itself, only the folders you choose. The container can, however, reach everything the user from `user` may access. To narrow this down, share just one folder, for example `- /volume1/Name/3D:/bibliotheken/3D`. It automatically becomes a library on the first start.

### 3. Start

```bash
docker compose up -d
```

Docker downloads the ready-made image of the latest version itself. On a NAS you can also paste the text into the Docker interface as a new project.

### 4. Create the first account

Open `http://<server-address>:8095` and create your account.

> [!IMPORTANT]
> Do this right after the start: whoever opens the page first becomes administrator.

### 5. Choose print folders

After signing in, a window takes you to the **Libraries**. Click through to your folder there and choose **Use this folder**.

![Welcome window with examples for different NAS devices](bilder/willkommen.png)

The window appears on every reload until you tick **Don't show again**. You can add more folders at any time under **Settings → Libraries**.

### What happens to your files

STL-Copilot moves and renames nothing. It only writes:

- the description (md file), when you save it in the browser, or a description from MakerWorld, when you ask for it or switch that on
- files you upload yourself

It only deletes what an administrator deletes in the menu `⋯` and confirms, but then for good. With `:ro` after the folder, all of this is ruled out.

### Access from outside

STL-Copilot is made for the home network. When you are away, a VPN is the best choice. Behind a reverse proxy with https, enter its address as `TRUSTED_PROXY`.

## Installation on Windows

STL-Copilot is also available as a normal Windows program with a setup, without Docker and without signing in. Download and instructions: **[STL-Copilot for Windows](https://github.com/ossilampe/Windows/tree/main/STL-Copilot)**

## Forgotten password

![Sign-in page with help for a forgotten password](bilder/anmeldung.png)

**A user has forgotten their password:** an administrator sets a new one under **Settings → Users**. The user has to choose their own at the next sign-in.

**No administrator can get in any more:** then the console on the server helps.

```bash
docker exec -it stl-copilot verwaltung passwort NAME
```

The command deletes the old password, signs out all browsers of this user and shows a one-time password (the output is in German):

```text
Das Passwort von „Anna“ ist gelöscht, alle Browser sind abgemeldet.

    Einmal-Passwort: xxxx-xxxx-xxxx

Beim nächsten Anmelden muss ein neues Passwort vergeben werden.
```

| Command | What it does |
|---|---|
| `verwaltung benutzer` | shows all users with their role |
| `verwaltung passwort NAME` | deletes the password and prints a one-time password |
| `verwaltung passwort NAME --tokens-sperren` | also deletes all API tokens, for example after losing a phone |
| `verwaltung verwalter NAME` | unblocks a user and makes them administrator |

Put `docker exec -it stl-copilot` in front of every command. Names with spaces go in quotation marks.

## Matching with MakerWorld

Under **Settings → MakerWorld** you can enter your own Bambu account, as a profile name, account number or link to one of your own models. No password is needed; only public information is read. STL-Copilot then shows for every project whether it is already published, and can filter the projects by that. Files are matched by name and exact size, or by hand if you prefer.

If a project has no description, STL-Copilot can put the one from MakerWorld into the folder as an md file, at the press of a button or automatically. Existing descriptions are never overwritten. The matching runs once a day and only while an account is entered.

![Project with the badge "On MakerWorld" and a description taken from there](bilder/makerworld-projekt.png)

| Entering the account | Author and license |
|:---:|:---:|
| ![MakerWorld settings](bilder/einstellungen-makerworld.png) | ![Author and license in the detail view](bilder/urheber.png) |

## Updating and backing up

**Updating at the press of a button:** under **Menu → Update** an administrator sees the installed and the latest version and can install it directly. Settings and users are kept.

![Update page](bilder/update.png)

This needs a small helper, because a container cannot replace itself. It comes from the same image and goes under `services` in the compose file:

```yaml
  update:
    image: ghcr.io/ossilampe/stl-copilot:latest
    container_name: stl-copilot-update
    restart: unless-stopped
    command: python -m app.update
    user: "0:0"
    network_mode: none
    volumes:
      - daten:/data                # the same line as for stl-copilot
      - /var/run/docker.sock:/var/run/docker.sock
```

> [!NOTE]
> The helper may control Docker, which is a far-reaching right. That is why it has no network access and only knows the commands "status" and "start update". The replacement is done by [Watchtower](https://github.com/nicholas-fedor/watchtower), which is started briefly just for this and only touches the containers of STL-Copilot. If you do not want this, leave the block out.

Once a day STL-Copilot asks GitHub for the latest version. `UPDATE_CHECK: "0"` under `environment` switches this off.

**Updating by hand:** run this on the server in the folder of the compose file, not in the console of the container.

```bash
docker compose pull
docker compose up -d
```

To stay on a fixed version, write for example `1.6.1` instead of `latest`.

**Backing up:** stop the container, pack the data into a file, start it again.

```bash
docker compose stop
docker run --rm -v stl-copilot-daten:/data:ro -v "$PWD":/ziel alpine tar czf /ziel/stl-copilot-daten.tar.gz -C /data .
docker compose start
```

The data contains the database, the previews and the old versions of your descriptions.

## Container settings

These settings are optional and go under `environment` in `docker-compose.yml`:

| Name | Meaning |
|---|---|
| `TZ` | time zone, for example `Europe/Berlin` |
| `ADMIN_USER`, `ADMIN_PASSWORD` | creates the first administrator at the start instead of on the web page |
| `TRUSTED_PROXY` | address of the reverse proxy |
| `PREVIEW_JOBS` | conversions at the same time, default 2 |
| `UPDATE_CHECK` | `0` switches off the daily check for new versions |

## Android app and API

An Android app is planned: **[STL-Copilot App](https://github.com/ossilampe/Apps/tree/main/Android/STL-Copilot-App)**

You create access for it under **Settings → Apps & API**. Use a separate token for every device, so that you can revoke each one on its own.

![API token with QR code](bilder/einstellungen-api.png)

For your own scripts: all calls start with `/api/v1`; the complete description is on your server under `/api/openapi.json`.

```bash
curl -H "Authorization: Bearer sc_YOUR_TOKEN" "http://<server-address>:8095/api/v1/entries?q=vase"
```

| Call | Purpose |
|---|---|
| `POST /app-login` | exchange name and password for a token |
| `GET /folders`, `GET /folders/{id}` | libraries, folder contents with description |
| `GET /entries?q=…&ext=.stl&projects=true` | search and filter, page by page |
| `GET /files/{id}/thumb`, `/geometry`, `/raw`, `/download` | preview picture, 3D data, file |
| `GET /files/{id}/print`, `/plates/{n}` | print details, picture of a build plate |
| `PUT /folders/{id}/description` | save the description (token with write access) |
| `PUT` and `DELETE /favorites/{id}` | favourites |
| `PUT /folders/{id}/files/{name}` | upload a file (raw content) * |
| `POST /folders/{id}/folders`, `POST /libraries/new` | create a folder or a library * |
| `POST /entries/{id}/move` | move a file, folder or library * |

\* needs an administrator's token with the permission **Read, edit, upload and organise**.

Users, tokens and existing libraries can only be managed in the browser, not with a token. The same goes for deleting.

## MCP for Claude and other AI programs

An MCP server (Streamable HTTP) runs under `/mcp` and takes the same tokens. It can search, read folders and print details, set favourites and, with a token that may edit, change descriptions. With an administrator's token that has the permission **Read, edit, upload and organise** it can also upload files, create folders and libraries, and move files, folders and libraries. It cannot delete.

To upload, the program asks for a link per file and sends the file there itself (`curl`), so it needs a shell on the computer that holds the files, as Claude Code has. A link is valid for 15 minutes and for that one file. Behind a reverse proxy with its own login, `/mcp` and `/dl/` must be reachable without that login.

```bash
claude mcp add --transport http stl-copilot http://<server-address>:8095/mcp --header "Authorization: Bearer sc_YOUR_TOKEN"
```

## Troubleshooting

| Problem | Solution |
|---|---|
| The container does not start, "unable to open database file" | The data belongs to another user, for example because `user` was changed later. Enter the original number again. |
| My folder is missing from the selection | The drive is not shared, see step 2. Then run `docker compose up -d`. Otherwise the user from `user` has no read access. |
| The description cannot be saved | The user from `user` may not write to the folder, or it is mounted with `:ro`. |
| New files are missing | Scan again: in a wide window click the arrow icon at the top, in a narrow one choose **Rescan folders** in the menu. |
| The preview takes a long time | The 3D data is prepared the first time; after that it is fast. |
| The slicer does not open | The slicer must be installed on this PC. For OrcaSlicer, switch on the link association. |
| The slicer opens but loads nothing | The PC cannot reach the server under this address. Enter the right one under **Settings → System**. |
| "could not find an available … address pool" at the start | Docker has no free networks left. Add the line `network_mode: bridge` to `docker-compose.yml`. |

`docker logs stl-copilot` shows the messages of the container.

## For developers

Python with FastAPI and SQLite; the interface is plain JavaScript with three.js and needs no build step.

Build the image yourself: `docker build -t stl-copilot .`

The parts for the Windows program are under [Windows](https://github.com/ossilampe/Windows/tree/main/STL-Copilot).

```bash
pip install -r requirements.txt pytest httpx
python -m pytest tests
DATA_DIR=./daten LIBRARY_ROOT=/path uvicorn app.main:app --port 8095
```

three.js is included under the MIT license, see `app/static/vendor`.
