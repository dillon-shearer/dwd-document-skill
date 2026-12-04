import contextlib
import io
import socket
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import kindle_cloud as kc

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))


def row(title, authors, series="", idx=None):
    return {"title": title, "authors": authors, "series": series, "series_index": idx}


def doc(asin, title, author, category="KindlePDoc"):
    return {"asin": asin, "title": title, "author": author, "category": category, "date": "2026-01-01 10:00"}


def main():
    def no_network(*a, **k):
        raise AssertionError("the matching test must not touch the network")
    socket.socket.connect = no_network
    socket.create_connection = no_network

    rows = {
        1: row("Tiny Test", ["Ann Author"], "Test Saga", 1.0),
        2: row("The Big Test", ["Ann Author"]),
        3: row("Two Hands", ["Ann Author", "Bob Writer"]),
        4: row("Run", ["Cal Crafter"]),
    }
    docs = [
        doc("A1", "Tiny Test - Ann Author", "Ann Author"),
        doc("A2", "Test Saga 1 - Tiny Test", "Ann Author"),
        doc("A3", "Big Test, The - Ann Author", "Ann Author"),
        doc("A4", "Two Hands - Ann Author &amp; Bob Writer", "Ann Author"),
        doc("A5", "The Big Test", "Ann Author"),
        doc("B1", "Tiny Test - Other Person", "Other Person"),
        doc("B2", "Tiny Test", "Other Person"),
        doc("B3", "Unknown Book - Ann Author", "Ann Author"),
        doc("B4", "Tiny - Ann Author", "Ann Author"),
        doc("B5", "Tiny Test 2 - Ann Author", "Ann Author"),
        doc("B6", "Tiny Test", "Ann Author", category="KindleEBook"),
        doc("B7", "Reset - Cal Crafter", "Cal Crafter"),
        doc("B8", "Run Fast - Cal Crafter", "Cal Crafter"),
        doc("B9", "Two Hands", "Bob Writer Jr"),
    ]
    picked, left = kc.match_docs(docs, rows)
    got = {d["asin"]: bid for bid, d in picked}
    check("plain, Kindle, title-sort and 'title - authors' forms are picked for their row",
          got == {"A1": 1, "A2": 1, "A3": 2, "A4": 3, "A5": 2}, got)
    check("a Doc whose title or author is not in books.csv is never picked",
          {d["asin"] for d in left} == {"B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9"}, [d["asin"] for d in left])
    check("purchased books (not KindlePDoc) are never picked", "B6" not in got)

    picked, left = kc.match_docs(docs, rows, [2])
    check("with ids, only those rows' Docs are picked",
          sorted(d["asin"] for _, d in picked) == ["A3", "A5"] and len(left) == len(docs) - 2,
          [d["asin"] for _, d in picked])

    try:
        kc.match_docs(docs, rows, [99])
        check("an id not in books.csv is refused", False, "no error")
    except kc.Fail:
        check("an id not in books.csv is refused", True)

    check("an empty list picks nothing", kc.match_docs([], rows) == ([], []))
    check("curly quotes, dashes and spacing normalise", kc.norm("Don\u2019t  Stop \u2013 Now") == kc.norm("don't stop - now"))

    tmpdir = tempfile.TemporaryDirectory()
    tmp = Path(tmpdir.name) / "books.csv"
    store = {"docs": list(docs), "deleted": [], "lag": 2}

    class FakeBrowser:
        def __init__(self, profile):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    def fake_list(b):
        if store["lag"]:
            store["lag"] -= 1
            return list(store["docs"])
        return [d for d in store["docs"] if d["asin"] not in store["deleted"]]

    def fake_delete(b, d):
        store["deleted"].append(d["asin"])
        return d["asin"] != "A5"

    real = (kc.Browser, kc.open_docs, kc.list_docs, kc.delete_doc, kc.time.sleep)
    kc.Browser, kc.open_docs, kc.list_docs, kc.delete_doc = FakeBrowser, lambda b: None, fake_list, fake_delete
    kc.time.sleep = lambda s: None
    try:
        tmp.write_text("id,title,authors,series,series_index\n1,Tiny Test,Ann Author,Test Saga,1\n2,The Big Test,Ann Author,,\n"
                       "3,Two Hands,Ann Author & Bob Writer,,\n4,Run,Cal Crafter,,\n", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = kc.main(["delete", "1", "--csv", str(tmp), "--write"])
        check("delete --write removes only the picked Docs and waits for the list to catch up",
              rc == 0 and sorted(store["deleted"]) == ["A1", "A2"] and "2 deleted and gone" in out.getvalue(),
              f"rc={rc} {store['deleted']} {out.getvalue()}")
        store.update(deleted=[], lag=0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = kc.main(["delete", "2", "--csv", str(tmp)])
        check("delete without --write deletes nothing", rc == 0 and store["deleted"] == [] and "Dry run" in out.getvalue(),
              out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = kc.main(["delete", "2", "--csv", str(tmp), "--write"])
        check("a Doc Amazon refuses to delete fails the run", rc == 1 and "1 refused by Amazon" in out.getvalue(), out.getvalue())
    finally:
        kc.Browser, kc.open_docs, kc.list_docs, kc.delete_doc, kc.time.sleep = real
        tmpdir.cleanup()
    pages = [{"asin": f"P{i}", "title": "A &amp; B", "author": "C", "category": "KindlePDoc"} for i in range(60)]
    starts = []

    def fake_mycd(b, v2, payload):
        start = payload["input"]["fetchCriteria"]["startIndex"]
        starts.append(start)
        return {"GetContentOwnershipData": {"items": pages[start:start + kc.BATCH], "numberOfItems": len(pages),
                                            "hasMoreItems": False}}

    real = kc.mycd
    kc.mycd = fake_mycd
    try:
        listed = kc.list_docs(None)
    finally:
        kc.mycd = real
    check("list pages through the whole list and unescapes titles",
          starts == [0, 25, 50] and [d["asin"] for d in listed] == [d["asin"] for d in pages] and listed[0]["title"] == "A & B",
          f"{starts} {len(listed)}")

    class SignInBrowser:
        def __init__(self, profile=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def goto(self, url):
            return "https://www.amazon.com/ap/signin?x=1"

    real = (kc.Browser, kc.chrome_exe)
    kc.Browser, kc.chrome_exe = SignInBrowser, lambda: "chrome.exe"
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = kc.main(["check", "--profile", "someprofile"])
    finally:
        kc.Browser, kc.chrome_exe = real
    check("a sign-in page stops with exit 1 and prints the sign-in command",
          rc == 1 and '& "chrome.exe" --user-data-dir="someprofile"' in out.getvalue() and kc.DOCS_URL in out.getvalue(),
          f"rc={rc} {out.getvalue()}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
