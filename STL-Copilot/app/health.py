"""Gesundheitsprüfung für den Webserver und den Update-Helfer (gleiches Image)."""
import urllib.request
from pathlib import Path

if b"app.update" in Path("/proc/1/cmdline").read_bytes():
    from . import update
    raise SystemExit(update.ask("status") is None)
urllib.request.urlopen("http://127.0.0.1:8080/api/v1/status", timeout=4)
