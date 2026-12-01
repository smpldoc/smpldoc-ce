# Bundle format (v1.0 draft)

**Status: v1.0 schemas, validator and writer built. smpldoc writes a bundle for each plain-text,
PDF, TIFF, JPEG and PNG document (see "What smpldoc writes today").** This page is the
contract. Once v1.0 is released, it changes only as described under "Versions".

- Schemas: `smpldoc/domain/schemas/bundle/1.0/*.schema.json` (JSON Schema 2020-12).
- Example: `tests/fixtures/bundles/1.0/invoice/` (fictional).
- Check one: `python -m smpldoc bundle-validate FOLDER` (no configuration needed).

A **bundle** is everything smpldoc knows about one document. One email can carry several
documents, so one job can have several bundles.

## Layout

```
bundles/<company>/<bundle-id>/
  manifest.json
  original/<file name as received>
  text.json
  layout.json
  fields.json
  card.json
  pages/0001.png ...      optional, regenerable
  history/<version>/...   older derived files, kept after an upgrade
```

`<bundle-id>` and `job_id` are smpldoc ids: 32 lowercase hex characters, time ordered. Paths are
the same in a folder and in a bucket. All JSON is strict UTF-8 (no duplicate keys, no `NaN`), keys
in `snake_case`, times in UTC ISO 8601 ending in `Z`, dates `YYYY-MM-DD`, and amounts as decimal
strings (`"1234.56"`), never floats.

## Files

### `manifest.json`

```json
{
  "format": "smpldoc.bundle",
  "version": "1.0",
  "bundle_id": "019ac8f0c4000000000000000000b001",
  "company": "acme",
  "job_id": "019ac8f0c4000000000000000000a001",
  "created_at": "2026-12-01T09:30:00Z",
  "source": {"kind": "mail", "sender": "scanner@example.com", "subject": "Scan", "received_at": "2026-12-01T09:29:58Z"},
  "original": {"path": "original/scan-0001.pdf", "content_type": "application/pdf", "size": 182044, "sha256": "..."},
  "engines": [{"step": "ocr", "name": "tesseract", "version": "5.3.0"}],
  "files": {"text.json": "sha256...", "layout.json": "sha256...", "fields.json": "sha256...", "card.json": "sha256..."},
  "upgraded_from": []
}
```

### `text.json`: the raw data and where it is

Every piece of text read from the document, in reading order. Positions are fractions of the page
(0 to 1, origin top left), so they do not depend on the scan resolution.

```json
{"pages": [{"page": 1, "width_pt": 612, "height_pt": 792, "rotation": 0, "source": "ocr",
  "words": [{"id": "p1w1", "text": "Invoice", "box": [0.08, 0.06, 0.21, 0.09], "confidence": 0.97}]}]}
```

`source` is `pdf-text` when the PDF carried its own text, or `ocr` when it was read from pixels.

### `layout.json`: enough to rebuild the document

The structure on top of `text.json`, by reference to word ids: blocks (heading, paragraph, table,
form field, signature, stamp), lines, table cells, and reading order. A renderer can rebuild the
document's content and layout from `text.json` and `layout.json` alone. It is a faithful
replica, not a pixel copy: the original stays in the bundle for that.

### `fields.json`: the answer, with its evidence

```json
{"kind": "invoice",
 "fields": [{"name": "amount_due", "value": "1234.56", "confidence": 0.93,
             "evidence": ["p1w88", "p1w89"], "engine": "rules"}]}
```

Every value points to the words it was read from, so a person or an agent can check it.

### `card.json`: the quick read

Small on purpose (at most 2048 bytes), so thousands can be searched at once.

```json
{"kind": "invoice", "category": "financial", "title": "Invoice 4471 from Example Supply Co",
 "parties": ["Example Supply Co", "Acme Ltd"], "dates": {"issued": "2026-11-28", "due": "2026-12-28"},
 "totals": {"currency": "USD", "amount_due": "1234.56"}, "pages": 2, "language": "en",
 "summary": "Invoice for 40 pallets of packaging, due 28 December.", "tags": []}
```

