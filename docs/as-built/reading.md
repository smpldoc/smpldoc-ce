# As built: reading

How a document becomes text, values and a bundle. Everything here runs on the container's own machine, except
`module-openrouter`, which is off until it is set up.

### `extract-plain-text` 1.0.1

*Since 0.1.0.* Reads `Name: value` lines from text documents, such as the email's own text.

- No network and no AI service.
- Only text types are read: at most 100 values, from lines of at most 200 characters.

**Expected tests**

- `tests/test_adapters.py` (`PlainTextExtractorTest`): lines become pairs, other types give nothing, the limits hold, and the shared `ExtractorContract` passes

### `extract-pdf-image` 1.4.0

*Since 0.1.0.* Reads PDF, TIFF, JPEG and PNG with Poppler and Tesseract, with the place of every word and how sure the reader is.

- The kind comes from the file's first bytes, never from its name or the type the sender gave.
- A PDF page with its own text is read from that text. A page with fewer than 20 letters and digits is drawn and read as a picture.
- `Label: value` on one line becomes a value: at most 100 a document, labels of at most 4 words.
- The company, date, total and number of an invoice or receipt are reasoned from the whole page, wherever they are printed
  (`domain/details.py`). There is one answer to each, and none when two are about as likely.
- A page read as a picture is read several times, turned upright and at the size that reads best; the readings are joined word
  by word, and each word keeps how many agreed on it.
- A scan can be made into a searchable PDF: the same picture with its words under it. Pages are drawn for the portal here too.
- Each program runs apart, without a shell, with 120 seconds and 512 MB. A drawn page is at most 5,000 pixels on its long side.
- At most `SMPLDOC_READER_MAX_PAGES` pages (100) and 25 MB. A file that cannot be read gives one of six codes: `too-large`,
  `too-many-pages`, `unreadable`, `timeout`, `no-reader`, `encrypted`.

**Expected tests**

- `tests/test_reading.py` (`SniffTest`, `LabelFieldsTest`, `ReadErrorTest`): the sender cannot choose the kind; labels give values with their words as evidence; an error carries only its code
- `tests/test_local_reader.py` (`ParseTest`, `MissingEnginesTest`, `FailingProgramTest`, `RealEnginesTest`): real files of every kind are read; broken, huge and slow ones end with a code and never a crash
- `tests/test_details.py` (`FindTest`, `TotalTest`, `CompanyTest`, `DateAndNumberTest`, `InReadingTest`): the four details are found beside, under and far from their labels, a doubtful one is left out, and a line that disagrees with the page loses its name

### `document-types` 1.1.0

*Since 0.2.1.* Says what each document is while it is read, before any rule runs, and finds the values people look for
([TYPES.md](../TYPES.md)).

- Eight types: `bill`, `receipt`, `statement`, `order`, `delivery`, `contract`, `resume`, `identity`. Anything that is none of them for
  sure is `document`, also when it could not be read.
- Patterns over text that was read anyway. No model and no network.
- Operator's tags: at most 50 a mailbox, each with 1 to 10 markers of 2 to 80 characters. Every marker has to be there, as whole
  words. A tag may name the type, and then it wins.
- The type, tags, folder and what to check are the values `smpldoc.type`, `smpldoc.tag`, `smpldoc.folder` and `smpldoc.check`. No
  outside answer can write a name that starts with `smpldoc.`.
- A label that gave a `Name: value` pair is not read again as a known label.
- Known labels, with the value beside or under them, on the first 10 pages. A value of the wrong shape is left out. The last
  total on the page wins.
- Word files: only the part with the text is opened, at most 10 MB unpacked. A file that declares its own XML entities is refused.
- The values beside known labels are those that are no company, date, total or number of the document: those four are left to
  the answer reasoned from the whole page, also where it gave none.

**Expected tests**

- `tests/test_doctype.py` (`BuiltInTypesTest`, `TagsTest`): each type is found from its own words, a doubtful one is `document`, and it takes next to no time
- `tests/test_known_fields.py` (`KnownFieldsTest`): invoices in columns give the right values, and what does not look right is left out
- `tests/test_entries.py` (`WordFileTest`): Word text is read; a hostile, broken or huge file gives nothing
- `tests/test_reading_types.py` (`TypesTest`): the whole way from a file to a typed job that a rule can use

