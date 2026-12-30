import argparse
import csv
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

CALIBRE_DIR = Path(os.environ.get("CALIBRE_DIR", r"C:\Program Files\Calibre2"))
HERE = Path(__file__).resolve().parent
BOOKS_CSV = HERE / "books.csv"
BACKUP_ROOT = Path.home() / "calibre_backups"
MAIL_CONFIG = Path(os.environ.get("APPDATA", str(Path.home()))) / "calibre" / "smtp.py.json"
KINDLE_DOMAIN = "kindle.com"
SENT_LABEL = "kindle_sent"
SENT_NAME = "Sent to Kindle"
MAX_SEND_BYTES = 25 * 1024 * 1024
MAIL_BLOCKED_EXTS = {".ade", ".adp", ".apk", ".appx", ".bat", ".cab", ".chm", ".cmd", ".com", ".cpl", ".dll", ".dmg",
                     ".exe", ".hta", ".img", ".ins", ".iso", ".isp", ".jar", ".jnlp", ".jse", ".lib", ".lnk", ".mde",
                     ".msc", ".msi", ".msix", ".msp", ".mst", ".nsh", ".pif", ".ps1", ".scr", ".sct", ".shb", ".sys",
                     ".vb", ".vbe", ".vbs", ".vhd", ".vxd", ".wsc", ".wsf", ".wsh", ".xll"}
MIN_WORD_RATIO = 0.95
GUI_PROCESSES = ("calibre.exe", "calibre-server.exe")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BAD_TITLE = [
    (re.compile(r"[\(\)\[\]]"), "title has brackets"),
    (re.compile(r"\bbook\s+\d+\b", re.I), "title has a book number"),
    (re.compile(r"\ba\s+novel\b", re.I), "title has 'A Novel'"),
    (re.compile(r"\bthriller\b", re.I), "title has a genre subtitle"),
    (re.compile(r"\bearc\b", re.I), "title has 'eARC'"),
    (re.compile(r"\btrilogy\b|\bcycle\b|\bseries\b", re.I), "title may hold series text"),
    (re.compile(r":"), "title has a subtitle"),
]


TIMEOUT_CODE = 124
SEND_TIMEOUT = 900


class Fail(Exception):
    pass


def exe(name):
    path = CALIBRE_DIR / name
    if not path.exists():
        raise Fail(f"Calibre tool not found: {path}")
    return str(path)


def run(args, check=True, secret=None, timeout=900, stdin=None):
    what = Path(args[0]).name + ("" if secret or len(args) < 2 else " " + args[1])
    proc = None
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              creationflags=NO_WINDOW, timeout=timeout, input=stdin)
    except subprocess.TimeoutExpired:
        pass
    if proc is None:
        if check:
            raise Fail(f"{what} timed out after {timeout}s")
        return TIMEOUT_CODE, f"{what} timed out after {timeout}s"
    out = proc.stdout + proc.stderr
    if secret:
        out = out.replace(secret, "***")
    if check and proc.returncode != 0:
        tail = "\n".join(out.strip().splitlines()[-8:])
        raise Fail(f"{what} failed (exit {proc.returncode}):\n{tail}")
    return proc.returncode, out


def calibredb(lib, *args, check=True):
    return run([exe("calibredb.exe"), *args, "--library-path", str(lib)], check=check)[1]


def gui_running():
    if os.name != "nt":
        return []
    found = []
    for name in GUI_PROCESSES:
        proc = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH", "/FO", "CSV"],
                              capture_output=True, text=True, creationflags=NO_WINDOW)
        if f'"{name}"'.lower() in proc.stdout.lower():
            found.append(name)
    return found


def refuse_if_gui():
    found = gui_running()
    if found:
        raise Fail("Calibre is running (" + ", ".join(found) + "). Close Calibre completely and run again. Nothing was changed.")


def check_library_path(lib):
    lib = Path(lib).resolve()
    if not (lib / "metadata.db").is_file():
        raise Fail(f"Not a Calibre library (no metadata.db): {lib}")
    return lib


