# Bundle format (v1.0)

The contract for the files smpldoc writes for each document. It changes only as described under
"Versions"; what smpldoc writes is described under "What smpldoc writes".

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
   a **reprocess** (read the original again, slower),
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

## What smpldoc writes

The runner writes one bundle per readable document, between the extract step and the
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
  dpi, except for a TIFF that states it; the boxes are fractions of the page either way.
- **Text in pixels is read several times.** A scanned page, a JPEG or a PNG is first read once to see how
  high its words are, whether its lines lean and whether it reads at all. A JPEG is first turned the way its
  camera says (EXIF). A page that reads badly is tried turned: a small drawing of it shows which way its lines
  run, to a quarter turn, so a page whose lines run level or straight up is tried on its side and upside
  down, a page photographed at another angle is tried the four ways its lines can run, and the turn that
  reads best is kept. A page covered in specks, of which 20 words or more still read for certain, is upright
  and is not tried turned; a turn that reads that well ends the search. The page is then drawn again with its words about 28 pixels high, the size Tesseract
  reads best, and upright when its lines lean more than a degree (a new drawing that reads clearly less is
  not kept), and read up to seven ways: other page layouts, thresholds, twice at half size, where print
  larger than the rest reads best and a stroke through a zero fades, and at a smaller size. A reading that
  would add nothing is left out. A page on which the first two readings give the same words with confidence
  is read no more; where they give four words in five alike, the print is clear and the smaller size is left
  out; and the readings at half size, which are for numbers, are left out when no more than a quarter of the
  page's numbers are still in doubt after the readings at full size. All the readings of one page share one
  time limit; when it runs out, the readings made so far are the page, and once a quarter of it is used only
  the two readings that find most (another threshold, scattered words) are still made.
- **How the readings become one.** Where the readings differ, the text with the most confidence behind it
  wins and keeps the box and confidence of its surest reading. Readings that split a place into words
  another way (`$8)` `.62` against `$81.62`) are counted together: the same letters are a vote for what
  stands there, and other letters replace it when the readings that gave them have more confidence together.
  A word only the extra readings found is kept when their confidence comes to at least 0.3. Each word is in
  the result once. Each word
  read this way also carries, for the code that looks for values (it is not written to `text.json`):
  `agree`, the share of all the readings of the page that gave this text at this place (1 of 7 is 0.14,
  all 7 is 1), and `others`, every other text read at this place with the confidence behind it summed over
  the readings that gave it, surest first. Words of a PDF's own text, and of a page read once, have `agree`
  1 and no `others`.
- **What else a character could be.** Tesseract weighs several characters for each place in a word, and is
  asked for them (`lstm_choice_mode=2`, as hOCR). A word read from pixels carries them in `chars`, also only
  for the code that looks for values: one entry for each character of its text, each a list of (character,
  how likely from 0 to 1), likeliest first, without the character that was read and without any choice under
  0.1; an empty entry where nothing else was likely, and no `chars` at all when that is so for the whole
  word. Over several readings that gave the same text, each choice has the likelihood of the reading that
  found it likeliest. `$6.86` with `0` at 0.56 for its first `6` and `0` at 0.33 for its last may be `$0.80`.
  The choices widen what can be checked against the rest of the page; they
  do not say which is right. The likelihood is Tesseract's own for that place, not a word's confidence.
- **Boxes** are fractions of the page as it was read: for a page that was turned or straightened that is the
  page with its text upright. A page turned a quarter has its width and height swapped; a page turned by
  another angle has the width and height of the upright frame around it. A TIFF is read like a scanned PDF,
  page by page, when its pixels are stored in strips that are plain or packed by PackBits, LZW, Deflate or
  fax group 4, as grey, black and white, RGB or a palette. Any other TIFF (tiles, JPEG or fax group 3 inside,
  16 bits), a PNG with transparency, an interlaced PNG and a picture Poppler cannot draw are read once, as
  they are.
- **Engines:** the manifest names each program that read the document, with the version installed:
  `split` and `pdf-text` (Poppler) for a PDF, `ocr` (Tesseract) when any page was read from pixels, then
  `layout` (`reader-blocks`), `fields` (`label-lines`) and `card`.
- **Layout and fields from a reading:** blocks and lines are the reader's own. A field is a line that starts
  with up to four words, the last ending in a colon (`Amount due: 1234.56`); its value is the rest of the line,
  its evidence those words, and its confidence the lowest of theirs. A colon inside a word (`10:30`) is not a
  label. After those lines come `company`, `date`, `total` and the document's number (`invoice_number`,
  `receipt_number` and so on), found wherever they are printed, such as under a heading or far from their label. They
  are reasoned from the whole page and there is one answer to each. A line whose label says it holds one of them
  (`Amount due:`, `Invoice date:`, `Invoice no:`, `Store:`) is kept as it is where it agrees with that answer and left out where
  it does not; where the page gave no answer, such a line is kept from a PDF's own text and left out from a page read
  from pixels. On a page read from pixels, marks that are no letter or digit and doubtful words of one to three letters
  are passed over, a page that still leans is straightened before its rows are made, a digit read as a letter inside
  an amount or a date is put right (`l2.5O` is `12.50`), and a number read with little confidence is not given. There a
  total needs two witnesses when amounts disagree: its label, the subtotal and tax that add up to it, the lines above
  that add up to it, or what was paid. A subtotal and a tax at a usual rate give the total when the total itself was
  not read, or was read with one digit wrong; its evidence is then the words of the total as read, or of the subtotal and the tax. Where the
  readings of a page gave a word in more than one way (`others`), or the reader thought a character might be another
  digit (`chars`, at a likelihood of 0.3 or more), that reading is taken for a total only when the amounts then add up
  (the subtotal and tax, or what was paid less the change): one word, or two that add up to the amount beside the word
  "total". Zeros printed with a stroke and read as 6, 8 or 9 are put back together where the page's numbers show five or
  more such digits and no more zeros than that, and the amounts then agree. The value is then that reading, not the
  word's `text`. A total with one witness is left out when another reading of its own word is printed on another line
  of the totals. Where no line names a total, the one amount of the page is the total, or the largest amount when three
  or more lines just above it add up to it. A number is held to a higher confidence the lower its words' `agree`, and
  one read in two parts that all but touch is one number. A first digit that makes a month
  that cannot be is put right (`62/14/19` is `02/14/19`); where the page shows no date at all, a word shaped like a
  date is read with one or two of its likely digits if that makes exactly one day. The day under a rubber stamp is not
  the date, and the owner of a bank account in wiring instructions counts for the company. When two answers are about
  as likely, the field is left out. Known labels with their value beside or under them follow, with the engine
  `known-labels` ([TYPES.md](TYPES.md)): those that are no company, date, total or number of the document, which the answer above
  decides, also where it gave none.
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
