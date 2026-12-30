"""
Run with: uv run --group dev test_mcp.py
Pattern checking, atomic saves and the MCP endpoint. Uses a temp SQLite file.
"""
import json
import logging
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp_db.close()
os.environ["CROCHET_DB"] = tmp_db.name

from fastapi.testclient import TestClient  # noqa: E402

import patterns  # noqa: E402
import server as srv  # noqa: E402

results = []
def check(cond, msg):
    results.append((cond, msg))
    print(("PASS" if cond else "FAIL"), msg)


GOOD = "[HEAD]\n1: 6 sc in MR (6)\n2: 6 inc (12)"
MISCOUNTED = "1: 6 sc in MR (6)\n2: 6 inc (13)"
KEY, OTHER = "mcp_key_" + "a" * 16, "mcp_key_" + "b" * 16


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
    key = "save_key_" + "c" * 16
    check(not srv.known_key(key), "known_key: false before the first sync")
    srv.update_projects(key, lambda ps: ps)
    check(srv.known_key(key), "known_key: true once synced")
    def one(i):
        if i % 2:
            srv.add_project(key, f"add {i}", GOOD)
        else:
            srv.update_projects(key, lambda ps: srv.merge(ps, [project(f"sync {i}")]))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(40)))
    check(len(srv.load_projects(key)) == 40, "parallel adds and syncs on one key lose nothing")
    first = srv.add_project(key, "Otto", GOOD)
    again = srv.add_project(key, "Otto", GOOD)
    check(first["id"] == again["id"] and len(srv.load_projects(key)) == 41, "adding the same thing twice is one project")
    srv.SyncRequest(projects=[first])
    check(first["cursor"] == {"blockIndex": 0, "stepIndex": 0, "markerPending": False, "history": []},
          "a new project starts at the beginning")
    srv.update_projects(key, lambda ps: srv.merge(ps, [{**first, "deletedAt": 9**15, "updatedAt": 9**15}]))
    check(srv.add_project(key, "Otto", GOOD)["id"] != first["id"], "a deleted project can be added again")
    srv.update_projects(key, lambda ps: [project(str(i)) for i in range(srv.MAX_PROJECTS)])
    try:
        srv.add_project(key, "one more", GOOD)
        check(False, "full: refused")
    except ValueError:
        check(len(srv.load_projects(key)) == srv.MAX_PROJECTS, "full: refused, nothing saved")

t_saves()


# --- endpoint ---
def rpc(client, method, params=None, path=f"/mcp/{KEY}"):
    return client.post(path, headers={"accept": "application/json, text/event-stream"}, follow_redirects=False,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

def call(client, tool, key=KEY, **args):
    r = rpc(client, "tools/call", {"name": tool, "arguments": args}, path=f"/mcp/{key}").json()["result"]
    return bool(r.get("isError")), r["content"][0]["text"]

def synced(client, key):
    return client.post("/api/sync", json={"projects": []}, headers={"X-Sync-Key": key}).json()["projects"]

def t_endpoint():
    with TestClient(srv.app) as client:
        check(rpc(client, "ping").status_code == 401, "a key that never synced: 401")
        synced(client, KEY), synced(client, OTHER)
        check(rpc(client, "ping").status_code == 200, "a synced key: 200")
        check(rpc(client, "ping", path=f"/mcp/{KEY}/").status_code == 200, "trailing slash: 200")
        for path in ("/mcp", "/mcp/", "/mcp/short", f"/mcp/{KEY}/x", f"/mcp/{KEY}x"):
            r = rpc(client, "ping", path=path)
            check(r.status_code == 401 and "www-authenticate" not in r.headers, f"{path}: 401")
        check(client.get("/").status_code == 200 and client.get("/lib.js").status_code == 200, "the app is still served")

        tools = {t["name"]: t for t in rpc(client, "tools/list").json()["result"]["tools"]}
        check({n: t["annotations"]["readOnlyHint"] for n, t in tools.items()} ==
              {"get_pattern_syntax": True, "add_pattern": False, "test_file_upload": True}, "tools: the names, and which only reads")
        check(set(tools["add_pattern"]["inputSchema"]["properties"]) ==
              {"name", "pattern", "accept_count_mismatches"}, "add_pattern: arguments (and no key)")

        err, text = call(client, "get_pattern_syntax")
        check(not err and "DSL GRAMMAR" in text, "get_pattern_syntax returns the guide")

        err, text = call(client, "add_pattern", name="Bad", pattern="1: banana")
        check(err and "banana" in text and synced(client, KEY) == [], "syntax error: explained, nothing saved")
        err, _ = call(client, "add_pattern", name="Bad", pattern="1: banana", accept_count_mismatches=True)
        check(err and synced(client, KEY) == [], "syntax error: can't be accepted away")
        err, text = call(client, "add_pattern", name="Off", pattern=MISCOUNTED)
        check(err and "13" in text and synced(client, KEY) == [], "mismatch: refused at first")
        err, text = call(client, "add_pattern", name="Off", pattern=MISCOUNTED, accept_count_mismatches=True)
        check(not err and "13" in text and len(synced(client, KEY)) == 1, "mismatch: saved when accepted, with the warning")
        check(call(client, "add_pattern", name="  ", pattern=GOOD)[0], "blank name: refused")

        err, text = call(client, "add_pattern", name=" Otto ", pattern=GOOD)
        saved = [p for p in synced(client, KEY) if p["name"] == "Otto"]
        check(not err and json.loads(text)["rows"] == 2 and saved[0]["rawText"] == GOOD, "a good pattern reaches the phone's sync")
        check(synced(client, OTHER) == [], "another key doesn't see it")

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda i: call(client, "add_pattern", key=(KEY, OTHER)[i % 2],
                                         name=f"{'ab'[i % 2]}{i}", pattern=GOOD), range(20)))
        check(sorted(p["name"] for p in synced(client, OTHER)) == sorted(f"b{i}" for i in range(1, 20, 2)),
              "two connectors at once each write to their own key")

t_endpoint()


def t_log():
    for path, shown in ((f"/mcp/{KEY}", "/mcp/***"), (f"/?syncKey={KEY}&server=x", "syncKey=***&server=x")):
        rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                                ("127.0.0.1:1", "POST", path, "1.1", 200), None)
        for f in logging.getLogger("uvicorn.access").filters:
            f.filter(rec)
        check(shown in rec.getMessage() and KEY not in rec.getMessage(), f"access log: {shown}")

t_log()

passed = sum(1 for ok, _ in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
