import contextlib
import hashlib
import io
import json
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import calibre_lib as cl

SCRIPT = HERE / "calibre_lib.py"
WORDS = ("river stone lantern harbor meadow signal copper window garden thunder "
         "pilot canvas orbit marble forest engine silver valley").split()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))


def tool(*args):
    p = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=cl.NO_WINDOW)
    return p.returncode, p.stdout + p.stderr


def db(lib, *args):
    return cl.calibredb(lib, *map(str, args))


def png(w, h):
    raw = b"".join(b"\x00" + bytes([40, 90, 160]) * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_epub(path):
    chapters = []
    for c in range(1, 4):
        text = " ".join(WORDS[(i * 7 + c) % len(WORDS)] for i in range(400))
        chapters.append(f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter {c}</title></head>'
                        f'<body><h1>Chapter {c}</h1><p>{text}.</p></body></html>')
    manifest = "".join(f'<item id="c{i}" href="c{i}.xhtml" media-type="application/xhtml+xml"/>' for i in range(1, 4))
    spine = "".join(f'<itemref idref="c{i}"/>' for i in range(1, 4))
    nav = "".join(f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>Chapter {i}</text></navLabel><content src="c{i}.xhtml"/></navPoint>' for i in range(1, 4))
    opf = ('<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Tiny</dc:title><dc:creator>Test</dc:creator>'
           '<dc:language>en</dc:language><dc:identifier id="uid">tiny-test-book</dc:identifier><meta name="cover" content="cover"/></metadata>'
           f'<manifest><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/><item id="cover" href="cover.png" media-type="image/png"/>{manifest}</manifest>'
           f'<spine toc="ncx">{spine}</spine></package>')
    ncx = ('<?xml version="1.0" encoding="utf-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           '<head><meta name="dtb:uid" content="tiny-test-book"/></head><docTitle><text>Tiny</text></docTitle>'
           f'<navMap>{nav}</navMap></ncx>')
    container = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                 '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container)
        z.writestr("content.opf", opf)
        z.writestr("toc.ncx", ncx)
        z.writestr("cover.png", png(120, 160))
        for i, html in enumerate(chapters, 1):
            z.writestr(f"c{i}.xhtml", html)


def book_hashes(lib):
    return sorted(hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in Path(lib).rglob("*") if p.suffix.lower() in (".epub", ".mobi"))


def kindle_title_checks():
    rows = {1: {"title": "Empire of Silence", "authors": ["A"], "series": "The Sun Eater", "series_index": 1.0},
            2: {"title": "The Rift 2", "authors": ["B"], "series": "The Rift", "series_index": 2.0},
            3: {"title": "Influx", "authors": ["C"], "series": "", "series_index": None}}
    check("kindle title puts series and number first",
          cl.kindle_title(rows[1], rows) == "The Sun Eater 1 - Empire of Silence"
          and cl.kindle_title(rows[2], rows) == "The Rift 2 - The Rift 2", [cl.kindle_title(r, rows) for r in rows.values()])
    check("kindle title of a standalone book is the plain title", cl.kindle_title(rows[3], rows) == "Influx")
    ten = {i: {"title": f"Part {i}", "authors": ["D"], "series": "Long Saga", "series_index": float(i)} for i in range(1, 11)}
    got = [cl.kindle_title(ten[i], ten) for i in range(1, 11)]
    check("kindle title pads a series of 10 books to 01..10",
          got[0] == "Long Saga 01 - Part 1" and got[9] == "Long Saga 10 - Part 10" and got == sorted(got), got)
    check("kindle file name replaces characters Windows does not allow",
          cl.safe_filename('A: B/C?') == "A_ B_C_", cl.safe_filename('A: B/C?'))


def load_path_checks():
    row = {"title": "What? Now", "authors": ["A"], "series": "Saga: One", "series_index": 1.0}
    alone = {"title": "Who: Me", "authors": ["A"], "series": "", "series_index": None}
    rows = {1: row, 2: alone}
    check("load path cleans the series folder and file names",
          cl.load_path(row, rows) == Path("Saga_ One") / "1 - What_ Now.epub"
          and cl.load_path(alone, rows) == Path("Who_ Me.epub"), [cl.load_path(r, rows) for r in rows.values()])


def load_skip_checks():
    rows = {i: {"title": "Twin", "authors": ["A"], "series": "", "series_index": None} for i in (1, 2, 3)}
    books = {i: {"title": "Twin", "formats": ["x.epub"]} for i in (1, 2)}
    books[3] = {"title": "Twin", "formats": ["x.mobi"]}
    real = cl.list_books, cl.plan
    cl.list_books, cl.plan = lambda lib: books, lambda b, r: ({}, None, None)
    try:
        todo, skipped = cl.load_candidates("lib", rows, [], Path("dest"), False)
    finally:
        cl.list_books, cl.plan = real
    check("load writes only the first of two books with the same path and skips one with no EPUB",
          [t[0] for t in todo] == [1] and len(skipped) == 2 and "same path as [1]" in skipped[0]
          and "no EPUB" in skipped[1], f"{todo} {skipped}")
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "a.epub"
        target.write_bytes(b"old")
        try:
            cl.place_copy(Path(tmp) / "missing", target)
            failed = False
        except OSError:
            failed = True
        check("a failed load copy keeps the old file and leaves no part file",
              failed and target.read_bytes() == b"old" and files_under(tmp) == ["a.epub"], files_under(tmp))


def files_under(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))


def load_checks(tmp, lib, csv_path, common):
    dest = tmp / "reader"
    dest.mkdir()
    before = cl.count_files(lib)

    rc, out = tool("load", lib, dest, *common)
    check("load dry run prints the paths and leaves the folder empty",
          rc == 0 and str(dest / "Test Saga" / "1 - Tiny Test.epub") in out and str(dest / "Sample Standalone.epub") in out
          and "Dry run" in out and files_under(dest) == [], out)

    rc, out = tool("load", lib, dest, *common, "--write")
    check("load --write lays out one folder per series and standalone books on top",
          rc == 0 and files_under(dest) == ["Sample Standalone.epub", "Test Saga", "Test Saga/1 - Tiny Test.epub",
                                            "Test Saga/2 - Mobi Only.epub"], f"{out} {files_under(dest)}")
    check("load lists a book not in books.csv as skipped", "skip [4] Stray Book: not in books.csv" in out, out)
    check("load --write leaves the library file count and size unchanged", cl.count_files(lib) == before,
          f"{before} {cl.count_files(lib)}")
    copy = dest / "Test Saga" / "1 - Tiny Test.epub"
    _, meta = cl.run([cl.exe("ebook-meta.exe"), str(copy)])
    titles = [l.split(":", 1)[1].strip() for l in meta.splitlines() if l.startswith("Title")]
    check("load sets the title and title sort of the copy to its file name", titles == ["1 - Tiny Test"] * 2, meta)

    copy.write_bytes(b"old")
    rc, out = tool("load", lib, dest, *common, "--write")
    check("second load --write lists the file as already there and does not rewrite it",
          rc == 0 and f"already there: {copy}" in out and copy.read_bytes() == b"old", out)
    rc, out = tool("load", lib, dest, *common, "--write", "--replace", "1")
    check("load --replace rewrites the file", rc == 0 and "1 written, 0 failed" in out and zipfile.is_zipfile(copy), out)

    padded = tmp / "books-padded.csv"
    padded.write_text(csv_path.read_text(encoding="ascii") + "99,Tenth,Ann Writer,Test Saga,10\n", encoding="ascii")
    dest2 = tmp / "reader2"
    dest2.mkdir()
    rc, out = tool("load", lib, dest2, "--csv", padded, "--write")
    check("load pads the number when the series reaches 10 in books.csv",
          rc == 0 and "[99] not in the library" in out and files_under(dest2 / "Test Saga") ==
          ["01 - Tiny Test.epub", "02 - Mobi Only.epub"], f"{out} {files_under(dest2)}")

    messy = tmp / "books-messy.csv"
    messy.write_text(csv_path.read_text(encoding="ascii") + "4,Stray Book,Some One,,\n", encoding="ascii")
    dest3 = tmp / "reader3"
    dest3.mkdir()
    rc, out = tool("load", lib, dest3, "--csv", messy, "--write", "4")
    check("load skips a book that is not clean", rc == 0 and "run apply first" in out and files_under(dest3) == [], out)

    gone = tmp / "no-such-folder"
    rc, out = tool("load", lib, gone, *common, "--write")
    check("load to a missing folder exits 1 and names it", rc == 1 and str(gone) in out and not gone.exists(), out)
    rc, out = tool("load", lib, lib, *common, "--write")
    check("load into the library exits 1", rc == 1 and "inside the library" in out and cl.count_files(lib) == before, out)


def main():
    kindle_title_checks()
    load_path_checks()
    load_skip_checks()
    if not (cl.CALIBRE_DIR / "calibredb.exe").exists():
        print(f"SKIP calibre-library: Calibre not installed at {cl.CALIBRE_DIR}")
        return 0
    with tempfile.TemporaryDirectory(prefix="calibre-lib-test-") as tmp:
        tmp = Path(tmp)
        epub, mobi, lib = tmp / "tiny.epub", tmp / "tiny.mobi", tmp / "lib"
        make_epub(epub)
        cl.run([cl.exe("ebook-convert.exe"), str(epub), str(mobi)])
        lib.mkdir()
        db(lib, "add", epub, "-t", "Tiny Test (Test Saga Book 1)", "-a", "Ann Writer & Bob Narrator", "-T", "tag1,tag2")
        db(lib, "add", "-d", epub, "-t", "SAMPLE STANDALONE: A Novel", "-a", "Writer, Ann")
        db(lib, "add", "-d", mobi, "-t", "Mobi Only", "-a", "Ann Writer", "-s", "Test Saga", "-S", "2")
        db(lib, "add", "-d", epub, "-t", "Stray Book", "-a", "Some One", "-T", "keep")
        db(lib, "set_metadata", "1", "--field", "publisher:Acme")
        csv_path = tmp / "books.csv"
        csv_path.write_text("id,title,authors,series,series_index\n"
                            "1,Tiny Test,Ann Writer,Test Saga,1\n"
                            "2,Sample Standalone,Ann Writer,,\n"
                            "3,Mobi Only,Ann Writer,Test Saga,2\n", encoding="ascii")
        mail = tmp / "smtp.py.json"
        mail.write_text(json.dumps({"accounts": {"reader@" + cl.KINDLE_DOMAIN: ["EPUB", True, True]},
                                    "relay_host": "smtp.invalid", "relay_port": 587, "encryption": "TLS",
                                    "relay_username": "sender@example.invalid", "from_": "sender@example.invalid"}))
        common = ["--csv", csv_path, "--backup-root", tmp / "backups"]

        rc, out = tool("audit", lib, *common)
        check("audit lists messy books and exits non-zero",
              rc == 1 and all(f"[{i}]" in out for i in (1, 2, 4)) and "not in books.csv" in out, out)
        check("audit flags bad author and tags", "Bob Narrator" in out and "tag1" in out and "publisher" in out, out)

        dbfile = lib / "metadata.db"
        before = (dbfile.stat().st_size, dbfile.stat().st_mtime_ns)
        rc, out = tool("apply", lib, *common)
        after = (dbfile.stat().st_size, dbfile.stat().st_mtime_ns)
        check("apply dry run prints before/after and changes nothing",
              rc == 0 and "before" in out and "after" in out and "Dry run" in out and before == after, out)

        rc, out = tool("send", lib, *common, "--mail-config", mail)
        check("send dry run skips books not yet clean", rc == 0 and "run apply first" in out and "Dry run" in out, out)

        if cl.gui_running():
            print("SKIP write steps: Calibre is running on this machine")
            return 0 if all(results) else 1

        hashes = book_hashes(lib)
        rc, out = tool("apply", lib, *common, "--write")
        check("apply --write succeeds with clean check_library", rc == 0 and "check_library: clean" in out
              and "Book count unchanged: 4" in out and "Backup OK" in out, out)
        books = cl.list_books(lib)
        check("apply set title, authors, series", books[1]["title"] == "Tiny Test" and books[1]["authors"] == ["Ann Writer"]
              and books[1]["series"] == "Test Saga" and books[2]["title"] == "Sample Standalone", books)
        check("apply fixed author sort and title sort", books[2]["author_sort"] == "Writer, Ann"
              and books[1]["author_sort"] == "Writer, Ann" and books[2]["sort"] == "Sample Standalone", books)
        check("apply cleared publisher and tags", not books[1]["publisher"] and not books[1]["tags"], books[1])
        check("apply left the book not in books.csv alone",
              books[4]["title"] == "Stray Book" and books[4]["tags"] == ["keep"], books[4])
        check("apply left book files byte for byte", book_hashes(lib) == hashes)
        backups = list((tmp / "backups").iterdir())
        check("apply made a backup first", len(backups) == 1 and (backups[0] / "metadata.db").exists(), backups)

        rc, out = tool("audit", lib, *common)
        check("audit after apply lists only the book not in books.csv",
              rc == 1 and "[4]" in out and not any(f"[{i}]" in out for i in (1, 2, 3)), out)

        time.sleep(1.1)
        rc, out = tool("backup", lib, *common)
        check("backup copies the library with matching file count",
              rc == 0 and "Backup OK" in out and len(list((tmp / "backups").iterdir())) == 2, out)

        rc, out = tool("convert", lib, *common)
        check("convert dry run lists the MOBI-only book", rc == 0 and "[3] Mobi Only: MOBI -> EPUB" in out, out)
        time.sleep(1.1)
        rc, out = tool("convert", lib, *common, "--write")
        fmts = sorted(Path(f).suffix.lower() for f in cl.list_books(lib)[3]["formats"])
        check("convert --write adds a checked EPUB and keeps the MOBI",
              rc == 0 and "EPUB added" in out and fmts == [".epub", ".mobi"], out)
        check("convert --write made a backup first",
              "Backup OK" in out and len(list((tmp / "backups").iterdir())) == 3, out)

        rc, out = tool("send", lib, *common, "--mail-config", mail)
        check("send dry run lists clean books and skips the stray one",
              rc == 0 and all(f"[{i}]" in out for i in (1, 2, 3)) and "[4]" in out and "not in books.csv" in out
              and "Dry run" in out, out)
        check("send dry run hides the address", "reader@" not in out and "r***@" in out, out)
        rc, out = tool("send", lib, *common, "--mail-config", mail, "2")
        check("send dry run limited to given ids", rc == 0 and "[2]" in out and "[1]" not in out, out)
        check("send dry run created no column", cl.SENT_LABEL not in cl.custom_columns(lib))

        dead = tmp / "smtp-dead.py.json"
        dead.write_text(json.dumps({"accounts": {"reader@" + cl.KINDLE_DOMAIN: ["EPUB", True, True]},
                                    "relay_host": "127.0.0.1", "relay_port": 1, "encryption": "NONE",
                                    "relay_username": "nobody", "from_": "sender@example.invalid",
                                    "relay_password": "not-real".encode().hex()}))
        time.sleep(1.1)
        rc, out = tool("send", lib, *common, "--mail-config", dead, "--write", "2")
        books = cl.list_books(lib, ["*" + cl.SENT_LABEL])
        check("send --write backs up, fails on a dead relay, stamps nothing and checks the library",
              rc == 1 and "Backup OK" in out and len(list((tmp / "backups").iterdir())) == 4
              and "not stamped" in out and "check_library: clean" in out and "Book count unchanged: 4" in out
              and books[2]["extra"].get(cl.SENT_LABEL) in (None, "", "None"), out)
        check("send --write never prints the password", "not-real" not in out and "not-real".encode().hex() not in out, out)

        fake = "FAKE-SECRET-123"
        sleeper = [sys.executable, "-c", "import time;time.sleep(30)", "-p", fake]
        code, out = cl.run(sleeper, check=False, secret=fake, timeout=1)
        check("run timeout returns a result without the args", code == cl.TIMEOUT_CODE and fake not in out, out)
        try:
            cl.run(sleeper, secret=fake, timeout=1)
            msg = "no error"
        except cl.Fail as e:
            msg = str(e) + repr(e.__cause__) + repr(e.__context__)
        check("run timeout with check raises Fail without the args", "timed out" in msg and fake not in msg
              and "TimeoutExpired" not in msg, msg)

        hang = socket.socket()
        hang.bind(("127.0.0.1", 0))
        hang.listen(5)
        held = []

        def hold():
            with contextlib.suppress(OSError):
                for _ in range(5):
                    held.append(hang.accept())

        threading.Thread(target=hold, daemon=True).start()
        stall = tmp / "smtp-stall.py.json"
        stall.write_text(json.dumps({"accounts": {"reader@" + cl.KINDLE_DOMAIN: ["EPUB", True, True]},
                                     "relay_host": "127.0.0.1", "relay_port": hang.getsockname()[1],
                                     "encryption": "NONE", "relay_username": "nobody",
                                     "from_": "sender@example.invalid", "relay_password": fake.encode().hex()}))
        time.sleep(1.1)
        old_timeout, cl.SEND_TIMEOUT = cl.SEND_TIMEOUT, 3
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = cl.main(["send", str(lib), *map(str, common), "--mail-config", str(stall), "--write", "2"])
        except BaseException as e:
            rc = repr(e)
        finally:
            cl.SEND_TIMEOUT = old_timeout
            hang.close()
        out = buf.getvalue()
        books = cl.list_books(lib, ["*" + cl.SENT_LABEL])
        check("send --write on a stalled relay times out, stamps nothing and checks the library",
              rc == 1 and "timed out" in out and "not stamped" in out and "check_library: clean" in out
              and "Book count unchanged: 4" in out and books[2]["extra"].get(cl.SENT_LABEL) in (None, "", "None"),
              f"rc={rc} {out}")
        check("send --write timeout never prints the password",
              fake not in out and fake.encode().hex() not in out and isinstance(rc, int), out)

        marked = tmp / "marked.epub"
        make_epub(marked)
        with zipfile.ZipFile(marked, "a") as z:
            z.writestr("site.com", "site.com" + chr(10))
        with zipfile.ZipFile(marked) as z:
            before = {i.filename: z.read(i) for i in z.infolist()}
        dropped = cl.strip_mail_blocked(marked)
        with zipfile.ZipFile(marked) as z:
            after = {i.filename: z.read(i) for i in z.infolist()}
            first = z.infolist()[0]
        check("strip_mail_blocked drops a stray .com file and keeps the rest byte for byte",
              dropped == ["site.com"] and after == {k: v for k, v in before.items() if k != "site.com"}
              and first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED, f"{dropped} {list(after)}")
        check("strip_mail_blocked leaves a clean EPUB alone", cl.strip_mail_blocked(epub) == [])
        used = tmp / "used.epub"
        make_epub(used)
        with zipfile.ZipFile(used) as z:
            parts = {i.filename: z.read(i) for i in z.infolist()}
        parts["content.opf"] = parts["content.opf"].replace(
            b"</manifest>", b'<item id="x" href="run.exe" media-type="application/octet-stream"/></manifest>')
        parts["run.exe"] = b"x"
        with zipfile.ZipFile(used, "w") as z:
            for k, v in parts.items():
                z.writestr(k, v)
        try:
            cl.strip_mail_blocked(used)
            msg = "no error"
        except cl.Fail as e:
            msg = str(e)
        check("strip_mail_blocked refuses a blocked file the book uses", "run.exe" in msg, msg)

        rows = cl.load_csv(csv_path)
        out_dir = tmp / "export1"
        out_dir.mkdir()
        db(lib, "export", 1, "--to-dir", out_dir, "--single-dir", "--formats", "epub",
           "--dont-write-opf", "--dont-save-cover", "--dont-save-extra-files")
        copy = cl.prepare_copy(next(out_dir.glob("*.epub")), cl.kindle_title(rows[1], rows))
        _, meta = cl.run([cl.exe("ebook-meta.exe"), str(copy)])
        meta_title = next((l.split(":", 1)[1].strip() for l in meta.splitlines() if l.startswith("Title ")), "")
        books = cl.list_books(lib)
        check("prepared copy has the Kindle title and file name, library title unchanged",
              meta_title == "Test Saga 1 - Tiny Test" and copy.name == "Test Saga 1 - Tiny Test.epub"
              and books[1]["title"] == "Tiny Test" and books[1]["sort"] == "Tiny Test", f"{meta_title} {copy.name} {books[1]}")

        db(lib, "set_custom", cl.SENT_LABEL, 2, "2026-12-03T10:00:00")
        rc, out = tool("send", lib, *common, "--mail-config", mail)
        check("send dry run skips a stamped book", rc == 0 and "[2] Sample Standalone: already sent" in out
              and "Kindle title: Test Saga 1 - Tiny Test" in out, out)
        rc, out = tool("send", lib, *common, "--mail-config", mail, "--resend")
        check("send --resend dry run lists the stamped book", rc == 0 and "already sent" not in out
              and "Kindle title: Sample Standalone" in out and "Dry run" in out, out)
        rc, out = tool("send", lib, *common, "--mail-config", mail, "--resend", "2")
        check("send --resend with ids lists only that book", rc == 0 and "[2]" in out and "[1]" not in out
              and "1 book(s) to send" in out, out)
        mailed = []
        real_run = cl.run

        def fake_mail(args, *a, **k):
            if not str(args[0]).endswith("calibre-smtp.exe"):
                return real_run(args, *a, **k)
            attached = Path(args[args.index("-a") + 1])
            _, info = real_run([cl.exe("ebook-meta.exe"), str(attached)])
            mailed.append((attached.name, next((l.split(":", 1)[1].strip() for l in info.splitlines() if l.startswith("Title ")), "")))
            return 0, ""

        time.sleep(1.1)
        cl.run = fake_mail
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                rc = cl.main(["send", str(lib), *map(str, common), "--mail-config", str(stall), "--write", "--resend", "2"])
        finally:
            cl.run = real_run
        stamp = cl.list_books(lib, ["*" + cl.SENT_LABEL])[2]["extra"].get(cl.SENT_LABEL)
        check("send --write --resend attaches the Kindle-titled copy and re-stamps the book",
              rc == 0 and mailed == [("Sample Standalone.epub", "Sample Standalone")]
              and not str(stamp).startswith("2026-12-03T10:00") and "1 sent, 0 failed" in buf.getvalue(),
              f"rc={rc} {mailed} {stamp} {buf.getvalue()}")
        mailed.clear()
        time.sleep(1.1)
        cl.run = fake_mail
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = cl.main(["send", str(lib), *map(str, common), "--mail-config", str(stall), "--write", "--resend", "1"])
        finally:
            cl.run = real_run
        check("send --write attaches the series-first title and file name",
              rc == 0 and mailed == [("Test Saga 1 - Tiny Test.epub", "Test Saga 1 - Tiny Test")], f"rc={rc} {mailed}")
        load_checks(tmp, lib, csv_path, common)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