Categories in v1.0: `financial`, `legal`, `logistics`, `identity`, `correspondence`, `other`.
Kinds start with `invoice`, `bill`, `receipt`, `statement`, `contract`, `delivery-note`,
`purchase-order`, `letter`, `form`, `document` (unknown).

## Versions

`version` is `MAJOR.MINOR`.

- **Minor (1.0 to 1.1):** only adds optional fields or new kinds and categories. A 1.0 reader
  checks a 1.1 bundle leniently: unknown fields and unknown list values are accepted, everything
  else is checked. A bundle of the reader's own version is checked strictly: an unknown field is an
  error. A 1.1 reader reads 1.0 as is.
- **Major (1.x to 2.0):** may rename or restructure. It ships with an upgrade.
- smpldoc always reads every older version. It writes only the current one.

### Upgrades

Each version step has:

1. an upgrade note at `docs/bundle-upgrades/<from>-to-<to>.md`: what changed, why, and whether the
   upgrade is a **migrate** (rewrite the derived files from the old ones, fast, no engine needed) or
   a **reprocess** (read the original again, slower, may use an AI service),
2. an upgrade function with tests,
3. example bundles of the old version that must upgrade with nothing lost.

An upgrade never touches `original/`. It moves the old derived files to `history/<old version>/`,
writes the new ones, and adds a line to `upgraded_from` in the manifest, so it can be undone.

## Rules

- Allowed files: `manifest.json`, the original under `original/`, the four derived files, and
  anything under `pages/` or `history/`. Every file except the manifest and the original is listed
  in `files` with its SHA-256; the original carries its own hash and size.
- Paths are relative, use `/`, and have no empty, `.` or `..` parts. A link is never followed.
- Word ids are `p<page>w<n>` and unique; blocks are `p<page>b<n>`. Every id in `layout.json` and in
  `fields.json` evidence must be a word in `text.json`. Pages are numbered from 1, in order, and the
  card's page count matches. The card's kind matches `fields.json`.
- A bundle holds only what came in and what was read from it. No secrets, no tokens, no settings.
- Every file is listed with its hash in the manifest. `bundle validate` fails on a mismatch.
- Bundles are data. Nothing in a bundle is ever executed.

## What smpldoc writes today

Roadmap step 2. The runner writes one bundle per readable document, between the extract step and the
rules step. A `bundle` step event records `N written` and, if any were skipped, how many and why.

- **Where:** `<data dir>/bundles/<company slug>/<bundle id>/`, with the paths above. The bundle id is the
  document's id. Folders are created with mode 700.
- **Which documents:** attachments. The message text is a document only when nothing is attached.
  `text/plain` is read as text. PDF, TIFF, JPEG and PNG files are read by the local reader; their kind is
  decided from the file's first bytes, never from its name or the sender's content type. Anything else is
  skipped with the reason `not-readable-yet`; an empty text is `empty`; text over 256 KiB is `too-large`.
  A file the reader refuses is skipped with its reason: `too-many-pages`, `too-large` (over 25 MB),
  `encrypted`, `unreadable`, `timeout`, or `no-reader` (the programs are missing). A skipped document
  still takes part in the job exactly as before: only its bundle is missing.
- **Whole or not at all:** a bundle is written to a temporary folder and moved into place. Writing again
  (after a crash, or a reprocess) replaces the whole bundle. If the write fails the step is retried like any
  other, and the job fails after the last try.
- **Same input, same bytes.** `created_at` and `received_at` are the time the job arrived, in UTC, so a
  rewritten bundle is byte for byte the same unless the extraction changed.
- **PDFs:** each page's own text and word positions come from Poppler (`source: "pdf-text"`,
  confidence 1). A page with fewer than 20 letters and digits of its own is also drawn at up to 300 dpi
  (never more than 5000 pixels on its long side) and read by Tesseract, and whichever found more is kept,
  so a scan with a stamped page number is still read from its pixels (`source: "ocr"`). Page sizes are the
  PDF's own, in points.
