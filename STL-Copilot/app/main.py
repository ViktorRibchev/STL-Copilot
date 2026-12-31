import errno
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from html import escape, unescape
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote

import segno
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from markdown_it import MarkdownIt
from pydantic import BaseModel, Field

from . import NAME, VERSION, auth, db, desktop, makerworld, origin, previews, printinfo, scanner, update

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
LIB_ROOT = Path(os.environ.get("LIBRARY_ROOT", "/bibliotheken"))
# Ganzes Laufwerk des NAS: wird nicht von selbst eingelesen, die Ordner wählt der Verwalter im Browser aus
NAS_ROOT = Path(os.environ.get("NAS_ROOT", "/nas"))
STATIC = Path(__file__).parent / "static"
for _ext, _t in {".webp": "image/webp", ".md": "text/markdown", ".avif": "image/avif", ".js": "text/javascript",
                 ".svg": "image/svg+xml", ".m4v": "video/mp4", ".m4a": "audio/mp4", ".mov": "video/quicktime",
                 ".css": "text/css", ".3mf": "model/3mf", ".stl": "model/stl"}.items():
    mimetypes.add_type(_t, _ext)


@asynccontextmanager
async def lifespan(_app):
    db.init()
    first_start()
    scanner.reclassify()
    stop = threading.Event()
    t = threading.Thread(target=scanner.loop, args=(stop,), daemon=True)
    t.start()
    threading.Thread(target=makerworld.daily, args=(stop, add_description), daemon=True).start()
    yield
    stop.set()
    scanner.wake.set()


def first_start():
    """Beim allerersten Start jeden eingebundenen Ordner als Bibliothek anlegen."""
    if not db.one("SELECT 1 FROM settings WHERE key='secret'"):
        db.put_setting("secret", secrets.token_hex(32))
        if LIB_ROOT.is_dir():
            for p in sorted(LIB_ROOT.iterdir()):
                if p.is_dir() and not p.name.startswith("."):
                    db.run("INSERT OR IGNORE INTO libraries(name,path) VALUES(?,?)", p.name, str(p))
    name, pw = os.environ.get("ADMIN_USER"), os.environ.get("ADMIN_PASSWORD")
    if name and pw and not db.one("SELECT 1 FROM users"):
        add_user(name, pw, "admin")
    if desktop.active:
        desktop.owner()  # vor dem ersten Aufruf, damit niemand die Ersteinrichtung übernimmt


app = FastAPI(title=NAME + " API", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url="/api/openapi.json")
api = APIRouter(prefix="/api/v1")
User = Depends(auth.current)
Session = Depends(auth.session_only)
Admin = Depends(auth.admin)
Organizer = Depends(auth.organizer)


