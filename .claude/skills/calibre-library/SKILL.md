---
name: calibre-library
description: Clean, back up, convert and send the operator's Calibre e-book library by the approved library standard. Use for "clean my Calibre library", "audit my books", "add these new books", "convert my MOBI books", "send my new books to Kindle" or "load my books on the X4 Pro".
---

# Calibre library

## Where the library is now

Since 2026-12-30 the operator's library is the plain folder `Books` at the top of their external drive
(`D:\Books` on this PC): one folder per series with files named `<number> - <title>.epub`, and standalone
books at the top as `<title>.epub`. The operator no longer manages books in Calibre. The Calibre library on
this PC is kept as it was and is not the master.

To add a new book, put its EPUB in `Books` under that naming rule. Ask the operator before running any
Calibre command for them.

The operator's library: `C:\Users\dills\OneDrive\Desktop\dillon_calibre_lib` (Calibre 9.8, tools in
`C:\Program Files\Calibre2`). The standard was approved by the operator on 2026-12-03. Hard rule from
the operator: do not mangle anything.

Files here:

- `books.csv`: the approved table, one row per book (`id,title,authors,series,series_index`). Authors
  joined with ` & `. Blank series means standalone. Only the operator approves rows.
- `calibre_lib.py`: the tool (Python standard library only). Every change goes through it. Its `load` command
  writes EPUB copies to a folder for an e-reader (see E-reader folder below).
- `test_calibre_lib.py`: builds a throwaway library in a temp folder and checks the tool. Run by `check.py`.
- `kindle_cloud.py`: lists and deletes emailed Kindle Docs at Amazon (see Kindle cloud below).
- `test_kindle_cloud.py`: checks its matching and delete logic with no network. Run by `check.py`.

## Field rules

| Field | Rule |
|---|---|
| Title | The book's own name only. No series text, no "Book 1", no "A Novel", no "A Science-Fiction Thriller", no "eARC", no brackets. Normal title case, not all caps. A number stays only when it is part of the real name ("The Rift 2"). |
| Authors | The people who wrote it, as "First Last". Co-authors joined the Calibre way ("A & B"). Narrators, translators and editors are removed. |
| Author sort | "Last, First". Calibre's own rule; the tool sets it (see traps). |
| Title sort | Calibre's own rule ("Rift, The"); the tool sets it (see traps). |
| Series | The series name, spelled the same on every book in it. Standalone books have no series. |
| Series number | The reading order number: 1, 2, 3. Looked up, never guessed. |
| Publisher | Empty. |
| Tags | Empty. |
| Kept as is | Cover, description, ISBN and other ids, publish date, language, rating. |

## Kindle title rule (sent copy only)

The copy emailed to the Kindle gets a series-first title, so the Kindle library sorted by Title shows
each series in reading order. The library and `books.csv` keep the clean title above; only the exported
temp copy is changed (title and title sort, set with `ebook-meta.exe`), and its file is named the same
(characters Windows does not allow become `_`), because Amazon sometimes takes the shown title from the
file name. The rule comes from `books.csv` (`kindle_title` in `calibre_lib.py`):

- Book with a series: `<series> <number> - <title>`, e.g. `The Sun Eater 1 - Empire of Silence`,
  `The Rift 2 - The Rift 2`.
- The number is zero-padded to the width of the series' largest number in `books.csv`, so a series
  that reaches 10 books becomes `01`..`10` and Title sort stays in order.
- Book with no series: the plain title (`Influx`).

Kindle collections cannot be set by email or by Calibre (Amazon has no way to do it for emailed books),
so this title rule is the only grouping.

## Safety rules (no mangling)

1. Calibre must be closed while the tools run. Every writing command refuses to run while
   `calibre.exe` or `calibre-server.exe` is running.
