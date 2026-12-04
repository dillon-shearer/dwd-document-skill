import argparse
import base64
import html
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from calibre_lib import BOOKS_CSV, Fail, kindle_title, load_csv

DOCS_URL = "https://www.amazon.com/hz/mycd/digital-console/contentlist/pdocs/dateDsc/"
PROFILE = Path(os.environ.get("KINDLE_PROFILE", str(Path.home() / "kindle_agent_profile")))
CHROME_CANDIDATES = [
    os.environ.get("CHROME", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Google" / "Chrome" / "Application" / "chrome.exe"),
]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STOP_URL = re.compile(r"/ap/(signin|mfa|cvf|challenge)|/errors/validateCaptcha|captcha", re.I)


def chrome_exe():
    for c in CHROME_CANDIDATES:
        if c and Path(c).is_file():
            return c
    raise Fail("Chrome not found; set CHROME to chrome.exe")


def signin_command(profile=PROFILE):
    return f'& "{chrome_exe()}" --user-data-dir="{profile}" "{DOCS_URL}"'


def profile_in_use(profile):
    lock = Path(profile) / "lockfile"
    if not lock.exists():
        return False
    try:
        os.close(os.open(lock, os.O_RDWR))
    except PermissionError:
        return True
    except OSError:
        return False
    return False


class WebSocket:
    def __init__(self, url, timeout=60):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            ch = self.sock.recv(1)
            if not ch:
                raise Fail("DevTools closed the connection during the handshake")
            head += ch
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise Fail("DevTools refused the websocket: " + head.split(b"\r\n", 1)[0].decode(errors="replace"))

    def _exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise Fail("DevTools connection closed")
            buf += chunk
        return buf

    def send(self, text, opcode=1):
        data = text.encode() if isinstance(text, str) else text
        head = bytes([0x80 | opcode])
        n = len(data)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        parts = []
        while True:
            b0, b1 = self._exact(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            mask = self._exact(4) if b1 & 0x80 else None
            data = self._exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            op = b0 & 0x0F
            if op == 8:
                raise Fail("DevTools closed the connection")
            if op == 9:
                self.send(data, opcode=10)
                continue
            if op == 10:
                continue
            parts.append(data)
            if b0 & 0x80:
                return b"".join(parts).decode("utf-8", errors="replace")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Browser:
    def __init__(self, profile=PROFILE):
        self.profile = Path(profile)
        if not self.profile.is_dir():
            raise SignedOut(f"no Chrome profile at {self.profile}")
        if profile_in_use(self.profile):
            raise Fail(f"Chrome is already running with {self.profile}; close that window and run again")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        args = [chrome_exe(), "--headless=new", f"--user-data-dir={self.profile}", f"--remote-debugging-port={port}",
                "--no-first-run", "--no-default-browser-check", "--disable-extensions", "about:blank"]
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        info = None
        for _ in range(150):
            if self.proc.poll() is not None:
                raise Fail(f"headless Chrome exited at start (code {self.proc.returncode})")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
                    info = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.2)
        if not info:
            self.quit()
            raise Fail("headless Chrome did not open its DevTools port")
        self.ws = WebSocket(info["webSocketDebuggerUrl"])
        self.next_id = 0
        target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]

    def call(self, method, params=None, session=None):
        self.next_id += 1
        msg = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        while True:
            reply = json.loads(self.ws.recv())
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise Fail(f"{method}: {reply['error'].get('message')}")
                return reply.get("result", {})

    def page(self, method, params=None):
        return self.call(method, params, self.session)

    def js(self, expr, timeout=60):
        r = self.page("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True,
                                           "timeout": timeout * 1000})
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise Fail("page script failed: " + (d.get("exception", {}).get("description") or d.get("text", "")).splitlines()[0])
        return r.get("result", {}).get("value")

    def goto(self, url, timeout=60):
        self.page("Page.navigate", {"url": url})
        end = time.time() + timeout
        state = None
        while time.time() < end:
            time.sleep(0.5)
            try:
                state = self.js("[location.href, document.readyState]")
            except Fail:
                continue
            if state and state[1] == "complete" and state[0] != "about:blank":
                return state[0]
        raise Fail(f"page did not finish loading: {state[0] if state else url}")

    def quit(self):
        try:
            if getattr(self, "ws", None):
                self.ws.send(json.dumps({"id": 0, "method": "Browser.close"}))
                self.proc.wait(timeout=15)
        except (OSError, Fail, subprocess.TimeoutExpired):
            pass
        if self.proc.poll() is None:
            self.proc.kill()
        if getattr(self, "ws", None):
            self.ws.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.quit()


