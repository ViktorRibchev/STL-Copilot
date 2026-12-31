import json

from test_app import H, PW, env, find  # noqa: F401


def test_mcp(env):  # noqa: F811
    c, root, halter = env
    token = {s: c.post("/api/v1/tokens", json={"name": s, "scope": s}, headers=H).json()["token"] for s in ("lesen", "schreiben", "verwalten")}
    halter_id = find(c, projects=True)[0]["id"]
    c.cookies.clear()

    def rpc(method, params=None, scope="lesen", **head):
        return c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      headers={"authorization": "Bearer " + token[scope], **head})

    def tool(name, scope="lesen", /, **args):
        r = rpc("tools/call", {"name": name, "arguments": args}, scope).json()["result"]
        text = r["content"][0]["text"]
        return (text if r["isError"] else json.loads(text)), r["isError"]

    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    assert rpc("tools/list", authorization="Bearer sc_falsch").status_code == 401
    assert c.get("/mcp").status_code == 405
    assert rpc("initialize", {"protocolVersion": "2025-06-18"}).json()["result"]["protocolVersion"] == "2025-06-18"
    assert rpc("initialize", {"protocolVersion": "1999"}).json()["result"]["protocolVersion"] == "2025-11-25"
    assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                  headers={"authorization": "Bearer " + token["lesen"]}).status_code == 202
    assert rpc("gibtsnicht").json()["error"]["code"] == -32601
    assert rpc("tools/call", {"name": "delete_file"}).json()["error"]["code"] == -32602
    assert all(t["inputSchema"]["type"] == "object" for t in rpc("tools/list").json()["result"]["tools"])

    assert [x["name"] for x in tool("list_libraries")[0]] == ["Leer", "Werkstatt"]
    hits = tool("search", query="teil", extension=".STL")[0]
    assert [x["name"] for x in hits["entries"]] == ["Teil 2.stl", "Teil 10.stl"] and hits["entries"][0]["url"].startswith("http")
    f = tool("get_folder", folder_id=halter_id)[0]
    assert "Schraubendreher" in f["description"]["text"] and f["path"].startswith("Werkstatt / ")
    assert tool("get_folder", folder_id=99999) == ("nicht_gefunden", True)
    assert tool("get_folder", folder_id="x")[1] and tool("search", sort="falsch")[1] and tool("search", quatsch=1)[1]
    assert tool("set_favorite", id=halter_id, favorite=True)[0] == {"favorite": True}
    assert tool("search", favorites=True)[0]["total"] == 1

    new = {"folder_id": halter_id, "text": "# Neu", "version": f["description"]["version"]}
    assert tool("save_description", **new) == ("keine_schreibrechte", True)
    assert tool("save_description", "schreiben", **{**new, "version": "alt"}) == ("inzwischen_geaendert", True)
    assert not tool("save_description", "schreiben", **new)[1]
    assert (halter / "README.md").read_text("utf-8") == "# Neu"

    # Hochladen und Ordnen: nur mit dem eigenen Recht
    lib = tool("list_libraries")[0][0]["id"]
    for scope in ("lesen", "schreiben"):
        for name, args in (("get_upload_links", {"folder_id": lib, "file_names": ["a.stl"]}), ("create_folder", {"name": "Neu"}),
                           ("move", {"ids": [halter_id], "folder_id": lib})):
            assert tool(name, scope, **args) == ("token_darf_nicht", True)
        assert c.put(f"/api/v1/folders/{lib}/files/a.stl", content=b"x", headers={"authorization": "Bearer " + token[scope]}).status_code == 403
    for url in ("/api/v1/libraries", "/api/v1/users", "/api/v1/tokens"):
        assert c.get(url, headers={"authorization": "Bearer " + token["verwalten"]}).status_code == 403
    assert c.delete(f"/api/v1/files/{hits['entries'][0]['id']}", headers={"authorization": "Bearer " + token["verwalten"]}).status_code == 403
    mini = tool("create_folder", "verwalten", name="Миниатюри")[0]["id"]
    parts = tool("create_folder", "verwalten", name="Части", parent_id=mini)[0]["id"]
    assert (root / "Миниатюри" / "Части").is_dir() and tool("create_folder", "verwalten", name="../x")[1]
    links = tool("get_upload_links", "verwalten", folder_id=parts, file_names=["Дракон 1's.stl", "virus.exe"])[0]
    assert links[1]["error"] == "dateityp" and tool("get_upload_links", "verwalten", folder_id=parts, file_names=["../a.stl"])[1]
    names = ["kurz.stl", "щ" * 126 + ".stl"]
    mixed = tool("get_upload_links", "verwalten", folder_id=parts, file_names=names)[0]
    assert "url" in mixed[0] and mixed[1] == {"file_name": names[1], "error": "name_zu_lang"}
    url = links[0]["url"].split("://", 1)[1].split("/", 1)[1]
    assert "'" not in url
    assert c.put("/" + url.replace("/neu/", "/neu/x"), content=b"x").status_code == 403
    assert c.put("/" + url.replace(f"/{parts}/neu", f"/{mini}/neu"), content=b"x").status_code == 403
    assert c.put("/" + url.replace("dl/", "dl/1", 1), content=b"x").status_code == 403
    assert c.get("/" + url).status_code == 403
    assert c.put("/" + url, content=b"solid").status_code == 200
    assert (root / "Миниатюри" / "Части" / "Дракон 1's.stl").read_bytes() == b"solid"
    assert c.put("/" + url, content=b"neu").status_code == 409
    assert tool("move", "verwalten", ids=[halter_id, 99999], folder_id=parts)[0] == {"moved": [halter_id], "errors": {"99999": "nicht_gefunden"}}
    assert not halter.exists() and tool("get_folder", folder_id=halter_id)[0]["path"] == f"Миниатюри / Части / {halter.name}"