2. Before any change, the whole library folder is copied to `C:\Users\dills\calibre_backups\<YYYYMMDD-HHMMSS>\`
   (outside OneDrive) and the file count and byte total are checked.
3. Changes go through Calibre's own command line (`calibredb`). Nobody edits `metadata.db`, the `.opf`
   files or the folders by hand.
4. Book files in the library are never rewritten. Calibre may rename folders and files to match the new
   title; the content stays byte for byte the same.
5. A MOBI book gets an EPUB added beside it. The MOBI stays. DRM is never removed: a DRM file is reported and skipped.
6. The Kindle gets exported copies with the clean details written into the copy. The library file is not touched.
7. Every run prints a before/after table first (dry run). Nothing is applied to a book that is not in `books.csv`.
8. After a run, `calibredb check_library` must report no problems and the book count must be the same as before.
9. Never print, log, save or commit the mail password or the email addresses.

## The process (8 steps)

Run from the repo root. `LIB` is the library path in quotes. Without `--write` every command is a dry
run that changes nothing.

```sh
LIB="C:\Users\dills\OneDrive\Desktop\dillon_calibre_lib"
```

1. **Close Calibre.** Ask the operator to close it (check: `tasklist /FI "IMAGENAME eq calibre.exe"`).
   Do not kill it yourself.
2. **Audit**: list every book that breaks the rules or differs from `books.csv`, and every book not in it.
   Exit 0 means clean.
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py audit "$LIB"
   ```
3. **Plan**: for each book the audit says is "not in books.csv", look up the real title, authors, series
   and number (publisher page, Goodreads, the series' own book list). Show the operator the proposed rows
   and add them to `books.csv` only after the operator approves. Then preview:
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py apply "$LIB"
   ```
4. **Back up** (apply, convert and send also do this themselves with `--write`, before their first change):
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py backup "$LIB"
   ```
5. **Apply** the approved rows (backup, check_library first, `calibredb set_metadata` per book, then verify):
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py apply "$LIB" --write
   ```
6. **Convert**: any book in `books.csv` with no EPUB gets one made from its MOBI. Each EPUB must be a
   valid zip, have a cover, have at least 1 table of contents entry and at least 95% of the MOBI's
   words, or it is skipped and reported, never added.
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py convert "$LIB"
   python .claude/skills/calibre-library/calibre_lib.py convert "$LIB" --write
   ```
7. **Verify**: audit exits 0, and the apply/convert output said `check_library: clean` and
   `Book count unchanged`.
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py audit "$LIB"
   "C:\Program Files\Calibre2\calibredb.exe" check_library --csv --library-path "$LIB"
   ```
8. **Send**: export clean EPUB copies and email each to the single `@kindle.com` address in Calibre's
   email settings. A book is stamped in the `#kindle_sent` ("Sent to Kindle") date column only after
   its email went through, and stamped books are never sent again. With `--write` it backs up the
   library first, and at the end runs `check_library` and checks the book count. Give book ids to send only some.
   Books not in `books.csv`, not clean, with no EPUB, or over 25 MB are skipped and listed. The dry run
   prints each book's Kindle title (see the Kindle title rule).
   `--resend` also sends books already stamped and re-stamps them after the email goes through; it works
   with or without book ids. Use it when the Kindle title rule or a book file changed after the book was sent.
   ```sh
   python .claude/skills/calibre-library/calibre_lib.py send "$LIB"
   python .claude/skills/calibre-library/calibre_lib.py send "$LIB" --write
   python .claude/skills/calibre-library/calibre_lib.py send "$LIB" --write 38 39
   python .claude/skills/calibre-library/calibre_lib.py send "$LIB" --resend
   python .claude/skills/calibre-library/calibre_lib.py send "$LIB" --write --resend 34
   ```

Tell the operator after sending: sort the Kindle library by Title to get each series in order. Amazon
never replaces an older copy, so copies sent before stay until deleted at Amazon > Manage Your Content
and Devices > Docs (`kindle_cloud.py delete`, see Kindle cloud below).

Options on every command: `--csv PATH` (other table), `--backup-root PATH` (other backup folder);
`send` also takes `--mail-config PATH`. The test uses these to stay in a temp folder.

## E-reader folder (X4 Pro)

The Xteink X4 Pro takes plain EPUB files copied over USB and shows them by folder and file name. `load`
writes clean copies into a folder that already exists (`DEST`), one folder per series:

- Book with a series: `DEST/<series>/<number> - <title>.epub`, e.g. `The Sun Eater/1 - Empire of Silence.epub`.
  The number is zero-padded as in the Kindle title rule.
- Book with no series: `DEST/<title>.epub`, e.g. `Influx.epub`.

Characters Windows does not allow become `_` in both names. The copy's title and title sort are set to the
file name without `.epub`. The library is never changed: no backup, no `#kindle_sent` stamp.

```sh
python .claude/skills/calibre-library/calibre_lib.py load "$LIB" "$DEST"
python .claude/skills/calibre-library/calibre_lib.py load "$LIB" "$DEST" --write
```

Give book ids after `DEST` to write only some. Books not in `books.csv`, not clean or with no EPUB are
skipped and listed. A file already there is left alone and listed; `--replace` overwrites it.

## Phone relay (XTEINK app)

The X4 Pro cannot be loaded by USB from this PC, so books reach it over Wi-Fi through the operator's Android
phone. Copy the library to `C:\Users\dills\OneDrive\Books` as it is, series folders kept (PowerShell):

```powershell
robocopy "D:\Books" "C:\Users\dills\OneDrive\Books" *.epub /E
```

The copy reaches the phone only if the OneDrive app on the PC is signed in. If it is not, the operator drags the
`Books` folder into My files at https://onedrive.live.com.

Robocopy exit codes 0 to 7 mean no copy failed. `D:\Books` is only read, and nothing is deleted in OneDrive.
The operator does the phone steps: download the books in the OneDrive app, Import them in the XTEINK app, then
run Cloud Sync on the reader.

If the operator puts the reader's microSD card in this PC, copy straight to it instead, with no phone (here the
card is `F:`; check the letter first):