def load_csv(path):
    rows = {}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            bid = int(r["id"])
            series = r["series"].strip()
            idx = r["series_index"].strip()
            if series and not idx:
                raise Fail(f"{path}: id {bid} has a series but no series_index")
            rows[bid] = {
                "title": r["title"].strip(),
                "authors": [a.strip() for a in r["authors"].split("&") if a.strip()],
                "series": series,
                "series_index": float(idx) if series else None,
            }
    return rows


def list_books(lib, extra_fields=()):
    fields = "title,authors,author_sort,series,series_index,publisher,tags,formats,size,template"
    if extra_fields:
        fields += "," + ",".join(extra_fields)
    out = calibredb(lib, "list", "--for-machine", "-f", fields, "--template", "{sort}")
    books = {}
    for b in json.loads(out[out.index("["):]):
        books[b["id"]] = {
            "id": b["id"],
            "title": b.get("title") or "",
            "sort": b.get("template") or "",
            "authors": [a.strip() for a in (b.get("authors") or "").split("&") if a.strip()],
            "author_sort": b.get("author_sort") or "",
            "series": b.get("series") or "",
            "series_index": float(b.get("series_index") or 1.0),
            "publisher": b.get("publisher") or "",
            "tags": b.get("tags") or [],
            "formats": b.get("formats") or [],
            "extra": {f.lstrip("*"): b.get(f) for f in extra_fields},
        }
    return books


def calibre_sorts(titles, author_lists):
    code = ("import sys, json\n"
            "from calibre.ebooks.metadata import authors_to_sort_string, title_sort\n"
            "d = json.loads(sys.stdin.read())\n"
            "print(json.dumps({'t': [title_sort(t) for t in d['t']], 'a': [authors_to_sort_string(a) for a in d['a']]}))\n")
    _, out = run([exe("calibre-debug.exe"), "-c", code], stdin=json.dumps({"t": titles, "a": author_lists}))
    data = json.loads(out.strip().splitlines()[-1])
    return dict(zip(titles, data["t"])), {" & ".join(a): s for a, s in zip(author_lists, data["a"])}


def fmt_index(v):
    return "" if v is None else (str(int(v)) if float(v).is_integer() else str(v))


def target_of(row, tsorts, asorts):
    return {
        "title": row["title"],
        "sort": tsorts[row["title"]],
        "authors": " & ".join(row["authors"]),
        "author_sort": asorts[" & ".join(row["authors"])],
        "series": row["series"],
        "series_index": fmt_index(row["series_index"]),
        "publisher": "",
        "tags": "",
    }


def current_of(b):
    return {
        "title": b["title"],
        "sort": b["sort"],
        "authors": " & ".join(b["authors"]),
        "author_sort": b["author_sort"],
        "series": b["series"],
        "series_index": fmt_index(b["series_index"]),
        "publisher": b["publisher"],
        "tags": ", ".join(b["tags"]),
    }


def plan(books, rows):
    titles = sorted({r["title"] for r in rows.values()} | {b["title"] for b in books.values()})
    alists = {" & ".join(r["authors"]): r["authors"] for r in rows.values()}
    alists.update({" & ".join(b["authors"]): b["authors"] for b in books.values()})
    keys = sorted(alists)
    tsorts, asorts = calibre_sorts(titles, [alists[k] for k in keys])
    changes = {}
    for bid, row in rows.items():
        if bid not in books:
            continue
        want = target_of(row, tsorts, asorts)
        have = current_of(books[bid])
        diff = []
        for field in want:
            if field == "series_index" and not want["series"]:
                continue
            if have[field] != want[field]:
                diff.append((field, have[field], want[field]))
        if diff:
            changes[bid] = diff
    return changes, tsorts, asorts