- **Images:** every page of a TIFF, and JPEG and PNG files, are read by Tesseract (`source: "ocr"`), with
  each word's confidence. Images rarely state their real size, so `width_pt` and `height_pt` assume 300
  dpi; the boxes are fractions of the page either way.
- **Engines:** the manifest names each program that read the document, with the version installed:
  `split` and `pdf-text` (Poppler) for a PDF, `ocr` (Tesseract) when any page was read from pixels, then
  `layout` (`reader-blocks`), `fields` (`label-lines`) and `card`.
- **Layout and fields from a reading:** blocks and lines are the reader's own. A field is a line that starts
  with up to four words, the last ending in a colon (`Amount due: 1234.56`); its value is the rest of the line,
  its evidence those words, and its confidence the lowest of theirs. A colon inside a word (`10:30`) is not a
  label.
- **Text positions:** plain text has no page, so words sit on a fixed grid of 60 lines by 100 columns per
  page (longer lines are squeezed to fit), with `source: "text"` and confidence 1. The boxes give reading
  order and place on the grid, not ink on paper.
- **Layout:** each run of non-blank lines is one `paragraph` block.
- **Fields:** the `Name: value` pairs the extractor read, in order. Evidence is the words of the value on the
  first unused line that holds it, with confidence 1. A value that no line matches is kept with no
  evidence and confidence 0.5. Names are made to fit the format (`2nd_total` becomes `f_2nd_total`).
- **Card** (engine `rules`, `smpldoc/domain/card.py`): made offline from the document's text and fields by
  rules anyone can read. Anything that cannot be told for sure is left out, never guessed.
  - **Kind:** each kind has strong words (2 points: `invoice`, `Rechnung`, `delivery note`, `Dear ...`) and weak
    ones (1 point). A strong word in a short heading line or the subject, or in a field name, adds 2 more. The
    highest score of at least 3 wins; otherwise the kind is `document`. `fields.json` gets the same kind.
  - **Category** follows the kind. A form or unknown document with two or more identity words (passport, date
    of birth, nationality, ...) is `identity`.
  - **Dates** come from date fields: `issued` (`date`, `invoice_date`), `due` (`due_date`, `payment_due`), or the
    field's own name (`order_date` becomes `order`). Accepted: `2026-12-01`, `01.12.2026` (always day first),
    `25/12/2026`, `1 December 2026`, `Dec 1, 2026` and month names in English, German, French, Spanish, Italian,
    Dutch and Portuguese. A date that could be read two ways (`03/04/2026`) is left out.
  - **Totals** come from amount fields: `total`, `amount_due`, `subtotal`, `tax`, `net`. `1,234.56`, `1.234,56`,
    `1 234,56`, `1'234.50` and `(12.00)` are understood. The currency is set only when exactly one is named,
    in the amounts or else in the text (`€`, `£`, `$` as USD, or a code such as `CHF`).
  - **Parties:** the issuer (`from`, `vendor`, `supplier`, ...) first, then `bill_to`, `customer`, `ship_to` and
    the like. For an invoice, bill, receipt, statement, delivery note or order with no issuer field, the first
    line of the document is the issuer when it looks like a name.
  - **Title:** the kind, its number and its issuer (`Invoice INV-1042 from Example Supply Co`). An unknown
    document keeps the subject, or the file name.
  - **Language:** the commonest of English, German, French, Spanish, Italian, Dutch and Portuguese by their
    short words, or `und` when it is not clear.
  - **Summary:** one plain sentence from what was found. **Tags:** the kind and category, and `scanned` when
    any page was read from pixels. A card that would pass 2048 bytes is shortened in a fixed order.
- **Original:** stored exactly as received, under `original/` with a safe version of its file name.

Check any bundle with `python -m smpldoc bundle-validate FOLDER`.
