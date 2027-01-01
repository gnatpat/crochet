"""
Run with: uv run --group dev test_mcp.py
Pattern checking, atomic saves and the MCP endpoint. Uses a temp SQLite file.
"""
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

from testing import join  # noqa: E402, before server

from fastapi.testclient import TestClient  # noqa: E402

import patterns  # noqa: E402
import remote_file  # noqa: E402
import server as srv  # noqa: E402
import store  # noqa: E402

results = []
def check(cond, msg):
    results.append((cond, msg))
    print(("PASS" if cond else "FAIL"), msg)


GOOD = "[HEAD]\n1: 6 sc in MR (6)\n2: 6 inc (12)"
MISCOUNTED = "1: 6 sc in MR (6)\n2: 6 inc (13)"
SAM, ALEX = join(srv.accounts, "sam"), join(srv.accounts, "alex")
# What a chat app has once each of them has connected it.
KEY, OTHER = (srv.accounts.give("access", 3600, person=p, data={"client": "test", "scopes": []}) for p in "12")


# --- patterns ---
def t_patterns():
    ok = patterns.check(GOOD)
    check((ok.errors, ok.warnings, ok.rows) == ([], [], 2), "check: good pattern has 2 rows, no complaints")
    bad = patterns.check("1: 6 sc (6)\n2: banana (2)")
    check(len(bad.errors) == 1 and "line 2" in bad.errors[0] and "banana" in bad.errors[0],
          "check: an unknown stitch names its line")
    off = patterns.check(MISCOUNTED)
    check(off.errors == [] and "13" in off.warnings[0], "check: a count mismatch is a warning")
    check(patterns.check("note: hi").errors != [], "check: no rows is an error")
    for huge in ("1-999999999: 6 sc", "1: 999999999 sc", "[A] x 99999999\n1: 6 sc"):
        check(patterns.check(huge).errors != [], f"check: refuses {huge!r}")
    check(patterns.check('note: é😀 "x"\n1: 6 sc').errors == [], "check: unicode and quotes")
    guide = patterns.syntax_guide()
    check("DSL GRAMMAR" in guide and "WORKED EXAMPLE 4" in guide, "guide: has the grammar and examples")
    check("Pattern to convert" not in guide and "Now convert" not in guide, "guide: closing request removed")

t_patterns()


# --- saves ---
def project(id, **kw):
    return {"id": id, "name": id, "rawText": "1: 6 sc", "cursor": {}, "updatedAt": 1, **kw}

def t_saves():
    key = "3"
    def one(i):
        if i % 2:
            store.add_project(key, f"add {i}", GOOD)
        else:
            store.update_projects(key, lambda ps: store.merge(ps, [project(f"sync {i}")]))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(40)))
    check(len(store.load_projects(key)) == 40, "parallel adds and syncs for one person lose nothing")
    first = store.add_project(key, "Otto", GOOD)
    again = store.add_project(key, "Otto", GOOD)
    check(first["id"] == again["id"] and len(store.load_projects(key)) == 41, "adding the same thing twice is one project")
    srv.SyncRequest(projects=[first])
    check(first["cursor"] == {"blockIndex": 0, "stepIndex": 0, "markerPending": False, "history": []},
          "a new project starts at the beginning")
    store.update_projects(key, lambda ps: store.merge(ps, [{**first, "deletedAt": 9**15, "updatedAt": 9**15}]))
    check(store.add_project(key, "Otto", GOOD)["id"] != first["id"], "a deleted project can be added again")
    store.update_projects(key, lambda ps: [project(str(i)) for i in range(store.MAX_PROJECTS)])
    try:
        store.add_project(key, "one more", GOOD)
        check(False, "full: refused")
    except ValueError:
        check(len(store.load_projects(key)) == store.MAX_PROJECTS, "full: refused, nothing saved")

t_saves()