def rule_problems(b, tsorts, asorts, series_spellings):
    probs = []
    for rx, why in BAD_TITLE:
        if rx.search(b["title"]):
            probs.append(why)
    letters = [c for c in b["title"] if c.isalpha()]
    if len(letters) > 3 and all(c.isupper() for c in letters):
        probs.append("title is all caps")
    if b["series"] and b["series"].lower() in b["title"].lower() and b["series"].lower() != b["title"].lower():
        probs.append("title holds the series name")
    for a in b["authors"]:
        if "," in a:
            probs.append(f"author '{a}' is not 'First Last' (has a comma)")
    if b["title"] in tsorts and b["sort"] != tsorts[b["title"]]:
        probs.append(f"title sort '{b['sort']}' should be '{tsorts[b['title']]}'")
    key = " & ".join(b["authors"])
    if key in asorts and b["author_sort"] != asorts[key]:
        probs.append(f"author sort '{b['author_sort']}' should be '{asorts[key]}'")
    if b["publisher"]:
        probs.append(f"publisher is set ('{b['publisher']}')")
    if b["tags"]:
        probs.append(f"{len(b['tags'])} tag(s) set")
    if b["series"]:
        if len(series_spellings.get(b["series"].lower(), ())) > 1:
            probs.append("series spelled differently on other books: " + " / ".join(sorted(series_spellings[b["series"].lower()])))
        if not float(b["series_index"]).is_integer() or b["series_index"] < 1:
            probs.append(f"series number {b['series_index']} is not 1, 2, 3...")
    return probs


def audit_report(lib, rows):
    books = list_books(lib)
    changes, tsorts, asorts = plan(books, rows)
    spellings = {}
    for b in books.values():
        if b["series"]:
            spellings.setdefault(b["series"].lower(), set()).add(b["series"])
    report = []
    for bid in sorted(books):
        b = books[bid]
        lines = []
        if bid in rows:
            for field, have, want in changes.get(bid, []):
                lines.append(f"{field}: '{have}' should be '{want}'")
        else:
            lines.append("not in books.csv (needs an approved row)")
            lines += rule_problems(b, tsorts, asorts, spellings)
        if lines:
            report.append((bid, b["title"], lines))
    missing = sorted(set(rows) - set(books))
    return books, report, missing


def cmd_audit(a):
    lib = check_library_path(a.library)
    rows = load_csv(a.csv)
    books, report, missing = audit_report(lib, rows)
    for bid, title, lines in report:
        print(f"[{bid}] {title}")
        for l in lines:
            print(f"    {l}")
    for bid in missing:
        print(f"[{bid}] in books.csv but not in the library")
    n = len(report) + len(missing)
    print(f"\n{len(books)} books in library, {len(rows)} rows in books.csv, {n} listed.")
    return 1 if n else 0


def count_files(root):
    n = size = 0
    for dirpath, _, files in os.walk(root):
        for f in files:
            n += 1
            size += os.path.getsize(os.path.join(dirpath, f))
    return n, size


def do_backup(lib, root):
    root = Path(root).resolve()
    if root == lib or lib in root.parents:
        raise Fail(f"Backup folder {root} is inside the library")
    dest = root / datetime.now().strftime("%Y%m%d-%H%M%S")
    if dest.exists():
        raise Fail(f"Backup folder already exists: {dest}")
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(lib, dest, copy_function=shutil.copy2)
    src_n, src_size = count_files(lib)
    dst_n, dst_size = count_files(dest)
    if (src_n, src_size) != (dst_n, dst_size):
        raise Fail(f"Backup check failed: library has {src_n} files / {src_size} bytes, backup has {dst_n} / {dst_size}")
    print(f"Backup OK: {dest} ({dst_n} files, {dst_size} bytes)")
    return dest


def cmd_backup(a):
    lib = check_library_path(a.library)
    refuse_if_gui()
    do_backup(lib, a.backup_root)
    return 0


def library_clean(lib):
    out = calibredb(lib, "check_library", "--csv")
    problems = [l for l in out.splitlines() if l.strip() and not l.startswith("Vacuuming")]
    return problems


def print_table(rows, headers):
    widths = [max(len(str(r[i])) for r in rows + [headers]) for i in range(len(headers))]
    widths = [min(w, 60) for w in widths]
    def line(r):
        return "  ".join(str(c)[:60].ljust(widths[i]) for i, c in enumerate(r)).rstrip()
    print(line(headers))
    print(line(["-" * w for w in widths]))
    for r in rows:
        print(line(r))


