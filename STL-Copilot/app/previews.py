import base64
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import zipfile
from pathlib import Path

from PIL import Image, ImageOps

from . import db, printinfo
from .mesh import LOADERS

log = logging.getLogger("stl-copilot.vorschau")
Image.MAX_IMAGE_PIXELS = 200_000_000
_slots = threading.BoundedSemaphore(int(os.environ.get("PREVIEW_JOBS", "2")))
_locks, _guard = {}, threading.Lock()
_quiet = threading.local()
ROOT = str(Path(__file__).resolve().parent.parent)


class NoPreview(Exception):
    pass


# Bei geänderter Berechnung hochzählen, dann entstehen die Vorschauen neu
PREVIEW = "preview2"
OLD = ("_preview", "_preview.png", "_preview.err")


def cache_dir():
    d = db.DATA / "cache"
    d.mkdir(exist_ok=True)
    return d


def _cached(entry, suffix, build):
    """Baut eine Datei höchstens einmal je Dateistand; Fehler werden ebenfalls gemerkt."""
    target = cache_dir() / f"{entry['id']}_{entry['mtime']}_{entry['size']}_{suffix}"
    error = Path(str(target) + ".err")
    with _guard:
        lk = _locks.setdefault(target.name, threading.Lock())
    try:
        with lk:
            if target.exists():
                return target
            if error.exists():
                raise NoPreview(error.read_text("utf-8"))
            tmp = Path(str(target) + ".tmp")
            try:
                with _slots:
                    build(tmp)
                side = Path(str(tmp) + ".png")
                if side.exists():
                    side.replace(str(target) + ".png")
                tmp.replace(target)
            except NoPreview as err:
                error.write_text(str(err), "utf-8")
                raise
            finally:
                tmp.unlink(missing_ok=True)
            return target
    finally:
        with _guard:
            _locks.pop(target.name, None)


def _job(path, entry, job):
    if not entry["size"]:
        raise NoPreview("Datei ist leer")
    if entry["size"] > db.settings()["max_model_mb"] * 1024 * 1024:
        # nicht merken: die Grenze ist einstellbar
        raise TooBig("Datei ist größer als die eingestellte Grenze")

    def build(tmp):
        cmd = [sys.executable, "-m", "app.mesh", str(path), entry["ext"], job, str(tmp)]
        if getattr(_quiet, "on", False) and shutil.which("nice"):
            cmd = ["nice", "-n", "15", *cmd]
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=300,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        except subprocess.TimeoutExpired:
            raise NoPreview("Umwandlung hat zu lange gedauert")
        if r.returncode == 3:
            raise NoPreview(r.stderr.decode("utf-8", "replace").strip())
        if r.returncode:
            raise NoPreview("Datei ist beschädigt oder wird nicht unterstützt")
    return _cached(entry, job, build)


class TooBig(Exception):
    pass


def geometry(path, entry, full=False):
    if entry["kind"] == "gcode" and entry["ext"] != ".bgcode":
        return _job(path, entry, "gcode")
    if entry["ext"] not in LOADERS:
        raise NoPreview("Für dieses Format gibt es keine 3D-Vorschau")
    return _job(path, entry, "full" if full else PREVIEW)


def as_3mf(path, entry):
    return _job(path, entry, "3mf")


def _save(img, tmp):
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGBA" if img.mode in ("RGBA", "LA", "P", "PA") else "RGB")
    img.thumbnail((640, 640))
    img.save(tmp, "WEBP", quality=82)


def _gcode_image(path):
    best = b""
    with open(path, encoding="latin-1") as f:
        head = f.read(3_000_000)
    for block in re.findall(r"; thumbnail(?:_JPG)? begin[^\n]*\n(.*?); thumbnail(?:_JPG)? end", head, re.S):
        raw = base64.b64decode(re.sub(r"[;\s]", "", block))
        best = max(best, raw, key=len)
    return best


def _zip_image(path):
    with zipfile.ZipFile(path) as z:
        names = {n.lower().lstrip("/"): n for n in z.namelist()}
        for want in ("metadata/plate_1.png", "metadata/thumbnail.png", "thumbnails/thumbnail.png"):
            if want in names and z.getinfo(names[want]).file_size < 30_000_000:
                return z.read(names[want])
    return b""


def thumbnail(path, entry):
    kind, ext = entry["kind"], entry["ext"]
    if kind == "mesh":
        geo = geometry(path, entry)
        return Path(str(geo) + ".png")

    def build(tmp):
        try:
            if kind == "image" and ext != ".svg":
                with Image.open(path) as img:
                    _save(img, tmp)
            elif kind == "pdf":
                import pypdfium2
                with _pdf_lock:
                    pdf = pypdfium2.PdfDocument(str(path))
                    try:
                        page = pdf[0]
                        img = page.render(scale=640 / max(page.get_size())).to_pil()
                    finally:
                        pdf.close()
                _save(img, tmp)
            elif kind == "gcode" and ext != ".bgcode":
                raw = _zip_image(path) if ext == ".gcode.3mf" else _gcode_image(path)
                if not raw:
                    raise NoPreview("Kein Vorschaubild in der Datei")
                _save(Image.open(io.BytesIO(raw)), tmp)
            else:
                raise NoPreview("Keine Bildvorschau")
        except NoPreview:
            raise
        except Exception as err:
            log.warning("Keine Vorschau für %s: %r", entry["rel"], err)
            raise NoPreview("Datei ist beschädigt oder wird nicht unterstützt")
    try:
        return _cached(entry, "thumb", build)
    except NoPreview:
        if kind != "gcode":
            raise
        return Path(str(geometry(path, entry)) + ".png")


_pdf_lock = threading.Lock()  # PDFium ist nicht für mehrere Threads gebaut


def prepare(stop):
    """Bereitet nach dem Einlesen fehlende 3D-Vorschauen vor: eine nach der anderen, mit niedriger Priorität."""
    _quiet.on = True
    roots = {r["id"]: r["path"] for r in db.all_("SELECT id,path FROM libraries WHERE status='ok'")}
    printinfo.prepare(stop, roots)
    done = {f.name for f in cache_dir().iterdir()}
    todo = db.all_("SELECT * FROM entries WHERE kind IN ('mesh','gcode') AND size>0 ORDER BY mtime DESC")
    for e in todo:
        if stop.is_set():
            return
        base = f"{e['id']}_{e['mtime']}_{e['size']}_"
        if e["lib"] not in roots or any(base + s in done for s in (
                PREVIEW, PREVIEW + ".err", "gcode", "gcode.err")):
            continue
        try:
            geometry(Path(roots[e["lib"]], e["rel"]), e)
        except (NoPreview, TooBig):
            pass


def cleanup():
    current = {f"{r['id']}_{r['mtime']}_{r['size']}" for r in
               db.all_("SELECT id,mtime,size FROM entries WHERE is_dir=0")}
    for f in cache_dir().iterdir():
        if not f.name.endswith((".tmp", ".tmp.png")) and (
                f.name.endswith(OLD) or "_".join(f.name.split("_")[:3]) not in current):
            f.unlink(missing_ok=True)