@app.middleware("http")
async def headers(request: Request, call_next):
    r = await call_next(request)
    r.headers.setdefault("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.url.path.startswith("/api/"):
        r.headers.setdefault("Cache-Control", "no-store")
    else:
        r.headers.setdefault("Cache-Control", "no-cache")
    return r


# ---------------------------------------------------------------- Anmeldung
class Credentials(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=200)


class NewUser(BaseModel):
    name: str = Field(min_length=1, max_length=60, pattern=r"^\S(.*\S)?$")
    password: str = Field(min_length=8, max_length=200)
    role: Literal["leser", "bearbeiter", "admin"] = "leser"


def add_user(name, pw, role):
    if db.one("SELECT 1 FROM users WHERE name=?", name):
        raise HTTPException(409, "name_vergeben")
    return db.run("INSERT INTO users(name,pw,role,created) VALUES(?,?,?,?)",
                  name, auth.hash_pw(pw), role, int(time.time())).lastrowid


def set_cookie(request, response, user_id):
    response.set_cookie(auth.COOKIE, auth.new_session(user_id), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")


def client_ip(request):
    return request.client.host if request.client else "?"


@api.get("/status", tags=["Anmeldung"])
def status():
    """Ohne Anmeldung abrufbar: Version und ob die Ersteinrichtung noch fehlt."""
    return {"name": NAME, "version": VERSION, "setup": not db.one("SELECT 1 FROM users"),
            "desktop": desktop.active}


_setup_lock = threading.Lock()


@api.post("/setup", tags=["Anmeldung"])
def setup(body: NewUser, request: Request, response: Response):
    with _setup_lock:
        if db.one("SELECT 1 FROM users"):
            raise HTTPException(403, "schon_eingerichtet")
        uid = add_user(body.name, body.password, "admin")
    set_cookie(request, response, uid)
    return {"ok": True}


@api.post("/login", tags=["Anmeldung"])
def login(body: Credentials, request: Request, response: Response):
    set_cookie(request, response, auth.login(body.name, body.password, client_ip(request))["id"])
    return {"ok": True}


class AppLogin(Credentials):
    device: str = Field("App", min_length=1, max_length=60)


@api.post("/app-login", tags=["Anmeldung"])
def app_login(body: AppLogin, request: Request):
    """Für Apps: tauscht Name und Passwort gegen einen API-Token."""
    user = auth.login(body.name, body.password, client_ip(request))
    if user["must_change"]:
        raise HTTPException(403, "passwort_aendern")
    tid, tok = auth.new_token(user["id"], body.device, "lesen" if user["role"] == "leser" else "schreiben", None)
    return {"id": tid, "token": tok}


@api.post("/logout", tags=["Anmeldung"])
def logout(request: Request, response: Response, user=Session):
    db.run("DELETE FROM sessions WHERE hash=?", auth.sha(request.cookies[auth.COOKIE]))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


# ---------------------------------------------------------------- Eigenes Konto
@api.get("/me", tags=["Konto"])
def me(user=User):
    return {**{k: user[k] for k in ("id", "name", "role", "prefs", "can_write", "via")},
            "must_change": bool(user["must_change"])}


@api.patch("/me/prefs", tags=["Konto"])
def save_prefs(body: dict, user=User):
    prefs = {**user["prefs"], **body}
    text = json.dumps(prefs)
    if len(text) > 8000:
        raise HTTPException(400, "zu_gross")
    db.run("UPDATE users SET prefs=? WHERE id=?", text, user["id"])
    return prefs


class PasswordChange(BaseModel):
    old: str = Field("", max_length=200, description="Entfällt nach einem Einmal-Passwort")
    new: str = Field(min_length=8, max_length=200)


@api.post("/me/password", tags=["Konto"])
def change_password(body: PasswordChange, request: Request, user=Session):
    if not user["must_change"]:
        auth.login(user["name"], body.old, client_ip(request))
    elif auth.check_pw(body.new, user["pw"]):
        raise HTTPException(400, "passwort_gleich")
    db.run("UPDATE users SET pw=?, must_change=0 WHERE id=?", auth.hash_pw(body.new), user["id"])
    db.run("DELETE FROM sessions WHERE user_id=? AND hash<>?", user["id"], auth.sha(request.cookies[auth.COOKIE]))
    return {"ok": True}


class NewToken(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    scope: Literal["lesen", "schreiben", "verwalten"] = "lesen"
    days: int | None = Field(None, ge=1, le=3650)


@api.get("/tokens", tags=["Konto"])
def tokens(user=Session):
    return db.all_("SELECT id,name,hint,scope,created,expires,last_used FROM tokens WHERE user_id=? ORDER BY id DESC",
                   user["id"])


@api.post("/tokens", tags=["Konto"])
def create_token(body: NewToken, request: Request, user=Session):
    """Der Token wird nur dieses eine Mal gezeigt. Der QR-Code enthält Adresse und Token als JSON."""
    if body.scope == "schreiben" and user["role"] == "leser":
        raise HTTPException(403, "keine_schreibrechte")
    if body.scope == "verwalten" and user["role"] != "admin":
        raise HTTPException(403, "nur_admin")
    tid, tok = auth.new_token(user["id"], body.name, body.scope, body.days)
    buf = io.BytesIO()
    segno.make(json.dumps({"app": "stl-copilot", "url": base_url(request), "token": tok}), error="m").save(
        buf, kind="svg", scale=5, border=3, dark="#000", light="#fff", xmldecl=False)
    return {"id": tid, "token": tok, "qr": buf.getvalue().decode()}


@api.delete("/tokens/{tid}", tags=["Konto"])
def delete_token(tid: int, user=Session):
    db.run("DELETE FROM tokens WHERE id=? AND user_id=?", tid, user["id"])
    return {"ok": True}


# ---------------------------------------------------------------- Verwaltung
class UserPatch(BaseModel):
    role: Literal["leser", "bearbeiter", "admin"] | None = None
    active: bool | None = None
    password: str | None = Field(None, min_length=8, max_length=200)


@api.get("/users", tags=["Verwaltung"])
def users(user=Admin):
    return db.all_("SELECT id,name,role,active,created,(SELECT COUNT(*) FROM tokens t WHERE t.user_id=users.id) "
                   "AS tokens FROM users ORDER BY name COLLATE NOCASE")


@api.post("/users", tags=["Verwaltung"])
def create_user(body: NewUser, user=Admin):
    return {"id": add_user(body.name, body.password, body.role)}


def need_other_admin(c, uid):
    if not c.execute("SELECT 1 FROM users WHERE role='admin' AND active=1 AND id<>?", (uid,)).fetchone():
        raise HTTPException(409, "letzter_admin")


@api.patch("/users/{uid}", tags=["Verwaltung"])
def patch_user(uid: int, body: UserPatch, user=Admin):
    with db.transaction() as c:
        if (body.role and body.role != "admin") or body.active is False:
            need_other_admin(c, uid)
        if body.role:
            c.execute("UPDATE users SET role=? WHERE id=?", (body.role, uid))
        if body.active is not None:
            c.execute("UPDATE users SET active=? WHERE id=?", (int(body.active), uid))
        if body.password:
            c.execute("UPDATE users SET pw=?, must_change=? WHERE id=?",
                      (auth.hash_pw(body.password), int(uid != user["id"]), uid))
        if (body.password and uid != user["id"]) or body.active is False:
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    return {"ok": True}


@api.delete("/users/{uid}", tags=["Verwaltung"])
def delete_user(uid: int, user=Admin):
    with db.transaction() as c:
        need_other_admin(c, uid)
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True}


@api.get("/update", tags=["Verwaltung"])
def update_info(force: bool = False, user=Admin):
    return update.info(force)


@api.post("/update", tags=["Verwaltung"])
def update_start(user=Admin):
    """Stößt den Update-Helfer an. Der Container startet dabei neu."""
    if update.ask("start") is None:
        raise HTTPException(409, "kein_helfer")
    return {"ok": True}


class Link(BaseModel):
    url: str = Field(max_length=2000, pattern=r"^(https?://|mailto:)[^\s\"<>]+$")


@api.post("/open-link", tags=["Verwaltung"], include_in_schema=False)
def open_link(body: Link, user=Admin):
    """Nur als Windows-Programm: Links nach außen öffnen sich im normalen Browser."""
    if not desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    desktop.open_link(body.url)
    return {"ok": True}


class Library(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=1000)
    excludes: str = Field("", max_length=5000)


def library_path(text):
    if desktop.active:
        p = desktop.folder(text)
        if not p or not os.path.isdir(p):
            raise HTTPException(400, "ordner_fehlt")
        return p
    p = Path(os.path.realpath(text))
    if not any(p == r or r in p.parents for r in (Path(os.path.realpath(x)) for x in (LIB_ROOT, NAS_ROOT))):
        raise HTTPException(400, "ordner_ausserhalb")
    if not p.is_dir():
        raise HTTPException(400, "ordner_fehlt")
    return str(p)


@api.get("/libraries", tags=["Verwaltung"])
def libraries(user=Admin):
    rows = db.all_("SELECT l.*, e.files, e.models, e.size FROM libraries l LEFT JOIN entries e "
                   "ON e.lib=l.id AND e.rel='' ORDER BY l.name COLLATE NOCASE")
    for r in rows:
        r["writable"] = os.access(r["path"], os.W_OK)
    return rows


@api.post("/libraries", tags=["Verwaltung"])
def add_library(body: Library, user=Admin):
    path = library_path(body.path)
    if desktop.system_drive(path) if desktop.active else path == os.path.realpath(NAS_ROOT):
        raise HTTPException(400, "ordner_laufwerk")
    if db.one("SELECT 1 FROM libraries WHERE path=?" + (" COLLATE NOCASE" if desktop.active else ""), path):
        raise HTTPException(409, "ordner_schon_da")
    lid = db.run("INSERT INTO libraries(name,path,excludes) VALUES(?,?,?)", body.name, path, body.excludes).lastrowid
    scanner.wake.set()
    return {"id": lid}


# Name eines neuen Ordners oder einer Datei: keine Pfade, nichts Verstecktes
PLAIN = r"^[^/\\:*?\"<>|\x00-\x1f.\s]([^/\\:*?\"<>|\x00-\x1f]*[^/\\:*?\"<>|\x00-\x1f.\s])?$"


class NewLibrary(BaseModel):
    name: str = Field(max_length=80, pattern=PLAIN)


@api.post("/libraries/new", tags=["Verwaltung"])
def new_library(body: NewLibrary, user=Organizer):
    """Legt für hochgeladene Dateien einen leeren Ordner an und macht ihn zur Bibliothek."""
    if desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    path = LIB_ROOT / body.name
    try:
        path.mkdir(exist_ok=True)
        if path.is_symlink() or any(path.iterdir()):
            raise HTTPException(409, "bibliothek_schon_da")
    except OSError as err:
        logging.getLogger("stl-copilot").warning("Ordner nicht angelegt: %s", err)
        raise HTTPException(403, "ordner_schreibgeschuetzt")
    lid = add_library(Library(name=body.name, path=str(path)), user)["id"]
    scanner.scan_library(db.one("SELECT * FROM libraries WHERE id=?", lid))  # damit es den Ordner im Index schon gibt
    return {"id": lid, "folder": db.one("SELECT id FROM entries WHERE lib=? AND rel=''", lid)["id"]}


@api.put("/folders/{eid}/files/{name}", tags=["Verwaltung"])
async def upload_file(eid: int, request: Request, name: str = PathParam(max_length=200, pattern=PLAIN), user=Organizer):
    """Legt eine Datei (roher Inhalt) in einem Ordner ab, nie über eine vorhandene."""
    return await store(eid, name, request)


MAX_FILE_NAME_BYTES = 255  # limit of the file system; the API counts characters, not bytes


def upload_target(eid, name):
    if desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    if scanner.classify(name)[0] == "other":
        raise HTTPException(415, "dateityp")
    if len(name.encode()) > MAX_FILE_NAME_BYTES:
        raise HTTPException(400, "name_zu_lang")
    target = disk(entry(eid, True)) / name
    if target.exists():
        raise HTTPException(409, "datei_schon_da")
    return target


async def store(eid, name, request):
    target = upload_target(eid, name)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".stl-copilot-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            os.chmod(tmp, 0o664)
            os.link(tmp, target)  # scheitert, wenn es die Datei inzwischen gibt
        finally:
            Path(tmp).unlink(missing_ok=True)
    except FileExistsError:
        raise HTTPException(409, "datei_schon_da")
    except OSError as err:
        logging.getLogger("stl-copilot").warning("Hochladen fehlgeschlagen: %s", err)
        raise HTTPException(403, "ordner_schreibgeschuetzt")
    return {"ok": True}


@api.post("/folders/{eid}/folders", tags=["Verwaltung"])
def new_folder(eid: int, body: NewLibrary, user=Organizer):
    """Legt einen Unterordner an. Gibt es ihn schon, kommt seine Nummer zurück."""
    if desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    with scanner.lock:
        e = entry(eid, True)
        path = disk(e) / body.name
        try:
            path.mkdir(exist_ok=True)
        except FileExistsError:
            raise HTTPException(409, "name_schon_da")
        except OSError as err:
            logging.getLogger("stl-copilot").warning("Ordner nicht angelegt: %s", err)
            raise HTTPException(403, "ordner_schreibgeschuetzt")
        lib = db.one("SELECT * FROM libraries WHERE id=?", e["lib"])
        scanner._walk(lib, e["rel"], False)
        scanner._aggregate(lib)
        new = db.one("SELECT id FROM entries WHERE parent=? AND name=? AND is_dir=1", eid, body.name)
    if not new:  # Verknüpfung oder von den Regeln der Bibliothek ausgeschlossen
        raise HTTPException(409, "ordner_ausgeschlossen")
    return new


class Move(BaseModel):
    folder: int = Field(description="Zielordner")


@api.post("/entries/{eid}/move", tags=["Verwaltung"])
def move_entry(eid: int, body: Move, user=Organizer):
    """Verschiebt eine Datei, einen Ordner oder eine ganze Bibliothek in einen Ordner, nie über etwas Vorhandenes.
    Nummer, Favoriten und Angaben bleiben erhalten; aus einer Bibliothek wird dabei ein gewöhnlicher Ordner."""
    if desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    with scanner.lock:
        e, to = entry(eid), entry(body.folder, True)
        src = disk(entry(e["parent"], True)) / e["name"] if e["parent"] else disk(e)
        folder_path = disk(to)
        dst = folder_path / src.name
        if not src.exists():
            raise HTTPException(404, "datei_fehlt")
        # Eine Bibliothek zieht nur selbst um, sonst stimmt ihr Pfad nicht mehr. Laufwerke bleiben, wo sie sind.
        libs = [Path(os.path.realpath(r["path"])) for r in
                db.all_("SELECT path FROM libraries WHERE id<>?", 0 if e["rel"] else e["lib"])]
        if os.path.ismount(src) or src in (Path(os.path.realpath(r)) for r in (LIB_ROOT, NAS_ROOT)) or any(
                src in (p, *p.parents) for p in libs):
            raise HTTPException(409, "nicht_verschiebbar")
        if src in (folder_path, *folder_path.parents):
            raise HTTPException(409, "ziel_im_ordner")
        if os.path.lexists(dst):
            raise HTTPException(409, "name_schon_da")
        try:
            relocate(src, dst)
        except OSError as err:
            logging.getLogger("stl-copilot").warning("Verschieben fehlgeschlagen: %s", err)
            scanner.wake.set()
            raise HTTPException(403, "ordner_schreibgeschuetzt")
        reindex(e, to, src.name)
        forget(src)
        scanner._aggregate(db.one("SELECT * FROM libraries WHERE id=?", to["lib"]))
    scanner.wake.set()  # das Ziel kann noch in weiteren Bibliotheken liegen
    return {"ok": True}


def relocate(src, dst):
    try:
        return os.rename(src, dst)
    except OSError as err:
        if err.errno != errno.EXDEV or not os.access(src.parent, os.W_OK):
            raise
    # anderes Laufwerk: erst vollständig kopieren, dann das Original entfernen
    remove = shutil.rmtree if src.is_dir() else os.unlink
    try:
        shutil.copytree(src, dst, symlinks=True) if src.is_dir() else shutil.copy2(src, dst)
    except OSError:
        if dst.exists():
            remove(dst)
        raise
    remove(src)


def reindex(e, to, name):
    """Hängt einen verschobenen Eintrag samt Inhalt im Index um, statt ihn neu einzulesen."""
    old, new = e["rel"], f"{to['rel']}/{name}" if to["rel"] else name
    below = "lib=? AND (?='' OR rel=? OR substr(rel,1,?)=?)"
    span = lambda lib, rel: (lib, rel, rel, len(rel) + 1, rel + "/")  # noqa: E731
    with db.transaction() as c:
        for table in ("entries", "origin_notes", "mw_links"):
            rows = c.execute(f"SELECT rowid AS n, * FROM {table} WHERE {below}", span(e["lib"], old)).fetchall()
            c.execute(f"DELETE FROM {table} WHERE {below}", span(to["lib"], new))  # Reste, die es auf der Platte nicht mehr gab
            for r in rows:
                rel = new + (r["rel"][len(old):] if old else "/" + r["rel"] if r["rel"] else "")
                c.execute(f"UPDATE {table} SET lib=?, rel=? WHERE rowid=?", (to["lib"], rel, r["n"]))
                if table == "entries":
                    text = "\n" + scanner.fold(r["descr"]) if r["descr"] else ""
                    c.execute("UPDATE entries SET search=? WHERE id=?", (scanner.fold(rel) + text, r["id"]))
        c.execute("UPDATE entries SET parent=?, name=?, skey=? WHERE id=?", (to["id"], name, scanner.sort_key(name), e["id"]))
        if not old:
            c.execute("DELETE FROM libraries WHERE id=?", (e["lib"],))


def forget(path):
    """Gelöschtes aus dem Index aller Bibliotheken nehmen: Bibliotheken können ineinander liegen, und einen leeren
    Ordner hält das Einlesen für ein fehlendes Laufwerk und behielte die Einträge. Nur mit scanner.lock aufrufen."""
    for lib in db.all_("SELECT * FROM libraries"):
        root = Path(os.path.realpath(lib["path"]))
        if root not in path.parents:
            continue
        rel = path.relative_to(root).as_posix()
        e = db.one("SELECT id FROM entries WHERE lib=? AND rel=?", lib["id"], rel)
        if e:
            db.run(f"DELETE FROM entries WHERE {'parent' if path.exists() else 'id'}=?", e["id"])
        # sonst erbt eine neue Datei gleichen Namens die Angaben
        db.run("DELETE FROM origin_notes WHERE lib=? AND (rel=? OR substr(rel,1,?)=?)", lib["id"], rel, len(rel) + 1, rel + "/")
        scanner._aggregate(lib)


@api.delete("/files/{eid}", tags=["Verwaltung"])
def delete_file(eid: int, user=Admin):
    """Löscht die Datei endgültig von der Festplatte."""
    if desktop.active:
        raise HTTPException(404, "nicht_gefunden")
    with scanner.lock:
        e = entry(eid, False)
        path = disk(entry(e["parent"], True)) / e["name"]
        try:
            path.unlink(missing_ok=True)  # schon weg: dann nur noch den Eintrag entfernen
        except OSError as err:
            logging.getLogger("stl-copilot").warning("Löschen fehlgeschlagen: %s", err)
            raise HTTPException(403, "ordner_schreibgeschuetzt")
        forget(path)
    return {"ok": True}


class LibraryPatch(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    excludes: str = Field("", max_length=5000)


@api.patch("/libraries/{lid}", tags=["Verwaltung"])
def patch_library(lid: int, body: LibraryPatch, user=Admin):
    db.run("UPDATE libraries SET name=?, excludes=? WHERE id=?", body.name, body.excludes, lid)
    db.run("UPDATE entries SET name=?, skey=? WHERE lib=? AND rel=''", body.name, scanner.sort_key(body.name), lid)
    scanner.wake.set()
    return {"ok": True}


def delete_library_files(lid):
    lib = db.one("SELECT * FROM libraries WHERE id=?", lid)
    if desktop.active or not lib:
        raise HTTPException(404, "nicht_gefunden")
    path = Path(library_path(lib["path"]))
    # Nie ein ganzes Laufwerk und nie die Dateien einer anderen Bibliothek mitlöschen
    others = [Path(os.path.realpath(r["path"])) for r in db.all_("SELECT path FROM libraries WHERE id<>?", lid)]
    if path in (Path(os.path.realpath(r)) for r in (LIB_ROOT, NAS_ROOT)) or any(path in (o, *o.parents) for o in others):
        raise HTTPException(409, "bibliothek_enthaelt_andere")
    errors = []
    shutil.rmtree(path, onexc=lambda _f, p, err: errors.append((p, err)))
    # Ein eingebundener Ordner (Mount) lässt sich leeren, aber nicht entfernen
    if path.exists() and any(path.iterdir()):
        logging.getLogger("stl-copilot").warning("Löschen unvollständig: %s", errors[:5])
        scanner.scan_library(lib)
        raise HTTPException(403, "loeschen_unvollstaendig")
    forget(path)


@api.delete("/libraries/{lid}", tags=["Verwaltung"])
def delete_library(lid: int, files: bool = False, user=Admin):
    """Entfernt die Bibliothek aus dem Index. Nur mit `files=true` wird auch der Ordner samt Inhalt endgültig gelöscht."""
    with scanner.lock:
        if files:
            delete_library_files(lid)
        db.run("DELETE FROM libraries WHERE id=?", lid)
    return {"ok": True}


@api.get("/fs", tags=["Verwaltung"])
def browse(path: str = "", user=Admin):
    """Ordnerauswahl, begrenzt auf den eingebundenen Bereich."""
    if desktop.active:
        try:
            out = desktop.browse(path and library_path(path))
        except OSError:
            raise HTTPException(403, "nicht_lesbar")
        if path:
            out["dirs"].sort(key=lambda d: scanner.sort_key(d["name"]))
        return out
    roots = [os.path.realpath(r) for r in (NAS_ROOT, LIB_ROOT) if r.is_dir()]
    try:
        roots = [r for r in roots if any(os.scandir(r))]
    except OSError:
        raise HTTPException(403, "nicht_lesbar")
    if not path and len(roots) != 1:
        return {"path": "", "parent": None, "choose": False, "dirs": [{"name": r, "path": r} for r in roots]}
    p = library_path(path or roots[0])
    top = "" if len(roots) > 1 else None
    try:
        dirs = sorted((e.name for e in os.scandir(p) if e.is_dir(follow_symlinks=False)
                       and not e.name.startswith((".", "@", "#"))), key=scanner.sort_key)
    except OSError:
        raise HTTPException(403, "nicht_lesbar")
    return {"path": p, "parent": top if p in roots else str(Path(p).parent),
            "choose": p != os.path.realpath(NAS_ROOT),
            "dirs": [{"name": d, "path": os.path.join(p, d)} for d in dirs]}


class Settings(BaseModel):
    scan_minutes: int = Field(ge=0, le=10080)
    excludes: str = Field(max_length=5000)
    max_model_mb: int = Field(ge=1, le=4000)
    public_url: str = Field("", max_length=300, pattern=r"^(https?://\S+)?$")
    desc_name: str = Field(max_length=80, pattern=r"^[^/\\:*?\"<>|\x00-\x1f.][^/\\:*?\"<>|\x00-\x1f]*\.md$")


@api.get("/settings", tags=["Verwaltung"])
def get_settings(user=Admin):
    return db.settings()


@api.put("/settings", tags=["Verwaltung"])
def put_settings(body: Settings, user=Admin):
    for k, v in body.model_dump().items():
        db.put_setting(k, v)
    scanner.wake.set()
    return db.settings()


@api.get("/scan", tags=["Bibliothek"])
def scan_state(user=User):
    return scanner.state if user["role"] == "admin" else {k: scanner.state[k] for k in ("running", "seen", "finished")}


@api.post("/scan", tags=["Bibliothek"])
def scan_now(user=User):
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    scanner.wake.set()
    return {"ok": True}


# ---------------------------------------------------------------- Bibliothek
FIELDS = ("e.id,e.parent,e.lib,e.name,e.rel,e.is_dir,e.kind,e.ext,e.size,e.mtime,e.files,e.models,e.project,"
          "substr(e.descr,1,400) AS teaser, c.id AS cover_id, c.kind AS cover_kind, c.ext AS cover_ext, c.mtime AS cover_mtime, "
          "f.entry_id IS NOT NULL AS favorite, p.short AS print, "
          f"EXISTS(SELECT 1 FROM mw_links w WHERE e.is_dir=1 AND w.lib=e.lib AND w.rel=e.rel AND w.state IN {makerworld.LINKED}) AS published")
JOINS = ("FROM entries e LEFT JOIN entries c ON c.id=e.cover "
         "LEFT JOIN print_info p ON p.entry_id=e.id AND p.mtime=e.mtime AND p.size=e.size "
         "LEFT JOIN favorites f ON f.entry_id=e.id AND f.user_id=? ")
SORTS = {"name": "e.skey", "neu": "e.mtime DESC, e.skey", "groesse": "e.size DESC, e.skey", "typ": "e.ext, e.skey"}


def shape(r):
    for k in ("is_dir", "project", "favorite", "published"):
        r[k] = bool(r[k])
    if r["print"] is None:
        # noch nicht ausgewertet: die Oberfläche fragt dann einzeln nach
        r["print_pending"] = r["ext"] in printinfo.EXTS and r["size"] > 0
    else:
        r["print"] = json.loads(r["print"])
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]*>|[#*_`>|]+", " ", r.pop("teaser") or "")
    r["teaser"] = " ".join(re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t).split())[:180]
    cid, ck, cx, cm = (r.pop("cover_" + k) for k in ("id", "kind", "ext", "mtime"))
    if not r["is_dir"] and (r["kind"] in ("mesh", "gcode", "image", "pdf")
                            or (r["ext"] in scanner.CAD_IMAGE and r["size"])):
        cid, ck, cx, cm = r["id"], r["kind"], r["ext"], r["mtime"]
    # SVG wird nicht verkleinert, sondern direkt angezeigt
    r["cover"] = {"id": cid, "kind": ck, "v": cm, "image": f"/api/v1/files/{cid}/"
                  f"{'raw' if cx == '.svg' else 'thumb'}?v={cm}"} if cid else None
    return r


def entry(eid, is_dir=None):
    e = db.one("SELECT * FROM entries WHERE id=?", eid)
    if not e or (is_dir is not None and bool(e["is_dir"]) != is_dir):
        raise HTTPException(404, "nicht_gefunden")
    return e


def disk(e):
    """Echter Pfad eines Eintrags; muss innerhalb der Bibliothek liegen."""
    lib = db.one("SELECT path FROM libraries WHERE id=?", e["lib"])
    root = os.path.realpath(lib["path"])
    p = os.path.realpath(os.path.join(root, e["rel"]))
    if p != root and not p.startswith(root.rstrip(os.sep) + os.sep):
        raise HTTPException(404, "nicht_gefunden")
    if not os.path.exists(p):
        raise HTTPException(404, "datei_fehlt")
    return Path(p)


def crumbs(e):
    out = []
    while e:
        out.append({"id": e["id"], "name": e["name"]})
        e = db.one("SELECT id,name,parent FROM entries WHERE id=?", e["parent"]) if e["parent"] else None
    return out[::-1]


@api.get("/folders", tags=["Bibliothek"])
def roots(user=User):
    """Alle Bibliotheken (oberste Ebene)."""
    rows = [shape(r) for r in db.all_(f"SELECT {FIELDS} {JOINS} WHERE e.rel='' ORDER BY e.skey", user["id"])]
    status = {r["id"]: r["status"] for r in db.all_("SELECT id,status FROM libraries")}
    for r in rows:
        r["status"] = status[r["lib"]]
    return rows


@api.get("/folders/{eid}", tags=["Bibliothek"])
def folder(eid: int, sort: str = "name", user=User):
    """Inhalt eines Ordners samt Beschreibung."""
    e = entry(eid, True)
    scanner.refresh(e)
    e = entry(eid, True)
    order = SORTS.get(sort, SORTS["name"])
    rows = [shape(r) for r in db.all_(f"SELECT {FIELDS} {JOINS} WHERE e.parent=? ORDER BY e.is_dir DESC, {order}",
                                      user["id"], eid)]
    me_ = shape(db.one(f"SELECT {FIELDS} {JOINS} WHERE e.id=?", user["id"], eid))
    return {"folder": me_, "crumbs": crumbs(e), "entries": rows, "description": description(e, user),
            "makerworld": folder_models(e), "origin": origin_of(e, user)}


@api.get("/tree", tags=["Bibliothek"])
def tree(parent: int | None = None, user=User):
    """Unterordner für den Verzeichnisbaum."""
    where, args = ("e.parent=?", (parent,)) if parent else ("e.rel=''", ())
    rows = db.all_("SELECT id,name,models,EXISTS(SELECT 1 FROM entries k WHERE k.parent=e.id AND k.is_dir=1) AS more "
                   f"FROM entries e WHERE e.is_dir=1 AND {where} ORDER BY e.skey", *args)
    for r in rows:
        r["more"] = bool(r["more"])
    return rows


def entry_condition(q="", kind="", ext="", favorites=False, projects=False, published=None, under=None):
    """WHERE clause over JOINS and its values, shared by the list and the numbers on its filters."""
    where, args = ["e.rel<>''"], []
    for word in scanner.fold(q).split()[:8]:
        where.append("e.search LIKE ? ESCAPE '\\'")
        args.append("%" + re.sub(r"([%_\\])", r"\\\1", word) + "%")
    for col, val in (("kind", kind), ("ext", ext)):
        vals = [v for v in val.split(",") if v][:20]
        if vals:
            where.append(f"e.{col} IN ({','.join('?' * len(vals))})")
            args += vals
    if favorites:
        where.append("f.entry_id IS NOT NULL")
    if projects:
        where.append("e.project=1")
    if published is not None:
        where.append(f"{'' if published else 'NOT '}EXISTS(SELECT 1 FROM mw_links w WHERE w.lib=e.lib AND w.rel=e.rel "
                     f"AND w.state IN {makerworld.LINKED})")
    if under:
        u = entry(under, True)
        where.append("e.lib=?")
        args.append(u["lib"])
        if u["rel"]:
            where.append("substr(e.rel,1,?)=?")
            args += [len(u["rel"]) + 1, u["rel"] + "/"]
    return " AND ".join(where), args


@api.get("/entries", tags=["Bibliothek"])
def entries(q: str = "", kind: str = "", ext: str = "", favorites: bool = False, projects: bool = False,
            published: bool | None = None, under: int | None = None, sort: str = "name", page: int = 1, per_page: int = 48, user=User):
    """Suche und Filter über alle Bibliotheken oder unterhalb eines Ordners."""
    cond, args = entry_condition(q, kind, ext, favorites, projects, published, under)
    per_page, page = min(max(per_page, 1), 200), max(page, 1)
    total = db.one(f"SELECT COUNT(*) AS n {JOINS} WHERE {cond}", user["id"], *args)["n"]
    rows = db.all_(f"SELECT {FIELDS} {JOINS} WHERE {cond} ORDER BY e.is_dir DESC, {SORTS.get(sort, SORTS['name'])}, e.id "
                   "LIMIT ? OFFSET ?", user["id"], *args, per_page, (page - 1) * per_page)
    return {"total": total, "page": page, "per_page": per_page, "entries": [shape(r) for r in rows],
            "makerworld": bool(makerworld.config()["uid"])}


def count_entries(user, **filters):
    cond, args = entry_condition(**filters)
    return db.one(f"SELECT COUNT(*) AS n {JOINS} WHERE {cond}", user["id"], *args)["n"]


def count_files_by(column, user, **filters):
    cond, args = entry_condition(**filters)
    rows = db.all_(f"SELECT e.{column} AS value,COUNT(*) AS n {JOINS} WHERE {cond} AND e.is_dir=0 GROUP BY e.{column}",
                   user["id"], *args)
    return {r["value"]: r["n"] for r in rows}


@api.get("/stats", tags=["Bibliothek"])
def stats(q: str = "", kind: str = "", ext: str = "", favorites: bool = False, projects: bool = False,
          published: bool | None = None, under: int | None = None, user=User):
    """Anzahl je Filter der Filterleiste: so viele Einträge ergibt ein Druck auf den Filter."""
    search = {"q": q, "favorites": favorites, "under": under}
    return {"ext": count_files_by("ext", user, kind="mesh,gcode", **search),
            "kind": count_files_by("kind", user, **search),
            "projects": count_entries(user, projects=True, published=published, **search),
            "favorites": count_entries(user, q=q, kind=kind, ext=ext, favorites=True, projects=projects,
                                       published=published, under=under)}


@api.put("/favorites/{eid}", tags=["Bibliothek"])
def add_favorite(eid: int, user=User):
    entry(eid)
    db.run("INSERT OR IGNORE INTO favorites VALUES(?,?)", user["id"], eid)
    return {"favorite": True}


@api.delete("/favorites/{eid}", tags=["Bibliothek"])
def del_favorite(eid: int, user=User):
    db.run("DELETE FROM favorites WHERE user_id=? AND entry_id=?", user["id"], eid)
    return {"favorite": False}


# ---------------------------------------------------------------- Beschreibung
_md = MarkdownIt("commonmark", {"html": True, "linkify": False}).enable(["table", "strikethrough"])


PLAIN_TAGS = set("b i em strong u s sub sup kbd br hr p center details summary code pre h1 h2 h3 h4 h5 h6 "
                 "ul ol li table thead tbody tr td th blockquote".split())


def safe_html(raw, local):
    """Eingebettetes HTML: harmlose Tags ohne Attribute, Bilder mit geprüfter Adresse, alles andere fällt weg."""
    raw = re.sub(r"<!--.*?(-->|$)|<(script|style|iframe|svg|math|template|noscript)\b.*?(</\2\s*>|$)", "", raw,
                 flags=re.S | re.I)
    out, pos = [], 0
    for m in re.finditer(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*)>", raw):
        out.append(escape(unescape(raw[pos:m.start()])))
        pos = m.end()
        close, tag, attrs = m[1], m[2].lower(), m[3]
        if tag in PLAIN_TAGS:
            out.append(f"<{close}{tag}>")
        elif tag == "img" and not close:
            a = {k.lower(): unescape(v1 or v2) for k, v1, v2 in
                 re.findall(r"([a-zA-Z-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", attrs)}
            src, hit = a.get("src", ""), local(a.get("src", ""))
            if hit and not hit["is_dir"]:
                src = f"/api/v1/files/{hit['id']}/raw"
            elif not src.lower().startswith("https://"):
                continue
            width = f' width="{a["width"]}"' if re.fullmatch(r"\d{1,4}%?", a.get("width", "")) else ""
            out.append(f'<img src="{escape(src)}" alt="{escape(a.get("alt", ""))}" loading="lazy"{width}>')
    out.append(escape(unescape(raw[pos:])))
    return "".join(out)


def render_md(text, folder_entry):
    """Markdown zu HTML; Bilder und Links im Ordner zeigen auf die API, HTML läuft durch safe_html."""
    env_tokens = _md.parse(text)

    def local(url):
        if re.match(r"^([a-z][a-z0-9+.-]*:|//|#|/)", url, re.I):
            return None
        rel = os.path.normpath(os.path.join(folder_entry["rel"], unquote(url.split("#")[0].split("?")[0])))
        rel = rel.replace("\\", "/")
        return db.one("SELECT id,is_dir,kind FROM entries WHERE lib=? AND rel=?", folder_entry["lib"], rel)

    for block in env_tokens:
        if block.type == "html_block":
            block.content = safe_html(block.content, local)
        for tok in block.children or []:
            if tok.type == "html_inline":
                tok.content = safe_html(tok.content, local)
            if tok.type == "image":
                hit = local(tok.attrGet("src") or "")
                if hit and not hit["is_dir"]:
                    tok.attrSet("src", f"/api/v1/files/{hit['id']}/raw")
                tok.attrSet("loading", "lazy")
            elif tok.type == "link_open":
                hit = local(tok.attrGet("href") or "")
                if hit:
                    tok.attrSet("href", f"#/o/{hit['id']}" if hit["is_dir"] else f"/api/v1/files/{hit['id']}/raw")
                elif not (tok.attrGet("href") or "").startswith("#"):
                    tok.attrSet("target", "_blank")
                    tok.attrSet("rel", "noopener noreferrer")
    return _md.renderer.render(env_tokens, _md.options, {})


def description(e, user):
    path = db.one("SELECT path FROM libraries WHERE id=?", e["lib"])["path"]
    folder_path = os.path.join(path, e["rel"]) if e["rel"] else path
    writable = os.access(folder_path, os.W_OK)
    out = {"file": None, "text": "", "html": "", "version": "", "can_edit": bool(user["can_write"] and writable),
           "read_only": not writable}
    md = db.one("SELECT * FROM entries WHERE id=?", e["desc_id"]) if e["desc_id"] else None
    if md:
        try:
            raw = disk(md).read_bytes()
        except (OSError, HTTPException):
            return out
        if len(raw) > 1_000_000:
            out["can_edit"] = False
        text = scanner.read_text(disk(md), 1_000_000)
        out.update(file=md["name"], text=text, html=render_md(text, e), version=hashlib.sha256(raw).hexdigest()[:16])
    return out


class DescriptionBody(BaseModel):
    text: str = Field(max_length=900_000)
    version: str = Field("", description="Fassung, die bearbeitet wurde; leer beim Neuanlegen")


def write_description(eid, target, old, text):
    """Schreibt die md-Datei in einem Rutsch und liest den Ordner neu ein. Nur mit scanner.lock aufrufen."""
    text = text.replace("\r\n", "\n")
    if old is not None and b"\r\n" in old:
        text = text.replace("\n", "\r\n")
    try:
        if old:
            keep = db.DATA / "sicherungen"
            keep.mkdir(exist_ok=True)
            (keep / f"{eid}_{time.strftime('%Y%m%d-%H%M%S')}_{target.name}").write_bytes(old)
        fd, tmp = tempfile.mkstemp(prefix=".stl-copilot-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(text.encode("utf-8"))
            os.chmod(tmp, target.stat().st_mode & 0o777 if old is not None else 0o664)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    except OSError as err:
        logging.getLogger("stl-copilot").warning("Schreiben fehlgeschlagen: %s", err)
        raise HTTPException(403, "ordner_schreibgeschuetzt")
    e = entry(eid, True)
    lib = db.one("SELECT * FROM libraries WHERE id=?", e["lib"])
    scanner._walk(lib, e["rel"], False)
    db.run("UPDATE entries SET desc_mtime=NULL WHERE id=?", eid)  # Suchtext sicher neu einlesen
    scanner._aggregate(lib)


def add_description(eid, text):
    """Neue Beschreibung anlegen, nie eine vorhandene überschreiben."""
    with scanner.lock:
        e = entry(eid, True)
        target = disk(e) / db.settings()["desc_name"]
        if e["desc_id"] or target.exists():
            raise HTTPException(409, "beschreibung_vorhanden")
        write_description(eid, target, None, text)


@api.put("/folders/{eid}/description", tags=["Bibliothek"])
def save_description(eid: int, body: DescriptionBody, user=User):
    """Schreibt die Beschreibung in die md-Datei des Ordners. Die vorige Fassung landet in /data/sicherungen."""
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    with scanner.lock:
        e = entry(eid, True)
        folder_path = disk(e)
        md = entry(e["desc_id"]) if e["desc_id"] else None
        target = disk(md) if md else folder_path / db.settings()["desc_name"]
        old = target.read_bytes() if target.exists() else None
        if (hashlib.sha256(old).hexdigest()[:16] if old is not None else "") != body.version:
            raise HTTPException(409, "inzwischen_geaendert")
        write_description(eid, target, old, body.text)
        return description(entry(eid), user)


class Markdown(BaseModel):
    text: str = Field(max_length=900_000)


@api.post("/folders/{eid}/render", tags=["Bibliothek"])
def render_preview(eid: int, body: Markdown, user=User):
    return {"html": render_md(body.text, entry(eid, True))}


# ---------------------------------------------------------------- Dateien
def send_file(path, name, inline=False, cache=None):
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    safe = mime.startswith(("image/", "video/", "audio/")) or mime == "application/pdf"
    r = FileResponse(path, media_type=mime if safe or not inline else "text/plain; charset=utf-8", filename=name,
                     content_disposition_type="inline" if inline else "attachment")
    # PDF braucht den eingebauten Betrachter, alles andere bekommt eine Sandbox (SVG könnte Skripte enthalten)
    r.headers["Content-Security-Policy"] = ("frame-ancestors 'self'" if mime == "application/pdf"
                                            else "default-src 'none'; style-src 'unsafe-inline'; sandbox")
    if cache:
        r.headers["Cache-Control"] = cache
    return r


INLINE = ("image", "pdf", "video", "audio", "text", "markdown")


@api.get("/files/{eid}/raw", tags=["Dateien"])
def raw(eid: int, user=User):
    """Datei zum Anzeigen im Browser; unterstützt Teilabrufe für Video."""
    e = entry(eid, False)
    return send_file(disk(e), e["name"], inline=e["kind"] in INLINE, cache="private, no-cache")


@api.get("/files/{eid}/download", tags=["Dateien"])
def download(eid: int, user=User):
    e = entry(eid, False)
    return send_file(disk(e), e["name"])


def cached_file(path, mime, binary=False):
    r = FileResponse(path, media_type=mime)
    r.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return r


@api.get("/files/{eid}/thumb", tags=["Dateien"])
def thumb(eid: int, v: int = 0, user=User):
    """Vorschaubild. `v` ist der Zeitstempel der Datei und dient nur dem Zwischenspeicher des Browsers."""
    e = entry(eid, False)
    try:
        p = previews.thumbnail(disk(e), e)
    except (previews.NoPreview, previews.TooBig) as err:
        raise HTTPException(415, str(err))
    return cached_file(p, "image/png" if p.suffix == ".png" else "image/webp")


@api.get("/files/{eid}/geometry", tags=["Dateien"])
def geometry(eid: int, full: bool = False, v: int = 0, user=User):
    """3D-Daten im Format DRM1 (siehe app/mesh.py): vereinfacht oder in voller Auflösung."""
    e = entry(eid, False)
    try:
        return cached_file(previews.geometry(disk(e), e, full), "application/octet-stream")
    except (previews.NoPreview, previews.TooBig) as err:
        raise HTTPException(415, str(err))


@api.get("/files/{eid}/print", tags=["Dateien"])
def print_info(eid: int, user=User):
    """Druckangaben aus 3MF und G-Code: Zeit (Sekunden), Gewicht (g), Länge (m), Filamente, Einstellungen, Platten.
    `sliced` ist falsch bei Projektdateien, dort fehlen Zeit und Mengen."""
    e = entry(eid, False)
    info = printinfo.get(disk(e), e)
    return {"print": info, "short": printinfo.short(info)}


# ---------------------------------------------------------------- MakerWorld
class MakerWorldBody(BaseModel):
    account: str = Field("", max_length=300, description="Kontonummer oder Link zu einem eigenen Modell; leer entfernt das Konto")
    auto_md: bool = Field(False, description="Fehlende Beschreibungen als md-Datei im Projektordner anlegen")


class ModelLink(BaseModel):
    model: int
    link: bool = True


def folder_models(e):
    if not e["rel"] or not makerworld.config()["uid"]:
        return None
    return {"models": makerworld.of_folder(e), "maybe": makerworld.of_folder(e, "('vielleicht')"),
            "running": makerworld.state["running"], "done": makerworld.state["done"], "total": makerworld.state["total"],
            "checked": bool(makerworld.state["finished"] or db.one("SELECT 1 FROM mw_models"))}


@api.get("/makerworld", tags=["MakerWorld"])
def makerworld_state(user=User):
    """Eingetragenes Konto, Stand des Abgleichs und alle veröffentlichten Modelle mit ihren Ordnern."""
    conf = makerworld.config()
    return {**conf, "state": makerworld.state, "models": makerworld.overview(),
            "guess": makerworld.guess_account() if user["role"] == "admin" and not conf["uid"] else None}


@api.put("/makerworld", tags=["MakerWorld"])
def makerworld_account(body: MakerWorldBody, user=Admin):
    """Konto eintragen und abgleichen. Es werden nur öffentliche Angaben gelesen, ein Passwort ist nicht nötig."""
    conf = makerworld.config()
    try:
        if not body.account.strip():
            uid, name = None, None
        elif body.account.strip() == str(conf["uid"]):
            uid, name = conf["uid"], conf["name"]
        else:
            uid, name = makerworld.resolve(body.account)
    except makerworld.Refused as err:
        raise HTTPException(400, str(err))
    makerworld.set_account(uid, name, body.auto_md)
    makerworld.start(add_description)
    return makerworld_state(user)


@api.post("/makerworld/sync", tags=["MakerWorld"])
def makerworld_sync(user=User):
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    makerworld.start(add_description)
    return {"ok": True}


@api.put("/folders/{eid}/makerworld", tags=["MakerWorld"])
def link_model(eid: int, body: ModelLink, user=User):
    """Ein veröffentlichtes Modell einem Ordner zuordnen oder die Zuordnung lösen."""
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    e = entry(eid, True)
    try:
        makerworld.link(e, body.model, body.link)
    except makerworld.Refused as err:
        raise HTTPException(404, str(err))
    return folder_models(e)


@api.post("/folders/{eid}/makerworld/description", tags=["MakerWorld"])
def description_from_model(eid: int, user=User):
    """Beschreibung von MakerWorld als md-Datei anlegen, wenn der Ordner noch keine hat."""
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    text = makerworld.text_for(entry(eid, True))
    if not text:
        raise HTTPException(404, "mw_unbekannt")
    add_description(eid, text)
    return description(entry(eid), user)


class OriginBody(BaseModel):
    author: str = Field("", max_length=200)
    license: str = Field("", max_length=300, description="Freier Text oder Kürzel wie CC BY-NC")
    source: str = Field("", max_length=1000, description="Freier Text oder Internetadresse")


def origin_of(e, user):
    out = origin.get(disk(e), e, lambda r: scanner.read_text(disk(r), 100_000))
    return {**out, "can_edit": bool(user["can_write"])}


def save_origin(e, body, user):
    if not user["can_write"]:
        raise HTTPException(403, "keine_schreibrechte")
    origin.save(e, body.model_dump())
    return origin_of(e, user)


@api.get("/files/{eid}/origin", tags=["Dateien"])
def file_origin(eid: int, user=User):
    """Urheber, Lizenz und Quelle: von Hand eingetragen, aus der Datei oder vom nächsten Ordner mit Angaben."""
    return origin_of(entry(eid, False), user)


@api.put("/files/{eid}/origin", tags=["Dateien"])
def save_file_origin(eid: int, body: OriginBody, user=User):
    """Angaben zu einer Datei eintragen, ohne die Datei zu ändern. Alles leer entfernt den Eintrag."""
    return save_origin(entry(eid, False), body, user)


@api.get("/folders/{eid}/origin", tags=["Bibliothek"])
def folder_origin(eid: int, user=User):
    """Urheber, Lizenz und Quelle eines Ordners."""
    return origin_of(entry(eid, True), user)


@api.put("/folders/{eid}/origin", tags=["Bibliothek"])
def save_folder_origin(eid: int, body: OriginBody, user=User):
    """Angaben für alles in diesem Ordner eintragen. Alles leer entfernt den Eintrag."""
    return save_origin(entry(eid, True), body, user)


@api.get("/files/{eid}/plates/{n}", tags=["Dateien"])
def plate_image(eid: int, n: int, v: int = 0, user=User):
    """Bild einer Druckplatte aus einer 3MF-Datei."""
    e = entry(eid, False)
    try:
        png = printinfo.plate_image(disk(e), n) if e["ext"].endswith(".3mf") else None
    except (OSError, zipfile.BadZipFile):
        png = None
    if not png or not png.startswith(b"\x89PNG"):
        raise HTTPException(404, "nicht_gefunden")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@api.get("/files/{eid}/text", tags=["Dateien"])
def text(eid: int, user=User):
    e = entry(eid, False)
    if e["kind"] not in ("text", "markdown"):
        raise HTTPException(415, "Keine Textdatei")
    t = scanner.read_text(disk(e), 300_000)
    parent = entry(e["parent"])
    return {"text": t, "cut": e["size"] > 300_000, "html": render_md(t, parent) if e["kind"] == "markdown" else None}


@api.get("/files/{eid}/archive", tags=["Dateien"])
def archive(eid: int, user=User):
    e = entry(eid, False)
    if e["kind"] != "archive":
        raise HTTPException(415, "Kein Archiv")
    try:
        with zipfile.ZipFile(disk(e)) as z:
            items = [i for i in z.infolist() if not i.is_dir()]
    except (zipfile.BadZipFile, OSError):
        raise HTTPException(415, "Datei ist beschädigt oder wird nicht unterstützt")
    return {"total": len(items), "items": [{"name": i.filename, "size": i.file_size} for i in items[:500]]}


class _Pipe(io.RawIOBase):
    def __init__(self):
        self.buf = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        return len(b)

    def take(self):
        out = bytes(self.buf)
        self.buf.clear()
        return out


def zip_stream(files):
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED, allowZip64=True, strict_timestamps=False) as z:
        for path, name in files:
            try:
                src = open(path, "rb")
            except OSError:
                continue
            with src:
                info = zipfile.ZipInfo.from_file(path, name, strict_timestamps=False)
                with z.open(info, "w", force_zip64=True) as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)
                        yield pipe.take()
    yield pipe.take()


@api.get("/folders/{eid}/download", tags=["Dateien"])
def download_folder(eid: int, user=User):
    """Ganzer Ordner als ZIP, ohne Zwischenspeichern auf der Festplatte."""
    e = entry(eid, True)
    root = disk(e)
    skip = len(e["rel"]) + 1 if e["rel"] else 0
    lib_root = db.one("SELECT path FROM libraries WHERE id=?", e["lib"])["path"]
    rows = db.all_("SELECT rel FROM entries WHERE lib=? AND is_dir=0 AND substr(rel,1,?)=? ORDER BY rel",
                   e["lib"], skip, e["rel"] + "/" if skip else "")
    real_root = os.path.realpath(root)
    files = []
    for r in rows:
        p = os.path.join(lib_root, r["rel"])
        if os.path.realpath(p).startswith(real_root):
            files.append((p, f"{e['name']}/{r['rel'][skip:]}"))
    name = quote(e["name"] + ".zip")
    return StreamingResponse(zip_stream(files), media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


# ---------------------------------------------------------------- Slicer
def base_url(request):
    return ((not desktop.active and db.settings()["public_url"]) or str(request.base_url)).rstrip("/")


def sign(eid, fmt, exp):
    key = json.loads(db.one("SELECT value FROM settings WHERE key='secret'")["value"])
    return hmac.new(key.encode(), f"{eid}|{fmt}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]


class SlicerBody(BaseModel):
    slicer: Literal["bambu", "orca"]


@api.post("/files/{eid}/slicer", tags=["Dateien"])
def slicer_link(eid: int, body: SlicerBody, request: Request, user=User):
    """Link zum Öffnen im Slicer. Der Slicer hat keine Anmeldung, deshalb gilt der Datei-Link nur 15 Minuten."""
    e = entry(eid, False)
    if e["kind"] not in ("mesh", "gcode") or e["ext"] == ".glb":
        raise HTTPException(415, "Dieses Format kann der Slicer nicht öffnen")
    path = disk(e)
    fmt, name = "orig", e["name"]
    if body.slicer == "bambu" and e["kind"] == "mesh" and e["ext"] != ".3mf":
        fmt, name = "3mf", Path(e["name"]).stem + ".3mf"
        try:
            previews.as_3mf(path, e)  # jetzt umwandeln, damit der Slicer nicht warten muss
        except (previews.NoPreview, previews.TooBig) as err:
            raise HTTPException(415, str(err))
    elif body.slicer == "bambu" and not e["ext"].endswith(".3mf"):
        raise HTTPException(415, "bambu_gcode")
    # Leerzeichen und Sonderzeichen im Namen machen den Slicern beim Speichern Probleme
    name = re.sub(r"[^\w.\-()+äöüÄÖÜß]+", "_", name)
    exp = int(time.time()) + 900
    url = f"{base_url(request)}/dl/{exp}/{sign(eid, fmt, exp)}/{eid}/{fmt}/{quote(name)}"
    scheme = "bambustudio" if body.slicer == "bambu" else "orcaslicer"
    return {"url": url, "open": f"{scheme}://open?file={quote(url, safe='')}"}


@app.api_route("/dl/{exp}/{sig}/{eid}/{fmt}/{name}", methods=["GET", "HEAD"], include_in_schema=False)
def signed_download(exp: int, sig: str, eid: int, fmt: str, name: str):
    if exp < time.time() or not hmac.compare_digest(sig.encode(), sign(eid, fmt, exp).encode()):
        raise HTTPException(403, "Link ist abgelaufen")
    e = entry(eid, False)
    path = disk(e)
    if fmt == "3mf":
        path = previews.as_3mf(path, e)
    return send_file(path, name)


def upload_link(eid, name, base):
    """Adresse, an die ein Programm ohne Anmeldung 15 Minuten lang genau diese eine Datei schicken kann."""
    upload_target(eid, name)
    exp = int(time.time()) + 900
    return f"{base}/dl/{exp}/{sign(eid, 'neu/' + name, exp)}/{eid}/neu/{quote(name)}"


@app.put("/dl/{exp}/{sig}/{eid}/neu/{name}", include_in_schema=False)
async def signed_upload(exp: int, sig: str, eid: int, request: Request, name: str = PathParam(max_length=200, pattern=PLAIN)):
    if exp < time.time() or not hmac.compare_digest(sig.encode(), sign(eid, "neu/" + name, exp).encode()):
        raise HTTPException(403, "Link ist abgelaufen")
    done = await store(eid, name, request)
    scanner.wake.set()
    return done


# ---------------------------------------------------------------- Oberfläche
app.include_router(api)
from . import mcp  # noqa: E402  erst hier, weil mcp die Funktionen oben benutzt

app.include_router(mcp.router)


@app.get("/api/{rest:path}", include_in_schema=False)
def no_api(rest: str):
    return JSONResponse({"detail": "nicht_gefunden"}, 404)


@app.get("/{name:path}", include_in_schema=False)
def static(name: str):
    p = (STATIC / (name or "index.html")).resolve()
    if STATIC.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404, "nicht_gefunden")
    return FileResponse(p)