def cmd_apply(a):
    lib = check_library_path(a.library)
    rows = load_csv(a.csv)
    books = list_books(lib)
    changes, _, _ = plan(books, rows)
    missing = sorted(set(rows) - set(books))
    table = []
    for bid in sorted(changes):
        for field, have, want in changes[bid]:
            table.append([bid, field, have or "(empty)", want or "(empty)"])
    if table:
        print_table(table, ["id", "field", "before", "after"])
    for bid in missing:
        print(f"[{bid}] in books.csv but not in the library, skipped")
    skipped = sorted(set(books) - set(rows))
    if skipped:
        print(f"Not in books.csv, left alone: {', '.join(map(str, skipped))}")
    print(f"\n{len(changes)} of {len(books)} books need changes.")
    if not a.write:
        print("Dry run. Nothing was changed. Add --write to apply.")
        return 0
    if not changes:
        print("Nothing to do.")
        return 0
    refuse_if_gui()
    before_count = len(books)
    do_backup(lib, a.backup_root)
    problems = library_clean(lib)
    if problems:
        raise Fail("check_library reports problems before any change, stopping:\n" + "\n".join(problems[:20]))
    for bid in sorted(changes):
        args = ["set_metadata", str(bid)]
        for field, _, want in changes[bid]:
            args += ["--field", f"{field}:{want}"]
        try:
            calibredb(lib, *args)
        except Fail as e:
            print(f"[{bid}] FAILED, stopping here: {e}")
            verify(lib, rows, before_count)
            return 1
        print(f"[{bid}] updated: {', '.join(f for f, _, _ in changes[bid])}")
    return verify(lib, rows, before_count)


def verify(lib, rows, before_count):
    ok = True
    problems = library_clean(lib)
    if problems:
        ok = False
        print("check_library reports problems:")
        for p in problems[:40]:
            print("    " + p)
    else:
        print("check_library: clean")
    books = list_books(lib)
    if len(books) != before_count:
        ok = False
        print(f"Book count changed: {before_count} before, {len(books)} after")
    else:
        print(f"Book count unchanged: {len(books)}")
    changes, _, _ = plan(books, rows)
    if changes:
        ok = False
        print(f"Still different from books.csv: {', '.join(map(str, sorted(changes)))}")
    return 0 if ok else 1