### `card` 1.1.0

*Since 0.1.0.* A few hundred bytes about a document: its kind, who it is between, its dates and totals ([BUNDLE_FORMAT.md](../BUNDLE_FORMAT.md)).

- Made by rules anyone can read, offline. The same document always gives the same card.
- What cannot be told for sure is left out: an ambiguous date such as `03/04/2026`, or an amount when two currencies are present.
- A document that matches no kind clearly is called `document`. A type that is already known is taken as it is.

**Expected tests**

- `tests/test_card.py` (`KindTest`, `DatesTest`, `TotalsTest`, `PartiesTitleSummaryTest`, `LanguageTest`, `SafetyTest`): each kind is known by its own words in several languages; dates and amounts are right or left out; every card is small, valid and free of control characters

### `bundle-format` 1.0.0

*Since 0.1.0.* The bundle, version 1.0: the original file with its text, layout, fields and card, each listed with its hash
([BUNDLE_FORMAT.md](../BUNDLE_FORMAT.md)).

- `bundle-validate FOLDER` checks one with no settings and no network.
- A newer minor version is read and its additions ignored. A newer major version is refused.
- Links are refused. A bundle has at most 2,000 files and 256 MB.

**Expected tests**

- `tests/test_bundle.py` (`ExampleBundleTest`, `ManifestTest`, `IntegrityTest`, `ContentTest`, `CliTest`): the example is valid; a changed, missing or extra file is found; every value points at real words
- `tests/test_schema_check.py` (`SchemaCheckTest`): the checker refuses any schema keyword it does not understand

### `bundle-write` 1.1.0

*Since 0.1.0.* Writes a bundle for each document that can be read.

- Each value says which way it was found: a `Name: value` line, or a known label.
- The original is stored exactly as it came. The same input gives the same bytes, so writing twice is harmless.
- Plain text has no real page, so its words are placed on a grid of 60 lines by 100 characters.
- A document that cannot be read gets no bundle, and the job's history says why.

**Expected tests**

- `tests/test_bundle_writer.py` (`WrittenBundleIsValidTest`, `TextAndPositionsTest`, `LayoutTest`, `FieldsAndCardTest`, `OriginalNameTest`, `SkipReasonTest`, `ReadDocumentBundleTest`): every bundle passes `bundle-format`'s own check; every word has a place; a hostile file name cannot leave its folder

### `bundle-store` 1.0.1

*Since 0.1.0.* Stores a bundle whole or not at all, apart for each company.

- Written to a temporary folder and moved into place, so a reader sees the old bundle or the new one. It is on the disk
  before the write returns.
- Every name is checked before anything is written. Links are never followed.

**Expected tests**

- `tests/test_adapters.py` (`FileBundleStoreTest`): the shared `BundleStoreContract` passes; a refused write leaves nothing; files and folders are flushed before the bundle gets its name; no company reads another's bundle

### `module-openrouter` 0.1.2

*Since 0.2.0.* An AI model of the operator's choice, with their own key, as a second reader ([modules/openrouter.md](../modules/openrouter.md)).

- Off until a plugin is added. It needs feature level 3.
- **Read** asks for up to 20 named fields when a document could not be read. It only adds values, never replaces one, and the
  job waits for a person unless `read.then=rules`.
- **Compare** takes about 1 in 100, 10 or 2 finished jobs, on its own thread, and never changes a job.
- Sent out: pictures of at most 5 pages and the names of the fields. Nothing about the email or the job.
- Every value comes with the printed line it was copied from and is checked against that line, its type and the words on the
  page. A refused value is asked for once more, then left out.
- At most `daily-limit` calls a day (40), counted across restarts. `privacy` starts at `zero-retention`.

**Expected tests**

- `tests/test_answer_form.py` (`FieldsTest`, `FormTest`, `CheckTest`, `AskTest`, `CompareTest`, `SampleTest`): each kind of bad answer is refused with its reason, and one bad field leaves the others
- `tests/test_second_reader.py` (`CallTest`, `ReadTest`, `CompareTest`, `SettingsTest`): a document read well never leaves the container; every way the service can fail holds the job and loses nothing; the key never follows a redirect