```powershell
robocopy "D:\Books" "F:\Books" *.epub /E
```

Fonts go in `Fonts` on the card as `<size>-<name>.xtf`.

## Kindle cloud (delete old emailed copies)

Amazon keeps every emailed copy, so a resent book shows up twice on the Kindle. `kindle_cloud.py` lets an
agent list and delete emailed Docs at Amazon > Manage Your Content and Devices > Docs, so the operator does
not have to. Amazon has no API: the tool drives headless Chrome (no window) with a Chrome profile the
operator signed in to, `C:\Users\dills\kindle_agent_profile` (outside the repo and OneDrive), and calls
the Docs page's own requests from inside the page. Python standard library only.

```sh
python .claude/skills/calibre-library/kindle_cloud.py check
python .claude/skills/calibre-library/kindle_cloud.py list
python .claude/skills/calibre-library/kindle_cloud.py delete 34
python .claude/skills/calibre-library/kindle_cloud.py delete --write 34
```

- `check`: exit 0 and "signed in" when the Docs page loads. Otherwise exit 1 and print the sign-in command.
- `list`: read only. Every emailed Doc as title | author | date added, all pages.
- `delete [ids]`: dry run unless `--write`. Picks Docs whose title and author match a `books.csv` row
  (no ids: every row) and prints what it would delete and what it leaves alone. A title matches as the
  plain title, the title sort ("Rift, The"), the Kindle title, or any of those followed by
  ` - <authors>` (books emailed before the Kindle title rule show as "Title - Author"). The author must be
  the row's authors or its first author (Amazon keeps only the first). Only `KindlePDoc` items are ever
  touched, never purchased books. `--write` deletes, then lists again (up to 90 s, because Amazon's list
  lags a few seconds) and exits 1 if a picked Doc is still there or Amazon refused it.

Resend order (a fixed file or a new title rule): delete the old copy first, then send again.

```sh
python .claude/skills/calibre-library/kindle_cloud.py delete 34
python .claude/skills/calibre-library/kindle_cloud.py delete --write 34
python .claude/skills/calibre-library/calibre_lib.py send "$LIB" --write --resend 34
```