def mobi_encrypted(path):
    with open(path, "rb") as f:
        head = f.read(78 + 8)
        if len(head) < 86 or head[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
            return None
        off = struct.unpack(">I", head[78:82])[0]
        f.seek(off)
        rec = f.read(16)
    return struct.unpack(">H", rec[12:14])[0] != 0


def epub_toc_count(path):
    with zipfile.ZipFile(path) as z:
        cont = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(e.get("full-path") for e in cont.iter() if e.tag.endswith("rootfile"))
        opf = ET.fromstring(z.read(opf_path))
        base = opf_path.rsplit("/", 1)[0] + "/" if "/" in opf_path else ""
        items = [e for e in opf.iter() if e.tag.endswith("}item") or e.tag == "item"]
        for e in items:
            if e.get("media-type") == "application/x-dtbncx+xml":
                ncx = ET.fromstring(z.read(base + e.get("href")))
                return sum(1 for n in ncx.iter() if n.tag.endswith("navPoint"))
        for e in items:
            if "nav" in (e.get("properties") or "").split():
                nav = ET.fromstring(z.read(base + e.get("href")))
                return sum(1 for n in nav.iter() if n.tag.endswith("}a") or n.tag == "a")
    return 0


def word_count(src, tmp, name):
    txt = Path(tmp) / f"{name}.txt"
    run([exe("ebook-convert.exe"), str(src), str(txt)])
    return len(re.findall(r"\w+", txt.read_text(encoding="utf-8", errors="replace")))


def check_epub(epub, mobi, tmp):
    try:
        with zipfile.ZipFile(epub) as z:
            if z.testzip() is not None:
                return "EPUB zip has a bad file", ""
            if z.read("mimetype").strip() != b"application/epub+zip":
                return "EPUB mimetype is wrong", ""
    except (zipfile.BadZipFile, KeyError) as e:
        return f"EPUB is not a valid zip: {e}", ""
    cover = Path(tmp) / "cover-check.jpg"
    run([exe("ebook-meta.exe"), str(epub), "--get-cover", str(cover)], check=False)
    if not cover.exists() or cover.stat().st_size == 0:
        return "EPUB has no cover", ""
    toc = epub_toc_count(epub)
    if toc < 1:
        return "EPUB table of contents is empty", ""
    mw = word_count(mobi, tmp, "mobi")
    ew = word_count(epub, tmp, "epub")
    if mw == 0 or ew < MIN_WORD_RATIO * mw:
        return f"EPUB has {ew} words, MOBI has {mw} (needs {int(MIN_WORD_RATIO * 100)}%)", ""
    return "", f"toc {toc} entries, words {ew}/{mw}"


def cmd_convert(a):
    lib = check_library_path(a.library)
    rows = load_csv(a.csv)
    books = list_books(lib)
    todo, report = [], []
    for bid in sorted(books):
        b = books[bid]
        exts = {Path(f).suffix.lower(): f for f in b["formats"]}
        if ".epub" in exts:
            continue
        if bid not in rows:
            report.append(f"[{bid}] {b['title']}: no EPUB, but not in books.csv, skipped")
            continue
        if ".mobi" not in exts:
            report.append(f"[{bid}] {b['title']}: no EPUB and no MOBI, skipped")
            continue
        enc = mobi_encrypted(exts[".mobi"])
        if enc:
            report.append(f"[{bid}] {b['title']}: MOBI is DRM-protected, skipped (DRM is not removed)")
            continue
        todo.append((bid, b["title"], exts[".mobi"]))
    for bid, title, mobi in todo:
        print(f"[{bid}] {title}: MOBI -> EPUB")
    for r in report:
        print(r)
    print(f"\n{len(todo)} book(s) to convert.")
    if not a.write:
        print("Dry run. Nothing was changed. Add --write to convert.")
        return 0
    if not todo:
        return 0
    refuse_if_gui()
    before_count = len(books)
    do_backup(lib, a.backup_root)
    added, failed = [], []
    for bid, title, mobi in todo:
        with tempfile.TemporaryDirectory(prefix=f"calibre-conv-{bid}-") as tmp:
            epub = Path(tmp) / f"book{bid}.epub"
            code, out = run([exe("ebook-convert.exe"), mobi, str(epub), "--no-default-epub-cover"], check=False)
            if "DRM" in out and code != 0:
                failed.append(f"[{bid}] {title}: DRM-protected, skipped")
                continue
            if code != 0 or not epub.exists():
                failed.append(f"[{bid}] {title}: conversion failed: {out.strip().splitlines()[-1] if out.strip() else code}")
                continue
            try:
                err, info = check_epub(epub, mobi, tmp)
            except Exception as e:
                err, info = f"check crashed: {e}", ""
            if err:
                failed.append(f"[{bid}] {title}: {err}, not added")
                continue
            try:
                calibredb(lib, "add_format", "--dont-replace", str(bid), str(epub))
            except Fail as e:
                failed.append(f"[{bid}] {title}: add_format failed, stopping here: {e}")
                break
            added.append(f"[{bid}] {title}: EPUB added ({info})")
    for l in added + failed:
        print(l)
    rc = verify_count_and_clean(lib, before_count)
    return 1 if failed or rc else 0


def verify_count_and_clean(lib, before_count):
    ok = True
    problems = library_clean(lib)
    if problems:
        ok = False
        print("check_library reports problems:\n    " + "\n    ".join(problems[:40]))
    else:
        print("check_library: clean")
    n = len(list_books(lib))
    if n != before_count:
        ok = False
        print(f"Book count changed: {before_count} before, {n} after")
    else:
        print(f"Book count unchanged: {n}")
    return 0 if ok else 1


def mail_settings(path):
    path = Path(path)
    if not path.is_file():
        raise Fail(f"Calibre mail settings not found: {path}. Set up email in Calibre: Preferences > Sharing books by email.")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    to = [addr for addr, v in (cfg.get("accounts") or {}).items() if addr.lower().endswith("@" + KINDLE_DOMAIN)]
    if len(to) != 1:
        raise Fail(f"Expected exactly one @{KINDLE_DOMAIN} address in Calibre's email settings, found {len(to)}")
    s = {
        "host": cfg.get("relay_host") or "",
        "port": int(cfg.get("relay_port") or 0),
        "enc": cfg.get("encryption") or "TLS",
        "user": cfg.get("relay_username") or "",
        "from": cfg.get("from_") or "",
        "to": to[0],
        "subject": (cfg.get("subjects") or {}).get(to[0]) or "",
        "hex": cfg.get("relay_password") or "",
    }
    missing = [k for k in ("host", "port", "user", "from", "hex") if not s[k]]
    return s, missing


def mask(addr):
    name, _, dom = addr.partition("@")
    return (name[:1] + "***@" + dom) if dom else "***"


def custom_columns(lib):
    out = calibredb(lib, "custom_columns")
    return {l.rsplit(" (", 1)[0].strip() for l in out.splitlines() if l.strip().endswith(")")}


def series_number(row, rows):
    width = max(len(str(int(r["series_index"]))) for r in rows.values() if r["series"] == row["series"])
    whole, dot, frac = fmt_index(row["series_index"]).partition(".")
    return f"{whole.zfill(width)}{dot}{frac}"


def kindle_title(row, rows):
    if not row["series"]:
        return row["title"]
    return f"{row['series']} {series_number(row, rows)} - {row['title']}"


def safe_filename(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .") or "book"


def prepare_copy(epub, title):
    run([exe("ebook-meta.exe"), str(epub), "-t", title, "--title-sort", title])
    dest = epub.with_name(safe_filename(title) + ".epub")
    if dest != epub:
        os.replace(epub, dest)
    return dest


def export_epub(lib, bid, tmp):
    d = Path(tmp) / str(bid)
    d.mkdir()
    calibredb(lib, "export", str(bid), "--to-dir", str(d), "--single-dir", "--formats", "epub",
              "--dont-write-opf", "--dont-save-cover", "--dont-save-extra-files")
    return list(d.glob("*.epub"))


def skip_reason(bid, books, rows, changes):
    if bid not in books:
        return f"[{bid}] not in the library"
    if bid not in rows:
        return f"[{bid}] {books[bid]['title']}: not in books.csv"
    if bid in changes:
        return f"[{bid}] {books[bid]['title']}: details differ from books.csv, run apply first"
    return ""


def epub_of(b):
    return next((f for f in b["formats"] if f.lower().endswith(".epub")), None)


def send_candidates(lib, rows, ids, resend=False):
    cols = custom_columns(lib)
    has_col = SENT_LABEL in cols
    books = list_books(lib, ["*" + SENT_LABEL] if has_col else [])
    changes, _, _ = plan(books, rows)
    picked = sorted(ids) if ids else sorted(books)
    todo, skipped = [], []
    for bid in picked:
        reason = skip_reason(bid, books, rows, changes)
        if reason:
            skipped.append(reason)
            continue
        b = books[bid]
        sent = b["extra"].get(SENT_LABEL) if has_col else None
        if sent and sent != "None" and not resend:
            skipped.append(f"[{bid}] {b['title']}: already sent {sent}")
            continue
        epub = epub_of(b)
        if not epub:
            skipped.append(f"[{bid}] {b['title']}: no EPUB, run convert first")
            continue
        size = os.path.getsize(epub)
        if size > MAX_SEND_BYTES:
            skipped.append(f"[{bid}] {b['title']}: EPUB is {size / 1048576:.1f} MB, over the 25 MB mail limit")
            continue
        todo.append((bid, b["title"], " & ".join(b["authors"]), size, kindle_title(rows[bid], rows)))
    return todo, skipped, has_col


def strip_mail_blocked(epub):
    with zipfile.ZipFile(epub) as z:
        infos = z.infolist()
        bad = [i.filename for i in infos if Path(i.filename).suffix.lower() in MAIL_BLOCKED_EXTS]
        if not bad:
            return []
        opf = b"".join(z.read(i) for i in infos if i.filename.lower().endswith(".opf"))
        used = [n for n in bad if re.search(rb'href="[^"]*' + re.escape(Path(n).name.encode()) + rb'"', opf)]
        if used:
            raise Fail("the book uses a file mail blocks: " + ", ".join(used))
        tmp = epub.with_suffix(".strip")
        with zipfile.ZipFile(tmp, "w") as out:
            for i in infos:
                if i.filename not in bad:
                    out.writestr(i, z.read(i))
    os.replace(tmp, epub)
    return bad


def cmd_send(a):
    lib = check_library_path(a.library)
    rows = load_csv(a.csv)
    todo, skipped, has_col = send_candidates(lib, rows, a.ids, a.resend)
    try:
        s, missing = mail_settings(a.mail_config)
        print(f"Mail: {s['host']}:{s['port']} {s['enc']}, to {mask(s['to'])}" + (f", missing: {', '.join(missing)}" if missing else ""))
    except Fail as e:
        s, missing = None, ["settings"]
        print(f"Mail: {e}")
    for bid, title, authors, size, ktitle in todo:
        print(f"[{bid}] {title} - {authors} ({size / 1048576:.1f} MB) -> Kindle title: {ktitle}")
    for l in skipped:
        print("skip " + l)
    print(f"\n{len(todo)} book(s) to send.")
    if not a.write:
        print("Dry run. Nothing was sent or changed. Add --write to send.")
        return 0
    if missing:
        raise Fail("Mail settings are incomplete, nothing sent.")
    if not todo:
        return 0
    refuse_if_gui()
    before_count = len(list_books(lib))
    do_backup(lib, a.backup_root)
    if not has_col:
        calibredb(lib, "add_custom_column", SENT_LABEL, SENT_NAME, "datetime")
        if SENT_LABEL not in custom_columns(lib):
            raise Fail("Could not create the #kindle_sent column")
        print(f"Created column #{SENT_LABEL} ({SENT_NAME})")
    secret = bytes.fromhex(s["hex"]).decode("utf-8")
    sent = failed = 0
    with tempfile.TemporaryDirectory(prefix="calibre-send-") as tmp:
        for bid, title, authors, _, ktitle in todo:
            files = export_epub(lib, bid, tmp)
            if len(files) != 1:
                print(f"[{bid}] {title}: export gave {len(files)} EPUB files, not sent")
                failed += 1
                continue
            try:
                files[0] = prepare_copy(files[0], ktitle)
                dropped = strip_mail_blocked(files[0])
            except (Fail, zipfile.BadZipFile) as e:
                print(f"[{bid}] {title}: {e}, not sent")
                failed += 1
                continue
            if dropped:
                print(f"[{bid}] {title}: removed from the sent copy only: {', '.join(dropped)}")
            size = files[0].stat().st_size
            if size > MAX_SEND_BYTES:
                print(f"[{bid}] {title}: exported copy is {size / 1048576:.1f} MB, over 25 MB, not sent")
                failed += 1
                continue
            args = [exe("calibre-smtp.exe"), "-r", s["host"], "--port", str(s["port"]), "-e", s["enc"],
                    "-u", s["user"], "-p", secret, "-t", "300", "-a", str(files[0]),
                    "-s", s["subject"] or title, s["from"], s["to"], f"{title} - {authors}"]
            code, out = run(args, check=False, secret=secret, timeout=SEND_TIMEOUT)
            if code != 0:
                tail = out.strip().splitlines()[-1] if out.strip() else f"exit {code}"
                print(f"[{bid}] {title}: email failed, not stamped: {tail}")
                failed += 1
                continue
            stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
            calibredb(lib, "set_custom", SENT_LABEL, str(bid), stamp)
            print(f"[{bid}] {title}: sent, stamped {stamp}")
            sent += 1
    print(f"\n{sent} sent, {failed} failed.")
    rc = verify_count_and_clean(lib, before_count)
    return 1 if failed or rc else 0


def load_path(row, rows):
    if not row["series"]:
        return Path(safe_filename(row["title"]) + ".epub")
    name = safe_filename(f"{series_number(row, rows)} - {row['title']}")
    return Path(safe_filename(row["series"])) / (name + ".epub")


def load_candidates(lib, rows, ids, dest, replace):
    books = list_books(lib)
    changes, _, _ = plan(books, rows)
    todo, skipped, taken = [], [], {}
    for bid in sorted(set(ids) or set(rows) | set(books)):
        reason = skip_reason(bid, books, rows, changes)
        if reason:
            skipped.append(reason)
            continue
        title = books[bid]["title"]
        if not epub_of(books[bid]):
            skipped.append(f"[{bid}] {title}: no EPUB, run convert first")
            continue
        rel = load_path(rows[bid], rows)
        target = dest / rel
        first = taken.setdefault(str(rel).lower(), bid)
        if first != bid:
            skipped.append(f"[{bid}] {title}: same path as [{first}]: {target}")
            continue
        if target.exists() and not replace:
            skipped.append(f"[{bid}] {title}: already there: {target}")
            continue
        todo.append((bid, title, target))
    return todo, skipped


def place_copy(src, target):
    target.parent.mkdir(exist_ok=True)
    part = target.with_name(target.name + ".part")
    try:
        shutil.copyfile(src, part)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def cmd_load(a):
    lib = check_library_path(a.library)
    dest = Path(a.dest).resolve()
    problem = ""
    if not dest.is_dir():
        problem = f"Folder does not exist: {dest}"
    elif dest == lib or lib in dest.parents:
        problem = f"Folder {dest} is inside the library"
    if problem:
        print(f"ERROR: {problem}. Nothing was written.", file=sys.stderr)
        return 1
    rows = load_csv(a.csv)
    todo, skipped = load_candidates(lib, rows, a.ids, dest, a.replace)
    for bid, title, target in todo:
        print(f"[{bid}] {title} -> {target}")
    for l in skipped:
        print("skip " + l)
    print(f"\n{len(todo)} book(s) to write.")
    if not a.write:
        print("Dry run. Nothing was written. Add --write to write.")
        return 0
    if not todo:
        return 0
    refuse_if_gui()
    written = failed = 0
    with tempfile.TemporaryDirectory(prefix="calibre-load-") as tmp:
        for bid, title, target in todo:
            try:
                files = export_epub(lib, bid, tmp)
                if len(files) != 1:
                    raise Fail(f"export gave {len(files)} EPUB files")
                place_copy(prepare_copy(files[0], target.stem), target)
            except (Fail, OSError) as e:
                print(f"[{bid}] {title}: {e}, not written")
                failed += 1
                continue
            print(f"[{bid}] {title}: written")
            written += 1
    print(f"\n{written} written, {failed} failed.")
    return 1 if failed else 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="Audit, back up, clean, convert, send and load a Calibre library by the approved standard.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, helptext in [
        ("audit", cmd_audit, "read only: list books that break the standard"),
        ("backup", cmd_backup, "copy the library folder to the backup folder"),
        ("apply", cmd_apply, "set details from books.csv (dry run unless --write)"),
        ("convert", cmd_convert, "add an EPUB to books that only have MOBI (dry run unless --write)"),
        ("send", cmd_send, "email clean EPUB copies to the Kindle (dry run unless --write)"),
        ("load", cmd_load, "write clean EPUB copies to a folder, one folder per series (dry run unless --write)"),
    ]:
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("library", help="path to the Calibre library folder")
        sp.add_argument("--csv", default=str(BOOKS_CSV), help="approved book table (default: books.csv beside this script)")
        sp.add_argument("--backup-root", default=str(BACKUP_ROOT), help="backup parent folder (default: %(default)s)")
        if name in ("apply", "convert", "send", "load"):
            sp.add_argument("--write", action="store_true", help="make the changes")
        if name == "send":
            sp.add_argument("ids", nargs="*", type=int, help="only these book ids")
            sp.add_argument("--mail-config", default=str(MAIL_CONFIG), help="Calibre mail settings file")
            sp.add_argument("--resend", action="store_true", help="also send books already stamped in #kindle_sent")
        if name == "load":
            sp.add_argument("dest", help="existing folder to write the copies to")
            sp.add_argument("ids", nargs="*", type=int, help="only these book ids")
            sp.add_argument("--replace", action="store_true", help="overwrite files already there")
        sp.set_defaults(fn=fn)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