MYCD_JS = """(async (v2, payload) => {
  if (!window.csrfToken) return {error: "NO_PAGE_TOKEN"};
  const body = new URLSearchParams(v2
    ? {activity: payload.activity, activityInput: JSON.stringify(payload.input), clientId: "MYCD_WebService", csrfToken: window.csrfToken}
    : {data: JSON.stringify({param: payload}), csrfToken: window.csrfToken, clientId: "MYCD_WebService"});
  const res = await fetch(v2 ? "/hz/mycd/digital-console/ajax" : "/hz/mycd/ajax", {method: "POST", body, credentials: "include"});
  const text = await res.text();
  try { return {status: res.status, data: JSON.parse(text)}; } catch (e) { return {status: res.status, error: "NOT_JSON"}; }
})(%s, %s)"""
BATCH = 25
CONFIRM_WAIT = 90
DASHES = {ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2212"}
DASHES.update({ord(c): "'" for c in "\u2018\u2019\u201b"})
DASHES.update({ord(c): '"' for c in "\u201c\u201d"})
ARTICLE = re.compile(r"^(a|an|the)\s+(.+)$", re.I)


class SignedOut(Fail):
    pass


def norm(s):
    s = unicodedata.normalize("NFKC", html.unescape(s or "")).translate(DASHES)
    return " ".join(s.split()).casefold()


def sort_title(t):
    m = ARTICLE.match(t.strip())
    return f"{m.group(2)}, {m.group(1)}" if m else t


def doc_keys(row, rows):
    authors = " & ".join(row["authors"])
    titles = {row["title"], sort_title(row["title"]), kindle_title(row, rows)}
    titles.add(sort_title(kindle_title(row, rows)))
    names = set()
    for t in titles:
        names.add(norm(t))
        names.add(norm(f"{t} - {authors}"))
    return names, {norm(authors)} | {norm(a) for a in row["authors"][:1]}


def match_docs(docs, rows, ids=None):
    wanted = sorted(ids) if ids else sorted(rows)
    missing = [i for i in wanted if i not in rows]
    if missing:
        raise Fail("not in books.csv: " + ", ".join(map(str, missing)))
    keys = [(bid, doc_keys(rows[bid], rows)) for bid in wanted]
    picked, left = [], []
    for d in docs:
        hit = None
        if d.get("category") == "KindlePDoc":
            t, a = norm(d.get("title")), norm(d.get("author"))
            hit = next((bid for bid, (titles, authors) in keys if t in titles and a in authors), None)
        if hit is None:
            left.append(d)
        else:
            picked.append((hit, d))
    return picked, left


def open_docs(b):
    url = b.goto(DOCS_URL)
    if STOP_URL.search(url):
        kind = "a captcha" if "captcha" in url.lower() else "a sign-in or code page"
        raise SignedOut(f"Amazon showed {kind} instead of the Docs page")
    if not url.startswith("https://www.amazon.com/hz/mycd/"):
        raise SignedOut(f"Amazon sent the browser to {urllib.parse.urlsplit(url)._replace(query='').geturl()}")
    if not b.js("typeof window.csrfToken === 'string'"):
        raise SignedOut("the Docs page loaded without its session")


def mycd(b, v2, payload):
    r = b.js(MYCD_JS % (json.dumps(v2), json.dumps(payload)))
    if r.get("error") or r.get("status") != 200:
        raise SignedOut(f"Amazon did not answer with data ({r.get('error') or r.get('status')})")
    d = r["data"]
    if d.get("error") == "AUTHENTICATION_ERROR":
        raise SignedOut("Amazon says the session is not signed in")
    return d


def list_docs(b):
    docs, start = [], 0
    while True:
        inp = {"contentType": "KindlePDoc", "contentCategoryReference": "pdocs", "itemStatusList": ["Active"],
               "fetchCriteria": {"sortOrder": "DESCENDING", "sortIndex": "DATE", "startIndex": start,
                                 "batchSize": BATCH, "totalContentCount": -1}, "surfaceType": "Tablet"}
        d = mycd(b, True, {"activity": "GetContentOwnershipData", "input": inp}).get("GetContentOwnershipData")
        if not d or "items" not in d:
            raise Fail("Amazon's Docs answer had no items list")
        items = d["items"]
        for i in items:
            when = i.get("acquiredTime")
            docs.append({"asin": i["asin"], "title": html.unescape(i.get("title", "")),
                         "author": html.unescape(i.get("author", "")), "category": i.get("category"),
                         "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(when / 1000)) if when else i.get("acquiredDate", "")})
        start += len(items)
        if not items or start >= d.get("numberOfItems", 0):
            return docs


def delete_doc(b, doc):
    d = mycd(b, False, {"DeleteContent": {"asinDetails": {doc["asin"]: {"category": "KindlePDoc"}}}})
    r = d.get("DeleteContent") or {}
    return bool(r.get("success") and (r.get("resultMap") or {}).get(doc["asin"]))


def doc_line(d):
    return f"{d['title']} | {d['author']} | {d['date']}"


def signed_out_help(reason, profile):
    print(f"Not signed in: {reason}.")
    print("Stopped. Ask the operator to sign in again: paste this line into PowerShell, sign in to Amazon,")
    print('tick "Keep me signed in", check the Docs list shows, then close that Chrome window fully:')
    print("  " + signin_command(profile))
    return 1


def session(a, fn):
    try:
        with Browser(a.profile) as b:
            open_docs(b)
            return fn(b)
    except SignedOut as e:
        return signed_out_help(str(e), a.profile)


def cmd_check(a):
    def run(b):
        n = len(list_docs(b))
        print(f"signed in: the Docs page loads ({n} emailed Docs)")
        return 0
    return session(a, run)


def cmd_list(a):
    def run(b):
        docs = list_docs(b)
        for d in docs:
            print(doc_line(d))
        print(f"\n{len(docs)} emailed Docs (title | author | date added)")
        return 0
    return session(a, run)


def cmd_delete(a):
    rows = load_csv(a.csv)
    match_docs([], rows, a.ids)

    def run(b):
        docs = list_docs(b)
        picked, left = match_docs(docs, rows, a.ids)
        print("Would delete:" if not a.write else "Deleting:")
        for bid, d in picked:
            print(f"  [{bid}] {doc_line(d)}")
        if not picked:
            print("  (none)")
        print("Left alone:")
        for d in left:
            print(f"  {doc_line(d)}")
        if not left:
            print("  (none)")
        if not a.write:
            print(f"\nDry run: {len(picked)} would be deleted, nothing deleted. Add --write to delete.")
            return 0
        if not picked:
            print("\nNothing matched, nothing deleted.")
            return 0
        failed = [d for _, d in picked if not delete_doc(b, d)]
        end = time.time() + CONFIRM_WAIT
        while True:
            present = {d["asin"] for d in list_docs(b)}
            still = [d for _, d in picked if d["asin"] in present]
            if not still or time.time() > end:
                break
            time.sleep(5)
        for d in still:
            print(f"STILL THERE: {doc_line(d)}")
        print(f"\n{len(picked) - len(still)} deleted and gone from the list, {len(still)} still there"
              + (f", {len(failed)} refused by Amazon" if failed else "") + ".")
        return 1 if still or failed else 0
    return session(a, run)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="List and delete emailed Kindle Docs at Amazon with headless Chrome.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, helptext in [
        ("check", cmd_check, "check the saved Amazon session can open the Docs page"),
        ("list", cmd_list, "read only: print every emailed Doc"),
        ("delete", cmd_delete, "delete Docs that match books.csv rows (dry run unless --write)"),
    ]:
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--profile", default=str(PROFILE), help="Chrome profile signed in to Amazon (default: %(default)s)")
        if name == "delete":
            sp.add_argument("ids", nargs="*", type=int, help="only these books.csv ids (default: every row)")
            sp.add_argument("--csv", default=str(BOOKS_CSV), help="approved book table (default: books.csv beside this script)")
            sp.add_argument("--write", action="store_true", help="delete the picked Docs")
        sp.set_defaults(fn=fn)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
