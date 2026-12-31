"""
Run with: uv run --group dev test_browser.py [folder for screenshots]
The screens, in a phone-sized Chrome, with the app under /crochet/ as nginx serves it.
Uses an installed Chrome, or a Chromium already downloaded by Playwright.
"""
import base64
import glob
import os
import socket
import sys
import threading
import time
from urllib.parse import urljoin

from testing import PASSWORD, join  # noqa: E402, before server

import uvicorn  # noqa: E402
from playwright.sync_api import Error, sync_playwright  # noqa: E402

import server as srv  # noqa: E402
import store  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else None
PATTERN = "[HEAD]\n1: 6 sc in MR (6)\n2: 6 inc (12)\n3: 12 sc (12)"
results = []
def check(cond, msg):
    results.append((cond, msg))
    print(("PASS" if cond else "FAIL"), msg)


def make_pdf(pages: list[str]) -> bytes:
    objs = [b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(pages), b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for i, text in enumerate(pages):
        s = b"BT /F1 24 Tf 60 700 Td (" + text.encode() + b") Tj ET"
        objs.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>/Contents %d 0 R>>" % (5 + 2 * i))
        objs.append(b"<</Length %d>>stream\n%s\nendstream" % (len(s), s))
    out, offsets = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (n, o)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


async def under_prefix(scope, receive, send):
    if scope["type"] == "http":
        if not scope["path"].startswith("/crochet/"):
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        path = scope["path"][len("/crochet"):]
        scope = {**scope, "path": path, "raw_path": path.encode(),
                 "headers": [*scope["headers"], (b"x-forwarded-prefix", b"/crochet/")]}
    await srv.app(scope, receive, send)


def serve(port):
    server = uvicorn.Server(uvicorn.Config(under_prefix, host="127.0.0.1", port=port, log_level="error"))
    server.install_signal_handlers = lambda: None
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


def launch(p):
    try:
        return p.chromium.launch(channel="chrome")
    except Error:
        found = sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")))
        return p.chromium.launch(executable_path=found[-1])


def sign_in(page, name):
    page.fill("#name", name)
    page.fill("#password", PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("Crochet tracker").wait_for()


def on_server(person):
    return {p["name"]: p for p in store.load_projects(person) if not p.get("deletedAt")}


def otto(updated, taps):
    history = [{"blockIndex": 1, "stepIndex": 0, "markerPending": False}] * taps
    return {"id": "otto", "name": "Otto", "rawText": PATTERN, "updatedAt": updated, "createdAt": 1, "lastOpenedAt": 1,
            "cursor": {"blockIndex": 1, "stepIndex": 0, "markerPending": False, "history": history}}


def move_over(page, base):
    """A phone from before accounts, with a stitch that hadn't synced."""
    store.update_projects("1", lambda _: [otto(5, 0)])
    page.goto(base)
    check(page.locator("#password").is_visible(), "signed out: the sign-in page")
    page.evaluate("""([otto, server]) => {
      localStorage['wooble:projects'] = JSON.stringify([{ id: 'otto', name: 'Otto', createdAt: 1, lastOpenedAt: 1 }]);
      localStorage['wooble:project:otto'] = JSON.stringify(otto);
      localStorage['wooble:sync'] = JSON.stringify({ key: 'k'.repeat(32), server });
    }""", [otto(9, 1), base.rstrip("/")])
    key = srv.accounts.invite().rpartition("/")[2]
    page.goto(f"{base}join/{key}")
    page.fill("#name", "sam")
    page.fill("#password", PASSWORD)
    page.fill("#again", PASSWORD)
    page.get_by_role("button", name="Join").click()
    page.wait_for_function("JSON.parse(localStorage['wooble:sync']).person === '1'")
    check(page.locator(".proj-item").count() == 1 and len(on_server("1")["Otto"]["cursor"]["history"]) == 1,
          "a phone from before accounts: joining uploads its last stitch")
    check("kkkk" not in page.evaluate("localStorage['wooble:sync']"), "and forgets the sync key")


def run(page, base, stop):
    seen, errors = [], []
    page.on("request", lambda r: seen.append(r.url))
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    shot = lambda name: SHOTS and page.screenshot(path=f"{SHOTS}/{name}.png")
    history = lambda: page.evaluate("JSON.parse(localStorage['wooble:project:' + location.hash.slice(4)]).cursor.history.length")
    label = page.locator(".viewer-page")
    clip = page.get_by_title("Attachments")

    move_over(page, base)

    # A new pattern by hand
    page.goto(base + "#/new")
    page.locator("input[type=text]").fill("Crow")
    page.locator("textarea").fill(PATTERN)
    page.get_by_text("Parse & start").click()
    for _ in range(2):
        page.locator(".big-button").click()
    tapped = history()
    check(tapped > 0, "counting works")

    # Attach
    clip.click()
    pdf = make_pdf([f"Page {n} row {n * 11}" + (" bobble" if n in (4, 6) else "") for n in range(1, 8)])
    add = page.locator("input[type=file]")
    add.set_input_files([{"name": "Crow Pattern.pdf", "mimeType": "application/pdf", "buffer": pdf},
                         {"name": "fake.pdf", "mimeType": "application/pdf", "buffer": b"<html>"}])
    page.get_by_text("fake.pdf was not added").wait_for()
    check(page.locator(".file-item").count() == 1, "attach: the PDF is listed, a fake one is refused with a message")
    page.keyboard.press("Space")
    check(history() == tapped, "a key pressed over the list doesn't count a stitch")
    shot("list")
    page.get_by_text("Close", exact=True).click()

    # View
    clip.click()
    page.locator(".textLayer span").first.wait_for()
    check(label.inner_text() == "1 / 7", "📎 opens the PDF in one tap")
    shot("viewer")
    for key in ("Space", "Enter", "Backspace", "ArrowLeft"):
        page.keyboard.press(key)
    check(history() == tapped, "keys in the viewer don't count stitches")
    href = page.get_by_title("Open outside the app").get_attribute("href")
    check(page.request.get(urljoin(base, href)).body() == pdf, "open natively: a plain link")

    page.get_by_title("Find").click()
    page.locator(".viewer-find input").fill("bobble")
    page.wait_for_function("document.querySelector('.viewer-find .muted').textContent === '1/2'")
    page.get_by_title("Next match").click()
    page.wait_for_function("document.querySelector('.viewer-page').textContent === '6 / 7'")
    check(True, "find: counts matches and jumps to them")
    shot("find")
    page.get_by_title("Zoom in").click()
    page.wait_for_timeout(500)

    place = "JSON.parse(localStorage['wooble:filePlaces'])"
    before = page.evaluate(f"Object.values({place})[0]")
    page.go_back()
    check(page.locator(".viewer").count() == 0 and history() == tapped and page.locator(".big-button").is_visible(),
          "the back button returns to the same stitch")
    page.locator(".big-button").click()
    tapped = history()
    clip.click()
    page.locator(".textLayer span").first.wait_for()
    page.wait_for_timeout(300)
    after = page.evaluate(f"Object.values({place})[0]")
    check(before["page"] == after["page"] and abs(before["top"] - after["top"]) < 5 and abs(before["scale"] - after["scale"]) < 0.02,
          f"reopens at the same place and zoom (page {after['page']})")

    # Pinch: two fingers moving apart
    scale = after["scale"]
    page.evaluate("""() => {
      const s = document.querySelector('.viewer-scroll');
      const fire = (type, gap) => s.dispatchEvent(new TouchEvent(type, { bubbles: true, cancelable: true, touches: [-1, 1].map((d, i) =>
        new Touch({ identifier: i, target: s, clientX: 195 + d * gap, clientY: 400 })) }));
      fire('touchstart', 50); for (let g = 51; g <= 75; g++) fire('touchmove', g);
    }""")
    page.wait_for_timeout(500)
    pinched = page.evaluate(f"Object.values({place})[0].scale")
    check(abs(pinched / scale - 1.5) < 0.1, f"pinch zooms by as much as the fingers moved (x{pinched / scale:.2f})")
    page.get_by_title("Back to counting").click()

    # A photo, then switching between the two
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")
    page.get_by_title("Menu").click()
    page.get_by_text("📎 Attachments…").click()
    add.set_input_files([{"name": "chart.png", "mimeType": "image/png", "buffer": png}])
    page.locator(".file-item", has_text="chart.png").click()
    page.locator(".viewer-image").wait_for()
    check(not page.get_by_title("Find").is_visible(), "a photo opens, without the search button")
    page.locator(".viewer-name").select_option(label="Crow Pattern.pdf")
    page.locator(".textLayer span").first.wait_for()
    page.keyboard.press("Escape")
    page.locator(".viewer").wait_for(state="detached")

    # A file that arrives from ChatGPT shows up on return to the app, unopened
    pid = page.evaluate("location.hash.slice(4)")
    tmp = store.new_temp_file()
    tmp.write_bytes(make_pdf(["never opened"]))
    store.add_attachment("1", pid, "From ChatGPT.pdf", tmp)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_function("Object.values(JSON.parse(localStorage['wooble:files']))[0].length === 3")
    check(True, "a file added elsewhere arrives with the next sync")

    # No signal
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()
    clip.click()
    page.locator(".textLayer span").first.wait_for()
    page.go_back()
    stop()
    page.reload()
    page.locator(".big-button").click()
    check(history() > tapped, "server gone, page reloaded: counting still works")
    clip.click()
    page.locator(".textLayer span").first.wait_for()
    check("/ 7" in label.inner_text(), "server gone: a file opened before still opens")
    page.locator(".viewer-name").select_option(label="From ChatGPT.pdf")
    page.get_by_text("Couldn't reach the server").wait_for()
    check(True, "server gone: a file never opened says why it can't")
    page.keyboard.press("Escape")

    check(errors == [], f"no page errors {errors}")
    strays = {u for u in seen if not u.startswith((base, "blob:", "data:"))}
    check(not strays, f"every request stays under the prefix {strays or ''}")


def remove_files(page, base):
    page.on("dialog", lambda d: d.accept())
    page.goto(base)
    sign_in(page, "sam")
    page.get_by_text("Crow").first.click()
    clip = page.get_by_title("Attachments")
    page.get_by_title("Menu").click()
    page.get_by_text("📎 Attachments…").click()
    page.get_by_title("Remove chart.png").click()
    page.wait_for_function("document.querySelectorAll('.file-item').length === 2")
    check(len(list(store.FILES_DIR.iterdir())) == 2, "second phone: sees the files, and removing one deletes it")
    page.get_by_text("Close", exact=True).click()
    page.goto(base + "#/")
    page.get_by_title("Delete").first.click()
    for _ in range(80):
        if not list(store.FILES_DIR.iterdir()):
            break
        page.wait_for_timeout(100)
    check(not list(store.FILES_DIR.iterdir()), "deleting the pattern deletes its files")


def two_people(page, base):
    """Signing in and out of one phone."""
    page.on("dialog", lambda d: d.accept())
    shot = lambda name: SHOTS and page.screenshot(path=f"{SHOTS}/{name}.png")
    taps = lambda: page.evaluate("JSON.parse(localStorage['wooble:project:otto']).cursor.history.length")
    names = lambda: page.locator(".proj-name").all_inner_texts()
    saved = lambda: page.evaluate("""async () => {
      const urls = [];
      for (const k of await caches.keys()) for (const r of await (await caches.open(k)).keys()) urls.push(r.url);
      return urls; }""")
    empty = page.get_by_text("No projects yet")
    banner = page.get_by_text("You're signed out.")

    def tap():
        before = taps()
        page.get_by_text("Otto").first.click()
        page.locator(".big-button").click()
        page.goto(base + "#/")
        return taps() == before + 1

    def sign_out():
        page.goto(base + "account")
        page.get_by_role("button", name="Sign out").click()
        page.locator("#password").wait_for()

    join(srv.accounts, "alex")
    page.goto(base)
    sign_in(page, "sam")
    page.get_by_text("Otto").first.wait_for()
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()
    page.get_by_title("Sync and account").click()
    page.get_by_text("Synced ").wait_for()
    shot("sync")
    page.goto(base + "#/")

    # The sign-in runs out
    page.context.clear_cookies()
    page.reload()
    banner.wait_for()
    shot("signed-out")
    check(tap(), "sign-in ran out: still opens, and counts")
    page.get_by_role("link", name="Sign in").click()
    sign_in(page, "sam")
    page.wait_for_function("JSON.parse(localStorage['wooble:sync']).lastSyncAt > Date.now() - 2000")
    page.wait_for_timeout(300)
    check(len(on_server("1")["Otto"]["cursor"]["history"]) == taps() and not banner.is_visible(),
          "signed in again: the stitch syncs")

    # Signing out, with a stitch that hasn't synced
    page.context.set_offline(True)
    tap()
    unsynced = taps()
    page.context.set_offline(False)
    page.goto(base + "account")
    check(not any("account" in u or "join" in u for u in saved()), "the account pages aren't saved offline")
    behind = len(on_server("1")["Otto"]["cursor"]["history"]) < unsynced
    sign_out()
    check(True, "signing out: the sign-in page, not the saved app")
    # Before a first sync has said who this is
    page.context.route("**/api/sync", lambda r: r.abort())
    sign_in(page, "alex")
    page.get_by_title("Sync and account").wait_for()
    page.wait_for_timeout(500)
    check(names() == [] and empty.is_visible(), "the next person never sees the last one's patterns, even before syncing")
    page.context.unroute("**/api/sync")
    page.reload()
    empty.wait_for()
    page.wait_for_function("JSON.parse(localStorage['wooble:sync'] || '{}').person === '2'")
    check(on_server("2") == {}, "the next person has none of the last one's patterns, here or on the server")
    page.context.set_offline(True)
    page.reload()
    empty.wait_for()
    page.context.set_offline(False)
    page.goto(base + "#/new")
    page.locator("input[type=text]").fill("Alex's fox")
    page.locator("textarea").fill(PATTERN)
    page.get_by_text("Parse & start").click()
    page.locator(".big-button").wait_for()
    page.wait_for_timeout(3000)
    sign_out()
    sign_in(page, "sam")
    page.get_by_text("Otto").first.wait_for()
    page.wait_for_timeout(1000)
    check(behind and taps() == unsynced == len(on_server("1")["Otto"]["cursor"]["history"]),
          "back again: a stitch that hadn't synced is still there, and syncs")
    check(set(on_server("2")) == {"Alex's fox"} and "Alex's fox" not in on_server("1") and len(names()) == len(on_server("1")),
          "and nothing has crossed over")

    # Someone else signs in without the first signing out
    page.context.clear_cookies()
    page.reload()
    page.get_by_role("link", name="Sign in").click()
    sign_in(page, "alex")
    page.get_by_text("Alex's fox").wait_for()
    check(len(names()) == 1 and set(on_server("2")) == {"Alex's fox"}, "someone else signing in straight after: still only their own")


with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
base = f"http://127.0.0.1:{port}/crochet/"
server = serve(port)

def stop():
    server.should_exit = True
    server.force_exit = True
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            time.sleep(0.05)
        except OSError:
            return

with sync_playwright() as p:
    browser = launch(p)
    phone = lambda: browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True).new_page()
    page = phone()
    page.set_default_timeout(8000)
    try:
        run(page, base, stop)
        server = serve(port)
        page = phone()
        page.set_default_timeout(8000)
        remove_files(page, base)
        page = phone()
        page.set_default_timeout(8000)
        two_people(page, base)
    except Error as e:
        check(False, f"stopped: {e}")
        print("  the page says:", page.locator("body").inner_text()[:300])
        if SHOTS:
            page.screenshot(path=f"{SHOTS}/stopped.png")
    browser.close()

passed = sum(1 for ok, _ in results if ok)
print(f"\n{passed}/{len(results)} passed")
sys.stdout.flush()
os._exit(0 if passed == len(results) else 1)