# --- endpoint ---
def rpc(client, method, params=None, path="/mcp", key=KEY):
    who = {"authorization": f"Bearer {key}"} if key else {}
    return client.post(path, headers={"accept": "application/json, text/event-stream", **who}, follow_redirects=False,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

def call(client, tool, key=KEY, **args):
    r = rpc(client, "tools/call", {"name": tool, "arguments": args}, key=key).json()["result"]
    return bool(r.get("isError")), r["content"][0]["text"]

def synced(client, who):
    return client.post("/api/sync", json={"projects": []}, headers=who).json()["projects"]

def t_endpoint():
    with TestClient(srv.app) as client:
        check(rpc(client, "ping").status_code == 200, "a connected chat app: 200")
        told = rpc(client, "ping", key="").headers["www-authenticate"]
        check("http://localhost:8000/.well-known/oauth-protected-resource" in told, "no token: told how to sign in")
        check(rpc(client, "ping", path="/mcp/").status_code == 200, "trailing slash: 200")
        for path, key in (("/mcp", ""), ("/mcp/", ""), ("/mcp", "nope"), ("/mcp/old_sync_key", ""), (f"/mcp/{KEY}", "")):
            check(rpc(client, "ping", path=path, key=key).status_code == 401, f"{path.replace(KEY, 'token')} {key}: 401")
        check(client.get("/mcp", headers={"authorization": f"Bearer {KEY}"}).status_code == 405, "GET: refused, not held open")
        check(client.get("/", headers=SAM).status_code == 200 and client.get("/lib.js", headers=SAM).status_code == 200,
              "signed in: the app is served")
        out = client.get("/", headers={"accept": "text/html"})
        check(out.status_code == 401 and 'name="password"' in out.text and client.get("/lib.js").status_code == 401,
              "signed out: only the sign-in page")
        check(client.get("/api/health").status_code == 200, "health: open to anyone")

        tools = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
        check({n: t["annotations"]["readOnlyHint"] for n, t in tools.items()} ==
              {"get_pattern_syntax": True, "add_pattern": False, "list_patterns": True, "attach_file": False},
              "tools: their names, and which only read")
        for t in ("add_pattern", "attach_file"):
            f = tools[t]["inputSchema"]["properties"]["file"]
            check(tools[t]["_meta"] == {"openai/fileParams": ["file"]} and f["required"] == ["download_url", "file_id"]
                  and set(f["properties"]) == {"download_url", "file_id", "mime_type", "file_name"}
                  and "default" not in f,
                  f"{t}: declares its file the way ChatGPT needs")
        check("file" not in tools["add_pattern"]["inputSchema"]["required"], "add_pattern: the file is optional")
        check(set(tools["add_pattern"]["inputSchema"]["properties"]) ==
              {"name", "pattern", "accept_count_mismatches", "file"}, "add_pattern: arguments (and no key)")

        err, text = call(client, "get_pattern_syntax")
        check(not err and "DSL GRAMMAR" in text, "get_pattern_syntax returns the guide")

        err, text = call(client, "add_pattern", name="Bad", pattern="1: banana")
        check(err and "banana" in text and synced(client, SAM) == [], "syntax error: explained, nothing saved")
        err, _ = call(client, "add_pattern", name="Bad", pattern="1: banana", accept_count_mismatches=True)
        check(err and synced(client, SAM) == [], "syntax error: can't be accepted away")
        err, text = call(client, "add_pattern", name="Off", pattern=MISCOUNTED)
        check(err and "13" in text and synced(client, SAM) == [], "mismatch: refused at first")
        err, text = call(client, "add_pattern", name="Off", pattern=MISCOUNTED, accept_count_mismatches=True)
        check(not err and "13" in text and len(synced(client, SAM)) == 1, "mismatch: saved when accepted, with the warning")
        check(call(client, "add_pattern", name="  ", pattern=GOOD)[0], "blank name: refused")

        err, text = call(client, "add_pattern", name=" Otto ", pattern=GOOD)
        saved = [p for p in synced(client, SAM) if p["name"] == "Otto"]
        check(not err and json.loads(text)["rows"] == 2 and saved[0]["rawText"] == GOOD, "a good pattern reaches the phone's sync")
        check(synced(client, ALEX) == [], "someone else doesn't see it")

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: call(client, "add_pattern", key=(KEY, OTHER)[i % 2],
                                         name=f"{'ab'[i % 2]}{i}", pattern=GOOD), range(20)))
        check(sorted(p["name"] for p in synced(client, ALEX)) == sorted(f"b{i}" for i in range(1, 20, 2)),
              "two connectors at once each write to their own")

t_endpoint()


def t_files():
    def fake(url, dest):
        if "broken" in url:
            raise store.StoreError("Downloading the file failed (HTTP 403).", 400)
        dest.write_bytes(b"%PDF-1.4 " + url.encode())
    real, remote_file.download = remote_file.download, fake
    file = lambda what: {"download_url": f"https://x/{what}", "file_id": "file_1", "file_name": f"{what}.pdf"}
    key = OTHER
    with TestClient(srv.app) as client:
        err, text = call(client, "add_pattern", key=key, name="Crow", pattern=GOOD, file=file("crow"))
        crow = json.loads(text)
        check(not err and crow["attached"] == "crow.pdf", "add_pattern: attaches the file")
        err, text = call(client, "add_pattern", key=key, name="Fox", pattern=GOOD, file=file("broken"))
        fox = json.loads(text)
        check(not err and "403" in fox["file_problem"] and "attached" not in fox, "file fails: pattern saved, problem reported")
        err, text = call(client, "attach_file", key=key, pattern_id=fox["pattern_id"], file=file("fox"))
        check(not err and "fox.pdf" in text, "attach_file: to a pattern already there")
        call(client, "attach_file", key=key, pattern_id=fox["pattern_id"], file=file("fox"))
        listed = json.loads(call(client, "list_patterns", key=key)[1])["patterns"]
        listed = [p for p in listed if p["name"] in ("Crow", "Fox")]
        check(sorted((p["name"], p["files"]) for p in listed) == [("Crow", ["crow.pdf"]), ("Fox", ["fox.pdf"])],
              "list_patterns: names and files, a retry adds nothing")
        check("rawText" not in str(listed), "list_patterns: names only")
        check(call(client, "attach_file", key=key, pattern_id="nope", file=file("x"))[0], "unknown pattern: refused")
        check(call(client, "attach_file", key=KEY, pattern_id=fox["pattern_id"], file=file("x"))[0], "someone else's pattern: refused")
        check(call(client, "attach_file", key=key, pattern_id=fox["pattern_id"], file="file_123")[0], "only a file id: refused")
    remote_file.download = real
    for url in ("http://example.com/a.pdf", "https://localhost/a", "https://127.0.0.1/a", "https://169.254.169.254/a",
                "https://[::1]/a", "https://example.com:8152/a", "file:///etc/passwd", "nonsense"):
        path = store.new_temp_file()
        try:
            remote_file.download(url, path)
            check(False, f"download {url}: refused")
        except store.StoreError:
            check(not path.exists(), f"download {url}: refused")

t_files()


def t_log():
    for path, shown in ((f"/mcp/{KEY}", "/mcp/***"), (f"/api/files/{KEY}?x=1", "/api/files/***?x=1")):
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                                ("127.0.0.1:1", "POST", path, "1.1", 200), None)
        for f in logging.getLogger("uvicorn.access").filters:
            f.filter(rec)
        check(shown in rec.getMessage() and KEY not in rec.getMessage(), f"access log: {shown}")

t_log()

passed = sum(1 for ok, _ in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
