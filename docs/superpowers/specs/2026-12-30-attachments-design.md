# Attachments on patterns

**Why:** while working a row, look up a tricky bit in the original PDF or a photo,
over and over, without losing your stitch.

**Goals:** PDFs and photos on any pattern, added in the app or by ChatGPT, one
tap from the counting screen, usable without signal after the first open.

**Non-goals:** annotating files; other file types; attachments without sync on;
ChatGPT editing or deleting anything.

## Approaches

- **Own viewer, PDF.js (picked):** opens over the counting screen where you left
  off, has zoom and search, works offline. Plus a small button to open the file natively.
- The phone's viewer only: little to build, but leaves the app and starts at page 1.
- Pages as pictures from the server: light, but no search or sharp zoom.

Storage: the server's disk, over R2. It has 13 GB free, the data folder is
already backed up nightly, and R2 would need credentials and its own backup.

## Design

- **Separate from pattern sync.** A pattern is one blob, last write wins, so a
  file list inside it would be lost whenever a phone that hadn't seen the file
  yet saved a stitch. Files have their own table; the server is the authority
  and `/api/sync` replies with the current list.
- **Links.** A file opens at `/api/files/<random id>/<name>`. The 128-bit id is
  the credential, so the phone's own viewer can open it without the sync key
  in the link. Ids are masked in the log like the key.
- **Checked by content,** not by claimed type: PDF, JPEG, PNG, WebP, GIF. HEIC is
  refused with an explanation.
- **Limits:** 30 MB a file, 20 a pattern, 1 GB a key, 5 GB in all. Anyone can
  make a sync key, so the total cap is what protects the disk.
- **Deleting a pattern** deletes its files. Backups keep them until they expire.
- **ChatGPT:** `add_pattern` takes the PDF too; `list_patterns` (names only) and
  `attach_file` cover patterns already there. If the file fails, the pattern is
  still saved and the reply says so. Files are fetched over https from public
  addresses only, no redirects.
- **Viewer:** 📎 opens the file last looked at, at the place last looked at.
  ✕ or the phone's back button returns to the same stitch. Keys and taps in the
  viewer never count stitches.
- **Offline:** opened files are kept in the browser. A small service worker
  keeps the app itself, network first, so a reload without signal works too.
- **Tests:** a browser test covers the screens, in the same `[check]`.