If `check` says not signed in (Amazon showed a sign-in, code or captcha page), stop: never type a
password or try to get past it. Ask the operator to paste this line into PowerShell, sign in, tick
"Keep me signed in", check the Docs list shows, then close that Chrome window fully:

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir="C:\Users\dills\kindle_agent_profile" "https://www.amazon.com/hz/mycd/digital-console/contentlist/pdocs/dateDsc/"
```

The tool refuses to run while that profile is open in Chrome, because a second Chrome on the same profile
would hand the job to the open window. Never copy the profile folder or print cookies or tokens.

## Mail settings

`send` reads Calibre's own settings at run time from `%APPDATA%\calibre\smtp.py.json`: `relay_host`,
`relay_port`, `encryption`, `relay_username`, `from_`, the one key of `accounts` ending in `@kindle.com`,
and `relay_password`. Calibre stores the password as the hex of its UTF-8 bytes (`as_hex_unicode`);
`bytes.fromhex(v).decode("utf-8")` gives the same result as Calibre's `from_hex_unicode`. The password is
passed to `calibre-smtp.exe -p` only and scrubbed from any error text. If mail is not set up, the
operator sets it in Calibre: Preferences > Sharing books by email (Gmail needs an app password).

## Calibre command line notes (9.8, checked on this machine)

- `calibredb list --for-machine -f title,authors,author_sort,series,series_index,publisher,tags,formats`
  gives JSON. Empty series and publisher keys are missing, not empty. `authors` is one string joined with
  ` & `. Title sort is not a list field: use `-f template --template "{sort}"`. Custom columns are listed
  as `*label`; an unset datetime comes back as the string `"None"`.
- `calibredb set_metadata ID --field name:value` sets one field; `--field publisher:` and `--field tags:`
  clear them, `--field series:` removes the series (the old series number stays, harmless).
  Field names: `set_metadata --list-fields` (title sort is `sort`).
- `set_metadata` does not recompute author sort or title sort when you change authors or title. The tool
  computes both with Calibre's own functions (`calibre-debug -c` with `authors_to_sort_string` and
  `title_sort`) and sets them in the same call.
- `set_metadata` renames the book folder and file to the new title (old empty author folders are removed).
  The file content is unchanged.
- `calibredb check_library` first vacuums `metadata.db` (it writes). Use `--csv`: empty output (apart
  from the "Vacuuming database..." line) means clean. Run it only in write mode.
- Only one Calibre program may use any library at a time. When `calibre.exe` or another `calibredb`
  (even on a different library) is running, calibredb exits 1 with "Another calibre program such as
  calibre-server.exe or the main calibre program is running". Never run two tool commands at once.
- `calibredb add_custom_column kindle_sent "Sent to Kindle" datetime`; `set_custom` takes the label
  without `#` (`set_custom kindle_sent ID 2026-12-03T21:30:00`, local time). With `#` it fails.
- `calibredb export ID --to-dir D --single-dir --formats epub --dont-write-opf --dont-save-cover --dont-save-extra-files`
  writes the library details into the copy. The file is named from the title sort and authors with `:`
  turned into `_` (e.g. `Rift_ A Science-Fiction Thriller, The - ...epub`), so the tool exports each book
  to its own folder and takes the one EPUB there.
- `ebook-convert in.mobi out.epub --no-default-epub-cover`: without that flag a missing cover is replaced
  by a generated one and the cover check would pass falsely. DRM: the MOBI header encryption field is
  checked first; ebook-convert also fails with a DRM error.
- `calibre-smtp -r HOST --port 587 -e TLS -u USER -p PASS -a FILE -s SUBJECT FROM TO TEXT` sends one mail.
  Gmail's 25 MB limit counts the encoded message, so an EPUB above about 18 MB may still bounce; that
  shows as a failed send and the book is not stamped.
- Gmail rejects (552 5.7.0 "potential security issue") any attachment holding a file with an executable
  extension. Some downloaded EPUBs carry a stray root file named like a website (`oceanofpdf.com`). `send`
  removes such files from the exported copy only and prints what it removed; if the book's OPF manifest
  uses one, the book is not sent.
