import json

from test_app import H, PW, env, find  # noqa: F401


def test_mcp(env):  # noqa: F811
    c, root, halter = env
    token = {s: c.post("/api/v1/tokens", json={"name": s, "scope": s}, headers=H).json()["token"] for s in ("lesen", "schreiben")}
    halter_id = find(c, projects=True)[0]["id"]
    c.cookies.clear()

    def rpc(method, params=None, scope="lesen", **head):
        return c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                      headers={"authorization": "Bearer " + token[scope], **head})

    def tool(name, scope="lesen", **args):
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
