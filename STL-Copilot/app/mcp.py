"""MCP-Server für KI-Programme wie Claude: POST /mcp mit einem API-Token (Einstellungen → Apps & API).

Zustandslos nach "Streamable HTTP": jede Anfrage bekommt genau eine JSON-Antwort, es gibt keine Sitzungen und keinen
SSE-Strom. Die Werkzeuge rufen die Funktionen der API auf, damit gelten dieselben Rechte. Hochladen, Löschen und
Verwalten bleiben wie bei jedem Token dem Browser vorbehalten.
"""
import json
from contextvars import ContextVar
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, TypeAdapter, ValidationError, validate_call

from . import NAME, VERSION, auth, main

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SORT = {"name": "name", "newest": "neu", "largest": "groesse", "type": "typ"}
Sort = Literal["name", "newest", "largest", "type"]
FolderId = Annotated[int, Field(description="Folder id from list_libraries, search or get_folder")]
_user, _base = ContextVar("user"), ContextVar("base")


def brief(r):
    out = {"id": r["id"], "name": r["name"], "path": r["rel"], "type": "folder" if r["is_dir"] else r["ext"].lstrip("."),
           "size_bytes": r["size"], "url": f"{_base.get()}/#/o/{r['id'] if r['is_dir'] else r['parent']}"}
    if r["is_dir"]:
        out["print_files"] = r["models"]
    for k, v in (("favorite", r["favorite"]), ("print", r["print"]), ("description", r["teaser"])):
        if v:
            out[k] = v
    return out


def list_libraries():
    """List all libraries (top-level folders) of the 3D print collection."""
    return [brief(r) for r in main.roots(_user.get())]


def search(query: Annotated[str, Field(description="Words in names, paths and descriptions; empty matches all")] = "",
           extension: Annotated[str, Field(description="File types, comma separated, e.g. .stl,.3mf")] = "",
           folder_id: Annotated[int | None, Field(description="Only below this folder")] = None,
           favorites: bool = False,
           projects: Annotated[bool, Field(description="Only folders that contain print files")] = False,
           sort: Sort = "name", page: int = 1):
    """Search files and folders in all libraries, 50 per page."""
    r = main.entries(q=query, ext=extension.lower(), under=folder_id, favorites=favorites, projects=projects,
                     sort=SORT[sort], page=page, per_page=50, user=_user.get())
    return {"total": r["total"], "page": r["page"], "entries": [brief(e) for e in r["entries"]]}


def get_folder(folder_id: FolderId, sort: Sort = "name"):
    """Contents of a folder with its Markdown description, author and license."""
    r = main.folder(folder_id, SORT[sort], _user.get())
    d, o = r["description"], r["origin"]
    return {"folder": brief(r["folder"]), "path": " / ".join(c["name"] for c in r["crumbs"]),
            "description": {k: d[k] for k in ("file", "text", "version", "can_edit")},
            "origin": {k: v for k, v in o.items() if v and k in ("author", "license", "source", "source_url")},
            "entries": [brief(e) for e in r["entries"]]}


def get_print_details(file_id: int):
    """Print time (seconds), weight (g), filaments, settings and plates of a sliced 3MF or G-code file."""
    return main.print_info(file_id, _user.get())["print"]


def set_favorite(id: Annotated[int, Field(description="File or folder id")], favorite: bool):
    """Add a file or folder to the favorites of the token's owner, or remove it."""
    return (main.add_favorite if favorite else main.del_favorite)(id, _user.get())


def save_description(folder_id: FolderId, text: Annotated[str, Field(max_length=900_000, description="The whole new Markdown text")],
                     version: Annotated[str, Field(description="description.version from get_folder; empty if there is none yet")] = ""):
    """Replace the Markdown description of a folder, written to a file in it. Needs a token that may edit. Read it with get_folder first."""
    d = main.save_description(folder_id, main.DescriptionBody(text=text, version=version), _user.get())
    return {"file": d["file"], "version": d["version"]}


READ = {"readOnlyHint": True, "openWorldHint": False}
WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
CALLS, TOOLS = {}, []
for f, hints in ((list_libraries, READ), (search, READ), (get_folder, READ), (get_print_details, READ),
                 (set_favorite, WRITE), (save_description, WRITE | {"destructiveHint": True})):
    CALLS[f.__name__] = validate_call(f)
    TOOLS.append({"name": f.__name__, "description": f.__doc__, "inputSchema": TypeAdapter(f).json_schema(), "annotations": hints})


def call(name, args):
    try:
        out, failed = json.dumps(CALLS[name](**args), ensure_ascii=False), False
    except HTTPException as err:
        out, failed = str(err.detail), True
    except ValidationError as err:
        out, failed = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in err.errors()), True
    return {"content": [{"type": "text", "text": out}], "isError": failed}


router = APIRouter()


@router.post("/mcp", include_in_schema=False)
def mcp(request: Request, msg: dict = Body(), user=Depends(auth.current)):
    if "id" not in msg:  # Benachrichtigung, keine Antwort erwartet
        return Response(status_code=202)
    _user.set(user)
    _base.set(main.base_url(request))
    params = msg.get("params")
    params = params if isinstance(params, dict) else {}
    answer = lambda **kw: JSONResponse({"jsonrpc": "2.0", "id": msg["id"], **kw})  # noqa: E731
    match msg.get("method"):
        case "initialize":
            v = params.get("protocolVersion")
            return answer(result={"protocolVersion": v if v in VERSIONS else VERSIONS[0], "capabilities": {"tools": {}},
                                  "serverInfo": {"name": NAME, "version": VERSION}})
        case "ping":
            return answer(result={})
        case "tools/list":
            return answer(result={"tools": TOOLS})
        case "tools/call":
            args = params.get("arguments") or {}
            if params.get("name") not in CALLS or not isinstance(args, dict):
                return answer(error={"code": -32602, "message": "Unknown tool or invalid arguments"})
            return answer(result=call(params["name"], args))
    return answer(error={"code": -32601, "message": "Method not found"})


@router.get("/mcp", include_in_schema=False)
def no_stream():
    return Response(status_code=405, headers={"Allow": "POST"})
